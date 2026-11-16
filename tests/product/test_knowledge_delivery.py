"""Actual runtime receipts and MCP deliveries under a changing KM authority."""
import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from harness.core import ActionContext, AuthorizationPolicy, Capability, Registry, Result, Runtime, Store, StoreError
from harness.product.knowledge_delivery import project_delivery
from harness.product.store import ProductError
from harness.transports.approval import MCPActionGate
from test_tool_methodology import base_system, system  # noqa: F401


PRIVATE = 'PRIVATE PRIOR BUSINESS CONCLUSION'
ARGS = {'scope': 'table', 'db': 'business', 'schema_name': 'main', 'table_name': 'orders',
        'category': 'rule', 'content': 'Les avoirs réduisent le montant net. ' + PRIVATE,
        'title': 'PRIVATE PRIOR TITLE', 'evidence': {'observation': 'PRIVATE PRIOR EVIDENCE'}}


class Session:
    pass


def model_context(authority, binding):
    return authority.context(binding['user_id'], binding['workspace_id'], binding['session_id'], binding['task_id'], 'model')


def build(system, tmp_path, *, capability='legacy.doc_add', read=False, cache=0, after_handler=None):
    authority, _, _, binding = system
    invocations, deliveries, validations = [], [], []
    def validate(name, arguments):
        validations.append(name)
        try:
            model_context(authority, binding)
        except ProductError as error:
            raise StoreError(error.code, str(error)) from None
    def handler(arguments, execution):
        invocations.append(arguments)
        _, data = authority.intercept(binding, capability, arguments, execution.idempotency_key)
        if after_handler:
            after_handler()
        return Result(data=data, methodology={'schema_version': 1, 'phase': 'proposal',
            'next_actions': [{'name': 'doc_add', 'arguments': {'content': 'PRIVATE PRIOR NEXT ACTION'}}]},
            warnings=['PRIVATE PRIOR WARNING'])
    registry = Registry()
    from harness.results import output_schema_for
    registry.register(Capability(capability, 'Fixture governed KM', handler, permission='knowledge.propose',
        read_only=read, mutation_class='technical', cache_ttl=cache,
        output_schema=output_schema_for(capability, product=True)))
    from harness.persistence import migration_context
    with migration_context():
        bootstrap = Store(tmp_path / 'runtime.sqlite3')
        bootstrap.close()
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=['knowledge.propose'],
        authorization=AuthorizationPolicy(technical_capabilities=() if read else (capability,)))
    def projection(name, arguments, result):
        deliveries.append({'cached': result.cached, 'replayed': result.replayed})
        return project_delivery(authority, binding, name, arguments, result)
    runtime.delivery_projection = projection
    caller = lambda key: ActionContext('alice', 'trusted-task:' + str(key), 'main')
    gate = MCPActionGate(runtime, transport='stdio', actor_id='alice',
        caller_context=caller, validate_authority=validate)
    context = SimpleNamespace(request_context=SimpleNamespace(session=Session()))
    return SimpleNamespace(runtime=runtime, gate=gate, context=context, invocations=invocations,
        deliveries=deliveries, validations=validations, validate=validate, caller=caller)


def share(system):
    authority, store, _, binding = system
    store.share_session(binding['session_id'], 'alice', 'bob', 'reader')
    assert model_context(authority, binding).shared


def test_actual_named_mcp_write_then_shared_journal_replay_is_metadata_only(system, tmp_path):
    from mcp.shared.memory import create_connected_server_and_client_session
    from harness.transports.mcp import make_server
    app = build(system, tmp_path)
    async def scenario():
        server = make_server(app.runtime, actor_id='alice', caller_context=app.caller, validate_authority=app.validate)
        async with create_connected_server_and_client_session(server) as session:
            async def call():
                received = await session.call_tool('doc_add', {**ARGS, 'runtime_context': {'idempotency_key': 'same-key'}})
                return received.structuredContent or json.loads(received.content[0].text)
            first = await call()
            assert first['ok'] and PRIVATE in json.dumps(first)
            share(system)
            again = await call()
            assert again['ok'] and again['replayed']
            assert again['data']['id'] == first['data']['id']
            assert again['data']['version_id'] == first['data']['version_id']
            assert again['data']['scope']['resource'] == 'data://business/main/orders'
            assert again['data']['exploitable'] is False
            assert again['methodology']['shared_metadata_only'] is True
            assert again['methodology']['next_actions'] == []
            assert again['evidence_ids'] == []
            assert 'PRIVATE' not in json.dumps(again)
    asyncio.run(scenario())
    # The final authority check also projects the immutable canonical receipt,
    # whose replay flag stays false. The actual replay delivery must still have
    # crossed the privacy boundary, as its metadata-only body proves above.
    assert len(app.invocations) == 1 and any(item['replayed'] for item in app.deliveries)
    with app.runtime.store._lock:
        rows = app.runtime.store._connection.execute('SELECT result FROM calls WHERE capability=?', ('legacy.doc_add',)).fetchall()
        assert len(rows) == 1 and PRIVATE in rows[0][0]
        assert app.runtime.store._connection.execute('SELECT count(*) FROM action_authorizations').fetchone()[0] == 0
    authority, _, _, binding = system
    with authority.service('space')._db(model_context(authority,binding)) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM knowledge_outbox WHERE topic='knowledge.proposed'").fetchone()[0] == 1


