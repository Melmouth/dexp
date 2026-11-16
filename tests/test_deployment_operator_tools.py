"""Operator launch boundaries; no Docker, service process or model is started."""
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import stat
import time

import pytest


def tool(name):
    path = Path(__file__).resolve().parents[1] / 'tools' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


service = tool('deployment_service')
qualification = tool('qualify_clients')
TOKEN = 'test-only-client-bearer-token-1234567890'


def private_file(path, payload):
    path.write_text(payload)
    path.chmod(0o600)
    return path


def secret_file(tmp_path):
    return private_file(tmp_path / 'service.env.json', json.dumps({
        'HARNESS_READER_DSN': 'host=example.test user=reader password=TEST_ONLY',
        'HARNESS_MCP_TOKEN': TOKEN}))


def deployment(tmp_path, clients=('codex', 'claude')):
    root = tmp_path / 'deployment'
    root.mkdir()
    (root / 'operator').mkdir(mode=0o700)
    profile = Path(__file__).resolve().parents[1] / 'src/harness/clients/desktop-seccomp.json'
    private_file(root / 'operator/desktop-seccomp.json', profile.read_text())
    for client in clients:
        (root / ('client-' + client)).mkdir()
        (root / 'operator' / (client + '-home')).mkdir()
        private_file(root / 'operator' / (client + '.client.env'), 'HARNESS_MCP_TOKEN=' + TOKEN + '\n')
    return root


def qualification_arguments(root, client='both'):
    prompt = private_file(root / 'operator/recipe.txt',
        'Inspecte les métadonnées observées des objets autorisés avec les outils MCP annoncés.\n'
        'Signale les capacités absentes et les limites de couverture.\n')
    return ['qualify', '--deployment', str(root), '--client', client, '--prompt-file', str(prompt),
            '--codex-model', 'operator-codex-model', '--claude-model', 'operator-claude-model']


def test_service_environment_does_not_inherit_operator_credentials_or_python_injection(tmp_path, monkeypatch):
    monkeypatch.setattr(service.os, 'environ', {
        'PATH': '/usr/bin', 'HOME': '/home/operator', 'LANG': 'C.UTF-8',
        'SANDBOX_DSN': 'PRIVATE_ADMIN', 'PGPASSWORD': 'PRIVATE_ADMIN',
        'ANTHROPIC_API_KEY': 'PRIVATE_MODEL', 'OPENAI_API_KEY': 'PRIVATE_MODEL',
        'PYTHONPATH': '/untrusted', 'PYTHONHOME': '/untrusted', 'LD_PRELOAD': '/untrusted.so',
        'HARNESS_READER_DSN': 'PRIVATE_INHERITED_DSN', 'HARNESS_MCP_TOKEN': 'PRIVATE_INHERITED_TOKEN',
    })
    environment = service.service_environment(secret_file(tmp_path))
    assert set(environment) == {'PATH', 'HOME', 'LANG', 'HARNESS_READER_DSN',
                                'HARNESS_MCP_TOKEN', 'PYTHONNOUSERSITE', 'PYTHONUNBUFFERED'}
    assert environment['HARNESS_MCP_TOKEN'] == TOKEN
    assert 'PRIVATE_' not in json.dumps(environment)
    assert environment['PYTHONNOUSERSITE'] == '1'


@pytest.mark.parametrize('payload', ['[]', 'null', '"invalid"', '{"HARNESS_READER_DSN":"missing token"}',
    '{"HARNESS_READER_DSN":"reader","HARNESS_MCP_TOKEN":"token","EXTRA":"bad"}',
    '{"HARNESS_READER_DSN":null,"HARNESS_MCP_TOKEN":"token"}'])
def test_service_rejects_non_object_or_non_allowlisted_credentials(tmp_path, payload):
    with pytest.raises(ValueError, match='Invalid service secret'):
        service.service_environment(private_file(tmp_path / 'secrets.json', payload))


def test_service_rejects_world_readable_credentials(tmp_path):
    path = secret_file(tmp_path)
    path.chmod(0o644)
    with pytest.raises(ValueError, match='owner'):
        service.service_environment(path)


