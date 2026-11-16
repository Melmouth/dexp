"""A model cannot publish through the file facade without exact user consent."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path

import pytest

from harness.compat.artifacts import publish_text
from harness.compat.bridge import LegacyBridge
from harness.core import ActionContext, AuthorizationPolicy, Registry, Runtime
from harness.data.service import DataService


@pytest.fixture
def system(tmp_path):
    workspace = tmp_path / 'workspace'
    state = tmp_path / 'private'
    workspace.mkdir()
    service = DataService(state / 'catalog')
    bridge = LegacyBridge(workspace, state_path=state, data_service=service)
    registry = Registry()
    bridge.register(registry)
    runtime = Runtime(registry, state / 'runtime.db', grants=('legacy', 'legacy.write'),
                      authorization=AuthorizationPolicy())
    yield workspace, state, runtime
    runtime.store.close()


def test_publication_requires_exact_consent_and_replay_has_one_effect(system):
    workspace, _, runtime = system
    caller = ActionContext('client-user', 'explicit-export-request')
    arguments = {'path': 'report.md', 'content': '# Conclusions\n\nRésultat métier.'}
    denied = runtime.call('legacy.file_write', arguments, idempotency_key='export', action_context=caller)
    assert not denied.ok and denied.error.code == 'authorization_required'
    assert not (workspace / 'output').exists()
    runtime.authorize_action('legacy.file_write', arguments, idempotency_key='export',
                             action_context=caller, approved_by='native-user-dialog')
    saved = runtime.call('legacy.file_write', arguments, idempotency_key='export', action_context=caller)
    assert saved.ok, saved.error
    artifact = workspace / 'output/report.md'
    assert artifact.read_text() == arguments['content']
    before = artifact.stat().st_mtime_ns
    replay = runtime.call('legacy.file_write', arguments, idempotency_key='export', action_context=caller)
    assert replay.ok and replay.replayed and artifact.stat().st_mtime_ns == before
    changed = runtime.call('legacy.file_write', dict(arguments, content='Changed'),
                           idempotency_key='export-2', action_context=caller)
    assert not changed.ok and artifact.read_text() == arguments['content']


def test_permission_does_not_authorize_native_text_file_as_part_of_analysis(system):
    workspace, _, runtime = system
    args = {'path': 'analysis.md', 'content': 'Unsolicited output'}
    assert not runtime.call('legacy.file_write', args, idempotency_key='write').ok
    assert not (workspace / 'output/analysis.md').exists()
    for field in ('user_approved', 'approval', 'authorization_token'):
        result = runtime.call('legacy.file_write', {**args, field: True}, idempotency_key=field)
        assert not result.ok and result.error.code == 'invalid_arguments'


def test_replacement_requires_exact_fingerprint_and_never_truncates_on_failure(tmp_path):
    workspace, state = tmp_path / 'work', tmp_path / 'private'
    workspace.mkdir()
    first = publish_text(workspace, state, path='report.txt', content='Before')
    target = workspace / 'output/report.txt'
    for expected in (None, '0' * 64):
        with pytest.raises(ValueError):
            publish_text(workspace, state, path='report.txt', content='After', expected_sha256=expected)
        assert target.read_text() == 'Before'
    result = publish_text(workspace, state, path='report.txt', content='After', expected_sha256=first['sha256'])
    assert result['replaced'] and target.read_text() == 'After'
    assert result['sha256'] == hashlib.sha256(b'After').hexdigest()


@pytest.mark.parametrize('path', ['../outside.md', '.harness/report.md', 'output/.private.md',
                                 '/tmp/outside.md', 'report.py', 'report.sh', 'output', ''])
def test_invalid_publication_paths_cannot_escape_scope(tmp_path, path):
    with pytest.raises(ValueError):
        publish_text(tmp_path, tmp_path / '.private', path=path, content='x')
    assert not (tmp_path / 'outside.md').exists()


@pytest.mark.parametrize('kind', ['output_directory', 'subdirectory', 'file'])
def test_symlink_cannot_redirect_publication(tmp_path, kind):
    workspace, outside = tmp_path / 'work', tmp_path / 'outside'
    workspace.mkdir()
    outside.mkdir()
    target = outside / 'report.md'
    target.write_text('Preserve')
    if kind == 'output_directory':
        (workspace / 'output').symlink_to(outside, target_is_directory=True)
        relative = 'report.md'
    else:
        (workspace / 'output').mkdir()
        if kind == 'subdirectory':
            (workspace / 'output/sub').symlink_to(outside, target_is_directory=True)
            relative = 'sub/report.md'
        else:
            (workspace / 'output/report.md').symlink_to(target)
            relative = 'report.md'
    with pytest.raises((ValueError, OSError)):
        publish_text(workspace, tmp_path / 'private', path=relative, content='Changed',
                     expected_sha256=hashlib.sha256(b'Preserve').hexdigest())
    assert target.read_text() == 'Preserve'


def test_concurrent_publications_never_replace_each_other(tmp_path):
    def run(text):
        try:
            return publish_text(tmp_path, tmp_path / '.private', path='same.txt', content=text)
        except (ValueError, FileExistsError):
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run, ['first', 'second']))
    assert sum(value is not None for value in outcomes) == 1
    assert (tmp_path / 'output/same.txt').read_text() in ('first', 'second')
    assert not list((tmp_path / 'output').glob('.publish-*'))


def test_fifo_is_rejected_without_blocking(tmp_path):
    (tmp_path / 'output').mkdir()
    os.mkfifo(tmp_path / 'output/report.txt')
    with pytest.raises(ValueError):
        publish_text(tmp_path, tmp_path / '.private', path='report.txt', content='x', expected_sha256='0' * 64)


def test_real_operations_file_is_frozen_before_consent(system):
    import json
    workspace, _, runtime = system
    (workspace / 'input').mkdir()
    target = workspace / 'input/values.csv'
    target.write_text('amount\n10\n')
    operations = workspace / 'input/operations.json'
    approved = [{'op': 'set_cell', 'row': 0, 'column': 'amount', 'value': 20}]
    operations.write_text(json.dumps(approved))
    args = {'path': 'values.csv', 'ops_file': 'input/operations.json', 'overwrite': True}
    caller = ActionContext('client-user', 'explicit-table-edit')
    proposal = runtime.authorization_request('legacy.file_write', args, idempotency_key='edit', action_context=caller)
    assert 'ops_file' not in proposal.arguments
    assert json.loads(proposal.arguments['ops_json']) == approved
    assert Path(proposal.arguments['path']) == target
    operations.write_text(json.dumps([{'op': 'delete_column', 'name': 'amount'}]))
    runtime.authorize_action('legacy.file_write', proposal.arguments, idempotency_key='edit',
        action_context=caller, approved_by='native-dialog', expected_action_fingerprint=proposal.scope_hash)
    result = runtime.call('legacy.file_write', proposal.arguments, idempotency_key='edit', action_context=caller)
    assert result.ok, result.error
    assert '20' in target.read_text() and 'amount' in target.read_text()
    refused = runtime.call('legacy.file_write', args, idempotency_key='changed-file', action_context=caller)
    assert not refused.ok and target.read_text().startswith('amount')


def test_mcp_can_read_and_replace_existing_document_without_client_hash_code(system):
    import asyncio
    import json
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import ElicitResult
    from harness.plugins.repository import register
    from harness.transports.mcp import make_server
    workspace, _, runtime = system
    register(runtime.registry, workspace)
    runtime.grants |= {'read'}
    (workspace / 'output').mkdir()
    target = workspace / 'output/report.md'
    original = '# Résultats\r\n'.encode() + b'one\r\ntwo\r\n'
    target.write_bytes(original)
    prompts = []

    async def accept(context, params):
        prompts.append(params.message)
        return ElicitResult(action='accept', content={})

    def decoded(result):
        return result.structuredContent or json.loads(result.content[0].text)

    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=accept) as client:
            read = decoded(await client.call_tool('repository_read', {'path': 'output/report.md', 'lines': 1}))
            assert read['ok'] and read['data']['truncated']
            assert read['data']['bytes'] == len(original)
            assert read['data']['text'] == '# Résultats'
            request = {'path': 'report.md', 'content': '# Résultats actualisés\n',
                       'expected_sha256': read['data']['sha256'],
                       'runtime_context': {'idempotency_key': 'requested-document-update'}}
            updated = decoded(await client.call_tool('file_write', request))
            assert updated['ok'] and updated['data']['replaced'], updated
            replay = decoded(await client.call_tool('file_write', request))
            assert replay['ok'] and replay['replayed']
            assert target.read_text() == request['content']
    asyncio.run(scenario())
    assert len(prompts) == 1 and 'Résultats actualisés' in prompts[0]
