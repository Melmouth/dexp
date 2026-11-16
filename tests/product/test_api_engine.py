"""Local provider fixtures exercise the API engine without a paid inference."""
import asyncio
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, replace
import json
import socket
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from harness.product.api_connections import APIConnection
from harness.product.api_engine import APIEngine
from harness.product.api_transport import APITransport, strict_json
from harness.product.frontend_catalog import model_catalog, validate_session_selection
from harness.product.native_policy import ProviderAdmissionError
from harness.product.providers import ProviderManager


@contextmanager
def error_code(code):
    with pytest.raises(ProviderAdmissionError) as caught:
        yield
    assert caught.value.code == code


@pytest.fixture
def connection(monkeypatch):
    monkeypatch.setenv('HARNESS_FIXTURE_KEY', 'fixture-provider-credential')
    return APIConnection(id='api-team', driver='openai_responses', endpoint='http://127.0.0.1:9123/v1/responses',
        api_key_env='HARNESS_FIXTURE_KEY', workspace_ids=('main',), user_ids=('alice',), models=('fixture-model',),
        state='qualification_only', allow_insecure_loopback=True)


def configured(connection):
    return ProviderManager(api_connections=[connection], api_allowed_endpoints=[connection.endpoint])


@pytest.mark.parametrize('driver', ['openai_responses', 'anthropic_messages'])
@pytest.mark.parametrize('managed', [False, True])
def test_api_welcome_defers_to_server_lifecycle_but_standalone_keeps_its_greeting(connection, mcp, driver, managed):
    manager = configured(replace(connection, driver=driver, protocol=None))
    b = binding(manager, provider=driver, welcome_managed=managed)
    events = []
    async def scenario():
        async def emit(kind, payload):
            events.append((kind, deepcopy(payload)))
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'token', None,
            http_transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response(driver, text='Réponse.'))))
        try:
            return await engine.send(b, 'Question', emit)
        finally:
            await engine.close()
    assert asyncio.run(scenario())['ok']
    welcome = [p for kind, p in events if kind == 'assistant.message' and p.get('message_id', '').startswith('api-welcome-')]
    assert len(welcome) == (0 if managed else 1)
    assert any(kind == 'assistant.message' and p.get('text') == 'Réponse.' for kind, p in events)


def binding(manager, **extra):
    selection = validate_session_selection(manager, SimpleNamespace(id='main'), SimpleNamespace(user_id='alice'),
                                          connection_id='api-team')
    return {'user_id': 'alice', 'workspace_id': 'main', 'provider': 'openai_responses', 'account_id': '',
            'connection_id': 'api-team', 'execution_path': 'remote', 'selection': selection, 'task_id': 'fixture-task', **extra}


def response(driver, *, text='', calls=(), model='fixture-model', response_id='response-1'):
    if driver == 'openai_responses':
        return {'id': response_id, 'model': model, 'status': 'completed', 'usage': {'input_tokens': 12, 'output_tokens': 8},
            'output': ([{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]}] if text else []) +
                [{'type': 'function_call', 'call_id': identifier, 'name': name, 'arguments': json.dumps(arguments)}
                 for identifier, name, arguments in calls]}
    if driver == 'anthropic_messages':
        return {'id': response_id, 'model': model, 'stop_reason': 'tool_use' if calls else 'end_turn',
            'usage': {'input_tokens': 12, 'output_tokens': 8},
            'content': ([{'type': 'text', 'text': text}] if text else []) +
                [{'type': 'tool_use', 'id': identifier, 'name': name, 'input': arguments} for identifier, name, arguments in calls]}
    return {'id': response_id, 'model': model, 'usage': {'prompt_tokens': 12, 'completion_tokens': 8},
        'choices': [{'index': 0, 'finish_reason': 'tool_calls' if calls else 'stop', 'message': {'role': 'assistant', 'content': text or None,
            'tool_calls': [{'id': identifier, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(arguments)}}
                           for identifier, name, arguments in calls]}}]}


TOOLS = [{'name': 'harness_capabilities', 'description': 'Capabilities',
          'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'note_read', 'description': 'Read', 'inputSchema': {'type': 'object', 'properties': {
        'value': {'type': 'string'}, 'runtime_context': {'type': 'object'}}, 'additionalProperties': False},
     '_meta': {'harness/capability': 'note.read'}, 'annotations': {'readOnlyHint': True}},
    {'name': 'note_save', 'description': 'Save', 'inputSchema': {'type': 'object', 'properties': {
        'text': {'type': 'string'}, 'runtime_context': {'type': 'object'}}, 'additionalProperties': False},
     '_meta': {'harness/capability': 'note.save'}, 'annotations': {'readOnlyHint': False}},
    {'name': 'evidence_assess', 'description': 'Assess', 'inputSchema': {'type': 'object', 'properties': {
        'run_id': {'type': 'string'}, 'runtime_context': {'type': 'object'}}},
     '_meta': {'harness/capability': 'evidence.assess'}, 'annotations': {'readOnlyHint': True}}]


class FixtureMCP:
    calls = []
    receipts = {}
    tools_value = TOOLS

    def __init__(self, url, token, elicitation):
        self.elicitation = elicitation

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def tools(self):
        return deepcopy(self.tools_value)

    async def call(self, name, arguments):
        self.calls.append((name, deepcopy(arguments)))
        key = arguments.get('runtime_context', {}).get('idempotency_key')
        if key in self.receipts:
            return deepcopy(self.receipts[key])
        result = {'structuredContent': {'ok': True, 'data': {'value': 'observed'}, 'run_id': 'a' * 32,
                                       'call_id': 'b' * 32, 'evidence_ids': ['c' * 32]}}
        self.receipts[key] = result
        return deepcopy(result)


