"""Real stdio and product emission failures; no model or source is contacted.

The historical capabilities shape is replayed through the actual adapter and
product journal. Injected faults reproduce failure classes, not an unrecorded
cause for the historical incident.
"""
import asyncio
import json
import hashlib
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from backend_test import Providers, env, headers, session, signing, wait_for
from harness.product.app import _provider_error, create_product_app
from harness.product.execution_errors import error_payload
from harness.product.native_codex import CodexDriver
from harness.product.native_policy import ProviderAdmissionError
from harness.product.native_process import NativeRPC
from harness.product.store import ProductError


_PROGRAM = '''import json,sys
from pathlib import Path
frames=json.loads(Path(sys.argv[1]).read_text())
for line in sys.stdin:
 request=json.loads(line)
 if 'id' not in request:continue
 print(json.dumps({'id':request['id'],'result':{}}),flush=True)
 if request['method']=='fixture/start':
  for frame in frames:print(json.dumps(frame),flush=True)
'''


def notification(method, **params):
    return {'method': method, 'params': params}


def replay_frames(fault):
    frames = [notification('item/agentMessage/delta', itemId='partial', delta='Observation partielle.'),
        notification('item/completed', item={'type': 'agentMessage', 'id': 'partial',
            'phase': 'commentary', 'text': 'Observation partielle.'})]
    if fault == 'telemetry':
        frames.append(notification('thread/tokenUsage/updated', tokenUsage={'total': ['PRIVATE-TELEMETRY']}))
    elif fault == 'authorization':
        frames.append(notification('account/rateLimits/updated', rateLimits={'primary': {'usedPercent': 10}}))
    elif fault == 'missing_message_id':
        frames.append(notification('item/completed', item={'type': 'agentMessage', 'text': 'PRIVATE-MISSING-ID'}))
    elif fault == 'foreign_tool':
        frames.append(notification('item/completed', item={'type': 'mcpToolCall', 'id': 'foreign',
            'server': 'outside-harness', 'tool': 'PRIVATE-FOREIGN-TOOL', 'result': {}}))
    elif fault == 'oversized_message':
        frames.append(notification('item/completed', item={'type': 'agentMessage', 'id': 'too-large',
            'text': 'PRIVATE-OVERSIZED' * 70000}))
    nested = {'content': [{'type': 'text', 'text': 'PRIVATE-OVERSIZED' * 70000 if fault == 'oversized'
                          else 'Catalog observation. ' * 2000}], 'isError': False}
    result = {'content': [{'type': 'text', 'text': json.dumps(nested)}], 'isError': False}
    frames += [notification('item/started', item={'type': 'mcpToolCall', 'id': 'catalog',
                   'server': 'harness', 'tool': 'harness_capabilities', 'arguments': {'details': True}}),
               notification('item/completed', item={'type': 'mcpToolCall', 'id': 'catalog',
                   'server': 'harness', 'tool': 'harness_capabilities', 'result': result}),
               notification('item/completed', item={'type': 'agentMessage', 'id': 'final',
                   'phase': 'final_answer', 'text': 'Conclusion de la fixture.'}),
               notification('turn/completed', turn={'status': 'completed'})]
    return frames