def test_service_refuses_credentials_inside_exposed_workspace_before_exec(tmp_path, monkeypatch):
    path = secret_file(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['service', '--python', '/installed/bin/python',
        '--workspace', str(tmp_path), '--secrets', str(path)])
    monkeypatch.setattr(service.os, 'execve', lambda *args: pytest.fail('A service must not launch'))
    with pytest.raises(ValueError, match='outside the exposed workspace'):
        service.main()


def test_service_preserves_venv_path_and_uses_isolated_python(tmp_path, monkeypatch):
    path = secret_file(tmp_path)
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    binary = tmp_path / 'installed-python'
    binary.symlink_to(sys.executable)
    calls = []
    monkeypatch.setattr(sys, 'argv', ['service', '--python', str(binary),
        '--workspace', str(workspace), '--secrets', str(path), '--port', '8123'])
    monkeypatch.setattr(service.os, 'chdir', lambda root: calls.append(('chdir', root)))
    monkeypatch.setattr(service.os, 'execve', lambda *args: calls.append(('execve', args)))
    service.main()
    executable, argv, env = calls[1][1]
    assert executable == str(binary)
    assert argv[:4] == [str(binary), '-I', '-m', 'harness']
    assert argv[-2:] == ['--port', '8123']
    assert 'HARNESS_READER_DSN' in env and env['HARNESS_MCP_TOKEN'] == TOKEN
    assert calls[0] == ('chdir', workspace)


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_client_command_mounts_only_workspace_and_clean_home_without_source_or_dsn(tmp_path, client):
    root = deployment(tmp_path)
    argv = qualification.command(root, client, 'qualified:local', ['docker'], model='operator-selected-model')
    mounts = [argv[index + 1] for index, value in enumerate(argv) if value == '--mount']
    assert mounts == [f'type=bind,src={root}/client-{client},dst={root}/client-{client},readonly',
                      f'type=bind,src={root}/operator/{client}-home,dst=/home/tester']
    assert '--read-only' in argv and '--cap-drop' in argv
    assert argv[argv.index('--env-file') + 1] == str(root / 'operator' / f'{client}.client.env')
    assert TOKEN not in ' '.join(argv)
    assert 'HARNESS_READER_DSN' not in ' '.join(argv)
    assert '/var/run/docker.sock' not in ' '.join(argv)
    assert '--dangerously-bypass-approvals-and-sandbox' not in argv
    assert '--dangerously-bypass-hook-trust' not in argv
    assert '--output-last-message' not in argv
    assert argv[argv.index('--model') + 1] == 'operator-selected-model'
    if client == 'codex':
        assert argv[argv.index('--sandbox') + 1] == 'read-only'
        assert 'approval_policy="never"' in argv


@pytest.mark.parametrize('payload', [
    'HARNESS_MCP_TOKEN=' + TOKEN + '\nHARNESS_READER_DSN=PRIVATE\n',
    'HARNESS_MCP_TOKEN=' + TOKEN + '\nOPENAI_API_KEY=PRIVATE\n',
    'HARNESS_MCP_TOKEN=' + TOKEN + '\nHARNESS_MCP_TOKEN=' + TOKEN + '\n',
    'HARNESS_MCP_TOKEN\n', 'HARNESS_MCP_TOKEN=short\n',
    'HARNESS_MCP_TOKEN=' + TOKEN + '\x00\n', 'export HARNESS_MCP_TOKEN=' + TOKEN + '\n',
])
def test_client_environment_rejects_non_token_secrets_and_invalid_bearer_values(tmp_path, payload):
    root = deployment(tmp_path)
    private_file(root / 'operator' / 'codex.client.env', payload)
    with pytest.raises(ValueError):
        qualification.command(root, 'codex', 'qualified:local', ['docker'])


def test_client_token_requires_permissions_0600(tmp_path):
    root = deployment(tmp_path)
    (root / 'operator' / 'codex.client.env').chmod(0o644)
    with pytest.raises(ValueError, match='0600'):
        qualification.command(root, 'codex', 'qualified:local', ['docker'])


