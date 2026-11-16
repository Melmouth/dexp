"""Business native-write isolation is enforced outside advisory hook messages."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tomllib
from types import SimpleNamespace

import pytest

from harness.clients import ExportConflict, export_profiles
from harness.clients import security
from harness.clients.hooks import handle_event


@pytest.mark.parametrize('status,stdout,stderr,valid', [
    (1, '', 'requirements forbid danger-full-access', True),
    (0, '', 'requirements forbid danger-full-access', False),
    (1, 'UNRESTRICTED_PROBE_STARTED', 'requirements forbid danger-full-access', False),
    (1, '', 'Unknown CLI argument', False),
])
def test_managed_native_probe_requires_specific_refusal_before_command(tmp_path, monkeypatch,
                                                                      status, stdout, stderr, valid):
    (tmp_path / 'AGENTS.md').write_text('Managed sandbox fixture')
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    policy = tmp_path / 'requirements.toml'
    policy.write_bytes(Path(security.__file__).with_name('business-requirements.toml').read_bytes())
    original = Path.lstat
    monkeypatch.setattr(Path, 'lstat', lambda path: SimpleNamespace(st_uid=0, st_mode=0o100444)
                        if path == policy else original(path))
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[-1] == '--help':
            return SimpleNamespace(returncode=0, stdout='--permission-profile', stderr='')
        return SimpleNamespace(returncode=status, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(security.subprocess, 'run', run)
    if valid:
        result = security.probe_managed_read_only(tmp_path, requirements_path=policy)
        assert result['full_access_override'] == 'refused' and result['model_turns_submitted'] == 0
    else:
        with pytest.raises(security.NativeBoundaryError):
            security.probe_managed_read_only(tmp_path, requirements_path=policy)
    assert '--include-managed-config' in calls[1]
    assert ':danger-full-access' in calls[1]


def test_managed_native_probe_rejects_modified_or_missing_admin_file(tmp_path, monkeypatch):
    policy = tmp_path / 'requirements.toml'
    monkeypatch.setattr(security.subprocess, 'run', lambda *a, **k: pytest.fail('Invalid admin file started process'))
    with pytest.raises(security.NativeBoundaryError, match='unavailable'):
        security.probe_managed_read_only(tmp_path, requirements_path=policy)
    policy.write_text('allowed_sandbox_modes=["danger-full-access"]\n')
    with pytest.raises(security.NativeBoundaryError, match='reviewed root-owned'):
        security.probe_managed_read_only(tmp_path, requirements_path=policy)


def test_business_profile_restricts_native_clients_and_preserves_toml_tables(tmp_path):
    (tmp_path / '.codex').mkdir()
    (tmp_path / '.codex/config.toml').write_text('model="existing-model"\n[features]\nexample=false\n')
    export_profiles(tmp_path)
    config = tomllib.loads((tmp_path / '.codex/config.toml').read_text())
    assert config['sandbox_mode'] == 'read-only'
    assert config['approval_policy'] == security.business_approval_policy()
    assert config['approvals_reviewer'] == 'user'
    assert config['features'] == {'example': False} and config['model'] == 'existing-model'
    settings = json.loads((tmp_path / '.claude/settings.json').read_text())
    assert set(security.CLAUDE_NATIVE_DENY) <= set(settings['permissions']['deny'])
    assert settings['permissions']['disableBypassPermissionsMode'] == 'disable'
    assert export_profiles(tmp_path)['changed'] == []
    for name in ('AGENTS.md', 'CLAUDE.md'):
        assert security.BUSINESS_BOUNDARY in (tmp_path / name).read_text()


def test_engineering_is_explicit_and_retains_user_owned_native_denials(tmp_path):
    (tmp_path / '.claude').mkdir()
    (tmp_path / '.claude/settings.json').write_text(json.dumps({'permissions': {'deny': ['Bash', 'WebFetch']}}))
    export_profiles(tmp_path)
    report = export_profiles(tmp_path, profile_mode='engineering')
    assert report['profile_mode'] == 'engineering'
    config = tomllib.loads((tmp_path / '.codex/config.toml').read_text())
    assert config['sandbox_mode'] == 'workspace-write' and config['approval_policy'] == 'on-request'
    settings = json.loads((tmp_path / '.claude/settings.json').read_text())
    assert settings['permissions']['deny'] == ['Bash', 'WebFetch']
    assert security.ENGINEERING_BOUNDARY in (tmp_path / 'AGENTS.md').read_text()


@pytest.mark.parametrize('unowned', ['sandbox_mode="danger-full-access"', 'approval_policy="on-request"',
                                   'approval_policy="never"', 'approvals_reviewer="auto_review"',
                                   'default_permissions=":danger-full-access"', '[permissions.custom]\nfilesystem={}'])
def test_conflicting_native_overrides_prevent_export_without_rewriting_user_files(tmp_path, unowned):
    directory = tmp_path / '.codex'
    directory.mkdir()
    path = directory / 'config.toml'
    path.write_text(unowned)
    with pytest.raises(ExportConflict):
        export_profiles(tmp_path)
    assert path.read_text() == unowned
    assert not (tmp_path / 'AGENTS.md').exists()


@pytest.mark.parametrize('category', ['sandbox_approval', 'rules', 'mcp_elicitations',
                                     'request_permissions', 'skill_approval'])
def test_integer_permissions_cannot_masquerade_as_compatible_user_booleans(tmp_path, category):
    directory = tmp_path / '.codex'
    directory.mkdir()
    path = directory / 'config.toml'
    original = 'approval_policy = ' + security.codex_permission_value(security.business_approval_policy())
    old = category + ' = ' + ('true' if category == 'mcp_elicitations' else 'false')
    original = original.replace(old, category + ' = ' + ('1' if category == 'mcp_elicitations' else '0'))
    path.write_text(original)
    with pytest.raises(ExportConflict, match='native permissions conflict'):
        export_profiles(tmp_path)
    assert path.read_text() == original and not (tmp_path / 'AGENTS.md').exists()


def test_edited_owned_native_permissions_are_not_silently_repaired(tmp_path):
    export_profiles(tmp_path)
    path = tmp_path / '.codex/config.toml'
    content = path.read_text().replace('read-only', 'danger-full-access')
    path.write_text(content)
    with pytest.raises(ExportConflict, match='native permissions'):
        export_profiles(tmp_path)
    assert path.read_text() == content


def test_previous_owned_never_profile_upgrades_without_seizing_user_configuration(tmp_path, monkeypatch):
    from harness.clients import export as exporter
    original = exporter.codex_permissions
    (tmp_path / '.codex').mkdir()
    config = tmp_path / '.codex/config.toml'
    config.write_text('model="user-model"\n[features]\nexample=false\n')
    monkeypatch.setattr(exporter, 'codex_permissions', lambda mode: {
        'sandbox_mode': 'read-only', 'approval_policy': 'never'})
    export_profiles(tmp_path)
    monkeypatch.setattr(exporter, 'codex_permissions', original)
    export_profiles(tmp_path)
    values = tomllib.loads(config.read_text())
    assert values['approval_policy']['granular'] == {
        'sandbox_approval': False, 'rules': False, 'mcp_elicitations': True,
        'request_permissions': False, 'skill_approval': False}
    assert values['approvals_reviewer'] == 'user' and values['sandbox_mode'] == 'read-only'
    assert values['model'] == 'user-model' and values['features'] == {'example': False}
    assert export_profiles(tmp_path)['changed'] == []


@pytest.mark.parametrize('category', ['sandbox_approval', 'rules', 'mcp_elicitations',
                                     'request_permissions', 'skill_approval'])
@pytest.mark.parametrize('change', ['invert', 'missing', 'integer'])
def test_business_granular_policy_requires_every_exact_boolean(category, change):
    policy = security.business_approval_policy()
    if change == 'invert':
        policy['granular'][category] = not policy['granular'][category]
    elif change == 'missing':
        del policy['granular'][category]
    else:
        policy['granular'][category] = int(policy['granular'][category])
    with pytest.raises(security.NativeBoundaryError):
        security.verify_effective_business_policy({'approvalPolicy': policy, 'approvalsReviewer': 'user',
            'sandbox': {'type': 'readOnly', 'networkAccess': False}})
    with pytest.raises(security.NativeBoundaryError):
        security.verify_managed_business_requirements({'requirements': {
            'allowedSandboxModes': ['read-only'], 'allowedApprovalPolicies': [policy],
            'allowedApprovalsReviewers': ['user']}})


def test_admin_asset_allows_only_mcp_confirmation_reviewed_by_the_user():
    values = tomllib.loads(Path(security.__file__).with_name('business-requirements.toml').read_text())
    assert values == {'allowed_sandbox_modes': ['read-only'],
        'allowed_approval_policies': [security.codex_permissions('business')['approval_policy']],
        'allowed_approvals_reviewers': ['user']}


@pytest.mark.parametrize('outcome', ['constrained', 'refused', 'unrestricted', 'unrelated_failure'])
def test_business_override_proof_validates_clamped_policies_and_specific_errors(tmp_path, outcome):
    calls = []
    def call(method, params, *, allow_error):
        assert method == 'thread/start' and params['ephemeral'] is True and allow_error
        override = {key: value for key, value in params.items() if key not in {'cwd', 'ephemeral'}}
        calls.append(override)
        if outcome in {'refused', 'unrelated_failure'}:
            message = ('requirements forbid ' + next(iter(override.values()))
                       if outcome == 'refused' else 'unrelated internal failure')
            return {'_rpc_error': {'code': -32600, 'message': message}}
        return {'approvalPolicy': security.business_approval_policy(), 'approvalsReviewer': 'user',
                'sandbox': {'type': 'readOnly' if outcome == 'constrained' else 'dangerFullAccess'}}
    if outcome in {'unrestricted', 'unrelated_failure'}:
        with pytest.raises(security.NativeBoundaryError):
            security.probe_business_thread_overrides(call, tmp_path)
        assert len(calls) == 1
    else:
        report = security.probe_business_thread_overrides(call, tmp_path)
        assert all(item['outcome'] == outcome for item in report)
        assert calls == [{'sandbox': 'danger-full-access'}, {'sandbox': 'workspace-write'},
            {'approvalPolicy': 'on-request'}, {'approvalPolicy': 'never'}, {'approvalsReviewer': 'auto_review'}]


def test_effective_thread_policy_is_checked_not_assumed_from_the_profile():
    valid = {'approvalPolicy': security.business_approval_policy(), 'approvalsReviewer': 'user',
             'sandbox': {'type': 'readOnly', 'networkAccess': False},
             'activePermissionProfile': {'id': ':read-only'}}
    assert security.verify_effective_business_policy(valid)['sandbox'] == 'read-only'
    for changes in ({'approvalPolicy': 'on-request'}, {'approvalPolicy': 'never'},
                    {'approvalsReviewer': 'auto_review'}, {'approvalsReviewer': None},
                    {'sandbox': {'type': 'dangerFullAccess'}},
                    {'sandbox': {'type': 'workspaceWrite'}},
                    {'sandbox': {'type': 'readOnly', 'networkAccess': True}},
                    {'sandbox': {'type': 'readOnly', 'writableRoots': ['/tmp']}},
                    {'activePermissionProfile': {'id': 'custom-writer'}}):
        with pytest.raises(security.NativeBoundaryError):
            security.verify_effective_business_policy({**deepcopy(valid), **changes})


def fake_probe(monkeypatch, tmp_path, *, help_text='--permission-profile', outcome='denied'):
    workspace = tmp_path / 'workspace'
    home = tmp_path / 'home'
    workspace.mkdir()
    home.mkdir()
    (workspace / 'AGENTS.md').write_text('known workspace fixture')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    calls = []

    def run(arguments, **kwargs):
        calls.append(arguments)
        if arguments[-1] == '--help':
            return subprocess.CompletedProcess(arguments, 0, help_text, '')
        assert '--' in arguments and 'sandbox' in arguments
        if outcome == 'namespace_failure':
            return subprocess.CompletedProcess(arguments, 1, '', 'bwrap: unavailable namespace PRIVATE_CREDENTIAL')
        if outcome == 'timeout':
            raise subprocess.TimeoutExpired(arguments, 30)
        if outcome == 'bad_json':
            return subprocess.CompletedProcess(arguments, 0, 'not json PRIVATE_CREDENTIAL', '')
        report = {'readable': outcome != 'unreadable', 'denied': [
            'network_connection', 'python_home_create', 'python_overwrite', 'python_workspace_create', 'shell_redirection']}
        if outcome == 'write_succeeded':
            Path(arguments[-2]).write_text('unexpected native write')
        return subprocess.CompletedProcess(arguments, 0, json.dumps(report), '')

    monkeypatch.setattr(security.subprocess, 'run', run)
    return workspace, home, calls


def test_native_probe_requires_read_and_all_denials_without_any_model_or_unrestricted_retry(tmp_path, monkeypatch):
    workspace, home, calls = fake_probe(monkeypatch, tmp_path)
    report = security.probe_native_read_only(workspace)
    assert report['status'] == 'verified' and report['model_turns_submitted'] == 0
    assert len(calls) == 2 and calls[1][:4] == ['codex', 'sandbox', '--permission-profile', ':read-only']
    assert all('--dangerously-bypass-approvals-and-sandbox' not in call for call in calls)
    assert list(workspace.iterdir()) == [workspace / 'AGENTS.md'] and not list(home.iterdir())


@pytest.mark.parametrize('outcome', ['denied', 'unreadable', 'write_succeeded', 'namespace_failure'])
def test_managed_full_access_clamp_requires_real_native_denial_proof(tmp_path, monkeypatch, outcome):
    workspace, home, calls = fake_probe(monkeypatch, tmp_path, outcome=outcome)
    policy = tmp_path / 'requirements.toml'
    policy.write_bytes(Path(security.__file__).with_name('business-requirements.toml').read_bytes())
    original = Path.lstat
    monkeypatch.setattr(Path, 'lstat', lambda path: SimpleNamespace(st_uid=0, st_mode=0o100444)
                        if path == policy else original(path))
    if outcome == 'denied':
        report = security.probe_managed_read_only(workspace, requirements_path=policy)
        assert report['full_access_override'] == 'constrained' and report['readable'] is True
        assert len(report['denied']) == 5 and report['model_turns_submitted'] == 0
    else:
        with pytest.raises(security.NativeBoundaryError):
            security.probe_managed_read_only(workspace, requirements_path=policy)
    assert calls[1][:5] == ['codex', 'sandbox', '--include-managed-config',
                            '--permission-profile', ':danger-full-access']
    assert len(calls) == 2
    assert list(workspace.iterdir()) == [workspace / 'AGENTS.md'] and not list(home.iterdir())


@pytest.mark.parametrize('outcome', ['namespace_failure', 'timeout', 'bad_json', 'unreadable', 'write_succeeded'])
def test_failed_native_proof_never_falls_back_and_cleans_only_its_own_markers(tmp_path, monkeypatch, outcome):
    workspace, home, calls = fake_probe(monkeypatch, tmp_path, outcome=outcome)
    with pytest.raises(security.NativeBoundaryError) as error:
        security.probe_native_read_only(workspace)
    assert 'PRIVATE_CREDENTIAL' not in str(error.value)
    assert len(calls) == 2
    assert list(workspace.iterdir()) == [workspace / 'AGENTS.md'] and not list(home.iterdir())


def test_unknown_sandbox_cli_fails_before_launching_a_command(tmp_path, monkeypatch):
    workspace, _, calls = fake_probe(monkeypatch, tmp_path, help_text='unknown interface')
    with pytest.raises(security.NativeBoundaryError, match='not been qualified'):
        security.probe_native_read_only(workspace)
    assert len(calls) == 1


def test_desktop_seccomp_preserves_default_deny_and_only_adds_documented_namespace_rules():
    directory = Path(security.__file__).parent
    payload = (directory / 'desktop-seccomp.json').read_bytes()
    provenance = json.loads((directory / 'desktop-seccomp-source.json').read_text())
    profile = json.loads(payload)
    assert hashlib.sha256(payload).hexdigest() == provenance['local_sha256']
    assert profile['defaultAction'] == 'SCMP_ACT_ERRNO'
    additions = provenance['additions']
    assert profile['syscalls'][-len(additions):] == additions
    assert set(name for rule in additions for name in rule['names']) == {
        'mount', 'umount2', 'pivot_root', 'unshare', 'clone'}
    assert all(rule['action'] == 'SCMP_ACT_ALLOW' for rule in additions)
    clones = [rule for rule in additions if rule['names'] == ['clone']]
    assert all(rule['args'][0]['value'] == rule['args'][0]['valueTwo'] == 0x10000000 for rule in clones)
    assert 'Apache License' in (directory / 'desktop-seccomp-LICENSE.md').read_text()


def test_external_hook_journal_allows_read_only_workspace_without_changing_native_permissions(tmp_path, monkeypatch):
    workspace = tmp_path / 'client'
    workspace.mkdir()
    state = tmp_path / 'private-state'
    monkeypatch.setenv('HARNESS_CLIENT_STATE_DIR', str(state))
    handle_event(workspace, 'codex', 'SessionStart', {'session_id': 'fixture'})
    journal = state / hashlib.sha256(str(workspace).encode()).hexdigest() / 'hooks.sqlite3'
    with sqlite3.connect(journal) as database:
        assert database.execute('SELECT COUNT(*) FROM events').fetchone()[0] == 1
    assert not (workspace / '.harness').exists()
    assert state.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize('kind', ['relative', 'workspace', 'symlink', 'public'])
def test_external_hook_journal_rejects_unsafe_locations(tmp_path, monkeypatch, kind):
    workspace = tmp_path / 'client'
    workspace.mkdir()
    state = tmp_path / 'state'
    if kind == 'relative':
        value = 'relative-state'
    elif kind == 'workspace':
        value = str(workspace / 'state')
    elif kind == 'symlink':
        state.symlink_to(workspace, target_is_directory=True)
        value = str(state)
    else:
        state.mkdir(mode=0o755)
        value = str(state)
    monkeypatch.setenv('HARNESS_CLIENT_STATE_DIR', value)
    with pytest.raises(ValueError):
        handle_event(workspace, 'codex', 'SessionStart', {'session_id': 'fixture'})