class ReplayProviders(Providers):
    def __init__(self, directory, fault, monkeypatch):
        super().__init__()
        self.directory, self.fault, self.monkeypatch = directory, fault, monkeypatch
        self.app, self.rpc = None, None
        self.received_completions = []

    async def catalogue(self):
        # Real governed catalogue + SDK serialization, with no source/model
        # call. This grows with the actual advertised contracts rather than a
        # synthetic string that could miss schema/envelope amplification.
        from harness.app import create_app
        from harness.config import Config
        from harness.core import Registry, Runtime
        from harness.product.industrial_permissions import USER
        from harness.product.knowledge_capabilities import discovery, proposal_contract, proposal_read_contract
        from harness.transports.tool_names import public_capabilities
        from mcp.server.fastmcp import FastMCP
        runtime = create_app(Config(self.directory, self.directory / 'catalogue-state', compatibility=True,
            authorization={'mode': 'required'}, grants=('read', 'legacy', 'legacy.write')))
        try:
            registry = Registry()
            descriptors = [runtime.registry.get(d['name']) for d in runtime.registry.describe()]
            for item in discovery(descriptors, USER):
                registry.register(proposal_read_contract(proposal_contract(runtime.registry.get(item['name']))))
            governed = Runtime(registry, runtime.store, grants=('read', 'legacy', 'knowledge.propose'))
            # Reconstruct the incident's old SDK list-return shape using the
            # real current contracts. Production now has paged canonical
            # controls; the overflow regression must remain independently
            # covered without forcing that old catalogue behavior on them.
            server = FastMCP('historical-catalogue-fixture')
            @server.tool()
            def catalogue() -> list[dict]:
                return public_capabilities(governed.registry.describe())
            blocks, structured = await server.call_tool('catalogue', {})
            wire = {'content': [part.model_dump(mode='json') for part in blocks],
                    'structuredContent': structured, 'isError': False}
            if self.fault == 'actual_catalogue_nested':
                return {'content': [{'type': 'text', 'text': json.dumps(wire, ensure_ascii=False)}], 'isError': False}
            return wire
        finally:
            runtime.store.close()

    async def send(self, context, text, emit):
        self.calls += 1
        program, frames = self.directory / 'native-fixture.py', self.directory / 'frames.json'
        program.write_text(_PROGRAM)
        notifications = replay_frames(self.fault)
        if self.fault.startswith('actual_catalogue'):
            wire = await self.catalogue()
            for frame in notifications:
                if frame['method'] == 'item/completed' and frame['params'].get('item', {}).get('type') == 'mcpToolCall':
                    frame['params']['item']['result'] = wire
            # Prove this exact live-schema envelope exceeded the unchanged
            # product limit before replaying it through the native subprocess.
            raw = {'server': 'harness', 'name': 'harness_capabilities', 'result': wire, 'error': False}
            assert len(json.dumps(raw, ensure_ascii=False).encode()) > 1_000_000
            with pytest.raises(ProductError, match='volumineux') as caught:
                self.app.state.product_store.event(context['session_id'], 'tool.completed', raw, context['task_id'])
            assert caught.value.code == 'event_too_large'
        frames.write_text(json.dumps(notifications))
        driver = CodexDriver(SimpleNamespace(model='fixture', catalog=self.directory / 'absent.json'),
            None, self.directory, 'http://127.0.0.1:1/unused', None)
        driver.binding = context
        driver.finished = asyncio.get_running_loop().create_future()

        async def checked_emit(kind, payload):
            if (self.fault == 'authorization' and kind == 'quota'
                    or self.fault == 'capabilities_authorization' and kind == 'tool.completed'):
                original = self.app.state.admin.require
                def revoked(actor, workspace, permission):
                    if permission == 'connection.use':
                        raise ProductError('permission_denied', 'PRIVATE-AUTHORIZATION-CONTEXT', 403)
                    return original(actor, workspace, permission)
                self.monkeypatch.setattr(self.app.state.admin, 'require', revoked)
            if self.fault == 'storage' and kind == 'tool.completed':
                # A genuine persistence exception must still fail the native
                # callback; projection is not a generic "ignore emit errors".
                original = self.app.state.product_store.event
                def unavailable(*args, **kwargs):
                    self.monkeypatch.setattr(self.app.state.product_store, 'event', original)
                    raise sqlite3.OperationalError('PRIVATE-SQLITE-CONTEXT')
                self.monkeypatch.setattr(self.app.state.product_store, 'event', unavailable)
            await emit(kind, payload)

        driver.emit = checked_emit
        async def inspect_notification(method, params):
            item = params.get('item', {})
            if method == 'item/completed' and item.get('type') == 'mcpToolCall':
                before = json.dumps(item, sort_keys=True)
                await driver._notification(method, params)
                # Projection cannot truncate/change the MCP envelope that the
                # provider and model actually received.
                assert json.dumps(item, sort_keys=True) == before
                self.received_completions.append(item)
            else:
                await driver._notification(method, params)
        self.rpc = driver.rpc = NativeRPC([sys.executable, str(program), str(frames)],
            cwd=self.directory, env={}, on_notification=inspect_notification,
            on_disconnect=driver._disconnected, on_diagnostic=driver._diagnostic)
        try:
            await self.rpc.start()
            await self.rpc.call('fixture/start')
            await asyncio.wait_for(driver.finished, 3)
            return {'ok': True}
        finally:
            await driver.close()