@pytest.mark.parametrize('relative', ['client-codex', 'operator/codex-home', 'operator/codex.client.env', 'operator'])
def test_client_mounts_and_secret_file_reject_symlinks_including_parents(tmp_path, relative):
    root = deployment(tmp_path)
    original = root / relative
    moved = tmp_path / 'relocated'
    original.rename(moved)
    original.symlink_to(moved, target_is_directory=moved.is_dir())
    with pytest.raises(ValueError, match='symlinks'):
        qualification.command(root, 'codex', 'qualified:local', ['docker'])


def test_all_client_configuration_is_preflighted_before_logs_or_processes(tmp_path, monkeypatch):
    root = deployment(tmp_path, clients=['codex'])
    monkeypatch.setattr(sys, 'argv', qualification_arguments(root))
    monkeypatch.setattr(qualification.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('No model may launch'))
    with pytest.raises(ValueError, match='Prepare'):
        qualification.main()
    assert not list((root / 'operator').glob('*.jsonl'))
    assert not list((root / 'operator').glob('*.log'))


def test_existing_second_client_evidence_is_preserved_before_any_client_starts(tmp_path, monkeypatch):
    root = deployment(tmp_path)
    evidence = root / 'operator' / 'claude.events.jsonl'
    evidence.write_text('preserve previous evidence')
    monkeypatch.setattr(sys, 'argv', qualification_arguments(root))
    monkeypatch.setattr(qualification.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('No model may launch'))
    with pytest.raises(FileExistsError, match='already exists'):
        qualification.main()
    assert evidence.read_text() == 'preserve previous evidence'
    assert not (root / 'operator' / 'codex.events.jsonl').exists()


