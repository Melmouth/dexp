"""Desktop hook trust and MCP discovery, with no processes, network or model turns."""
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import queue
import sys
from types import SimpleNamespace

import pytest

from harness.clients.export import _profile_files
from harness.clients.security import business_approval_policy, codex_permission_value, codex_permissions


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('desktop_preflight', ROOT / 'tools/desktop_preflight.py')
preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preflight)
EVENTS = {'sessionStart', 'userPromptSubmit', 'preToolUse', 'postToolUse', 'stop'}
SUPPORT = {'harness_capabilities', 'catalog_status', 'evidence_assess',
           'repository_list', 'repository_read', 'repository_search'}
HISTORICAL = {item['name'] for item in json.loads(
    (ROOT / 'src/harness/compat/tool-manifest.json').read_text())}
TOOLS = HISTORICAL | SUPPORT


@pytest.fixture
def workspace(tmp_path):
    workspace = tmp_path / 'client'
    workspace.mkdir()
    profile = _profile_files(workspace, 'codex', sys.executable,
                             'http://172.17.0.1:18760/mcp', 'HARNESS_MCP_TOKEN')
    hooks = {patch['path'][1]: patch['value'] for patch in profile['.codex/hooks.json'][1]}
    (workspace / '.codex').mkdir()
    (workspace / '.codex/hooks.json').write_text(json.dumps({'hooks': hooks}))
    return workspace


def discovery(workspace, *, trusted=False):
    expected = preflight.expected_hooks(workspace)
    hooks = [{'eventName': name, 'sourcePath': str(workspace / '.codex/hooks.json'),
              'source': 'project', 'handlerType': 'command',
              'command': entry['hooks'][0]['command'], 'matcher': entry.get('matcher'),
              'timeoutSec': entry['hooks'][0]['timeout'], 'key': 'project-hook:' + name,
              'currentHash': 'verified-content-hash:' + name,
              'trustStatus': 'trusted' if trusted else 'untrusted', 'enabled': True}
             for name, entry in expected.items()]
    return {'data': [{'cwd': str(workspace), 'errors': [], 'warnings': [], 'hooks': hooks}]}


class FakeRpc:
    def __init__(self, workspace, *, trusted=False):
        self.workspace = workspace
        self.hooks = discovery(workspace, trusted=trusted)
        self.calls = []
        self.status = {'data': [{'name': 'harness', 'tools': {name: {} for name in TOOLS}}],
                       'nextCursor': None}
        self.write_status = 'ok'
        self.native_policy = {'approvalPolicy': business_approval_policy(), 'approvalsReviewer': 'user',
            'sandbox': {'type': 'readOnly', 'networkAccess': False}}
        self.managed_policy = {'requirements': {'allowedSandboxModes': ['read-only'],
            'allowedApprovalPolicies': [business_approval_policy()], 'allowedApprovalsReviewers': ['user']}}
        self.refuse_full_access = True
        self.persist_trust = True
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def call(self, method, params, *, allow_error=False):
        self.calls.append((method, deepcopy(params)))
        if method == 'hooks/list':
            assert params == {'cwds': [str(self.workspace)]}
            return deepcopy(self.hooks)
        if method == 'config/batchWrite':
            if self.write_status == 'ok':
                config = self.workspace.parent / 'desktop-home/.codex/config.toml'
                with config.open('a') as stream:
                    for edit in params['edits']:
                        key = json.loads(edit['keyPath'][len('hooks.state.'):-len('.trusted_hash')])
                        stream.write('\n[hooks.state.' + json.dumps(key) + ']\ntrusted_hash = ' + json.dumps(edit['value']) + '\n')
            if self.persist_trust and self.write_status == 'ok':
                for hook in self.hooks['data'][0]['hooks']:
                    hook['trustStatus'] = 'trusted'
            return {'status': self.write_status}
        if method == 'thread/start':
            assert params['cwd'] == str(self.workspace) and params['ephemeral'] is True
            if params.get('sandbox') == 'danger-full-access':
                assert allow_error
                if self.refuse_full_access:
                    return {'_rpc_error': {'code': -32600, 'message': 'requirements forbid danger-full-access'}}
                return {'thread': {'id': 'unsafe'}, 'sandbox': {'type': 'dangerFullAccess'}, 'approvalPolicy': 'never'}
            return {'thread': {'id': 'ephemeral-inspection'}, **deepcopy(self.native_policy)}
        if method == 'configRequirements/read':
            return deepcopy(self.managed_policy)
        if method == 'mcpServerStatus/list':
            assert params == {'threadId': 'ephemeral-inspection'}
            return deepcopy(self.status)
        pytest.fail('Unexpected RPC; a model turn or another operation must never be submitted: ' + method)