def observe(env, tmp_path, monkeypatch, fault):
    config, auth, token = env
    providers = ReplayProviders(tmp_path, fault, monkeypatch)
    app = create_product_app(config, authenticator=auth, provider_manager=providers)
    providers.app = app
    with TestClient(app, base_url='https://testserver') as client:
        identity = token()
        sid = session(client, identity).json()['id']
        response = client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(identity),
            json={'text': 'Question de fixture.', 'idempotency_key': 'one-native-turn'})
        assert response.status_code == 202
        task = response.json()['task_id']
        events = wait_for(client, identity, sid, lambda values: any(
            e['type'] in {'task.completed', 'task.failed'} and e.get('task_id') == task for e in values))
        # Task failure is persisted just before its structured error event.
        if any(e['type'] == 'task.failed' for e in events):
            events = wait_for(client, identity, sid, lambda values: any(e['type'] == 'error' for e in values))
        return events, providers


@pytest.mark.parametrize('fault', ['none', 'telemetry', 'oversized', 'actual_catalogue', 'actual_catalogue_nested'])
def test_nested_capabilities_replay_reaches_real_product_journal_and_bad_telemetry_is_nonfatal(
        env, tmp_path, monkeypatch, fault):
    events, providers = observe(env, tmp_path, monkeypatch, fault)
    assert providers.calls == 1
    assert any(e['type'] == 'task.completed' for e in events)
    assert not any(e['type'] in {'task.failed', 'error'} for e in events)
    assert any(e['type'] == 'tool.completed' and e['payload']['name'] == 'harness_capabilities' for e in events)
    completed = next(e for e in events if e['type'] == 'tool.completed')
    # Real controls now have their own canonical runtime activities. This old
    # non-receipt fixture gets only a transport completion, not a phantom start
    # that would remain open alongside the actual runtime receipt.
    assert not any(e['type'] == 'tool.started' for e in events)
    assert completed['payload']['native_call_id'] == 'catalog'
    assert completed['payload']['activity_id'].startswith('transport:')
    assert completed['payload']['counts_as_operation'] is False
    assert 'result' not in completed['payload']
    original = providers.received_completions[0]['result']
    serialized = json.dumps({'result': original, 'error': None}, ensure_ascii=False,
                            sort_keys=True, separators=(',', ':')).encode()
    reference = completed['payload']['result_reference']
    assert reference['bytes'] == len(serialized)
    assert reference['sha256'] == hashlib.sha256(serialized).hexdigest()
    assert len(json.dumps(completed['payload']).encode()) < 2000
    if fault == 'oversized':
        assert reference['bytes'] > 1_000_000
        assert 'PRIVATE-OVERSIZED' in json.dumps(original)
    if fault.startswith('actual_catalogue'):
        assert reference['bytes'] > 1_000_000
    finals=[e for e in events if e['type']=='assistant.final']
    assert len(finals)==1 and finals[0]['payload']['methodology_status']=='complete'
    assert not any(e['type']=='assistant.message' and e['payload'].get('channel')=='final' for e in events)
    warnings = [e['payload'] for e in events if e['type'] == 'internal.diagnostic']
    assert len(warnings) == (1 if fault == 'telemetry' else 0)
    if warnings:
        assert warnings[0]['code'] == 'native_notification_ignored'
        assert warnings[0]['diagnostic']['method'] == 'thread/tokenUsage/updated'
    assert 'PRIVATE-TELEMETRY' not in json.dumps(events)
    assert 'PRIVATE-OVERSIZED' not in json.dumps(events)