@pytest.fixture
def mcp(monkeypatch):
    FixtureMCP.calls, FixtureMCP.receipts, FixtureMCP.tools_value = [], {}, TOOLS
    monkeypatch.setattr('harness.product.api_engine.MCPConnection', FixtureMCP)
    return FixtureMCP


def test_api_selection_has_connection_without_fabricated_native_account(connection):
    manager = configured(connection)
    b = binding(manager)
    assert manager.authorize_binding(b) is connection
    assert manager.accounts == []
    assert b['selection']['qualification_sha256'] is None
    assert b['selection']['configuration_sha256']
    catalog = model_catalog(manager, 'alice', 'main')
    assert catalog['instances'][0]['connection_id'] == 'api-team'
    assert catalog['instances'][0]['models'][0]['access_status'] == 'not_verified'
    assert model_catalog(manager, 'bob', 'main')['instances'] == []
    assert manager.public_connections('alice', 'other') == {'connections': []}
    assert 'fixture-provider-credential' not in json.dumps(catalog)
    assert 'HARNESS_FIXTURE_KEY' not in json.dumps(catalog)
    manager.set_connection_admission(lambda b, c: False)
    assert model_catalog(manager, 'alice', 'main')['instances'] == []
    with error_code('api_connection_denied'):
        manager.authorize_binding(b)


def test_connection_scope_denial_hides_only_the_connection_not_the_catalogue(connection):
    from harness.product.store import ProductError
    manager = configured(connection)
    def denied(*args):
        raise ProductError('connection_scope_denied', 'Connexion non autorisée.', 403)
    manager.set_connection_admission(denied)
    assert manager.public_connections('alice', 'main') == {'connections': []}
    assert model_catalog(manager, 'alice', 'main')['instances'] == []
    def unavailable(*args):
        raise ProductError('state_unavailable', 'État indisponible.', 503)
    manager.set_connection_admission(unavailable)
    with pytest.raises(ProductError) as caught:
        manager.public_connections('alice', 'main')
    assert caught.value.code == 'state_unavailable'


def test_missing_local_secret_is_unavailable_without_an_inference_or_entitlement_claim(connection, monkeypatch):
    from harness.product.store import ProductError
    manager = configured(connection)
    monkeypatch.delenv('HARNESS_FIXTURE_KEY')
    instance = model_catalog(manager, 'alice', 'main')['instances'][0]
    assert instance['status'] == 'unavailable'
    assert instance['models'][0]['qualified'] is False
    assert instance['models'][0]['disabled_reason'] == 'api_credential_unavailable'
    assert instance['models'][0]['access_status'] == 'not_verified'
    with pytest.raises(ProductError) as caught:
        binding(manager)
    assert caught.value.code == 'api_credential_unavailable'


@pytest.mark.parametrize('driver,options', [
    ('openai_responses', {'reasoning_effort': True}),
    ('openai_responses', {'reasoning_effort': 'execute-shell'}),
    ('anthropic_messages', {'reasoning_effort': 'ultra'}),
    ('openai_responses', {'max_output_tokens': True}),
    ('openai_responses', {'max_output_tokens': 0}),
    ('openai_responses', {'max_output_tokens': 131073}),
    ('litellm', {'temperature': float('nan')}),
    ('litellm', {'temperature': float('inf')}),
    ('litellm', {'temperature': True}),
    ('litellm', {'temperature': -1}),
    ('openai_responses', {'api_key': 'model-controlled-secret'}),
    ('openai_responses', {'endpoint': 'https://model-controlled.example'}),
    ('openai_responses', {'tools': [{'type': 'code_interpreter'}]}),
])
def test_only_typed_supported_model_options_can_reach_a_transport(connection, driver, options):
    with error_code('api_model_option_not_supported'):
        replace(connection, driver=driver, protocol=None).profile('fixture-model', options)


@pytest.mark.parametrize('changes,code', [
    ({'endpoint': 'https://unapproved.example/v1/responses', 'state': 'production_authorized', 'authorization_reference': 'customer-approval'}, 'api_endpoint_not_admitted'),
    ({'endpoint': 'https://approved.example/v1/responses'}, 'api_endpoint_not_admitted'),
    ({'workspace_ids': ()}, 'api_workspace_scope_required'),
    ({'workspace_ids': ({},)}, 'invalid_api_workspace_ids'),
    ({'api_key_env': 'literal key value'}, 'api_secret_reference_required'),
    ({'endpoint': 'http://nonloopback.example/v1/responses'}, 'api_endpoint_not_admitted'),
    ({'endpoint': 'https://user:password@example.com/v1/responses'}, 'api_endpoint_not_admitted'),
    ({'endpoint': 'https://example.com/v1/responses?token=secret'}, 'api_endpoint_not_admitted'),
])
def test_connection_admission_is_closed(connection, changes, code):
    with error_code(code):
        value = replace(connection, **changes)
        value.verify({connection.endpoint})


def test_account_and_connection_registry_are_authoritative_after_bootstrap(connection):
    class Registry:
        accounts = None
        connections = None

        def load_provider_accounts(self):
            return self.accounts

        def save_provider_accounts(self, values):
            self.accounts = deepcopy(values)

        def load_provider_connections(self):
            return self.connections

        def save_provider_connections(self, values):
            self.connections = deepcopy(values)

    registry = Registry()
    manager = configured(connection)
    manager.configure_runtime(account_registry=registry)
    assert registry.connections == [asdict(connection)]
    registry.connections = []
    replacement = configured(connection)
    replacement.configure_runtime(account_registry=registry)
    assert replacement.api_connections == {}


