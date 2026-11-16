"""File edits execute against the exact source/destination versions approved."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import pytest

from harness.compat.bridge import LegacyBridge
from harness.core import ActionContext, AuthorizationPolicy, Failure, Registry, Result, Runtime
from harness.data.service import DataService
from harness.data.sources import Source


@pytest.fixture
def files(tmp_path):
    workspace, state = tmp_path / 'workspace', tmp_path / 'state'
    (workspace / 'input').mkdir(parents=True)
    (workspace / 'output').mkdir()
    database = tmp_path / 'query.sqlite'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER, name TEXT)')
        db.execute("INSERT INTO suppliers VALUES(1,'Supplier A')")
    service = DataService(state / 'catalog', [Source('client', 'sqlite', str(database))])
    service.refresh('client')
    bridge = LegacyBridge(workspace, state_path=state, data_service=service)
    registry = Registry()
    bridge.register(registry)
    runtime = Runtime(registry, state / 'runtime.sqlite', grants=('legacy', 'legacy.write'),
                      authorization=AuthorizationPolicy())
    yield workspace, state, runtime, bridge
    runtime.store.close()


def editing():
    return {'path': 'values.csv', 'overwrite': True, 'ops_json': json.dumps([
        {'op': 'set_cell', 'row': 0, 'column': 'amount', 'value': 20}])}


def prepared(runtime, name, arguments, key='action'):
    caller = ActionContext('user', 'request-' + key)
    proposal = runtime.authorization_request('legacy.' + name, arguments,
        idempotency_key=key, action_context=caller)
    runtime.authorize_action('legacy.' + name, proposal.arguments, idempotency_key=key,
        action_context=caller, approved_by='user-interface', expected_action_fingerprint=proposal.scope_hash)
    return proposal.arguments, {'idempotency_key': key, 'action_context': caller}


def test_real_user_approval_rejects_reordered_source_instead_of_editing_wrong_supplier(files):
    pytest.importorskip('mcp')
    from harness.transports.mcp import make_server
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import ElicitResult
    workspace, _, runtime, _ = files
    target = workspace / 'input/values.csv'
    target.write_text('supplier,amount\nA,10\nB,100\n')
    changed = 'supplier,amount\nB,100\nA,10\n'

    async def approve(context, params):
        assert 'values.csv' in params.message
        target.write_text(changed)
        return ElicitResult(action='accept', content={})

    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=approve) as client:
            result = await client.call_tool('file_write', {**editing(),
                'runtime_context': {'idempotency_key': 'reorder'}})
            payload = result.structuredContent or json.loads(result.content[0].text)
            assert not payload['ok'] and payload['error']['code'] == 'file_version_conflict'

    asyncio.run(scenario())
    assert target.read_text() == changed


def test_exact_prepared_replay_after_publication_never_reads_or_changes_current_file(files):
    workspace, _, runtime, _ = files
    target = workspace / 'input/values.csv'
    target.write_text('amount\n10\n')
    args, metadata = prepared(runtime, 'file_write', editing())
    first = runtime.call('legacy.file_write', args, **metadata)
    assert first.ok, first.to_dict()
    assert target.read_text() == 'amount\n20\n'
    target.write_text('amount\n999\n')
    replay = runtime.call('legacy.file_write', args, **metadata)
    assert replay.ok and replay.replayed and replay.call_id == first.call_id
    assert target.read_text() == 'amount\n999\n'


@pytest.mark.parametrize('change', ['source', 'destination', 'create_destination'])
def test_changed_file_during_worker_execution_never_publishes_output(files, monkeypatch, change):
    workspace, state, runtime, bridge = files
    source, target = workspace / 'input/values.csv', workspace / 'output/edited.csv'
    source.write_text('amount\n10\n')
    if change != 'create_destination':
        target.write_text('amount\n100\n')
    args, metadata = prepared(runtime, 'file_write', {**editing(), 'output': 'edited.csv'})
    original = bridge._invoke

    def changing_worker(name, arguments, **kwargs):
        # The worker has no actual workspace paths: it modifies private copies.
        assert Path(arguments['path']).is_relative_to(state / 'file-actions')
        assert Path(arguments['output']).is_relative_to(state / 'file-actions')
        result = original(name, arguments, **kwargs)
        assert result.ok, result.to_dict()
        (source if change == 'source' else target).write_text('amount\n999\n')
        return result

    monkeypatch.setattr(bridge, '_invoke', changing_worker)
    result = runtime.call('legacy.file_write', args, **metadata)
    assert not result.ok and result.error.code == 'file_version_conflict'
    assert source.read_text() == ('amount\n999\n' if change == 'source' else 'amount\n10\n')
    assert target.read_text() == ('amount\n100\n' if change == 'source' else 'amount\n999\n')
    assert not list((state / 'file-actions').iterdir())


def test_failed_worker_cannot_leave_partial_real_output(files, monkeypatch):
    workspace, state, runtime, bridge = files
    source = workspace / 'input/values.csv'
    source.write_text('amount\n10\n')
    args, metadata = prepared(runtime, 'file_write', editing())

    def partial_failure(name, arguments, **kwargs):
        Path(arguments['path']).write_text('partial,broken\n')
        return Result(ok=False, error=Failure('test_partial_failure', 'Worker failed'))

    monkeypatch.setattr(bridge, '_invoke', partial_failure)
    result = runtime.call('legacy.file_write', args, **metadata)
    assert result.error.code == 'test_partial_failure'
    assert source.read_text() == 'amount\n10\n'
    assert not list((state / 'file-actions').iterdir())


@pytest.mark.parametrize('publication_fails', [False, True])
def test_versioned_publication_never_replaces_the_physical_source(files, publication_fails):
    from harness.compat.file_actions import _state, execute_file_action, prepare_file_action
    from harness.core import StoreError

    workspace, state, _, _ = files
    original = workspace / 'output/values.csv'
    original.write_bytes(b'amount\n10\n')
    arguments = prepare_file_action(workspace, state, 'file_write', {
        'path': str(original), 'overwrite': True, 'ops_json': '[]'})
    published = []

    class Publications:
        file_state = staticmethod(_state)

        def publish_file(self, name, prepared, path, staged, expected, context):
            assert staged != original and staged.read_bytes() == b'amount\n20\n'
            assert original.read_bytes() == b'amount\n10\n'
            if publication_fails:
                raise StoreError('artifact_storage_unavailable', 'Storage unavailable')
            published.append(staged.read_bytes())
            return {'id': 'retained-new-version', 'path': path.as_posix()}

    def worker(prepared, staging):
        Path(prepared['path']).write_bytes(b'amount\n20\n')
        return Result(data={'text': 'Worker completed'})

    if publication_fails:
        with pytest.raises(StoreError, match='Storage unavailable'):
            execute_file_action(workspace, state, 'file_write', arguments, worker,
                                publications=Publications())
    else:
        result = execute_file_action(workspace, state, 'file_write', arguments, worker,
                                     publications=Publications())
        assert result.ok and result.data['artifact']['id'] == 'retained-new-version'
        assert published == [b'amount\n20\n']
    assert original.read_bytes() == b'amount\n10\n'
    assert not list((state / 'file-actions').iterdir())


def test_join_binds_both_inputs_and_destination_and_preserves_original_inputs(files):
    workspace, _, runtime, _ = files
    (workspace / 'input/left.csv').write_text('id,amount\n1,10\n')
    (workspace / 'input/right.csv').write_text('id,name\n1,A\n')
    args, metadata = prepared(runtime, 'file_join', {'path': 'left.csv', 'right': 'right.csv',
        'output': 'joined.csv', 'left_key': 'id', 'right_key': 'id'})
    assert [item['path'] for item in args['expected_files']] == [
        'input/left.csv', 'input/right.csv', 'output/joined.csv']
    assert args['expected_files'][-1]['sha256'] is None
    result = runtime.call('legacy.file_join', args, **metadata)
    assert result.ok, result.to_dict()
    assert 'A' in (workspace / 'output/joined.csv').read_text()
    assert (workspace / 'input/left.csv').read_text() == 'id,amount\n1,10\n'
    assert result.data['publication']['path'] == 'output/joined.csv'
    assert 'file-actions' not in result.data['text']


def test_changed_right_join_input_fails_before_worker(files, monkeypatch):
    workspace, _, runtime, bridge = files
    (workspace / 'input/left.csv').write_text('id,amount\n1,10\n')
    right = workspace / 'input/right.csv'
    right.write_text('id,name\n1,A\n')
    args, metadata = prepared(runtime, 'file_join', {'path': 'left.csv', 'right': 'right.csv',
        'output': 'joined.csv', 'left_key': 'id', 'right_key': 'id'})
    right.write_text('id,name\n1,B\n')
    monkeypatch.setattr(bridge, '_invoke', lambda *a, **k: pytest.fail('stale action started worker'))
    result = runtime.call('legacy.file_join', args, **metadata)
    assert result.error.code == 'file_version_conflict'
    assert not (workspace / 'output/joined.csv').exists()


@pytest.mark.parametrize('change', [False, True])
def test_sqlite_export_stages_result_and_protects_destination_version(files, monkeypatch, change):
    workspace, _, runtime, bridge = files
    target = workspace / 'output/suppliers.csv'
    args, metadata = prepared(runtime, 'export_query_to_file', {'db': 'client',
        'sql': 'SELECT id,name FROM suppliers', 'path': 'suppliers.csv'})
    if change:
        target.write_text('user-owned\n')
        monkeypatch.setattr(bridge, '_invoke', lambda *a, **k: pytest.fail('stale export started query'))
    result = runtime.call('legacy.export_query_to_file', args, **metadata)
    if change:
        assert result.error.code == 'file_version_conflict'
        assert target.read_text() == 'user-owned\n'
    else:
        assert result.ok, result.to_dict()
        assert target.read_text() == 'id,name\n1,Supplier A\n'
        assert result.data['publication']['path'] == 'output/suppliers.csv'


@pytest.mark.parametrize('mutation', ['missing', 'extra', 'duplicate', 'bad_digest', 'unrelated', 'ops_file'])
def test_model_supplied_file_manifest_cannot_change_the_action_scope(files, mutation):
    workspace, _, runtime, _ = files
    target = workspace / 'input/values.csv'
    target.write_text('amount\n10\n')
    args, metadata = prepared(runtime, 'file_write', editing())
    args = deepcopy(args)
    if mutation == 'missing':
        args['expected_files'] = []
    elif mutation == 'extra':
        args['expected_files'][0]['approved'] = True
    elif mutation == 'duplicate':
        args['expected_files'] *= 2
    elif mutation == 'bad_digest':
        args['expected_files'][0]['sha256'] = 'z' * 64
    elif mutation == 'unrelated':
        args['expected_files'][0]['path'] = 'output/unrelated.csv'
    else:
        args['ops_file'] = 'mutable.json'
    result = runtime.call('legacy.file_write', args, **metadata)
    assert not result.ok and result.error.code == 'invalid_arguments'
    assert target.read_text() == 'amount\n10\n'


def test_symlink_swap_after_consent_cannot_redirect_publication(files, tmp_path):
    workspace, _, runtime, _ = files
    target = workspace / 'input/values.csv'
    target.write_text('amount\n10\n')
    args, metadata = prepared(runtime, 'file_write', editing())
    outside = tmp_path / 'outside.csv'
    outside.write_text('amount\n999\n')
    target.unlink()
    target.symlink_to(outside)
    result = runtime.call('legacy.file_write', args, **metadata)
    assert not result.ok
    assert target.is_symlink() and outside.read_text() == 'amount\n999\n'


def test_raw_retry_after_lost_response_uses_durable_receipt_without_reopening_files(files, monkeypatch):
    workspace, state, runtime, bridge = files
    target = workspace / 'input/values.csv'
    target.write_text('supplier,amount\nA,10\nB,100\n')
    args = editing()
    caller = ActionContext('user', 'stable-request')
    metadata = {'action_context': caller, 'idempotency_key': 'raw-retry'}
    identifier = runtime.authorize_action('legacy.file_write', args, approved_by='operator', **metadata)
    first = runtime.call('legacy.file_write', args, **metadata)
    assert first.ok, first.to_dict()
    changed = 'supplier,amount\nB,100\nA,999\n'
    target.write_text(changed)
    # A fresh Runtime/SQLite connection cannot rely on a transport or process cache.
    recovered = Runtime(runtime.registry, state / 'runtime.sqlite', grants=runtime.grants,
                        authorization=AuthorizationPolicy())
    def forbidden(*args, **kwargs):
        pytest.fail('A completed delivery must not reopen or execute its file operation')
    monkeypatch.setattr(bridge, '_prepare_action', forbidden)
    monkeypatch.setattr(bridge, '_invoke', forbidden)
    try:
        assert recovered.authorization_request('legacy.file_write', args, **metadata) is None
        assert recovered.authorize_action('legacy.file_write', args, approved_by='operator', **metadata) == identifier
        replay = recovered.call('legacy.file_write', args, **metadata)
        assert replay.ok and replay.replayed and replay.call_id == first.call_id
        assert recovered.call('legacy.file_write', {**args, 'output': 'other.csv'}, **metadata).error.code == 'idempotency_conflict'
        foreign = {**metadata, 'action_context': ActionContext('another-user', 'stable-request')}
        assert recovered.call('legacy.file_write', args, **foreign).error.code == 'authorization_scope_mismatch'
        assert target.read_text() == changed
    finally:
        recovered.store.close()


def test_mcp_raw_ops_file_retry_after_success_is_shared_by_named_and_gateway_tools(files, monkeypatch):
    pytest.importorskip('mcp')
    from harness.transports.mcp import make_server
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import ElicitResult
    workspace, _, runtime, bridge = files
    target, operations = workspace / 'input/values.csv', workspace / 'input/operations.json'
    target.write_text('supplier,amount\nA,10\nB,100\n')
    operations.write_text(editing()['ops_json'])
    arguments = {'path': 'values.csv', 'overwrite': True, 'ops_file': 'input/operations.json'}
    prompts = []
    async def approve(context, params):
        prompts.append(params)
        return ElicitResult(action='accept', content={})
    def payload(result):
        return result.structuredContent or json.loads(result.content[0].text)
    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=approve) as client:
            first = payload(await client.call_tool('file_write', {**arguments,
                'runtime_context': {'idempotency_key': 'frozen-ops'}}))
            assert first['ok'], first
            changed = 'supplier,amount\nB,100\nA,999\n'
            target.write_text(changed)
            operations.unlink()
            def forbidden(*args, **kwargs):
                pytest.fail('Receipt replay must not prepare or perform any file operation')
            monkeypatch.setattr(bridge, '_prepare_action', forbidden)
            monkeypatch.setattr(bridge, '_invoke', forbidden)
            repeated = payload(await client.call_tool('harness_execute', {'name': 'legacy.file_write',
                'arguments': arguments, 'idempotency_key': 'frozen-ops'}))
            assert repeated['ok'] and repeated['replayed'] and repeated['call_id'] == first['call_id']
            assert target.read_text() == changed and len(prompts) == 1
    asyncio.run(scenario())