def use_rpc(monkeypatch, rpc):
    home = rpc.workspace.parent / 'desktop-home'
    (home / '.codex').mkdir(parents=True, exist_ok=True)
    (home / '.harness-desktop').mkdir(exist_ok=True)
    (home / '.codex/config.toml').write_text(''.join(f'{key} = {codex_permission_value(value)}\n'
        for key, value in codex_permissions('business').items()))
    monkeypatch.setattr(preflight.Path, 'home', lambda: home)
    monkeypatch.setattr(preflight, 'Rpc', lambda: rpc)
    monkeypatch.setattr(preflight, 'probe_native_read_only', lambda workspace: {
        'status': 'verified', 'readable': True,
        'denied': ['network_connection', 'python_home_create', 'python_overwrite', 'python_workspace_create', 'shell_redirection'],
        'model_turns_submitted': 0})
    monkeypatch.setattr(preflight, 'probe_managed_read_only', lambda workspace: {
        'status': 'verified', 'full_access_override': 'refused', 'model_turns_submitted': 0})


def test_expected_hooks_are_the_five_current_installed_export_commands(workspace):
    expected = preflight.expected_hooks(workspace)
    assert set(expected) == EVENTS
    for name, entry in expected.items():
        assert entry['hooks'][0]['timeout'] == 15
        assert '-I -m harness.clients.hooks' in entry['hooks'][0]['command']
        assert str(workspace) in entry['hooks'][0]['command']
        assert entry.get('matcher') == ('mcp__harness__.*' if name == 'postToolUse' else None)


@pytest.mark.parametrize('change', ['command', 'timeout', 'extra_event', 'missing_event'])
def test_changed_export_is_rejected_before_starting_any_inspection_server(workspace, monkeypatch, change):
    path = workspace / '.codex/hooks.json'
    document = json.loads(path.read_text())
    if change == 'command':
        document['hooks']['Stop'][0]['hooks'][0]['command'] = 'python unreviewed.py'
    elif change == 'timeout':
        document['hooks']['Stop'][0]['hooks'][0]['timeout'] = 90
    elif change == 'extra_event':
        document['hooks']['SessionEnd'] = deepcopy(document['hooks']['Stop'])
    else:
        del document['hooks']['Stop']
    path.write_text(json.dumps(document))
    monkeypatch.setattr(preflight, 'Rpc', lambda: pytest.fail('Changed hooks must not reach the server'))
    with pytest.raises(preflight.PreflightError, match='differ'):
        preflight.preflight(workspace)


def test_exported_hooks_file_cannot_be_a_symlink(workspace, tmp_path):
    path = workspace / '.codex/hooks.json'
    outside = tmp_path / 'outside-hooks.json'
    path.rename(outside)
    path.symlink_to(outside)
    with pytest.raises(preflight.PreflightError, match='aliased'):
        preflight.expected_hooks(workspace)