@pytest.mark.parametrize('driver,protocol,wire', [('openai_responses',None,'openai_responses'),
    ('anthropic_messages',None,'anthropic_messages'),('litellm',None,'litellm'),('litellm','responses','openai_responses')])
def test_three_adapters_share_mcp_and_preserve_commentary_boundaries(connection, mcp, driver,protocol,wire):
    connection = replace(connection, driver=driver,protocol=protocol)
    manager = configured(connection)
    b = binding(manager, provider=driver, messages=[{'role': 'user', 'content': 'Question précédente'},
                                                {'role': 'assistant', 'content': 'Réponse précédente'}])
    requests, events, checkpoints = [], [], []
    turns = [response(wire, text='Je consulte.', calls=[('call-1', 'note_read', {'value': 'one'})]),
             response(wire, text='Première lecture terminée.', calls=[('call-2', 'note_read', {'value': 'two'})]),
             response(wire, text='Voici le résultat.', response_id='response-3')]

    def http(request):
        requests.append(json.loads(request.content))
        assert request.headers.get('authorization') == 'Bearer fixture-provider-credential' if driver != 'anthropic_messages' else request.headers.get('x-api-key') == 'fixture-provider-credential'
        return httpx.Response(200, json=turns.pop(0))

    async def scenario():
        async def emit(kind, payload):
            events.append((kind, deepcopy(payload)))
        async def save(state):
            checkpoints.append(deepcopy(state))
        b['checkpoint_save'] = save
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'private-mcp-token', None,
                           http_transport=httpx.MockTransport(http))
        try:
            return await engine.send(b, 'Nouvelle question', emit)
        finally:
            await engine.close()

    assert asyncio.run(scenario())['ok']
    assert [name for name, _ in mcp.calls] == ['note_read', 'note_read']
    messages = {'assistant.message','assistant.candidate.promoted'}
    timeline = [payload['text'] if kind in messages else payload['name']
                for kind, payload in events if kind in messages | {'tool.started'}]
    assert timeline == ['Je consulte.', 'note_read', 'Première lecture terminée.', 'note_read', 'Voici le résultat.']
    final = [p for kind, p in events if kind == 'assistant.message'][-1]
    assert final['channel'] == 'final'
    assert len({p['message_id'] for kind, p in events if kind in messages}) == 3
    assert [p['channel'] for kind,p in events if kind=='assistant.candidate.promoted']==['commentary','commentary']
    assert all('runtime_context' not in json.dumps(tool) for tool in requests[0]['tools'])
    assert 'Question précédente' in json.dumps(requests[0], ensure_ascii=False) and 'Nouvelle question' in json.dumps(requests[0])
    assert checkpoints[-1]['stage'] == 'completed'
    assert any(state['stage'] == 'inference' and not state['resume_safe'] for state in checkpoints)
    assert any(state['stage'] == 'tools' and state['resume_safe'] for state in checkpoints)
    assert 'fixture-provider-credential' not in json.dumps(checkpoints)
    assert 'fixture-provider-credential' not in json.dumps(events)
    assert len([kind for kind, _ in events if kind == 'usage.sample']) == 3


@pytest.mark.parametrize('driver', ['openai_responses', 'anthropic_messages'])
def test_detailed_control_keeps_full_api_model_result_and_checkpoint_with_bounded_presentation(
        connection, mcp, monkeypatch, driver):
    connection = replace(connection, driver=driver, protocol=None)
    manager = configured(connection)
    b = binding(manager, provider=driver, canonical_runtime_events=True)
    catalogue = {'content': [{'type': 'text', 'text': 'COMPLETE-CATALOGUE' * 70000}], 'isError': False}
    encoded = json.dumps(catalogue, ensure_ascii=False, separators=(',', ':'))
    assert len(encoded.encode()) > 1_000_000
    requests, events, checkpoints = [], [], []
    turns = [response(driver, calls=[('catalogue-call', 'harness_capabilities', {})]),
             response(driver, text='Catalogue consulté.', response_id='response-2')]
    async def call(self, name, arguments):
        self.calls.append((name, deepcopy(arguments)))
        return deepcopy(catalogue)
    monkeypatch.setattr(mcp, 'call', call)
    def http(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=turns.pop(0))
    async def scenario():
        async def emit(kind, payload):
            events.append((kind, deepcopy(payload)))
        async def save(state):
            checkpoints.append(deepcopy(state))
        b['checkpoint_save'] = save
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'private-fixture-token', None,
                           http_transport=httpx.MockTransport(http))
        try:
            return await engine.send(b, 'Catalogue détaillé.', emit)
        finally:
            await engine.close()
    assert asyncio.run(scenario())['ok']
    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for child in value.values():
                yield from strings(child)
        elif isinstance(value, list):
            for child in value:
                yield from strings(child)
    assert len(requests) == 2 and [name for name, _ in mcp.calls] == ['harness_capabilities']
    assert encoded in strings(requests[1])
    assert encoded in strings(checkpoints[-1])
    completed = next(payload for kind, payload in events if kind == 'tool.completed')
    assert completed['status'] == 'completed' and completed['result_reference']['bytes'] > 1_000_000
    assert 'result' not in completed and len(json.dumps(completed).encode()) < 1000
    assert 'COMPLETE-CATALOGUE' not in json.dumps(events)


