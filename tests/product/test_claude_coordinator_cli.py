"""Local Claude transport qualification; application origin belongs to the product.

Claude 2.1.119 accepts a labelled coordinator carrier and updated system prompt,
but still sends a user-role model message and strips origin from its JSONL log.
That native transport log must never be used as the product's human-author audit.
No subscription account, paid endpoint or client source is contacted.
"""
import http.server
import json
from pathlib import Path
import shutil
import subprocess
import threading

import pytest

from harness.product.native_claude_probe import _handler
from harness.product.native_policy import native_environment


@pytest.mark.skipif(shutil.which('claude') is None, reason='No native CLI is installed by tests')
def test_real_claude_coordinator_carrier_has_system_context_and_explicit_transport_limitation(tmp_path):
    binary = Path(shutil.which('claude')).resolve()
    version = subprocess.run([str(binary), '--version'], capture_output=True, text=True,
        check=True, timeout=10).stdout.strip()
    if version != '2.1.119 (Claude Code)':
        pytest.skip('This receipt is limited to the qualified 2.1.119 stream protocol')
    home = tmp_path/'native'
    home.mkdir()
    (home/'.claude').mkdir()
    workspace = home/'workspace'
    workspace.mkdir()
    state = {'requests': [], 'calls': [], 'model': 'claude-sonnet-4-6'}
    fixture_server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _handler(state))
    thread = threading.Thread(target=fixture_server.serve_forever, daemon=True)
    thread.start()
    environment = native_environment(home, 'claude')
    environment.update({'ANTHROPIC_BASE_URL': f'http://127.0.0.1:{fixture_server.server_port}',
        'ANTHROPIC_API_KEY': 'sk-ant-offline-local-fixture'})
    command = [str(binary), '--print', '--bare', '--verbose', '--input-format', 'stream-json',
        '--output-format', 'stream-json', '--model', state['model'], '--tools', '',
        '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}', '--setting-sources', '']
    def invoke(extra, frame):
        result = subprocess.run(command + extra, input=json.dumps(frame)+'\n', cwd=workspace,
            env=environment, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0
        frames = [json.loads(line) for line in result.stdout.splitlines()]
        assert any(item.get('type') == 'result' and item.get('subtype') == 'success' for item in frames)
        return frames
    original = 'HUMAN_REQUEST_FIXTURE_027c'
    carrier = 'APPLICATION_COORDINATOR_FIXTURE_018b'
    try:
        initial = invoke([], {'type': 'user', 'message': {'role': 'user', 'content': original}})
        session = next(item['session_id'] for item in initial if item.get('session_id'))
        application_frame = {'type': 'user', 'isSynthetic': True, 'origin': {'kind': 'coordinator'},
            'shouldQuery': True, 'message': {'role': 'user', 'content': carrier}}
        invoke(['--resume', session, '--append-system-prompt',
            'INTERNAL_SYSTEM_REVIEW_FIXTURE Reprendre les vérifications, sans nouvelle autorisation.'], application_frame)
        assert len(state['requests']) == 2
        latest = state['requests'][-1]
        assert 'INTERNAL_SYSTEM_REVIEW_FIXTURE' in json.dumps(latest.get('system', []))
        assert latest['messages'][-1]['role'] == 'user'
        assert carrier in json.dumps(latest['messages'][-1])
        assert sum(original in json.dumps(message) for message in latest['messages']) == 1
        rows = []
        for path in (home/'.claude').rglob('*.jsonl'):
            for line in path.read_text().splitlines():
                value = json.loads(line)
                if value.get('type') == 'user':
                    rows.append(value)
        # Pin the actual limitation rather than falsely claiming SDK provenance:
        # the backend's typed application event must be the author authority.
        coordinator = [row for row in rows if carrier in json.dumps(row)]
        assert len(coordinator) == 1
        assert coordinator[0].get('origin') != {'kind': 'coordinator'}
        assert sum(original in json.dumps(row) for row in rows) == 1
    finally:
        fixture_server.shutdown()
        fixture_server.server_close()
        thread.join(timeout=2)
