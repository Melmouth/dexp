"""Verify the installed client profile and trust only its five exported hooks.

Run inside the dedicated desktop container, never against a personal Codex home.
Uses the local app-server protocol without submitting a model turn.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading

from harness.clients.hook_receipts import HookTrustJournal
from harness.clients.security import (NativeBoundaryError, probe_business_thread_overrides,
                                      probe_managed_read_only, probe_native_read_only,
                                      verify_effective_business_policy, verify_managed_business_requirements)


EVENTS = {'SessionStart': 'sessionStart', 'UserPromptSubmit': 'userPromptSubmit',
          'PreToolUse': 'preToolUse', 'PostToolUse': 'postToolUse', 'Stop': 'stop'}


class PreflightError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise PreflightError(message)


class Rpc:
    def __init__(self, *, environment=None):
        self.environment = environment

    def __enter__(self):
        self.process = subprocess.Popen(['codex', 'app-server', '--stdio'], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1, env=self.environment)
        self.messages = queue.Queue()
        self.sequence = 0

        def read():
            try:
                for line in self.process.stdout:
                    self.messages.put(json.loads(line))
            except (ValueError, OSError):
                pass
            finally:
                self.messages.put(None)

        threading.Thread(target=read, daemon=True).start()
        try:
            self.call('initialize', {'clientInfo': {'name': 'harness-desktop-preflight', 'version': '1'},
                'capabilities': {'experimentalApi': True}})
            self.send({'method': 'initialized', 'params': {}})
        except BaseException:
            self.__exit__()
            raise
        return self

    def send(self, value):
        self.process.stdin.write(json.dumps(value) + '\n')
        self.process.stdin.flush()

    def call(self, method, params, *, allow_error=False):
        self.sequence += 1
        self.send({'id': self.sequence, 'method': method, 'params': params})
        import time
        deadline = time.monotonic() + 45
        while True:
            require(time.monotonic() < deadline, 'Local app-server request timed out: ' + method)
            try:
                message = self.messages.get(timeout=max(.01, deadline - time.monotonic()))
            except queue.Empty:
                raise PreflightError('Local app-server request timed out: ' + method) from None
            require(message is not None, 'Local inspection server closed')
            if message.get('id') != self.sequence:
                continue
            if allow_error and 'error' in message:
                return {'_rpc_error': message['error']}
            require('error' not in message, 'Local app-server refused request: ' + method)
            return message['result']

    def __exit__(self, *_):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.terminate()  # Only our inspection process, never the shared daemon.
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)


def expected_hooks(workspace):
    from harness.clients.export import _profile_files
    generated = _profile_files(workspace, 'codex', sys.executable, 'http://172.17.0.1:18760/mcp',
                               'HARNESS_MCP_TOKEN')
    expected = {patch['path'][1]: patch['value']
                for patch in generated['.codex/hooks.json'][1]}
    path = workspace / '.codex/hooks.json'
    require(path.is_file() and not path.is_symlink(), 'Exported hooks file is missing or aliased')
    actual = json.loads(path.read_text())
    require(actual.get('hooks') == expected, 'Exported hooks differ from the installed harness')
    return {EVENTS[event]: entries[0] for event, entries in expected.items()}


def verified_hooks(value, workspace, expected):
    rows = value.get('data')
    require(isinstance(rows, list) and len(rows) == 1 and rows[0].get('cwd') == str(workspace),
            'Hook discovery returned another workspace')
    row = rows[0]
    require(not row.get('errors') and not row.get('warnings'), 'Hook discovery has unresolved diagnostics')
    hooks = row.get('hooks', [])
    require(len(hooks) == len(expected) and {h.get('eventName') for h in hooks} == set(expected),
            'Unexpected or missing hooks; no automatic trust granted')
    for hook in hooks:
        entry = expected[hook['eventName']]
        require(hook.get('sourcePath') == str(workspace / '.codex/hooks.json')
                and hook.get('source') == 'project' and hook.get('handlerType') == 'command'
                and hook.get('command') == entry['hooks'][0]['command']
                and hook.get('matcher') == entry.get('matcher')
                and hook.get('timeoutSec') == entry['hooks'][0]['timeout']
                and isinstance(hook.get('key'), str) and bool(hook['key'])
                and isinstance(hook.get('currentHash'), str) and bool(hook['currentHash']),
                'Discovered hook differs from its verified export')
    return hooks


def expected_tools():
    from importlib.resources import files
    manifest = json.loads(files('harness.compat').joinpath('tool-manifest.json').read_text())
    return {item['name'] for item in manifest} | {
        'harness_capabilities', 'catalog_status', 'evidence_assess',
        'repository_list', 'repository_read', 'repository_search'}


def preflight(workspace):
    workspace = workspace.resolve(strict=True)
    expected = expected_hooks(workspace)
    with Rpc() as rpc:
        hooks = verified_hooks(rpc.call('hooks/list', {'cwds': [str(workspace)]}), workspace, expected)
        edits = []
        for hook in hooks:
            prefix = 'hooks.state.' + json.dumps(hook['key'])
            if hook['trustStatus'] != 'trusted':
                edits.append({'keyPath': prefix + '.trusted_hash', 'value': hook['currentHash'],
                              'mergeStrategy': 'upsert'})
            require(hook.get('enabled') is True, 'An exported hook is disabled; inspect before enabling it')
        if edits:
            home = Path.home()
            journal = HookTrustJournal(home / '.codex/config.toml',
                                       home / '.harness-desktop/hook-trust-receipt.json')
            changed = rpc.call('config/batchWrite', {'edits': edits, 'filePath': None,
                               'expectedVersion': None, 'reloadUserConfig': True})
            require(changed.get('status') == 'ok', 'Hook trust was overridden or not persisted')
            journal.record([{'key': hook['key'], 'trusted_hash': hook['currentHash']}
                            for hook in hooks if hook['trustStatus'] != 'trusted'])
        hooks = verified_hooks(rpc.call('hooks/list', {'cwds': [str(workspace)]}), workspace, expected)
        require(all(h['trustStatus'] == 'trusted' and h['enabled'] for h in hooks),
                'Exported hooks are not all trusted and enabled')
        # A thread selects the project configuration. No turn is submitted and
        # the ephemeral inspection thread is not saved as a user conversation.
        thread = rpc.call('thread/start', {'cwd': str(workspace), 'ephemeral': True})
        try:
            native_policy = verify_effective_business_policy(thread)
            managed_policy = verify_managed_business_requirements(rpc.call('configRequirements/read', {}))
            managed_proof = probe_managed_read_only(workspace)
            override_proof = probe_business_thread_overrides(rpc.call, workspace)
            native_proof = probe_native_read_only(workspace)
        except NativeBoundaryError as error:
            raise PreflightError(str(error)) from None
        thread_id = thread['thread']['id']
        status = rpc.call('mcpServerStatus/list', {'threadId': thread_id})
        servers = status.get('data', [])
        require(status.get('nextCursor') is None and len(servers) == 1
                and servers[0].get('name') == 'harness', 'Expected only the harness MCP server')
        tools = servers[0].get('tools', {})
        require(set(tools) == expected_tools(),
                'Desktop app server did not discover the complete harness surface')
    import harness
    return {'ok': True, 'harness_version': harness.__version__, 'workspace': str(workspace),
            'trusted_enabled_hooks': sorted(expected), 'mcp_servers': ['harness'],
            'public_tools': len(tools), 'model_turns_submitted': 0,
            'native_policy': native_policy, 'native_write_protection': native_proof,
            'managed_policy': managed_policy, 'managed_policy_protection': managed_proof,
            'thread_override_protection': override_proof}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    args = parser.parse_args()
    try:
        require(sys.flags.isolated == 1, 'Run the installed interpreter with -I')
        report = preflight(args.workspace)
    except Exception as error:
        report = {'ok': False, 'error': str(error) if isinstance(error, PreflightError)
                  else type(error).__name__}
    print(json.dumps(report))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