@pytest.mark.parametrize('status', [400, 413])
def test_explicit_context_rejection_compacts_once_same_model_without_replaying_tools_or_checkpoint_loss(
        connection, mcp, status):
    manager, requests, events, checkpoints = configured(connection), [], [], []
    past = [{'role': 'user', 'content': 'Objectif métier.'},
            {'role': 'assistant', 'content': 'OLD-HISTORY-COMPLETE ' * 1000},
            {'role': 'user', 'content': 'Autre période.'},
            {'role': 'assistant', 'content': 'Conclusion conditionnelle : risque encore non mesuré.'}]
    b = binding(manager, messages=past, canonical_runtime_events=True)
    def http(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(200, json=response('openai_responses', calls=[('read-once', 'note_read', {'value': 'one'})]))
        if len(requests) == 2:
            return httpx.Response(status, json={'error': {'code': 'context_length_exceeded', 'message': 'PRIVATE-PROVIDER-BODY'}})
        return httpx.Response(200, json=response('openai_responses', text='Conclusion avec réserve.', response_id='response-final'))
    async def scenario():
        async def emit(kind, payload):
            events.append((kind, deepcopy(payload)))
        async def save(state):
            checkpoints.append(deepcopy(state))
        b['checkpoint_save'] = save
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'fixture-token', None,
                           http_transport=httpx.MockTransport(http))
        try:
            return await engine.send(b, 'Dernière demande.', emit)
        finally:
            await engine.close()
    assert asyncio.run(scenario())['ok']
    assert len(requests) == 3 and [name for name, _ in mcp.calls] == ['note_read']
    assert {request['model'] for request in requests} == {'fixture-model'}
    assert len(json.dumps(requests[2]).encode()) < len(json.dumps(requests[1]).encode())
    assert 'OLD-HISTORY-COMPLETE' not in json.dumps(requests[2])
    assert 'OLD-HISTORY-COMPLETE' in json.dumps(checkpoints[-1])
    assert 'risque encore non mesuré' in requests[2]['instructions']
    assert len([item for item in requests[2]['input'] if item.get('type') == 'function_call']) == 1
    assert len([item for item in requests[2]['input'] if item.get('type') == 'function_call_output']) == 1
    assert checkpoints[-1]['context_anchor']['evidence_references'][0]['call_id'] == 'b' * 32
    preflight = [value for kind, value in events if kind == 'context.preflight']
    assert len(preflight) == 3 and preflight[-1]['same_model_compaction_retry'] == 1
    assert preflight[-1]['estimated_input_tokens'] < preflight[-2]['estimated_input_tokens']
    assert preflight[-1]['estimate_exact'] is False and preflight[-1]['max_tokens'] is None
    assert 'PRIVATE-PROVIDER-BODY' not in json.dumps(events) + json.dumps(checkpoints)


@pytest.mark.parametrize('failure,expected,requests_count', [
    ('generic_413', 'api_request_rejected', 1),
    ('generic_400', 'api_request_rejected', 1),
    ('duplicate_code', 'api_request_rejected', 1),
    ('context_twice', 'api_context_length_exceeded', 2),
    ('stream_after_delta', 'api_response_incomplete', 1),
])
def test_context_recovery_never_retries_uncertain_or_generic_rejections_and_is_bounded(
        connection, mcp, failure, expected, requests_count):
    manager, requests, events = configured(connection), [], []
    b = binding(manager, messages=[{'role': 'user', 'content': 'Objectif.'},
        {'role': 'assistant', 'content': 'LONG-OLD-HISTORY ' * 1000},
        {'role': 'user', 'content': 'Ancienne question.'}, {'role': 'assistant', 'content': 'Réserve non résolue.'}])
    def http(request):
        requests.append(json.loads(request.content))
        if failure.startswith('generic_'):
            return httpx.Response(int(failure.rsplit('_', 1)[1]), json={'error': {'message': 'context_length_exceeded'}})
        if failure == 'duplicate_code':
            return httpx.Response(400, content=b'{"error":{"code":"context_length_exceeded","code":"other"}}')
        if failure == 'stream_after_delta':
            data = [{'type': 'response.output_text.delta', 'delta': 'Observation partielle.'},
                    {'type': 'error', 'error': {'code': 'context_length_exceeded'}}]
            return httpx.Response(200, content=''.join('data: ' + json.dumps(frame) + '\n\n' for frame in data),
                                  headers={'content-type': 'text/event-stream'})
        return httpx.Response(400, json={'error': {'code': 'context_length_exceeded'}})
    async def scenario():
        async def emit(kind, payload):
            events.append((kind, deepcopy(payload)))
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'fixture-token', None,
                           http_transport=httpx.MockTransport(http))
        try:
            with error_code(expected):
                await engine.send(b, 'Demande courante.', emit)
        finally:
            await engine.close()
    asyncio.run(scenario())
    assert len(requests) == requests_count and not mcp.calls
    if failure == 'stream_after_delta':
        assert any(kind == 'assistant.candidate.delta' and p['text'] == 'Observation partielle.' for kind, p in events)
        assert not any(kind == 'assistant.delta' and p.get('text') == 'Observation partielle.' for kind,p in events)


@pytest.mark.parametrize('driver', ['openai_responses', 'anthropic_messages', 'litellm'])
def test_model_result_projection_deduplicates_sdk_envelope_but_keeps_failure_and_business_fields(connection, driver):
    from harness.product.api_turn import ToolCall
    transport = APITransport(replace(connection, driver=driver, protocol=None).profile('fixture-model', {}))
    try:
        canonical = {'ok': False, 'error': {'code': 'query_unsupported', 'message': 'Contrôle indisponible.'},
                     'data': {'amount': 42, 'uncertainty': 'période incomplète'}, 'call_id': 'a' * 32}
        sdk = {'structuredContent': canonical, 'content': [{'type': 'text', 'text': json.dumps(canonical)}], 'isError': True}
        messages = []
        transport.append_result(messages, ToolCall('one', 'note_read', {}), sdk, True)
        saved = messages[0].get('output', messages[0].get('content'))
        if isinstance(saved, list):
            saved = saved[0]['content']
            assert messages[0]['content'][0]['is_error'] is True
        assert json.loads(saved) == canonical
        assert 'structuredContent' not in saved
        # A contradictory/non-JSON transport error cannot lose its envelope.
        contradictory = {'isError': True, 'structuredContent': {'ok': True}, 'content': [{'type': 'text', 'text': 'raw error'}]}
        values = []
        transport.append_result(values, ToolCall('two', 'note_read', {}), contradictory, True)
        saved = values[0].get('output', values[0].get('content'))
        if isinstance(saved, list):
            saved = saved[0]['content']
        assert json.loads(saved) == contradictory
    finally:
        asyncio.run(transport.close())