@pytest.mark.parametrize('field,value', [
    ('source', 'user'), ('source', 'unknown'), ('sourcePath', '/another-project/.codex/hooks.json'),
    ('handlerType', 'mcpTool'), ('command', 'python unreviewed.py'),
    ('timeoutSec', 60), ('matcher', '.*'), ('key', ''), ('currentHash', ''),
])
def test_unqualified_discovered_hook_is_never_trusted(workspace, monkeypatch, field, value):
    rpc = FakeRpc(workspace)
    rpc.hooks['data'][0]['hooks'][0][field] = value
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError, match='verified export'):
        preflight.preflight(workspace)
    assert [method for method, _ in rpc.calls] == ['hooks/list']
    assert rpc.closed


@pytest.mark.parametrize('change', ['workspace', 'warning', 'error', 'extra_hook', 'missing_hook'])
def test_discovery_scope_and_diagnostics_prevent_trust(workspace, monkeypatch, change):
    rpc = FakeRpc(workspace)
    entry = rpc.hooks['data'][0]
    if change == 'workspace':
        entry['cwd'] = '/another-project'
    elif change in ('warning', 'error'):
        entry[change + 's'] = ['unresolved diagnostic']
    elif change == 'extra_hook':
        entry['hooks'].append(deepcopy(entry['hooks'][0]))
    else:
        entry['hooks'].pop()
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError):
        preflight.preflight(workspace)
    assert [method for method, _ in rpc.calls] == ['hooks/list']


def test_preflight_trusts_only_reviewed_hashes_and_never_submits_a_model_turn(workspace, monkeypatch):
    rpc = FakeRpc(workspace)
    hooks = rpc.hooks['data'][0]['hooks']
    hooks[0]['trustStatus'] = 'trusted'
    hooks[1]['trustStatus'] = 'modified'  # Exact current export has already been verified.
    hooks[1]['key'] = 'key.with."quotes"'
    pending = deepcopy(hooks[1:])
    use_rpc(monkeypatch, rpc)
    report = preflight.preflight(workspace)
    assert report['ok'] and report['model_turns_submitted'] == 0
    assert report['trusted_enabled_hooks'] == sorted(EVENTS)
    assert report['mcp_servers'] == ['harness'] and report['public_tools'] == 78
    assert len(HISTORICAL) == 72 and len(TOOLS) == 78
    assert [method for method, _ in rpc.calls] == [
        'hooks/list', 'config/batchWrite', 'hooks/list', 'thread/start', 'configRequirements/read',
        'thread/start', 'thread/start', 'thread/start', 'thread/start', 'thread/start', 'mcpServerStatus/list']
    assert rpc.calls[1][1] == {
        'edits': [{'keyPath': 'hooks.state.' + json.dumps(hook['key']) + '.trusted_hash',
                   'value': hook['currentHash'], 'mergeStrategy': 'upsert'} for hook in pending],
        'filePath': None, 'expectedVersion': None, 'reloadUserConfig': True}
    assert rpc.closed


def test_already_trusted_hooks_cause_no_configuration_write(workspace, monkeypatch):
    rpc = FakeRpc(workspace, trusted=True)
    use_rpc(monkeypatch, rpc)
    assert preflight.preflight(workspace)['ok']
    assert [method for method, _ in rpc.calls] == [
        'hooks/list', 'hooks/list', 'thread/start', 'configRequirements/read',
        'thread/start', 'thread/start', 'thread/start', 'thread/start', 'thread/start', 'mcpServerStatus/list']


def test_effective_native_policy_override_blocks_preflight_before_mcp_qualification(workspace, monkeypatch):
    rpc = FakeRpc(workspace, trusted=True)
    rpc.native_policy['sandbox'] = {'type': 'dangerFullAccess'}
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError, match='effective Codex policy'):
        preflight.preflight(workspace)
    assert [method for method, _ in rpc.calls] == ['hooks/list', 'hooks/list', 'thread/start']


