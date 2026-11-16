"""Desktop launcher boundaries; no Docker, PowerShell, network or models run."""
from copy import deepcopy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import stat
import subprocess
import time
import tomllib
from urllib.parse import parse_qs, urlsplit

import pytest


SPEC = importlib.util.spec_from_file_location('desktop_launcher',
    Path(__file__).resolve().parents[1] / 'tools/launch_codex_desktop.py')
desktop = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(desktop)
TOKEN = 'fixture-only-client-token-01234567890123456789'
IMAGE_ID = 'sha256:' + '1' * 64
CONTAINER_ID = '2' * 64


def test_standalone_launcher_policy_matches_the_installed_runtime_contract():
    from harness.clients.security import codex_permissions
    values = tomllib.loads(desktop.BUSINESS_NATIVE_TOML)
    assert values == codex_permissions('business')
    assert values['approval_policy'] == desktop.BUSINESS_APPROVAL_POLICY
    assert desktop.business_policy(values)


@pytest.mark.parametrize('change', ['never', 'automatic_reviewer', 'native_escalation', 'no_mcp_consent', 'integer'])
def test_launcher_rejects_broken_or_broadened_business_confirmation_policy(launcher, change):
    path = launcher.workspace / '.codex/config.toml'
    original = path.read_text()
    if change == 'never':
        text = original.replace('approval_policy = { granular = { sandbox_approval = false, rules = false, '
            'mcp_elicitations = true, request_permissions = false, skill_approval = false } }',
            'approval_policy = "never"')
    elif change == 'automatic_reviewer':
        text = original.replace('approvals_reviewer = "user"', 'approvals_reviewer = "auto_review"')
    elif change == 'native_escalation':
        text = original.replace('sandbox_approval = false', 'sandbox_approval = true')
    elif change == 'no_mcp_consent':
        text = original.replace('mcp_elicitations = true', 'mcp_elicitations = false')
    else:
        text = original.replace('mcp_elicitations = true', 'mcp_elicitations = 1')
    assert text != original
    path.write_text(text)
    with pytest.raises(desktop.LauncherError, match='confirmations MCP humaines'):
        launcher.validate_files()
    assert path.read_text() == text


def private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o600)
    return path