def test_external_evidence_references_are_reauthorized_each_request_without_replaying_tools(connection,mcp):
    manager=configured(connection)
    reference={'result_id':'d'*32,'reader':'harness_read_result','authority':'current_server_authorized_journal'}
    validations,requests,events=[],[],[]
    b=binding(manager,context_evidence_references=[reference],context_reference_coverage={'complete':True})
    def validate(result):
        validations.append(result['call_id'])
        return {**result,'ok':True,'data':{'current_metadata':True}}
    b['context_result_revalidate']=validate
    def http(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200,json=response('openai_responses',
            calls=[('one','note_read',{'value':'one'})] if len(requests)==1 else [],
            text='' if len(requests)==1 else 'Conclusion avec réserve.',response_id='request-'+str(len(requests))))
    async def scenario():
        async def emit(kind,payload):
            events.append((kind,deepcopy(payload)))
        engine=APIEngine(manager.profile_for_binding(b),'http://localhost/mcp','fixture-token',None,
            http_transport=httpx.MockTransport(http))
        try:return await engine.send(b,'Question actuelle.',emit)
        finally:await engine.close()
    assert asyncio.run(scenario())['ok']
    assert validations.count('d'*32)==2
    assert validations.count('b'*32)==1
    assert [name for name,_ in mcp.calls]==['note_read']
    assert len(requests)==2
    assert all('d'*32 in request['instructions'] for request in requests)
    assert all('current_metadata' not in request['instructions'] for request in requests)
    assert '"complete":true' in requests[-1]['instructions']


def test_revocation_between_api_rounds_stops_before_next_request_and_never_replays_measurement(connection,mcp):
    from harness.core import StoreError
    manager=configured(connection)
    requests=[]
    b=binding(manager)
    def denied(result):
        raise StoreError('permission_denied','Current access revoked')
    b['context_result_revalidate']=denied
    def http(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200,json=response('openai_responses',calls=[('one','note_read',{'value':'one'})]))
    async def scenario():
        async def emit(kind,payload):pass
        engine=APIEngine(manager.profile_for_binding(b),'http://localhost/mcp','fixture-token',None,
            http_transport=httpx.MockTransport(http))
        try:
            with pytest.raises(StoreError) as caught:
                await engine.send(b,'Question.',emit)
            assert caught.value.code=='permission_denied'
        finally:await engine.close()
    asyncio.run(scenario())
    assert len(requests)==1 and [name for name,_ in mcp.calls]==['note_read']


def test_api_manager_executes_engine_path_without_workers_home(connection, mcp, monkeypatch):
    manager = configured(connection)
    admitted = []
    manager.configure_runtime(mcp_url='http://localhost/mcp', mcp_identity=lambda b: 'private',
                              workspace_admission=lambda b: admitted.append(b['task_id']))
    monkeypatch.setattr(APITransport, 'headers', lambda self: {})
    async def turn(self, messages, instructions, tools, delta):
        from harness.product.api_transport import ModelTurn
        assert 'PARCOURS DATA EXPLORER' in instructions
        return ModelTurn(text='Réponse', model='fixture-model', continuation=[{'role': 'assistant', 'content': 'Réponse'}])
    monkeypatch.setattr(APITransport, 'turn', turn)
    async def scenario():
        async def emit(*args):
            pass
        try:
            return await manager.send(binding(manager), 'Question', emit)
        finally:
            await manager.close()
    assert asyncio.run(scenario())['engine'] == 'api'
    assert admitted == ['fixture-task'] and manager.workers_root is None


@pytest.mark.parametrize('bad,code', [
    (response('openai_responses', calls=[('one', 'shell', {'command': 'touch unsafe'})]), 'api_tool_not_exposed'),
    (response('openai_responses', calls=[('one', 'note_read', {}), ('one', 'note_save', {})]), 'api_tool_calls_invalid'),
    (response('openai_responses', model='unrequested-model', calls=[('one', 'note_save', {})]), 'model_selection_mismatch'),
    (response('openai_responses', model={'malformed':True}, calls=[('one','note_save',{})]), 'api_response_invalid'),
    ({**response('openai_responses',text='Hidden code executed'), 'output':[{'type':'code_interpreter_call','id':'forbidden'}]}, 'api_unadvertised_provider_tool'),
])
def test_untrusted_provider_output_never_dispatches_tools(connection, mcp, bad, code):
    manager = configured(connection)
    async def scenario():
        async def emit(*args):
            pass
        engine = APIEngine(manager.profile_for_binding(binding(manager)), 'http://localhost/mcp', 'token', None,
                           http_transport=httpx.MockTransport(lambda request: httpx.Response(200, json=bad)))
        try:
            with error_code(code):
                await engine.send(binding(manager), 'Question', emit)
        finally:
            await engine.close()
    asyncio.run(scenario())
    assert mcp.calls == []


