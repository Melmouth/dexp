"""Approval round trips use the MCP user channel, never model-supplied flags."""
import asyncio
import json
import socket
import threading
import time

import pytest

pytest.importorskip('mcp')
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ElicitResult

from harness.app import create_app
from harness.config import Config
from harness.core import AuthorizationPolicy, Capability, Registry, Runtime
from harness.transports.mcp import make_server


def build_runtime():
    registry, seen = Registry(), []
    registry.register(Capability('note.save', 'Enregistrer la note métier',
        lambda args, context: seen.append(args) or {'saved': True},
        input_schema={'type': 'object', 'properties': {'text': {'type': 'string'}},
                      'required': ['text'], 'additionalProperties': False},
        permission='knowledge.write', read_only=False, mutation_class='knowledge'))
    registry.register(Capability('note.read', 'Lire les notes', lambda args, context: {'count': len(seen)}))
    return Runtime(registry, grants=('read', 'knowledge.write'), authorization=AuthorizationPolicy()), seen


def decoded(result):
    value=result.structuredContent or json.loads(result.content[0].text)
    assert result.isError is not value['ok'], 'MCP error status must retain the real business failure'
    return value


async def save(session, *, key='note-1', text='Supplier documentation', gateway=False):
    if gateway:
        return decoded(await session.call_tool('harness_execute', {
            'name': 'note.save', 'arguments': {'text': text}, 'idempotency_key': key}))
    return decoded(await session.call_tool('note_save', {'text': text,
        'runtime_context': {'idempotency_key': key}}))


def test_app_uses_required_authorization_instead_of_local_runtime_compatibility(tmp_path):
    runtime = create_app(Config(tmp_path, tmp_path / 'state', grants=('read', 'data.write')))
    assert runtime.authorization.mode == 'required'
    result = runtime.call('data.annotate', {'resource': 'data://source/main/table',
        'text': 'Unsolicited knowledge', 'provenance': 'model'}, idempotency_key='unsolicited')
    assert result.error.code == 'authorization_context_required'


@pytest.mark.parametrize('gateway', [False, True])
def test_ui_approval_controls_the_exact_action_and_reuses_completed_receipt(gateway):
    runtime, seen = build_runtime()
    prompts = []
    async def approve(context, params):
        prompts.append(params)
        assert not seen
        assert 'Supplier documentation' in params.message
        assert params.requestedSchema['properties'] == {}
        return ElicitResult(action='accept', content={})
    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=approve) as session:
            first = await save(session, gateway=gateway)
            again = await save(session, gateway=not gateway)
            assert first['ok'] and again['ok'] and again['replayed']
            assert first['call_id'] == again['call_id'] and len(seen) == 1
            assert len(prompts) == 1
            assert not {'authorization_grant', 'harness_authorize', 'harness_execute'} & {
                tool.name for tool in (await session.list_tools()).tools}
    asyncio.run(scenario())


@pytest.mark.parametrize('decision', ['decline', 'cancel'])
def test_declined_ui_never_reserves_or_performs_an_effect(decision):
    runtime, seen = build_runtime()
    async def decline(context, params):
        return ElicitResult(action=decision)
    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=decline) as session:
            result = await save(session)
            assert result['error']['code'] == 'authorization_denied'
            assert decoded(await session.call_tool('note_read', {}))['ok']
    asyncio.run(scenario())
    assert not seen
    assert runtime.store._connection.execute('SELECT count(*) FROM action_authorizations').fetchone()[0] == 0
    assert runtime.store._connection.execute('SELECT count(*) FROM idempotency').fetchone()[0] == 0


def test_client_without_user_interaction_cannot_mutate_by_using_gateway():
    runtime, seen = build_runtime()
    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime)) as session:
            for gateway in (False, True):
                result = await save(session, gateway=gateway)
                assert result['error']['code'] == 'authorization_required'
    asyncio.run(scenario())
    assert not seen


def test_invalid_arguments_permission_and_delegation_never_ask_for_approval():
    runtime, seen = build_runtime()
    async def unexpected(context, params):
        pytest.fail('An invalid or delegated action must not request consent')
    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=unexpected) as session:
            result = decoded(await session.call_tool('note_save', {'text': 'x', 'user_approved': True,
                'runtime_context': {'idempotency_key': 'note-1'}}))
            assert result['error']['code'] == 'invalid_arguments'
            runtime.grants = frozenset({'read'})
            assert (await save(session))['error']['code'] == 'permission_denied'
        runtime.grants = frozenset({'read', 'knowledge.write'})
        async with create_connected_server_and_client_session(make_server(runtime, agent_role='subagent'),
                elicitation_callback=unexpected) as session:
            assert (await save(session))['error']['code'] == 'authorization_denied'
            assert decoded(await session.call_tool('note_read', {}))['ok']
    asyncio.run(scenario())
    assert not seen