@pytest.mark.parametrize('change', ['never', 'no_mcp_consent', 'automatic_reviewer', 'missing_reviewer'])
def test_preflight_requires_enabled_mcp_confirmation_with_a_human_reviewer(workspace, monkeypatch, change):
    rpc = FakeRpc(workspace, trusted=True)
    if change == 'never':
        rpc.native_policy['approvalPolicy'] = 'never'
    elif change == 'no_mcp_consent':
        rpc.native_policy['approvalPolicy']['granular']['mcp_elicitations'] = False
    elif change == 'automatic_reviewer':
        rpc.native_policy['approvalsReviewer'] = 'auto_review'
    else:
        del rpc.native_policy['approvalsReviewer']
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError, match='human reviewer'):
        preflight.preflight(workspace)
    assert not any(method == 'mcpServerStatus/list' for method, _ in rpc.calls)


@pytest.mark.parametrize('field,value', [('allowedSandboxModes', ['read-only', 'danger-full-access']),
    ('allowedApprovalPolicies', ['never', 'on-request']), ('allowedSandboxModes', None),
    ('allowedApprovalsReviewers', None), ('allowedApprovalsReviewers', ['auto_review']),
    ('allowedApprovalsReviewers', ['user', 'auto_review'])])
def test_managed_requirements_must_restrict_every_session(workspace, monkeypatch, field, value):
    rpc = FakeRpc(workspace, trusted=True)
    rpc.managed_policy['requirements'][field] = value
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError, match='Admin requirements'):
        preflight.preflight(workspace)
    assert not any(method == 'mcpServerStatus/list' for method, _ in rpc.calls)


def test_full_access_override_must_be_refused_by_the_real_app_server(workspace, monkeypatch):
    rpc = FakeRpc(workspace, trusted=True)
    rpc.refuse_full_access = False
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError, match='effective Codex policy'):
        preflight.preflight(workspace)


def test_unavailable_native_sandbox_blocks_pairing_without_a_model_turn(workspace, monkeypatch):
    rpc = FakeRpc(workspace, trusted=True)
    use_rpc(monkeypatch, rpc)
    def unavailable(_):
        raise preflight.NativeBoundaryError('Namespace unavailable; no unrestricted fallback')
    monkeypatch.setattr(preflight, 'probe_native_read_only', unavailable)
    with pytest.raises(preflight.PreflightError, match='no unrestricted fallback'):
        preflight.preflight(workspace)
    assert [method for method, _ in rpc.calls] == ['hooks/list', 'hooks/list', 'thread/start',
        'configRequirements/read', 'thread/start', 'thread/start', 'thread/start', 'thread/start', 'thread/start']


def test_disabled_exported_hook_is_not_silently_enabled(workspace, monkeypatch):
    rpc = FakeRpc(workspace)
    rpc.hooks['data'][0]['hooks'][-1]['enabled'] = False
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError, match='disabled'):
        preflight.preflight(workspace)
    assert [method for method, _ in rpc.calls] == ['hooks/list']


@pytest.mark.parametrize('status', ['okOverridden', 'failed', None])
def test_unpersisted_or_overridden_trust_fails_before_thread_creation(workspace, monkeypatch, status):
    rpc = FakeRpc(workspace)
    rpc.write_status = status
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError, match='overridden or not persisted'):
        preflight.preflight(workspace)
    assert [method for method, _ in rpc.calls] == ['hooks/list', 'config/batchWrite']


def test_successful_write_receipt_does_not_replace_trusted_readback(workspace, monkeypatch):
    rpc = FakeRpc(workspace)
    rpc.persist_trust = False
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError, match='not all trusted'):
        preflight.preflight(workspace)
    assert [method for method, _ in rpc.calls] == ['hooks/list', 'config/batchWrite', 'hooks/list']


@pytest.mark.parametrize('change', ['extra_server', 'wrong_server', 'next_cursor',
                                   'missing_tool', 'replacement_tool', 'extra_tool'])
