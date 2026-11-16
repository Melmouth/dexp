"""Opt-in, offline Codex MCP approval regression against an installed image.

Run from Linux/WSL: python3 tools/qualify_mcp_approval.py --image IMAGE
For a Docker daemon accessed through WSL, pass --docker-prefix as a JSON argv.
Three disposable containers use isolated homes and managed-policy fixtures. No
auth, deployment state, database, model turn or live MCP endpoint is used. This
proves app-server prompt delivery, not the visual Windows UI or a human click.
The fixture has no effects and every prompt receives DECLINE, never acceptance.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4


GRANULAR = {'granular': {'sandbox_approval': False, 'rules': False,
                       'mcp_elicitations': True, 'request_permissions': False,
                       'skill_approval': False}}
GRANULAR_TOML = ('{ granular = { sandbox_approval = false, rules = false, '
                'mcp_elicitations = true, request_permissions = false, skill_approval = false } }')
MESSAGE = 'Isolated qualification fixture: decline this harmless request.'
MARKER = 'harness-mcp-approval-qualification-v1'


class QualificationError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise QualificationError(message)


def send(stream, value):
    stream.write(json.dumps(value) + '\n')
    stream.flush()


def fixture_server():
    """Nonmutating stdio MCP peer; unrelated client notifications are ignored."""
    for line in sys.stdin:
        request = json.loads(line)
        method, request_id = request.get('method'), request.get('id')
        if method == 'initialize':
            result = {'protocolVersion': '2025-11-25', 'capabilities': {'tools': {}},
                      'serverInfo': {'name': MARKER, 'version': '1'}}
        elif method == 'tools/list':
            result = {'tools': [{'name': 'probe_approval', 'description': MESSAGE,
                'inputSchema': {'type': 'object', 'properties': {}},
                'annotations': {'readOnlyHint': True, 'destructiveHint': False,
                                'openWorldHint': False}}]}
        elif method == 'tools/call' and request['params']['name'] == 'probe_approval':
            send(sys.stdout, {'jsonrpc': '2.0', 'id': 'fixture-consent',
                'method': 'elicitation/create', 'params': {'mode': 'form', 'message': MESSAGE,
                    'requestedSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}}})
            for reply_line in sys.stdin:
                reply = json.loads(reply_line)
                if reply.get('id') == 'fixture-consent':
                    result = {'content': [{'type': 'text', 'text': json.dumps({
                        'fixture': MARKER, 'action': reply.get('result', {}).get('action')})}]}
                    break
            else:
                return
        elif method == 'ping':
            result = {}
        elif request_id is not None:
            send(sys.stdout, {'jsonrpc': '2.0', 'id': request_id,
                              'error': {'code': -32601, 'message': 'Unsupported fixture method'}})
            continue
        else:
            continue
        send(sys.stdout, {'jsonrpc': '2.0', 'id': request_id, 'result': result})


class Rpc:
    def __enter__(self):
        environment = {key: value for key, value in os.environ.items()
                       if key in {'HOME', 'PATH', 'LANG', 'LC_ALL'}}
        environment['CODEX_HOME'] = str(Path.home() / '.codex')
        self.process = subprocess.Popen(['codex', 'app-server', '--stdio'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1, env=environment)
        self.messages, self.sequence, self.prompts = queue.Queue(), 0, []

        def read():
            try:
                for line in self.process.stdout:
                    self.messages.put(json.loads(line))
            finally:
                self.messages.put(None)

        threading.Thread(target=read, daemon=True).start()
        try:
            self.initialized = self.call('initialize', {'clientInfo': {'name': MARKER, 'version': '1'},
                                        'capabilities': {'experimentalApi': True}})
            send(self.process.stdin, {'method': 'initialized', 'params': {}})
        except BaseException:
            self.__exit__()
            raise
        return self

    def call(self, method, params):
        self.sequence += 1
        request_id = self.sequence
        send(self.process.stdin, {'id': request_id, 'method': method, 'params': params})
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            try:
                message = self.messages.get(timeout=max(.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            require(message is not None, 'Qualification app server closed during ' + method)
            if 'id' in message and 'method' in message:
                payload = message.get('params', {})
                require(message['method'] == 'mcpServer/elicitation/request'
                        and payload.get('serverName') == 'probe'
                        and payload.get('mode') == 'form' and payload.get('message') == MESSAGE,
                        'Unexpected approval request in isolated fixture')
                self.prompts.append(payload)
                send(self.process.stdin, {'id': message['id'], 'result': {'action': 'decline'}})
            elif message.get('id') == request_id:
                require('error' not in message, 'Qualification RPC refused ' + method)
                return message['result']
        raise QualificationError('Qualification RPC timed out: ' + method)

    def __exit__(self, *_):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)


def verified_policy(thread, expected):
    require(thread.get('approvalPolicy') == expected and thread.get('approvalsReviewer') == 'user'
            and thread.get('sandbox') == {'type': 'readOnly', 'networkAccess': False},
            'The effective approval, reviewer or sandbox boundary differs from the fixture')


def worker(phase):
    require(os.environ.get('HARNESS_APPROVAL_FIXTURE') == MARKER
            and Path('/probe/marker').read_text() == MARKER,
            'Internal worker requires the disposable qualification container')
    home, workspace = Path.home() / '.codex', Path.home() / 'workspace'
    home.mkdir(exist_ok=True)
    workspace.mkdir(exist_ok=True)
    expected = 'never' if phase == 'never' else GRANULAR
    policy = '"never"' if phase == 'never' else GRANULAR_TOML
    (home / 'config.toml').write_text('sandbox_mode = "read-only"\napprovals_reviewer = "user"\n'
        'approval_policy = ' + policy + '\n[features]\nshell_snapshot = false\n'
        '[mcp_servers.probe]\ncommand = "/opt/harness/bin/python"\n'
        'args = ["-I", "/probe/qualification.py", "--fixture-server"]\n')
    with Rpc() as rpc:
        managed = rpc.call('configRequirements/read', {})['requirements']
        require(managed.get('allowedApprovalPolicies') == [expected]
                and managed.get('allowedApprovalsReviewers') == ['user']
                and managed.get('allowedSandboxModes') == ['read-only'],
                'Managed policy was not applied by the Codex host')
        if phase == 'resume':
            # Explicit stale UI policy is also constrained when resuming.
            thread = rpc.call('thread/resume', {'threadId': (home / 'fixture-thread').read_text(),
                'cwd': str(workspace), 'approvalPolicy': 'never'})
        else:
            thread = rpc.call('thread/start', {'cwd': str(workspace), 'ephemeral': phase != 'never'})
        verified_policy(thread, expected)
        thread_id = thread['thread']['id']
        if phase == 'never':
            # A thread without history has no rollout. Persist fixture history
            # through Codex itself, without submitting any model turn.
            rpc.call('thread/inject_items', {'threadId': thread_id, 'items': [{'type': 'message',
                'role': 'user', 'content': [{'type': 'input_text', 'text': MESSAGE}]}]})
            (home / 'fixture-thread').write_text(thread_id)
        servers = rpc.call('mcpServerStatus/list', {'threadId': thread_id})
        require(servers.get('nextCursor') is None and len(servers.get('data', [])) == 1
                and servers['data'][0].get('name') == 'probe'
                and set(servers['data'][0].get('tools', {})) == {'probe_approval'},
                'Unexpected MCP surface in isolated qualification')
        result = rpc.call('mcpServer/tool/call', {'threadId': thread_id, 'server': 'probe',
                                                'tool': 'probe_approval', 'arguments': {}})
        require(not result.get('isError') and len(result.get('content', [])) == 1
                and json.loads(result['content'][0]['text']) == {'fixture': MARKER, 'action': 'decline'},
                'The nonmutating MCP fixture did not receive decline')
        require(len(rpc.prompts) == (0 if phase == 'never' else 1)
                and all(prompt.get('threadId') == thread_id for prompt in rpc.prompts),
                'Approval prompt delivery differs from the expected policy')
        overrides = []
        if phase != 'never':
            for override in ({'approvalPolicy': 'never'}, {'approvalPolicy': 'on-request'},
                             {'approvalsReviewer': 'auto_review'}, {'sandbox': 'workspace-write'},
                             {'sandbox': 'danger-full-access'}):
                resolved = rpc.call('thread/start', {'cwd': str(workspace), 'ephemeral': True, **override})
                verified_policy(resolved, GRANULAR)
                overrides.append(override)
        report = {'phase': phase, 'codex': rpc.initialized['userAgent'],
                  'app_server_elicitation_requests': len(rpc.prompts), 'mcp_result': 'decline',
                  'effective_policy': expected, 'effective_reviewer': 'user',
                  'effective_sandbox': 'read-only', 'constrained_overrides': overrides}
    if phase == 'never':
        # Assert the migration fixture actually persisted the previous policy.
        contexts = [json.loads(line) for path in (home / 'sessions').rglob('*.jsonl')
                    for line in path.read_text().splitlines() if '"turn_context"' in line]
        require(any(row.get('type') == 'turn_context'
                    and row.get('payload', {}).get('approval_policy') == 'never' for row in contexts),
                'The previous approval policy was not persisted for the resume regression')
        report['persisted_policy'] = 'never'
    return report


def qualify(image, docker_prefix):
    require(hasattr(os, 'getuid') and os.getuid() != 0,
            'Run qualification as a non-root Linux/WSL operator')
    require(isinstance(docker_prefix, list) and docker_prefix
            and all(isinstance(item, str) and item for item in docker_prefix), 'Invalid Docker argv')
    root = Path(__file__).resolve().parent.parent
    # Never pull an image or read a personal Codex home. Docker sees only these
    # disposable fixtures and the reviewed seccomp asset.
    inspected = subprocess.run([*docker_prefix, 'image', 'inspect', '--format', '{{.Id}}', image],
                               capture_output=True, text=True, timeout=20)
    require(inspected.returncode == 0 and inspected.stdout.strip().startswith('sha256:'),
            'Qualification requires an existing local client image')
    image = inspected.stdout.strip()
    reports = []
    with tempfile.TemporaryDirectory(prefix='harness-mcp-approval-') as temporary:
        fixture = Path(temporary)
        shutil.copyfile(__file__, fixture / 'qualification.py')
        (fixture / 'marker').write_text(MARKER)
        for phase in ('never', 'granular'):
            policy = '"never"' if phase == 'never' else GRANULAR_TOML
            (fixture / (phase + '.toml')).write_text('allowed_sandbox_modes = ["read-only"]\n'
                'allowed_approval_policies = [' + policy + ']\nallowed_approvals_reviewers = ["user"]\n')
            (fixture / (phase + '-home')).mkdir(mode=0o700)
        for phase in ('never', 'granular', 'resume'):
            name = 'harness-approval-proof-' + uuid4().hex
            managed = 'never' if phase == 'never' else 'granular'
            client_home = fixture / ('never-home' if phase == 'resume' else phase + '-home')
            command = [*docker_prefix, 'run', '--rm', '--pull', 'never', '--name', name,
                '--read-only', '--network=none', '--cap-drop=ALL', '--security-opt', 'no-new-privileges',
                '--security-opt', 'seccomp=' + str(root / 'src/harness/clients/desktop-seccomp.json'),
                '--tmpfs', '/tmp:rw,nosuid,nodev', '--user', f'{os.getuid()}:{os.getgid()}',
                '--env', 'HOME=/home/tester', '--env', 'HARNESS_APPROVAL_FIXTURE=' + MARKER,
                '--mount', f'type=bind,src={fixture},dst=/probe,readonly',
                '--mount', f'type=bind,src={client_home},dst=/home/tester',
                '--mount', f'type=bind,src={fixture / (managed + ".toml")},dst=/etc/codex/requirements.toml,readonly',
                image, '/opt/harness/bin/python', '-I', '/probe/qualification.py', '--worker', phase]
            try:
                completed = subprocess.run(command, capture_output=True, text=True, timeout=100)
                require(completed.returncode == 0, 'Offline approval qualification failed: ' + phase)
                report = json.loads(completed.stdout)
                require(report.get('ok') is True, 'Offline approval qualification returned failure: ' + phase)
                reports.append(report)
            finally:
                # A timed-out docker CLI does not guarantee container removal.
                # This random name identifies only the container we created.
                subprocess.run([*docker_prefix, 'rm', '--force', name], capture_output=True, timeout=15)
    return {'ok': True, 'image': image, 'model_turns_submitted': 0, 'auth_used': False,
            'network': 'none', 'live_mcp_used': False, 'automatic_acceptances': 0,
            'scope': 'Codex app-server prompt delivery; desktop visual interaction not exercised',
            'managed_policy_source': 'isolated qualification fixtures', 'phases': reports}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', help='Existing locally installed harness client image; never pulled')
    parser.add_argument('--docker-prefix', default='["docker"]', help='Docker launcher argv as JSON')
    parser.add_argument('--worker', choices=('never', 'granular', 'resume'), help=argparse.SUPPRESS)
    parser.add_argument('--fixture-server', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fixture_server:
        fixture_server()
        return 0
    if not args.worker and not args.image:
        parser.error('--image is required; this qualification is explicit opt-in')
    try:
        report = {'ok': True, **worker(args.worker)} if args.worker else qualify(
            args.image, json.loads(args.docker_prefix))
    except Exception as error:
        report = {'ok': False, 'model_turns_submitted': 0,
                  'error': str(error) if isinstance(error, QualificationError) else type(error).__name__}
    print(json.dumps(report))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
