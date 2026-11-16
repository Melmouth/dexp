"""Consent is exact, durable, independent from permissions and atomic with effects."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import sqlite3
import threading

import pytest

from harness.config import Config
from harness.core import (ActionContext, AuthorizationPolicy, Capability, Registry, Runtime, Store,
                          StoreError)
from harness.core.authorization import parse_authorization_policy


ARGS = {'text': 'Suppliers use the purchase organisation.'}
CONTEXT = ActionContext('authenticated-user', 'request-1')


def build_runtime(store=':memory:', *, policy=None, handler=None, permission=True, mutation_class='knowledge'):
    seen = []
    registry = Registry()
    registry.register(Capability('note.save', 'Save a business note',
        handler or (lambda args, context: seen.append(args) or {'saved': True}),
        input_schema={'type': 'object', 'properties': {'text': {'type': 'string'}},
                      'required': ['text'], 'additionalProperties': False},
        permission='knowledge.write', read_only=False, mutation_class=mutation_class))
    registry.register(Capability('note.read', 'Read notes', lambda args, context: {'count': len(seen)}))
    runtime = Runtime(registry, store, grants=('read', 'knowledge.write') if permission else ('read',),
                      authorization=policy or AuthorizationPolicy())
    return runtime, seen


def save(runtime, args=None, *, context=CONTEXT, key='note-1', **kwargs):
    return runtime.call('note.save', ARGS if args is None else args, action_context=context,
                        idempotency_key=key, **kwargs)


def approve(runtime, args=None, *, context=CONTEXT, key='note-1', **kwargs):
    return runtime.authorize_action('note.save', ARGS if args is None else args,
        action_context=context, idempotency_key=key, approved_by='authenticated-operator', **kwargs)


def rows(runtime):
    return [dict(row) for row in runtime.store._connection.execute('SELECT * FROM action_authorizations')]


def test_permission_key_schema_and_consent_are_distinct_boundaries():
    denied, seen = build_runtime(permission=False)
    assert save(denied).error.code == 'permission_denied'
    with pytest.raises(StoreError, match='Required permission'):
        approve(denied)
    runtime, seen = build_runtime()
    assert save(runtime, key=None).error.code == 'idempotency_required'
    assert save(runtime, {'text': 'x', 'user_approved': True}).error.code == 'invalid_arguments'
    with pytest.raises(StoreError) as exc:
        runtime.authorization_request('note.save', {'text': 1}, idempotency_key='note-1', action_context=CONTEXT)
    assert exc.value.code == 'invalid_arguments'
    assert save(runtime, context=None).error.code == 'authorization_context_required'
    assert save(runtime, context={'actor_id': 'authenticated-user', 'approved': True}).error.code == 'authorization_invalid'
    rejected = save(runtime)
    assert rejected.error.code == 'authorization_required'
    assert runtime.store.get_run(rejected.run_id)['calls'] == 0
    assert not runtime.store.list_calls(rejected.run_id) and not seen and not rows(runtime)
    assert runtime.store._connection.execute('SELECT count(*) FROM idempotency').fetchone()[0] == 0
    assert runtime.call('note.read', {}).ok


def test_exact_approval_is_reused_and_completed_receipt_is_not_a_new_effect():
    runtime, seen = build_runtime()
    request = runtime.authorization_request('note.save', ARGS, idempotency_key='note-1', action_context=CONTEXT)
    assert request.to_dict()['arguments'] == ARGS
    descriptor_copy = request.arguments
    descriptor_copy['text'] = 'changed'
    assert request.arguments == ARGS
    consent = approve(runtime)
    assert approve(runtime) == consent
    assert runtime.authorization_request('note.save', ARGS, idempotency_key='note-1', action_context=CONTEXT) is None
    first = save(runtime)
    assert first.ok and len(seen) == 1
    assert rows(runtime)[0]['claimed_call_id'] == first.call_id
    runtime.store._connection.execute('UPDATE action_authorizations SET expires_at=created_at-59,created_at=created_at-60')
    runtime.revoke_action_authorization(consent, revoked_by='operator')
    again = save(runtime)
    assert again.ok and again.replayed and again.call_id == first.call_id and len(seen) == 1
    assert approve(runtime) == consent
    assert len(rows(runtime)) == 1


@pytest.mark.parametrize('context,key,args', [
    (ActionContext('another-user', 'request-1'), 'note-1', ARGS),
    (ActionContext('authenticated-user', 'another-request'), 'note-1', ARGS),
    (CONTEXT, 'another-key', ARGS),
    (CONTEXT, 'note-1', {'text': 'A different note'}),
])
def test_unused_approval_cannot_cross_actor_request_key_or_contents(context, key, args):
    runtime, seen = build_runtime()
    approve(runtime)
    assert save(runtime, args, context=context, key=key).error.code == 'authorization_required'
    assert not seen and rows(runtime)[0]['claimed_call_id'] is None
    assert save(runtime).ok


def test_completed_receipt_cannot_cross_scope_or_gain_retroactive_consent():
    runtime, seen = build_runtime()
    approve(runtime)
    assert save(runtime).ok
    assert save(runtime, context=ActionContext('another-user', 'request-1')).error.code == 'authorization_scope_mismatch'
    assert save(runtime, {'text': 'Different'}).error.code == 'idempotency_conflict'
    with pytest.raises(StoreError) as exc:
        approve(runtime, context=ActionContext('another-user', 'request-1'))
    assert exc.value.code == 'authorization_scope_mismatch'
    local = Runtime(runtime.registry, runtime.store, grants=('knowledge.write',))
    assert save(local, key='legacy-write').ok
    assert save(runtime, key='legacy-write').error.code == 'authorization_scope_mismatch'
    assert len(seen) == 2


def test_expiry_and_revocation_deny_before_reservation_and_allow_new_authenticated_consent():
    runtime, seen = build_runtime()
    identifier = approve(runtime)
    # Move both timestamps into the past, keeping the durable expiry constraint.
    runtime.store._connection.execute('UPDATE action_authorizations SET expires_at=created_at-59,created_at=created_at-60')
    assert save(runtime).error.code == 'authorization_expired'
    replacement = approve(runtime)
    assert replacement != identifier
    runtime.revoke_action_authorization(replacement, revoked_by='operator')
    assert save(runtime).error.code == 'authorization_revoked'
    assert not seen
    assert all(row['claimed_call_id'] is None for row in rows(runtime))
    approve(runtime)
    assert save(runtime).ok and len(seen) == 1


@pytest.mark.parametrize('mode', ['required', 'trusted'])
def test_delegated_agents_cannot_mutate_even_with_technical_permission(mode):
    runtime, seen = build_runtime(policy=AuthorizationPolicy(mode=mode))
    child = replace(CONTEXT, agent_role='subagent')
    assert save(runtime, context=child).error.code == 'authorization_denied'
    with pytest.raises(StoreError) as exc:
        approve(runtime, context=child)
    assert exc.value.code == 'authorization_denied'
    assert runtime.call('note.read', {}, action_context=child).ok
    assert not seen


def test_technical_automation_requires_both_exact_name_and_technical_class():
    policy = AuthorizationPolicy(technical_capabilities=('note.save',))
    technical, seen = build_runtime(policy=policy, mutation_class='technical')
    assert save(technical, context=None).ok and len(seen) == 1
    business, seen = build_runtime(policy=policy)
    assert save(business).error.code == 'authorization_required' and not seen
    different, _ = build_runtime(policy=AuthorizationPolicy(technical_capabilities=('note.save.other',)),
                                 mutation_class='technical')
    assert save(different).error.code == 'authorization_required'


def test_uncertain_effect_stays_uncertain_and_cannot_be_reapproved():
    writes = []
    def effect_then_fail(args, context):
        writes.append(args)
        raise RuntimeError('secret')
    runtime, _ = build_runtime(handler=effect_then_fail)
    approve(runtime)
    assert save(runtime).error.code == 'execution_failed'
    assert save(runtime).error.code == 'outcome_unknown'
    with pytest.raises(StoreError) as exc:
        approve(runtime)
    assert exc.value.code == 'outcome_unknown' and len(writes) == 1


def test_call_limit_rollback_does_not_consume_consent():
    runtime, seen = build_runtime()
    approve(runtime)
    run = runtime.create_run(max_calls=1)
    assert runtime.call('note.read', {}, run_id=run).ok
    assert save(runtime, run_id=run).error.code == 'budget_exceeded'
    assert rows(runtime)[0]['claimed_call_id'] is None and not seen
    assert save(runtime).ok


def test_two_database_connections_cannot_consume_the_same_authorization_twice(tmp_path):
    started, release = threading.Event(), threading.Event()
    writes = []
    def effect(args, context):
        writes.append(args)
        started.set()
        assert release.wait(3)
        return {'saved': True}
    first, _ = build_runtime(tmp_path / 'runtime.db', handler=effect)
    second = Runtime(first.registry, Store(tmp_path / 'runtime.db'), grants=('knowledge.write',),
                     authorization=AuthorizationPolicy())
    try:
        approve(first)
        with ThreadPoolExecutor(max_workers=2) as executor:
            pending = executor.submit(save, first)
            assert started.wait(2)
            try:
                assert save(second).error.code == 'outcome_unknown'
            finally:
                release.set()
            result = pending.result()
        assert result.ok and save(second).replayed and len(writes) == 1
        assert len(rows(first)) == 1 and rows(first)[0]['claimed_call_id'] == result.call_id
    finally:
        first.store.close()
        second.store.close()


def test_arguments_are_snapshotted_before_consent_is_consumed():
    started, release = threading.Event(), threading.Event()
    received = []
    def effect(args, context):
        started.set()
        assert release.wait(3)
        received.append(args['text'])
        return {'saved': True}
    runtime, _ = build_runtime(handler=effect)
    args = dict(ARGS)
    approve(runtime, args)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(save, runtime, args)
        assert started.wait(2)
        args['text'] = 'Changed after approval'
        release.set()
        assert pending.result().ok
    assert received == [ARGS['text']]


def test_preview_redacts_secrets_and_consent_storage_keeps_only_hashes():
    runtime, _ = build_runtime()
    runtime.registry.register(Capability('configure', 'Configure', lambda args, context: {},
                                         permission='knowledge.write', read_only=False))
    args = {'dsn': 'postgres://secret:password', 'nested': {'api_key': 'private-value'}}
    request = runtime.authorization_request('configure', args, idempotency_key='private-key', action_context=CONTEXT)
    preview = json.dumps(request.to_dict())
    assert 'postgres://' not in preview and 'private-value' not in preview and '[REDACTED]' in preview
    runtime.authorize_action('configure', args, idempotency_key='private-key', action_context=CONTEXT,
                             approved_by='operator-private-id')
    serialized = json.dumps(rows(runtime))
    assert all(secret not in serialized for secret in ('private-value', 'postgres://', 'private-key',
               CONTEXT.actor_id, CONTEXT.request_id, 'operator-private-id'))


def test_config_is_required_while_direct_runtime_is_explicitly_trusted(tmp_path):
    assert Config.load(workspace=tmp_path).authorization.mode == 'required'
    assert Runtime(Registry()).authorization.mode == 'trusted'
    path = tmp_path / 'harness.toml'
    path.write_text('[harness.authorization]\nmode = "required"\ntechnical_capabilities = ["catalog.refresh"]\n'
                    'grant_ttl_seconds = 120\n')
    policy = Config.load(path).authorization
    assert policy == AuthorizationPolicy(technical_capabilities=('catalog.refresh',), grant_ttl_seconds=120)
    assert Config(tmp_path, tmp_path / 'state', authorization={'mode': 'trusted'}).authorization.mode == 'trusted'


@pytest.mark.parametrize('value', [
    True, [], {'mode': 'permissive'}, {'unknown': True}, {'user_approved': True},
    {'grant_ttl_seconds': True}, {'grant_ttl_seconds': 0}, {'grant_ttl_seconds': 86401},
    {'technical_capabilities': '*'}, {'technical_capabilities': ['catalog.*']},
    {'technical_capabilities': ['catalog.refresh', 'catalog.refresh']},
])
def test_policy_is_strict_and_portable(value):
    with pytest.raises(ValueError):
        parse_authorization_policy(value)


def test_ttl_is_bounded_by_config_and_permission_cannot_be_laundered_through_consent():
    runtime, _ = build_runtime(policy=AuthorizationPolicy(grant_ttl_seconds=10))
    with pytest.raises(ValueError):
        approve(runtime, ttl_seconds=11)
    approve(runtime)
    runtime.grants = frozenset({'read'})
    assert save(runtime).error.code == 'permission_denied'
    assert rows(runtime)[0]['claimed_call_id'] is None


def test_store_rejects_a_descriptor_for_different_call_arguments():
    runtime, seen = build_runtime()
    request = runtime.authorization_request('note.save', ARGS, idempotency_key='note-1', action_context=CONTEXT)
    approve(runtime)
    with pytest.raises(StoreError) as exc:
        runtime.store.claim_call(runtime.create_run(), 'bad-call', 'note.save', {'text': 'changed'},
            'note-1', request.request_hash, action_authorization=request)
    assert exc.value.code == 'authorization_invalid' and not seen


def test_expiry_is_checked_after_obtaining_the_database_write_lock(monkeypatch):
    from contextlib import contextmanager
    import harness.core.store as storage
    runtime, seen = build_runtime()
    approve(runtime)
    expiry = rows(runtime)[0]['expires_at']
    before, original = expiry - 1, runtime.store._transaction
    clock = [before]
    monkeypatch.setattr(storage.time, 'time', lambda: clock[0])
    # A competing transaction may hold the write lock beyond the grant's expiry.
    @contextmanager
    def delayed_transaction():
        with original() as db:
            clock[0] = expiry + 1
            yield db
    run = runtime.create_run()
    monkeypatch.setattr(runtime.store, '_transaction', delayed_transaction)
    assert save(runtime, run_id=run).error.code == 'authorization_expired'
    assert not seen and rows(runtime)[0]['claimed_call_id'] is None


def test_cli_role_is_fixed_by_the_operator_and_passed_to_the_server(tmp_path, monkeypatch):
    from harness.cli import main
    from harness.transports import mcp
    seen = []
    class Server:
        def run(self, **options):
            seen.append(options)
    def server(runtime, **options):
        assert runtime.authorization.mode == 'required'
        seen.append(options)
        return Server()
    monkeypatch.setattr(mcp, 'make_server', server)
    assert main(['--workspace', str(tmp_path), 'mcp', '--agent-role', 'subagent']) == 0
    assert seen[0]['agent_role'] == 'subagent' and seen[1]['transport'] == 'stdio'


def test_prepared_actions_bind_external_instructions_before_consent(tmp_path):
    operations = tmp_path / 'operations.json'
    operations.write_text('[{"operation":"original"}]')
    seen = []
    registry = Registry()
    def prepare(args):
        if 'ops_file' in args:
            args['ops_json'] = operations.read_text()
            args.pop('ops_file')
        return args
    registry.register(Capability('artifact.save', 'Apply declarative operations',
        lambda args, context: seen.append(args) or {'saved': True},
        permission='artifact.write', read_only=False, mutation_class='artifact', prepare_action=prepare))
    runtime = Runtime(registry, grants=('artifact.write',), authorization=AuthorizationPolicy())
    original = {'ops_file': 'operations.json'}
    proposal = runtime.authorization_request('artifact.save', original, idempotency_key='one', action_context=CONTEXT)
    assert 'ops_file' not in proposal.arguments and 'original' in proposal.arguments['ops_json']
    operations.write_text('[{"operation":"changed-during-review"}]')
    with pytest.raises(StoreError) as exc:
        runtime.authorize_action('artifact.save', original, idempotency_key='one', action_context=CONTEXT,
            approved_by='operator', expected_action_fingerprint=proposal.scope_hash)
    assert exc.value.code == 'authorization_scope_mismatch' and not rows(runtime)
    runtime.authorize_action('artifact.save', proposal.arguments, idempotency_key='one', action_context=CONTEXT,
        approved_by='operator', expected_action_fingerprint=proposal.scope_hash)
    result = runtime.call('artifact.save', proposal.arguments, idempotency_key='one', action_context=CONTEXT)
    assert result.ok and seen == [{'ops_json': '[{"operation":"original"}]'}]
    assert runtime.call('artifact.save', original, idempotency_key='one', action_context=CONTEXT).error.code == 'idempotency_conflict'


def test_preparation_revalidates_outputs_and_budget_before_any_consent():
    registry = Registry()
    registry.register(Capability('artifact.save', 'Prepare oversized instructions', lambda args, context: {},
        permission='artifact.write', read_only=False, prepare_action=lambda args: {'content': 'x' * 500}))
    runtime = Runtime(registry, grants=('artifact.write',), max_result_bytes=256, authorization=AuthorizationPolicy())
    with pytest.raises(StoreError) as exc:
        runtime.authorization_request('artifact.save', {}, idempotency_key='one', action_context=CONTEXT)
    assert exc.value.code == 'invalid_arguments' and not rows(runtime)


def test_receipt_preserves_permissions_that_depend_on_prepared_inputs():
    runtime, seen = build_runtime()
    runtime.grants = frozenset({'read', 'knowledge.write', 'derived.permission'})
    runtime.registry.register(Capability('derived.save', 'Save prepared content',
        lambda args, context: seen.append(args) or {}, permission='knowledge.write', read_only=False,
        prepare_action=lambda args: {**args, 'prepared': True},
        action_permissions=lambda args: ('derived.permission',) if args.get('prepared') else ()))
    metadata = {'action_context': CONTEXT, 'idempotency_key': 'derived'}
    runtime.authorize_action('derived.save', {}, approved_by='operator', **metadata)
    assert runtime.call('derived.save', {}, **metadata).ok
    runtime.grants = frozenset({'read', 'knowledge.write'})
    denied = runtime.call('derived.save', {}, **metadata)
    assert denied.error.code == 'permission_denied' and len(seen) == 1


def test_replay_metadata_preserves_historical_positional_idempotency_writes(tmp_path):
    path = tmp_path / 'historical-runtime.sqlite'
    historical_schema = '''CREATE TABLE idempotency (
        capability TEXT NOT NULL, key TEXT NOT NULL, request_hash TEXT NOT NULL,
        call_id TEXT NOT NULL REFERENCES calls(id), status TEXT NOT NULL, result TEXT,
        PRIMARY KEY(capability,key))'''
    with sqlite3.connect(path) as legacy:
        legacy.execute(historical_schema)
        original_sql = legacy.execute("SELECT sql FROM sqlite_master WHERE name='idempotency'").fetchone()[0]
    runtime, _ = build_runtime(path)
    db = runtime.store._connection
    assert db.execute("SELECT sql FROM sqlite_master WHERE name='idempotency'").fetchone()[0] == original_sql
    assert [row['name'] for row in db.execute('PRAGMA table_info(idempotency)')] == [
        'capability', 'key', 'request_hash', 'call_id', 'status', 'result']
    run = runtime.create_run('historical writer')
    db.execute('INSERT INTO calls VALUES (?,?,?,?,?,?,NULL,NULL)',
               ('historical-call', run, 'old.write', '{}', 'running', 1))
    db.execute('INSERT INTO idempotency VALUES (?,?,?,?,?,NULL)',
               ('old.write', 'historical-key', 'historical-hash', 'historical-call', 'running'))
    approve(runtime)
    assert save(runtime).ok
    assert db.execute('SELECT count(*) FROM action_deliveries').fetchone()[0] == 1