@pytest.mark.parametrize('fault,code,phase,category', [
    ('oversized_message', 'event_too_large', 'emission_persistence', 'processing'),
    ('authorization', 'permission_denied', 'emission_authorization', 'authorization'),
    ('capabilities_authorization', 'permission_denied', 'emission_authorization', 'authorization'),
    ('storage', 'native_event_processing_failed', 'emission_persistence', 'processing'),
    ('missing_message_id', 'native_message_id_missing', 'notification', 'protocol'),
    ('foreign_tool', 'unexpected_mcp_server', 'notification', 'authorization'),
])
def test_actual_emission_failures_preserve_original_code_partials_and_safe_recovery(
        env, tmp_path, monkeypatch, fault, code, phase, category):
    events, providers = observe(env, tmp_path, monkeypatch, fault)
    assert providers.calls == 1  # No implicit retry, resume, or API fallback.
    failed = next(e for e in events if e['type'] == 'task.failed')
    error = next(e['payload'] for e in events if e['type'] == 'error')
    assert failed['payload']['error_code'] == error['code'] == code
    assert error['category'] == category and error['diagnostic']['phase'] == phase
    if fault == 'storage':
        assert error['diagnostic']['exception_type'] == 'OperationalError'
        assert 'original_code' not in error['diagnostic']
    else:
        assert error['diagnostic']['original_code'] == code
    assert error['can_resume'] is False and error['recovery']['automatic'] is False
    assert error['recovery']['review_required'] and error['partial_results_preserved']
    assert any(e['type'] == 'assistant.message' and e['payload'].get('text') == 'Observation partielle.' for e in events)
    assert not any(e['type'] == 'task.completed' for e in events)
    assert not any(e['type'] == 'assistant.message' and e['payload'].get('channel') == 'final' for e in events)
    assert all(e['payload'].get('name') != 'PRIVATE-FOREIGN-TOOL' for e in events)
    assert 'PRIVATE-' not in json.dumps(events)
    assert providers.rpc.failure.code == code


@pytest.mark.parametrize('status,code,category', [(429, 'api_rate_limited', 'rate_limit'),
    (403, 'api_credentials_rejected', 'authentication'), (503, 'api_unavailable', 'unavailable')])
def test_api_http_failure_keeps_its_existing_code_without_retry_or_private_body(
        monkeypatch, status, code, category):
    from harness.product.api_connections import APIConnection
    from harness.product.api_transport import APITransport
    monkeypatch.setenv('HARNESS_FAILURE_FIXTURE_KEY', 'fixture-only-not-a-real-key')
    connection = APIConnection(id='fixture', driver='openai_responses',
        endpoint='http://127.0.0.1:1/v1/responses', api_key_env='HARNESS_FAILURE_FIXTURE_KEY',
        workspace_ids=('main',), models=('fixture-model',), state='qualification_only', allow_insecure_loopback=True)
    requests = []
    def answer(request):
        requests.append(request)
        return httpx.Response(status, json={'error': 'PRIVATE-API-BODY'})
    async def scenario():
        transport = APITransport(connection.profile('fixture-model', {}), http_transport=httpx.MockTransport(answer))
        async def delta(_text):
            pass
        try:
            with pytest.raises(ProviderAdmissionError) as caught:
                await transport.turn([], 'Fixture only.', [], delta)
            failure = caught.value
            mapped, payload = _provider_error(failure), error_payload(failure, partial_results_preserved=True)
            assert mapped.code == payload['code'] == code
            assert payload['category'] == category and payload['can_resume'] is False
            assert 'PRIVATE-' not in mapped.message + json.dumps(payload)
        finally:
            await transport.close()
    asyncio.run(scenario())
    assert len(requests) == 1