def test_connection_rechecked_after_inference_before_any_tool_is_dispatched(connection, mcp):
    manager, checks, requests = configured(connection), [], []
    def admit():
        checks.append(True)
        if len(checks) > 1:
            raise ProviderAdmissionError('api_connection_denied')
    def http(request):
        requests.append(request)
        return httpx.Response(200, json=response('openai_responses', calls=[('one', 'note_save', {'text': 'blocked'})]))
    async def scenario():
        async def emit(*args):
            pass
        b = binding(manager)
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'token', None,
                           admission=admit, http_transport=httpx.MockTransport(http))
        try:
            with error_code('api_connection_denied'):
                await engine.send(b, 'Question', emit)
        finally:
            await engine.close()
    asyncio.run(scenario())
    assert len(requests) == 1 and not mcp.calls


def test_applied_effort_is_not_inferred_from_a_successful_response(connection, mcp):
    manager, requests, events = configured(connection), [], []
    def http(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=response('openai_responses', text='Terminé.'))
    async def scenario():
        async def emit(kind, payload):
            events.append((kind,payload))
        engine=APIEngine(connection.profile('fixture-model', {'reasoning_effort':'high'}),
            'http://localhost/mcp','token',None,http_transport=httpx.MockTransport(http))
        try:
            await engine.send(binding(manager),'Question',emit)
        finally:
            await engine.close()
    asyncio.run(scenario())
    assert requests[0]['reasoning']=={'effort':'high'}
    selected=next(payload for kind,payload in events if kind=='model.selection')
    assert selected['requested']['model_options']=={'reasoning_effort':'high'}
    assert selected['effective']['status']=='submitted_not_confirmed'
    assert selected['effective']['confirmed_fields']==['model_id']
    assert selected['effective']['model_options']=={}


def test_gateway_echo_only_accepts_known_alias_without_confirming_upstream_model(connection,mcp):
    connection=replace(connection,driver='litellm',protocol=None)
    manager,events=configured(connection),[]
    async def scenario(actual,calls=()):
        async def emit(kind,payload):
            events.append((kind,payload))
        b=binding(manager,provider='litellm')
        engine=APIEngine(manager.profile_for_binding(b),'http://localhost/mcp','token',None,
            http_transport=httpx.MockTransport(lambda request:httpx.Response(200,
                json=response('litellm',text='Réponse',model=actual,calls=calls))))
        try:
            return await engine.send(b,'Question',emit)
        finally:
            await engine.close()
    assert asyncio.run(scenario('fixture-model'))['ok']
    selected=next(payload for kind,payload in events if kind=='model.selection')['effective']
    assert selected['gateway_selection_status']=='accepted'
    assert selected['upstream_model_status']=='not_confirmed' and selected['confirmed_fields']==[]
    with error_code('model_selection_mismatch'):
        asyncio.run(scenario('other-gateway-alias',[('one','note_save',{'text':'blocked'})]))
    assert not mcp.calls


def test_malformed_usage_is_unknown_instead_of_overflowing_billing_or_context(connection, mcp):
    manager, events = configured(connection), []
    answer=response('openai_responses',text='Terminé.')
    answer['usage']={'input_tokens':2**1000,'output_tokens':1}
    async def scenario():
        async def emit(kind,payload):
            events.append((kind,payload))
        b=binding(manager)
        engine=APIEngine(manager.profile_for_binding(b),'http://localhost/mcp','token',None,
            http_transport=httpx.MockTransport(lambda request:httpx.Response(200,json=answer)))
        try:
            await engine.send(b,'Question',emit)
        finally:
            await engine.close()
    asyncio.run(scenario())
    usage=next(payload for kind,payload in events if kind=='usage.sample')
    assert usage['output_tokens']==1 and 'input_tokens' not in usage
    assert not any(kind=='context.usage' for kind,payload in events)


def test_audit_uses_separate_run_and_model_cannot_supply_runtime_identifiers(connection, mcp):
    manager = configured(connection)
    turns = [response('openai_responses', calls=[('one', 'note_read', {'runtime_context': {'run_id': 'foreign', 'idempotency_key': 'borrowed'}}),
                                               ('two', 'evidence_assess', {'run_id': 'a' * 32}),
                                               ('three', 'note_read', {})]), response('openai_responses', text='Résultat')]
    async def scenario():
        async def emit(*args):
            pass
        engine = APIEngine(manager.profile_for_binding(binding(manager)), 'http://localhost/mcp', 'token', None,
                           http_transport=httpx.MockTransport(lambda request: httpx.Response(200, json=turns.pop(0))))
        try:
            await engine.send(binding(manager), 'Question', emit)
        finally:
            await engine.close()
    asyncio.run(scenario())
    assert mcp.calls[0][1]['runtime_context']['idempotency_key'].startswith('api:')
    assert 'run_id' not in mcp.calls[0][1]['runtime_context']
    assert mcp.calls[1][1]['run_id'] == 'a' * 32
    assert 'run_id' not in mcp.calls[1][1]['runtime_context']
    assert mcp.calls[2][1]['runtime_context']['run_id'] == 'a' * 32