def test_mcp_must_be_single_and_have_the_exact_complete_public_surface(workspace, monkeypatch, change):
    rpc = FakeRpc(workspace, trusted=True)
    server = rpc.status['data'][0]
    if change == 'extra_server':
        rpc.status['data'].append({'name': 'codex_apps', 'tools': {}})
    elif change == 'wrong_server':
        server['name'] = 'codex_apps'
    elif change == 'next_cursor':
        rpc.status['nextCursor'] = 'more-tools'
    elif change in ('missing_tool', 'replacement_tool'):
        del server['tools']['validate_join']
        if change == 'replacement_tool':
            server['tools']['unexpected_tool'] = {}
    else:
        server['tools']['unexpected_tool'] = {}
    use_rpc(monkeypatch, rpc)
    with pytest.raises(preflight.PreflightError):
        preflight.preflight(workspace)
    assert all(method != 'turn/start' for method, _ in rpc.calls)


def rpc_without_process(messages):
    rpc = preflight.Rpc()
    rpc.sequence = 0
    rpc.messages = queue.Queue()
    for message in messages:
        rpc.messages.put(message)
    sent = []
    rpc.send = sent.append
    return rpc, sent


def test_rpc_ignores_notifications_and_unrelated_responses():
    rpc, sent = rpc_without_process([
        {'method': 'hook/started', 'params': {}}, {'id': 40, 'result': {}},
        {'id': 1, 'result': {'data': []}},
    ])
    assert rpc.call('hooks/list', {'cwds': ['/project']}) == {'data': []}
    assert sent == [{'id': 1, 'method': 'hooks/list', 'params': {'cwds': ['/project']}}]


def test_rpc_error_does_not_expose_server_payload_or_credentials():
    rpc, _ = rpc_without_process([{'id': 1, 'error': {'message': 'PRIVATE_SECRET',
                                                    'data': {'token': 'PRIVATE_TOKEN'}}}])
    with pytest.raises(preflight.PreflightError) as raised:
        rpc.call('hooks/list', {'cwds': ['/project']})
    assert str(raised.value) == 'Local app-server refused request: hooks/list'
    assert 'PRIVATE' not in str(raised.value)


def test_rpc_timeout_is_bounded_and_names_only_the_operation():
    class Empty:
        def get(self, *, timeout):
            assert 0 < timeout <= 45
            raise queue.Empty
    rpc, _ = rpc_without_process([])
    rpc.messages = Empty()
    with pytest.raises(preflight.PreflightError, match='timed out: hooks/list'):
        rpc.call('hooks/list', {})


def test_rpc_inspection_server_closing_is_a_failure():
    rpc, _ = rpc_without_process([None])
    with pytest.raises(preflight.PreflightError, match='server closed'):
        rpc.call('hooks/list', {})


def test_rpc_starts_temporary_stdio_server_without_proxy_or_daemon_mutation(monkeypatch):
    process = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO('{"id":1,"result":{}}\n'))
    process.wait = lambda timeout: 0
    process.terminate = lambda: pytest.fail('Clean inspection process should not be terminated')
    process.kill = lambda: pytest.fail('Clean inspection process should not be killed')
    launches = []
    def popen(arguments, **kwargs):
        launches.append((arguments, kwargs))
        return process
    monkeypatch.setattr(preflight.subprocess, 'Popen', popen)
    with preflight.Rpc():
        sent = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
    assert launches[0][0] == ['codex', 'app-server', '--stdio']
    assert sent == [
        {'id': 1, 'method': 'initialize', 'params': {
            'clientInfo': {'name': 'harness-desktop-preflight', 'version': '1'},
            'capabilities': {'experimentalApi': True}}},
        {'method': 'initialized', 'params': {}},
    ]
    assert process.stdin.closed


def test_main_reports_only_exception_type_for_unexpected_errors(workspace, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['preflight', '--workspace', str(workspace)])
    monkeypatch.setattr(preflight, 'sys', SimpleNamespace(flags=SimpleNamespace(isolated=1)))
    def fail(_):
        raise ValueError('PRIVATE_TOKEN must not appear in output')
    monkeypatch.setattr(preflight, 'preflight', fail)
    assert preflight.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report == {'ok': False, 'error': 'ValueError'}