@pytest.mark.parametrize('published', [False, True])
def test_cached_proposal_discovery_revalidates_exact_version_before_shared_delivery(system, tmp_path, published):
    authority, _, _, binding = system
    _, item = authority.intercept(binding, 'legacy.doc_add', ARGS, 'initial')
    service = authority.service('space')
    item = service.decide(item['id'], decision='accept', expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key='accept', context=authority.context('alice', 'space'))
    if published:
        item = service.certify(item['id'], expected_revision=item['state_revision'],
            idempotency_key='certify', context=authority.context('steward', 'space'))
    app = build(system, tmp_path, capability='legacy.doc_lookup', read=True, cache=60)
    async def scenario():
        first = await app.gate.execute('legacy.doc_lookup', {'for_proposal': True}, app.context)
        assert first.ok and PRIVATE in json.dumps(first.to_dict())
        share(system)
        again = await app.gate.execute('legacy.doc_lookup', {'for_proposal': True}, app.context)
        assert app.deliveries[-1]['cached']
        assert 'PRIVATE' not in json.dumps(again.to_dict())
        if published:
            assert again.ok and again.cached
            assert again.data['items'][0]['id'] == item['id']
            assert again.data['total'] == 1 and again.data['items'][0]['exploitable'] is False
        else:
            assert not again.ok and again.error.code == 'knowledge_not_found'
            assert again.data is None
    asyncio.run(scenario())
    assert len(app.invocations) == 1


def test_comparison_receipt_replayed_in_shared_context_exposes_only_current_scope_metadata(system, tmp_path):
    authority, _, data, binding = system
    _, first = authority.intercept(binding, 'legacy.doc_add', ARGS, 'original')
    app = build(system, tmp_path)
    changed = {**ARGS, 'content': 'Les avoirs ne réduisent pas le montant net. ' + PRIVATE}
    async def scenario():
        result = await app.gate.execute('legacy.doc_add', changed, app.context, idempotency_key='comparison')
        assert result.ok and result.data['outcome'] == 'comparison_required'
        assert PRIVATE in json.dumps(result.to_dict())
        share(system)
        replay = await app.gate.execute('legacy.doc_add', changed, app.context, idempotency_key='comparison')
        assert replay.ok and replay.replayed and replay.data['outcome'] == 'comparison_required'
        assert replay.data['compared_versions'] == [{'id': first['id'], 'version_id': first['version_id']}]
        assert replay.data['candidates'][0]['scope']['resource'] == 'data://business/main/orders'
        assert 'PRIVATE' not in json.dumps(replay.to_dict())
        assert replay.methodology['next_actions'] == []
    asyncio.run(scenario())
    assert len(app.invocations) == 1
    with authority.service('space')._db(model_context(authority,binding)) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0] == 1


def test_authority_revoked_after_runtime_commit_blocks_delivery_without_retry(system, tmp_path, monkeypatch):
    authority, _, _, _ = system
    original = authority.context
    revoked = False
    def context(*args, **kwargs):
        if revoked:
            raise ProductError('conversation_execute_denied', 'Cette conversation ne peut plus être exécutée.', 403)
        return original(*args, **kwargs)
    monkeypatch.setattr(authority, 'context', context)
    def revoke():
        nonlocal revoked
        revoked = True
    app = build(system, tmp_path, after_handler=revoke)
    result = asyncio.run(app.gate.execute('legacy.doc_add', ARGS, app.context, idempotency_key='committed'))
    assert not result.ok and result.error.code == 'conversation_execute_denied'
    assert 'PRIVATE' not in json.dumps(result.to_dict())
    assert len(app.invocations) == 1
    assert PRIVATE in app.runtime.store._connection.execute('SELECT result FROM calls').fetchone()[0]


def test_projection_exception_never_falls_back_to_the_unfiltered_result(system, tmp_path):
    app = build(system, tmp_path)
    def broken(*args):
        raise RuntimeError('PRIVATE PROJECTION EXCEPTION')
    app.runtime.delivery_projection = broken
    result = asyncio.run(app.gate.execute('legacy.doc_add', ARGS, app.context, idempotency_key='committed'))
    assert not result.ok and result.error.code == 'delivery_projection_failed'
    assert 'PRIVATE' not in json.dumps(result.to_dict())
    assert len(app.invocations) == 1


def test_sharing_changes_during_projection_are_blocking(system, tmp_path, monkeypatch):
    authority, _, _, binding = system
    _, item = authority.intercept(binding, 'legacy.doc_add', ARGS, 'first')
    original = authority.context
    calls = 0
    def changing(*args, **kwargs):
        nonlocal calls
        calls += 1
        ctx = original(*args, **kwargs)
        return replace(ctx, shared=calls > 1)
    monkeypatch.setattr(authority, 'context', changing)
    with pytest.raises(StoreError) as failure:
        project_delivery(authority, binding, 'legacy.doc_add', ARGS, Result(data=item))
    assert failure.value.code == 'knowledge_authority_changed'