def test_failed_second_process_start_stops_first_client(tmp_path, monkeypatch):
    root = deployment(tmp_path)
    monkeypatch.setattr(sys, 'argv', qualification_arguments(root))
    class Process:
        stdin = io.StringIO()
    first = Process()
    calls = []
    stopped = []
    def launch(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:
            raise OSError('fake launch failure')
        return first
    monkeypatch.setattr(qualification.subprocess, 'Popen', launch)
    monkeypatch.setattr(qualification, '_stop', lambda docker, client, proc: stopped.append((client, proc)))
    with pytest.raises(OSError, match='fake launch'):
        qualification.main()
    assert stopped == [('codex', first)]


def test_timeout_cleanup_has_bounded_docker_and_process_waits(monkeypatch):
    waits, commands, killed = [], [], []
    class Process:
        def poll(self):
            return None
        def wait(self, timeout):
            waits.append(timeout)
            if len(waits) == 1:
                raise subprocess.TimeoutExpired('fake docker', timeout)
            return -9
        def kill(self):
            killed.append(True)
    def run(argv, **options):
        commands.append((argv, options))
        raise subprocess.TimeoutExpired('fake docker', options['timeout'])
    monkeypatch.setattr(qualification.subprocess, 'run', run)
    assert qualification._stop(['docker'], 'codex', Process()) == -9
    assert commands[0][1]['timeout'] == 30
    assert waits == [30, 10] and killed == [True]


def test_interrupted_qualification_stops_all_running_clients(tmp_path, monkeypatch):
    root = deployment(tmp_path)
    monkeypatch.setattr(sys, 'argv', qualification_arguments(root))
    class Process:
        def __init__(self):
            self.stdin = io.StringIO()
        def wait(self, timeout):
            raise KeyboardInterrupt()
    stopped = []
    monkeypatch.setattr(qualification.subprocess, 'Popen', lambda *args, **kwargs: Process())
    monkeypatch.setattr(qualification, '_stop', lambda docker, client, proc: stopped.append(client))
    with pytest.raises(KeyboardInterrupt):
        qualification.main()
    assert stopped == ['codex', 'claude']


@pytest.mark.parametrize('payload', ['', ' \n\t', 'a' * 65537, 'recipe\x00text', 'recipe\x01text'])
def test_operator_prompt_rejects_empty_oversized_or_control_content_before_any_launch(tmp_path, payload):
    root = deployment(tmp_path)
    path = private_file(root / 'operator/recipe.txt', payload)
    with pytest.raises(ValueError, match='prompt'):
        qualification.read_prompt(path, root)


def test_operator_prompt_requires_private_utf8_file_outside_client_workspace(tmp_path):
    root = deployment(tmp_path)
    path = private_file(root / 'operator/recipe.txt', 'Recette générique sans mesure implicite.\n')
    assert qualification.read_prompt(path, root).startswith('Recette générique')
    path.chmod(0o644)
    with pytest.raises(ValueError, match='0600'):
        qualification.read_prompt(path, root)
    path.chmod(0o600)
    path.write_bytes(b'\xff')
    with pytest.raises(ValueError, match='UTF-8'):
        qualification.read_prompt(path, root)
    exposed = private_file(root / 'client-codex/recipe.txt', 'Do not expose the operator recipe.')
    with pytest.raises(ValueError, match='outside exported'):
        qualification.read_prompt(exposed, root)


def test_missing_explicit_model_is_rejected_before_logs_or_processes(tmp_path, monkeypatch):
    root = deployment(tmp_path)
    argv = qualification_arguments(root)
    index = argv.index('--claude-model')
    del argv[index:index + 2]
    monkeypatch.setattr(sys, 'argv', argv)
    monkeypatch.setattr(qualification.subprocess, 'Popen', lambda *a, **k: pytest.fail('No model may launch'))
    with pytest.raises(ValueError, match='explicit model'):
        qualification.main()
    assert not list((root / 'operator').glob('*.jsonl'))
    assert not list((root / 'operator').glob('*.log'))


def test_operator_recipe_and_per_client_models_are_forwarded_without_domain_defaults(tmp_path, monkeypatch):
    root = deployment(tmp_path)
    argv = qualification_arguments(root)
    expected = (root / 'operator/recipe.txt').read_text()
    monkeypatch.setattr(sys, 'argv', argv)
    calls, prompts = [], []
    class Process:
        def wait(self, timeout):
            return 0
    def launch(command, **kwargs):
        calls.append(command)
        stream = kwargs['stdin']
        assert stat.S_ISREG(qualification.os.fstat(stream.fileno()).st_mode)
        prompts.append(stream.read())
        return Process()
    monkeypatch.setattr(qualification.subprocess, 'Popen', launch)
    with pytest.raises(SystemExit) as finished:
        qualification.main()
    assert finished.value.code == 0
    assert prompts == [expected, expected]
    assert [command[command.index('--model') + 1] for command in calls] == [
        'operator-codex-model', 'operator-claude-model']
    assert not any(word in expected for word in ('pbi_schema', 'invoice_amount_eur', 'dbt', 'HLK'))


def test_full_prompt_cannot_block_before_deadline_when_child_never_reads_stdin(tmp_path, monkeypatch):
    root = deployment(tmp_path)
    argv = qualification_arguments(root, 'codex')
    private_file(root / 'operator/recipe.txt', 'x' * qualification.MAX_PROMPT_BYTES)
    monkeypatch.setattr(sys, 'argv', argv)
    original = subprocess.Popen
    children, inputs = [], []
    def launch(command, **kwargs):
        stream = kwargs['stdin']
        assert stat.S_ISREG(qualification.os.fstat(stream.fileno()).st_mode)
        assert qualification.os.fstat(stream.fileno()).st_mode & 0o077 == 0
        inputs.append(stream)
        # A real Python process replaces Docker and deliberately ignores stdin.
        # The 64 KiB input is larger than a 4 KiB pipe and cannot stall a feeder.
        process = original([sys.executable, '-I', '-c', 'import time; time.sleep(0.1)'], **kwargs)
        children.append(process)
        return process
    monkeypatch.setattr(qualification.subprocess, 'Popen', launch)
    start = time.monotonic()
    try:
        with pytest.raises(SystemExit) as finished:
            qualification.main()
        assert finished.value.code == 0
        assert time.monotonic() - start < 5
        assert all(stream.closed for stream in inputs)
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