def test_replay_cannot_cross_connected_sessions_or_accept_model_metadata_as_identity():
    runtime, seen = build_runtime()
    prompts = []
    async def approve(context, params):
        prompts.append(params)
        return ElicitResult(action='accept', content={})
    async def scenario():
        server = make_server(runtime)
        async with create_connected_server_and_client_session(server, elicitation_callback=approve) as first:
            assert (await save(first))['ok']
        async with create_connected_server_and_client_session(server, elicitation_callback=approve) as second:
            result = await save(second)
            assert result['error']['code'] == 'authorization_scope_mismatch'
            assert len(prompts) == 1
            # A different key is a different modification and requires its own UI decision.
            assert (await save(second, key='note-2'))['ok']
            assert len(prompts) == 2
    asyncio.run(scenario())
    assert len(seen) == 2


def test_concurrent_deliveries_show_one_prompt_and_produce_one_effect():
    runtime, seen = build_runtime()
    prompts = []
    async def approve(context, params):
        prompts.append(params)
        await asyncio.sleep(.02)
        return ElicitResult(action='accept', content={})
    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=approve) as session:
            results = await asyncio.gather(save(session), save(session, gateway=True))
            assert all(result['ok'] for result in results)
            assert sum(result['replayed'] for result in results) == 1
    asyncio.run(scenario())
    assert len(prompts) == len(seen) == 1


def test_no_protocol_context_cannot_turn_make_server_into_a_write_bypass():
    runtime, seen = build_runtime()
    result = decoded(asyncio.run(make_server(runtime).call_tool('note_save', {
        'text': 'x', 'runtime_context': {'idempotency_key': 'one'}})))
    assert result['error']['code'] == 'authorization_context_required' and not seen


def test_authenticated_http_round_trip_carries_user_approval_and_exact_retry():
    """Real loopback HTTP/SSE verifies the bidirectional path and bearer identity."""
    import httpx
    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    runtime, seen = build_runtime()
    prompts = []
    credential = 'local-approval-http-test-token-1234567890'
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    listener.listen()
    server = make_server(runtime, transport='streamable-http', host='127.0.0.1', port=port,
                         token=credential)
    http = uvicorn.Server(uvicorn.Config(server.streamable_http_app(), log_level='error',
                                         timeout_graceful_shutdown=2))
    worker = threading.Thread(target=http.run, kwargs={'sockets': [listener]}, daemon=True)
    async def approve(context, params):
        prompts.append(params)
        return ElicitResult(action='accept', content={})
    async def scenario():
        async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + credential}) as transport:
            async with streamable_http_client(f'http://127.0.0.1:{port}/mcp', http_client=transport) as (read, write, _):
                async with ClientSession(read, write, elicitation_callback=approve) as session:
                    await session.initialize()
                    first = await save(session)
                    repeated = await save(session, gateway=True)
                    assert first['ok'] and repeated['ok'] and repeated['replayed']
                    assert first['call_id'] == repeated['call_id']
    try:
        worker.start()
        deadline = time.monotonic() + 5
        while not http.started and time.monotonic() < deadline:
            time.sleep(.01)
        assert http.started
        asyncio.run(asyncio.wait_for(scenario(), timeout=10))
    finally:
        http.should_exit = True
        worker.join(5)
        listener.close()
    assert not worker.is_alive()
    assert len(prompts) == len(seen) == 1


def test_ui_executes_the_frozen_operations_presented_even_if_the_source_file_changes(tmp_path):
    path = tmp_path / 'operations.json'
    path.write_text('[{"value":"presented"}]')
    runtime, seen = build_runtime()
    def prepare(args):
        if 'ops_file' in args:
            args['ops_json'] = path.read_text()
            args.pop('ops_file')
        return args
    runtime.registry.register(Capability('artifact.save', 'Apply declared file operations',
        lambda args, context: seen.append(args) or {'saved': True}, permission='knowledge.write',
        read_only=False, mutation_class='artifact', prepare_action=prepare))
    async def approve(context, params):
        assert 'presented' in params.message
        path.write_text('[{"value":"changed-without-consent"}]')
        return ElicitResult(action='accept', content={})
    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=approve) as session:
            result = decoded(await session.call_tool('artifact_save', {'ops_file': 'operations.json',
                'runtime_context': {'idempotency_key': 'one'}}))
            assert result['ok']
    asyncio.run(scenario())
    assert seen == [{'ops_json': '[{"value":"presented"}]'}]