def test_resume_pending_effect_uses_frozen_key_and_receipt_without_new_model_request(connection, mcp):
    manager, state, requests, events = configured(connection), {}, [], []
    turns = [response('openai_responses', calls=[('one', 'note_save', {'text': 'Frozen note'})]),
             response('openai_responses', text='Enregistré.')]
    crash = True

    def http(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=turns.pop(0))

    async def scenario():
        async def emit(kind, payload):
            events.append((kind, payload))
        async def save(value):
            nonlocal state, crash
            if value['stage'] == 'results' and crash:
                crash = False
                # Simulates a worker lost after the server produced a receipt,
                # before that receipt reached the dispatch checkpoint.
                raise RuntimeError('worker lost')
            state = deepcopy(value)
        async def run():
            b = binding(manager, checkpoint_save=save, checkpoint_load=lambda: deepcopy(state) or None)
            if state:
                b['messages'] = [{'role': 'assistant', 'content': 'Different paginated presentation window'}]
                b['history_coverage'] = 'partial'
            engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'token', None,
                               http_transport=httpx.MockTransport(http))
            try:
                return await engine.send(b, 'Save', emit)
            finally:
                await engine.close()
        with pytest.raises(RuntimeError, match='worker lost'):
            await run()
        assert len(requests) == 1 and state['stage'] == 'tools'
        assert state['resume_safe']
        await run()
    asyncio.run(scenario())
    assert len(requests) == 2
    assert len(mcp.calls) == 2 and len(mcp.receipts) == 1
    assert mcp.calls[0] == mcp.calls[1]
    assert state['stage'] == 'completed'


def test_partial_history_is_rejected_before_a_paid_request_or_mcp_connection(connection, mcp):
    manager = configured(connection)
    async def scenario():
        async def emit(*args):
            pass
        b = binding(manager, history_coverage='partial')
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'token', None)
        try:
            with error_code('api_history_incomplete'):
                await engine.send(b, 'Question', emit)
        finally:
            await engine.close()
    asyncio.run(scenario())
    assert mcp.calls == []


def test_interrupted_inference_is_not_silently_restarted(connection, mcp):
    manager, state = configured(connection), {}
    async def scenario():
        async def emit(*args):
            pass
        async def save(value):
            nonlocal state
            state = deepcopy(value)
        b = binding(manager, checkpoint_save=save, checkpoint_load=lambda: deepcopy(state) or None)
        def interrupted(request):
            raise httpx.ReadError('private provider diagnostic')
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'token', None,
                           http_transport=httpx.MockTransport(interrupted))
        try:
            with error_code('api_transport_interrupted'):
                await engine.send(b, 'Question', emit)
            assert state['stage'] == 'inference' and state['resume_safe'] is False
            with error_code('api_checkpoint_not_resumable'):
                await engine.send(b, 'Question', emit)
        finally:
            await engine.close()
    asyncio.run(scenario())


def test_real_mcp_http_approval_and_runtime_idempotence(connection):
    import uvicorn
    from harness.core import AuthorizationPolicy, Capability, Registry, Runtime
    from harness.transports.mcp import make_server
    registry, effects, approvals, requests, events = Registry(), [], [], [], []
    registry.register(Capability('note.save', 'Enregistrer une note',
        lambda args, context: effects.append(args) or {'saved': True},
        input_schema={'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text'], 'additionalProperties': False},
        permission='knowledge.write', read_only=False, mutation_class='knowledge'))
    runtime = Runtime(registry, grants=('read', 'knowledge.write'), authorization=AuthorizationPolicy())
    credential = 'fixture-private-mcp-credential-1234567890'
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    listener.listen()
    server = make_server(runtime, transport='streamable-http', host='127.0.0.1', port=port, token=credential)
    http = uvicorn.Server(uvicorn.Config(server.streamable_http_app(), log_level='error', timeout_graceful_shutdown=2))
    worker = threading.Thread(target=http.run, kwargs={'sockets': [listener]}, daemon=True)
    turns = [response('openai_responses', text='Je propose de conserver cette note.', calls=[('one', 'note_save', {'text': 'Note autorisée'})]),
             response('openai_responses', text='La note est enregistrée.')]
    def model(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=turns.pop(0))
    async def scenario():
        async def consent(binding, proposal):
            assert not effects
            approvals.append(proposal)
            return {'action': 'accept', 'content': {}}
        async def emit(kind, payload):
            events.append((kind, payload))
        manager = configured(connection)
        engine = APIEngine(manager.profile_for_binding(binding(manager)), f'http://127.0.0.1:{port}/mcp', credential, consent,
                           http_transport=httpx.MockTransport(model))
        try:
            return await engine.send(binding(manager), 'Conserve cette note', emit)
        finally:
            await engine.close()
    try:
        worker.start()
        deadline = time.monotonic() + 5
        while not http.started and time.monotonic() < deadline:
            time.sleep(.01)
        assert http.started
        assert asyncio.run(asyncio.wait_for(scenario(), timeout=15))['ok']
    finally:
        http.should_exit = True
        worker.join(5)
        listener.close()
    assert not worker.is_alive()
    assert len(approvals) == len(effects) == 1
    assert approvals[0]['request_id'].startswith('api:')
    assert {tool['name'] for tool in requests[0]['tools']} == {'note_save', 'harness_capabilities', 'harness_read_result'}
    assert all(not kind.startswith('user') for kind, _ in events)


@pytest.mark.parametrize('raw', ['{"x":1,"x":2}', '{"x":NaN}', '{"x":Infinity}', '{"x":1e999}', 'not json'])
def test_json_decoder_rejects_ambiguous_or_nonfinite_arguments(raw):
    with error_code('api_response_invalid'):
        strict_json(raw)


class ByteStream(httpx.AsyncByteStream):
    def __init__(self, value):
        self.value = value
        self.closed = False

    async def __aiter__(self):
        # Every byte boundary, including a UTF-8 character and SSE delimiter.
        for value in self.value:
            yield bytes([value])

    async def aclose(self):
        self.closed = True


def sse(*frames):
    return ''.join('data: ' + (frame if isinstance(frame, str) else json.dumps(frame, ensure_ascii=False)) + '\r\n\r\n'
                   for frame in frames).encode()


@pytest.mark.parametrize('driver,protocol,wire', [('openai_responses',None,'openai_responses'),
    ('anthropic_messages',None,'anthropic_messages'),('litellm',None,'litellm'),('litellm','responses','openai_responses')])