@pytest.fixture
def launcher(tmp_path):
    root = tmp_path / 'deployment'
    (root / 'client/.codex').mkdir(parents=True)
    (root / 'operator').mkdir(mode=0o700)
    (root / 'client/AGENTS.md').write_text('Workspace policy')
    (root / 'client/.codex/config.toml').write_text(
        desktop.BUSINESS_NATIVE_TOML + '[mcp_servers.harness]\nurl="' + desktop.MCP_URL + '"\nbearer_token_env_var="HARNESS_MCP_TOKEN"\n')
    (root / 'client/.codex/hooks.json').write_text(json.dumps({'hooks': {
        event: [{'hooks': [{'type': 'command', 'command': 'fixture'}]}]
        for event in ('SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'Stop')}}))
    private(root / 'operator/workspace.client.env', 'HARNESS_MCP_TOKEN=' + TOKEN + '\n')
    private(root / 'operator/workspace-home/.codex/auth.json', '{"fixture":"initial-auth"}')
    profile = Path(__file__).resolve().parents[1] / 'src/harness/clients/desktop-seccomp.json'
    private(root / 'operator/desktop-seccomp.json', profile.read_text())
    return desktop.Launcher(root, ['docker'])


def info(launcher, *, running=True):
    return {'id': CONTAINER_ID, 'image': IMAGE_ID, 'running': running, 'labels': dict(launcher.labels),
        'mounts': [
            {'Type': 'bind', 'Source': str(launcher.workspace), 'Destination': str(launcher.workspace), 'RW': False},
            {'Type': 'bind', 'Source': str(launcher.home), 'Destination': '/home/tester', 'RW': True}],
        'readonly': True, 'privileged': False, 'caps_add': None, 'caps_drop': ['ALL'],
        'security': ['no-new-privileges', 'seccomp=' + (launcher.operator / 'desktop-seccomp.json').read_text()],
        'tmpfs': {'/tmp': 'rw,nosuid,size=256m'},
        'memory': desktop.MEMORY, 'pids': 256, 'ports': {}, 'network': 'default', 'user': 'tester',
        'workdir': str(launcher.workspace), 'command': ['sleep', 'infinity']}


def output(value, *, code=0, stderr=''):
    return subprocess.CompletedProcess([], code, json.dumps(value) if not isinstance(value, str) else value, stderr)


def preflight(launcher):
    folder = launcher.home / '.harness-desktop'
    folder.mkdir(parents=True)
    helper = folder / 'desktop_preflight.py'
    helper.write_text('print("fixture")')
    digest = hashlib.sha256(helper.read_bytes()).hexdigest()
    private(launcher.operator / 'desktop-preflight.json', json.dumps({'sha256': digest}))
    return helper


def test_new_home_copies_only_initial_authentication_and_preserves_later_state(launcher):
    source = launcher.operator / 'workspace-home/.codex'
    (source / 'secrets.env').write_text('PRIVATE_SOURCE_CREDENTIALS')
    (source / 'config.toml').write_text('unrelated_private_configuration="PRIVATE"')
    launcher.prepare_home()
    assert {path.name for path in (launcher.home / '.codex').iterdir()} == {'auth.json', 'config.toml'}
    assert stat.S_IMODE(launcher.home.stat().st_mode) == 0o700
    auth = launcher.home / '.codex/auth.json'
    assert stat.S_IMODE(auth.stat().st_mode) == 0o600
    assert auth.read_text() == '{"fixture":"initial-auth"}'
    auth.write_text('{"fixture":"refreshed-auth"}')
    (launcher.home / '.codex/history.jsonl').write_text('existing session')
    launcher.prepare_home()
    assert auth.read_text() == '{"fixture":"refreshed-auth"}'
    assert (launcher.home / '.codex/history.jsonl').read_text() == 'existing session'
    assert 'PRIVATE' not in (launcher.home / '.codex/config.toml').read_text()
    config = tomllib.loads((launcher.home / '.codex/config.toml').read_text())
    assert config['features'] == {'apps': False, 'plugins': False}


def test_changed_home_config_is_not_silently_overwritten(launcher):
    launcher.prepare_home()
    config = launcher.home / '.codex/config.toml'
    config.write_text('sandbox_mode="read-only"\n')
    with pytest.raises(desktop.LauncherError, match='conservée'):
        launcher.prepare_home()
    assert config.read_text() == 'sandbox_mode="read-only"\n'


def test_home_symlink_is_rejected_before_authentication_is_copied(launcher, tmp_path):
    target = tmp_path / 'elsewhere'
    target.mkdir()
    launcher.home.symlink_to(target, target_is_directory=True)
    with pytest.raises(desktop.LauncherError, match='alias'):
        launcher.prepare_home()
    assert not list(target.iterdir())


def test_container_creation_has_only_client_mounts_and_no_secret_arguments(launcher, monkeypatch):
    observations = iter([None, info(launcher)])
    monkeypatch.setattr(launcher, 'inspect_container', lambda: next(observations))
    commands = []
    monkeypatch.setattr(desktop, 'run', lambda argv, **kwargs: commands.append(argv) or output(CONTAINER_ID))
    launcher.ensure_container(IMAGE_ID)
    assert launcher.container_id == CONTAINER_ID
    assert len(commands) == 1
    argv = commands[0]
    mounts = [argv[index + 1] for index, word in enumerate(argv) if word == '--mount']
    assert mounts == [f'type=bind,src={launcher.workspace},dst={launcher.workspace},readonly',
                      f'type=bind,src={launcher.home},dst=/home/tester']
    assert 'HARNESS_CLIENT_STATE_DIR=/home/tester/.harness-client-state' in argv
    assert '--read-only' in argv and '--cap-drop' in argv and '--security-opt' in argv
    assert argv[argv.index('--env-file') + 1] == str(launcher.env_file)
    assert argv[-3:] == [IMAGE_ID, 'sleep', 'infinity']
    assert TOKEN not in ' '.join(argv)
    assert not any(item in ' '.join(argv) for item in ('HARNESS_READER_DSN', 'runtime.db', 'docker.sock'))
    assert '--privileged' not in argv and '--publish' not in argv


def test_second_launch_adopts_same_container_without_restart(launcher, monkeypatch):
    monkeypatch.setattr(launcher, 'inspect_container', lambda: info(launcher))
    monkeypatch.setattr(desktop, 'run', lambda *args, **kwargs: pytest.fail('Existing running container must remain intact'))
    launcher.ensure_container(IMAGE_ID)
    assert launcher.container_id == CONTAINER_ID


def test_legacy_writable_workspace_is_refused_without_restarting_the_session(launcher, monkeypatch):
    current = info(launcher)
    current['mounts'][0]['RW'] = True
    monkeypatch.setattr(launcher, 'inspect_container', lambda: current)
    monkeypatch.setattr(desktop, 'run', lambda *args, **kwargs: pytest.fail('Do not mutate an existing session'))
    with pytest.raises(desktop.LauncherError, match='montages'):
        launcher.ensure_container(IMAGE_ID)


def test_stopped_owned_container_is_started_by_immutable_identity(launcher, monkeypatch):
    observations = iter([info(launcher, running=False), info(launcher)])
    monkeypatch.setattr(launcher, 'inspect_container', lambda: next(observations))
    commands = []
    monkeypatch.setattr(desktop, 'run', lambda argv, **kwargs: commands.append(argv) or output(CONTAINER_ID))
    launcher.ensure_container(IMAGE_ID)
    assert commands == [['docker', 'start', CONTAINER_ID]]


@pytest.mark.parametrize('change', [
    {'image': 'sha256:' + '3' * 64}, {'labels': {}}, {'readonly': False}, {'privileged': True},
    {'caps_add': ['SYS_ADMIN']}, {'caps_drop': []}, {'security': []}, {'user': 'root'},
    {'network': 'host'}, {'ports': {'8080/tcp': [{'HostPort': '8080'}]}},
    {'memory': 0}, {'pids': -1}, {'tmpfs': {'/tmp': 'rw,size=256m'}},
])
def test_foreign_or_weakened_container_is_never_restarted_or_removed(launcher, monkeypatch, change):
    observed = info(launcher)
    observed.update(change)
    monkeypatch.setattr(launcher, 'inspect_container', lambda: observed)
    monkeypatch.setattr(desktop, 'run', lambda *args, **kwargs: pytest.fail('Must not mutate rejected container'))
    with pytest.raises(desktop.LauncherError):
        launcher.ensure_container(IMAGE_ID)


def test_extra_mount_is_refused_even_when_expected_mounts_are_present(launcher):
    observed = info(launcher)
    observed['mounts'].append({'Type': 'bind', 'Source': '/private', 'Destination': '/private', 'RW': False})
    with pytest.raises(desktop.LauncherError, match='montages'):
        launcher.validate_container(observed, IMAGE_ID)


def test_container_inspection_never_requests_environment(launcher, monkeypatch):
    calls = []
    monkeypatch.setattr(desktop, 'run', lambda argv, **kwargs: calls.append(argv) or output(info(launcher)))
    assert launcher.inspect_container()['id'] == CONTAINER_ID
    assert '.Config.Env' not in calls[0][-1]
    assert calls[0][-1] != '{{json .}}'


def test_preflight_modified_after_operator_review_is_rejected(launcher, monkeypatch):
    helper = preflight(launcher)
    helper.write_text('print("unexpected code")')
    monkeypatch.setattr(desktop, 'run', lambda *args, **kwargs: pytest.fail('Modified helper must not execute'))
    launcher.container_id = CONTAINER_ID
    with pytest.raises(desktop.LauncherError, match='changé'):
        launcher.preflight_container()


def test_verified_preflight_must_succeed_before_remote_control(launcher, monkeypatch):
    preflight(launcher)
    launcher.container_id = CONTAINER_ID
    calls = []
    monkeypatch.setattr(desktop, 'run', lambda argv, **kwargs: calls.append(argv) or output({'ok': False}))
    with pytest.raises(desktop.LauncherError, match='hooks'):
        launcher.preflight_container()
    assert calls[0][:4] == ['docker', 'exec', CONTAINER_ID, '/opt/harness/bin/python']
    assert calls[0][-2:] == ['--workspace', str(launcher.workspace)]


def test_pairing_link_encodes_code_and_project_without_prompts_or_other_routes(tmp_path):
    code = 'temporary&code=only+once'
    workspace = tmp_path / 'Project & revue'
    url = desktop.pairing_url({'pairingCode': code, 'expiresAt': int(time.time()) + 60}, workspace)
    parsed = urlsplit(url)
    assert (parsed.scheme, parsed.netloc, parsed.path) == ('codex', 'settings', '/connections/remoteControl/add')
    assert parse_qs(parsed.query) == {'pairingCode': [code], 'projectPath': [str(workspace)], 'activate': ['true']}


@pytest.mark.parametrize('value', [
    {}, {'pairingCode': 'bad\ncode'}, {'pairingCode': 'https://example.test/token'},
    {'pairingCode': 'abcd', 'expiresAt': 1}, {'pairingCode': 'abcd', 'expiresAt': True},
    {'pairingCode': 'abcd', 'expiresAt': 'not a timestamp'},
])
def test_invalid_or_expired_pairing_data_is_refused(value, tmp_path):
    with pytest.raises(desktop.LauncherError):
        desktop.pairing_url(value, tmp_path)


def test_remote_connecting_is_not_announced_as_connected(launcher, monkeypatch):
    launcher.container_id = CONTAINER_ID
    values = iter([{'status': 'connecting', 'timedOut': False},
                   {'status': 'connected', 'timedOut': False, 'environmentId': 'fixture-environment'}])
    calls = []
    monkeypatch.setattr(desktop, 'run', lambda argv, **kwargs: calls.append(argv) or output(next(values)))
    monkeypatch.setattr(desktop.time, 'sleep', lambda seconds: None)
    launcher.remote_ready()
    assert len(calls) == 2 and launcher.environment_id == 'fixture-environment'
    assert all(command[-2:] == ['start', '--json'] for command in calls)


def test_windows_open_receives_pairing_only_on_stdin_and_does_not_submit_model_prompt(launcher, monkeypatch):
    launcher.container_id = CONTAINER_ID
    launcher.environment_id = 'fixture-environment'
    code = 'PRIVATE_TEMPORARY_PAIRING_CODE'
    calls = []
    def execute(argv, **kwargs):
        calls.append((argv, kwargs))
        if 'pair' in argv:
            return output({'pairingCode': code, 'expiresAt': int(time.time()) + 60,
                           'environmentId': launcher.environment_id})
        return output({'ok': True})
    monkeypatch.setattr(desktop, 'run', execute)
    launcher.open_desktop('powershell.exe')
    assert len(calls) == 2
    assert not any(code in argument or TOKEN in argument for argv, _ in calls for argument in argv)
    assert calls[1][0][-1] == desktop.OPEN_DESKTOP
    assert code in calls[1][1]['input_text']
    assert 'prompt=' not in calls[1][1]['input_text']
    assert not any('stop' in argv or 'kill' in argv or 'turn/start' in argv for argv, _ in calls)


def test_pairing_another_environment_is_refused_before_windows_open(launcher, monkeypatch):
    launcher.container_id = CONTAINER_ID
    launcher.environment_id = 'ours'
    calls = []
    monkeypatch.setattr(desktop, 'run', lambda argv, **kwargs: calls.append(argv) or output({
        'environmentId': 'somebody-else', 'pairingCode': 'PRIVATE_PAIR'}))
    with pytest.raises(desktop.LauncherError, match='autre connexion'):
        launcher.open_desktop('powershell.exe')
    assert len(calls) == 1


def test_remote_error_never_echoes_child_secret_output(launcher, monkeypatch, capsys):
    launcher.container_id = CONTAINER_ID
    monkeypatch.setattr(desktop, 'run', lambda *args, **kwargs:
        output('PRIVATE_PAIRING_CODE', code=1, stderr='PRIVATE_MCP_TOKEN'))
    with pytest.raises(desktop.LauncherError) as error:
        launcher.remote_ready()
    assert 'PRIVATE' not in str(error.value)
    assert 'PRIVATE' not in str(capsys.readouterr())


def test_missing_hook_and_second_mcp_are_refused_before_startup(launcher):
    assert launcher.validate_files() == TOKEN
    config = launcher.workspace / '.codex/config.toml'
    config.write_text(config.read_text() + '\n[mcp_servers.unrelated]\nurl="https://example.test/mcp"\n')
    with pytest.raises(desktop.LauncherError, match='unique'):
        launcher.validate_files()


def test_authentication_failure_does_not_start_another_mcp_service(launcher, monkeypatch):
    def rejected(*args):
        raise desktop.LauncherError('MCP authentication refused')
    monkeypatch.setattr(desktop, 'probe_mcp', rejected)
    monkeypatch.setattr(desktop.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('No service start after auth refusal'))
    with pytest.raises(desktop.LauncherError, match='authentication'):
        launcher.ensure_service(TOKEN)


def test_launch_lock_prevents_simultaneous_preparation(launcher):
    with desktop.launch_lock(launcher.operator):
        with pytest.raises(desktop.LauncherError, match='déjà'):
            with desktop.launch_lock(launcher.operator):
                pytest.fail('Second launch must not enter preparation')


def test_read_only_check_never_creates_home_starts_service_or_opens_app(launcher, monkeypatch, capsys):
    launcher.prepare_home()
    preflight(launcher)
    before = {str(path): path.read_bytes() for path in launcher.root.rglob('*') if path.is_file()}
    monkeypatch.setattr(desktop.shutil, 'which', lambda name: '/windows/powershell.exe')
    def execute(argv, **kwargs):
        if argv[0] == '/windows/powershell.exe':
            assert argv[-1] == desktop.CHECK_DESKTOP
            return output({'ok': True})
        if argv[1:3] == ['image', 'inspect']:
            return output(IMAGE_ID)
        if argv[1:3] == ['container', 'inspect']:
            return output('', code=1, stderr='No such container')
        pytest.fail('Unexpected mutating operation: ' + repr(argv[:3]))
    monkeypatch.setattr(desktop, 'run', execute)
    monkeypatch.setattr(desktop, 'probe_mcp', lambda *args: {'authenticated': True, 'public_tools': 78})
    monkeypatch.setattr(desktop.Launcher, 'prepare_home', lambda self: pytest.fail('Check must be read-only'))
    assert desktop.main(['--deployment', str(launcher.root), '--check']) == 0
    after = {str(path): path.read_bytes() for path in launcher.root.rglob('*') if path.is_file()}
    assert after == before
    result = json.loads(capsys.readouterr().out)
    assert result['app_opened'] is False and result['mode'] == 'check'


def response(payload, content_type='application/json'):
    stream = io.BytesIO(payload)
    stream.headers = {'Content-Type': content_type}
    return stream


def test_readiness_accepts_json_and_bounded_stateful_sse_response_frames():
    expected = {'jsonrpc': '2.0', 'id': 3, 'result': {'tools': []}}
    assert desktop.rpc_response(response(json.dumps(expected).encode()), 3) == expected
    payload = (': heartbeat\r\n\r\nevent: message\r\n'
               'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{}}\r\n\r\n'
               'event: message\r\nid: opaque-internal-event\r\ndata: ' + json.dumps(expected) + '\r\n\r\n')
    assert desktop.rpc_response(response(payload.encode(), 'text/event-stream; charset=utf-8'), 3) == expected


@pytest.mark.parametrize('payload', [b'data: invalid\n\n', b'data: {"id":99,"result":{}}\n\n', b'data: \xff\n\n'])
def test_readiness_rejects_malformed_or_missing_sse_rpc_response_without_echoing_source(payload):
    with pytest.raises(desktop.LauncherError):
        desktop.rpc_response(response(payload, 'text/event-stream'), 3)


def test_readiness_sse_size_is_bounded(monkeypatch):
    monkeypatch.setattr(desktop, 'MAX_OUTPUT', 24)
    with pytest.raises(desktop.LauncherError, match='volumineuse'):
        desktop.rpc_response(response(b'data: ' + b'x' * 40 + b'\n\n', 'text/event-stream'), 3)


def test_stateful_sse_readiness_reuses_session_and_negotiated_protocol_without_business_calls(monkeypatch):
    requests = []
    class Opener:
        def open(self, request, timeout):
            body = json.loads(request.data)
            requests.append((body, {key.lower(): value for key, value in request.header_items()}))
            method = body['method']
            if method == 'notifications/initialized':
                return response(b'')
            if method == 'initialize':
                result = {'serverInfo': {'name': 'Harness'}, 'protocolVersion': '2025-03-26'}
            else:
                assert method == 'tools/list'
                result = {'tools': [{'name': 'harness_capabilities'}] + [
                    {'name': 'fixture_tool_' + str(index)} for index in range(77)]}
            value = {'jsonrpc': '2.0', 'id': body['id'], 'result': result}
            stream = response(('event: message\ndata: ' + json.dumps(value) + '\n\n').encode(), 'text/event-stream')
            stream.headers['Mcp-Session-Id'] = 'fixture-session'
            return stream
    monkeypatch.setattr(desktop, 'build_opener', lambda *args: Opener())
    assert desktop.probe_mcp('http://127.0.0.1:8123/mcp', TOKEN) == {'authenticated': True, 'public_tools': 78}
    assert [body['method'] for body, _ in requests] == ['initialize', 'notifications/initialized', 'tools/list']
    assert requests[1][1]['mcp-session-id'] == requests[2][1]['mcp-session-id'] == 'fixture-session'
    assert requests[1][1]['mcp-protocol-version'] == '2025-03-26'


def test_seccomp_profile_is_pinned_and_unconfined_is_never_accepted(launcher):
    current = info(launcher)
    current['security'][-1] = 'seccomp=unconfined'
    with pytest.raises(desktop.LauncherError, match='seccomp'):
        launcher.validate_container(current, IMAGE_ID)
    path = launcher.operator / 'desktop-seccomp.json'
    path.write_text('{"defaultAction":"SCMP_ACT_ALLOW"}')
    with pytest.raises(desktop.LauncherError, match='seccomp'):
        launcher.seccomp_profile()