def test_sse_reassembly_keeps_private_thoughts_out_of_stream_and_retains_tool_arguments(connection, driver,protocol,wire):
    connection = replace(connection, driver=driver,protocol=protocol)
    if wire == 'openai_responses':
        output = response(wire, text='Vérifié.', calls=[('one', 'note_read', {'value': 'observed'})])
        output['output'].insert(0, {'type': 'reasoning', 'encrypted_content': 'private-continuation'})
        raw = sse({'type': 'response.reasoning_text.delta', 'delta': 'private thought'},
                  {'type': 'response.output_text.delta', 'delta': 'Vérifié.'},
                  {'type': 'response.completed', 'response': output})
    elif wire == 'anthropic_messages':
        raw = sse({'type': 'message_start', 'message': {'id': 'r', 'model': 'fixture-model', 'usage': {'input_tokens': 12}}},
                  {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}},
                  {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'thinking_delta', 'thinking': 'private thought'}},
                  {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'signature_delta', 'signature': 'private-continuation'}},
                  {'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}},
                  {'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'text_delta', 'text': 'Vérifié.'}},
                  {'type': 'content_block_start', 'index': 2, 'content_block': {'type': 'tool_use', 'id': 'one', 'name': 'note_read', 'input': {}}},
                  {'type': 'content_block_delta', 'index': 2, 'delta': {'type': 'input_json_delta', 'partial_json': '{"value":'}},
                  {'type': 'content_block_delta', 'index': 2, 'delta': {'type': 'input_json_delta', 'partial_json': '"observed"}'}},
                  {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 8}},
                  {'type': 'message_stop'})
    else:
        raw = sse({'id': 'r', 'model': 'fixture-model', 'choices': [{'index': 0, 'delta': {'content': 'Vérifié.',
            'reasoning_content': 'private thought', 'tool_calls': [{'index': 0, 'id': 'one', 'function': {'name': 'note_read', 'arguments': '{"value":'}}]}}]},
            {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '"observed"}'}}]}, 'finish_reason': 'tool_calls'}]},
            {'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 8}}, '[DONE]')
    stream, fragments = ByteStream(raw), []
    async def scenario():
        async def delta(text):
            fragments.append(text)
        adapter = APITransport(connection.profile('fixture-model', {}), http_transport=httpx.MockTransport(
            lambda request: httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=stream)))
        try:
            return await adapter.turn([], 'Instructions', [], delta)
        finally:
            await adapter.close()
    turn = asyncio.run(scenario())
    assert ''.join(fragments) == turn.text == 'Vérifié.'
    assert turn.calls[0].arguments == {'value': 'observed'}
    assert turn.model == 'fixture-model' and stream.closed
    assert 'private thought' not in ''.join(fragments)
    if wire != 'litellm':
        assert 'private-continuation' in json.dumps(turn.continuation)
    else:
        assert turn.continuation[0]['reasoning_content'] == 'private thought'


@pytest.mark.parametrize('status,code', [(401, 'api_credentials_rejected'), (403, 'api_credentials_rejected'),
    (404, 'api_model_or_endpoint_unavailable'), (429, 'api_rate_limited'), (503, 'api_unavailable'), (302, 'api_request_rejected')])
def test_provider_failures_never_retry_or_echo_sensitive_bodies(connection, status, code):
    requests = []
    def http(request):
        requests.append(request)
        return httpx.Response(status, json={'error': 'fixture-provider-credential private provider prompt'})
    async def scenario():
        async def delta(*args):
            pass
        adapter = APITransport(connection.profile('fixture-model', {}), http_transport=httpx.MockTransport(http))
        try:
            with error_code(code):
                await adapter.turn([], 'Instructions', [], delta)
        finally:
            await adapter.close()
    asyncio.run(scenario())
    assert len(requests) == 1


@pytest.mark.parametrize('raw,code', [
    (sse({'type': 'response.output_text.delta', 'delta': 'Partiel'}), 'api_stream_truncated'),
    (b'data: {"type":"response.completed"}', 'api_stream_truncated'),
    (b'data: {"x":1,"x":2}\n\n', 'api_response_invalid'),
])
def test_truncated_or_ambiguous_sse_cannot_complete_a_turn(connection, raw, code):
    async def scenario():
        async def delta(*args):
            pass
        adapter = APITransport(connection.profile('fixture-model', {}), http_transport=httpx.MockTransport(
            lambda request: httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=ByteStream(raw))))
        try:
            with error_code(code):
                await adapter.turn([], 'Instructions', [], delta)
        finally:
            await adapter.close()
    asyncio.run(scenario())


def test_cancellation_closes_active_provider_stream_and_remains_nonresumable(connection, mcp):
    started, closed, checkpoint = None, False, {}
    class BlockingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            started.set()
            yield b'data: {"type":"response.output_text.delta","delta":"Partiel"}\n\n'
            await asyncio.Event().wait()
        async def aclose(self):
            nonlocal closed
            closed = True
    async def scenario():
        nonlocal started, checkpoint
        started = asyncio.Event()
        manager = configured(connection)
        async def emit(*args):
            pass
        async def save(state):
            nonlocal checkpoint
            checkpoint = deepcopy(state)
        b = binding(manager, checkpoint_save=save)
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'token', None,
            http_transport=httpx.MockTransport(lambda request: httpx.Response(200,
                headers={'content-type': 'text/event-stream'}, stream=BlockingStream())))
        task = asyncio.create_task(engine.send(b, 'Question', emit))
        await asyncio.wait_for(started.wait(), timeout=2)
        await engine.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await engine.close()
    asyncio.run(scenario())
    assert closed and checkpoint['stage'] == 'inference' and checkpoint['resume_safe'] is False
