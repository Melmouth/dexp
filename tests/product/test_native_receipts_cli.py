"""Real Codex dispatcher proves acknowledged copies reached model fixture input.

The model is a local HTTP fixture and the MCP uses only a temporary catalogue.
No subscription account, paid model endpoint or client source is contacted.
"""
import asyncio
import http.server
import json
import shutil
import subprocess
import sys
import threading

import pytest

from harness.clients.export import export_profiles
from harness.clients.hooks import _welcome_line
from harness.product.native_policy import CODEX_FEATURES, sanitize_codex_catalog
from harness.product.native_probe import ModelFixture, _handler, _drive
from harness.product.native_profile_cli import resolve_native_binary
from harness.product.native_receipts import NativeReceiptTracker


class UsageFixture(ModelFixture):
    def response(self, body):
        value = super().response(body)
        value['usage'] = {'input_tokens': 1000, 'output_tokens': 10, 'total_tokens': 1010,
            'input_tokens_details': {'cached_tokens': 0}, 'output_tokens_details': {'reasoning_tokens': 0}}
        return value


def input_delivery_ids(body):
    found = set()
    for item in body.get('input', []):
        if not isinstance(item, dict) or item.get('type') != 'function_call_output':
            continue
        output = item.get('output')
        chunks = [output] if isinstance(output, str) else [value.get('text', '') for value in output
            if isinstance(value, dict)] if isinstance(output, list) else []
        for chunk in chunks:
            try:
                value = json.loads(chunk.split('Output:\n', 1)[-1])
            except (ValueError, AttributeError):
                continue
            if isinstance(value, dict):
                identifier = (value.get('delivery') or {}).get('context_delivery_id')
                if identifier:
                    found.add(identifier)
    return found


@pytest.mark.skipif(shutil.which('codex') is None, reason='No native binary is installed by tests')
def test_real_codex_generation_fence_acknowledges_only_receipts_present_in_captured_input(tmp_path):
    binary = resolve_native_binary('codex', 'codex')
    version = subprocess.run([str(binary), '--version'], capture_output=True, text=True,
        check=True, timeout=10).stdout.strip()
    if version != 'codex-cli 0.167.0':
        pytest.skip('This receipt is limited to the explicitly qualified 0.167 protocol')
    bundled = subprocess.run([str(binary), 'debug', 'models', '--bundled'], capture_output=True,
        text=True, check=True, timeout=10)
    catalog = sanitize_codex_catalog(json.loads(bundled.stdout))
    model = next((item['slug'] for item in catalog['models'] if item['slug'] == 'gpt-6.1-sol'),
        catalog['models'][0]['slug'])
    home = tmp_path/'native'
    home.mkdir()
    (home/'.codex').mkdir()
    (home/'.claude').mkdir()
    workspace = home/'workspace'
    export_profiles(workspace, client='codex', python_executable=sys.executable)
    (workspace/'harness.toml').write_text('[harness]\ncompatibility=true\ngrants=["read","legacy"]\n')
    catalog_path = home/'models.json'
    catalog_path.write_text(json.dumps(catalog))
    mcp_script = home/'fixture_mcp.py'
    mcp_script.write_text('''from pathlib import Path
from harness.app import create_app
from harness.config import Config
from harness.context import TurnBudget
from harness.context.results import install_result_delivery
from harness.transports.mcp import make_server
runtime=create_app(Config.load(workspace=Path.cwd()),legacy=True)
install_result_delivery(runtime,budget=TurnBudget(total=258400))
make_server(runtime).run(transport='stdio')
''')
    calls = [{'id': 'fixture_'+str(index), 'type': 'function_call', 'call_id': 'fixture_call_'+str(index),
        'name': 'harness_capabilities', 'namespace': 'mcp__harness', 'arguments': '{}'} for index in range(3)]
    fixture = UsageFixture([], calls, 'Qualification locale terminée.', _welcome_line())
    fixture_server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _handler(fixture))
    thread = threading.Thread(target=fixture_server.serve_forever, daemon=True)
    thread.start()
    overrides = {'model_provider': 'offline_fixture',
        'model_providers.offline_fixture': {'name': 'Local fixture',
            'base_url': f'http://127.0.0.1:{fixture_server.server_port}/v1', 'wire_api': 'responses',
            'requires_openai_auth': False, 'request_max_retries': 0, 'stream_max_retries': 0},
        'model': model, 'model_catalog_json': str(catalog_path), 'model_reasoning_effort': 'medium',
        'projects': {str(workspace): {'trust_level': 'trusted'}}, 'web_search': 'disabled',
        'features.enable_request_compression': False, **{f'features.{key}': value for key, value in CODEX_FEATURES.items()},
        'mcp_servers.harness': {'command': sys.executable, 'args': ['-I', str(mcp_script)],
            'required': True, 'default_tools_approval_mode': 'approve'}}
    try:
        driven = asyncio.run(_drive(str(binary), overrides, home, workspace, 30, {'reasoning_effort': 'medium'}))
    finally:
        fixture_server.shutdown()
        thread.join(timeout=2)
        fixture_server.server_close()
    assert driven['returncode'] == 0
    t = NativeReceiptTracker(version=version, qualified=True)
    acknowledged = set()
    observed = []
    for frame in driven['notifications']:
        method, params = frame['method'], frame['params']
        item = params.get('item', {})
        if method == 'item/completed' and item.get('type') == 'mcpToolCall':
            t.completed(item.get('server'), item.get('result'))
        elif method == 'thread/tokenUsage/updated':
            ids = set(t.observe(params))
            count = params.get('tokenUsage', {}).get('total', {}).get('inputTokens')
            observed.append((count, ids))
            if ids:
                assert type(count) is int and count % 1000 == 0
                index = count//1000 - 1
                assert 0 <= index < len(fixture.requests)
                assert ids <= input_delivery_ids(fixture.requests[index])
                acknowledged |= ids
    all_delivered = set().union(*(input_delivery_ids(body) for body in fixture.requests))
    assert len(all_delivered) == 3 and acknowledged == all_delivered, observed


@pytest.mark.skipif(shutil.which('codex') is None, reason='No native binary is installed by tests')
def test_real_codex_empty_internal_continuation_adds_developer_context_without_a_user_message(tmp_path, monkeypatch):
    from harness.product.native_process import NativeRPC
    original_call = NativeRPC.call
    original_response = UsageFixture.response
    starts, requests = [], []
    marker = 'INTERNAL_REVIEW_FIXTURE_82ab'
    async def call(self, method, params=None):
        if method == 'turn/start':
            if starts:
                params = {**params, 'input': [], 'additionalContext': {'harness_methodology_review': {
                    'kind': 'application', 'value': marker + ' Reprends les vérifications manquantes puis termine.'}}}
            starts.append(params)
        return await original_call(self, method, params)
    def response(self, body):
        requests.append(body)
        return original_response(self, body)
    monkeypatch.setattr(NativeRPC, 'call', call)
    monkeypatch.setattr(UsageFixture, 'response', response)
    test_real_codex_generation_fence_acknowledges_only_receipts_present_in_captured_input(tmp_path)
    assert [len(params['input']) for params in starts] == [1, 0]
    current, previous = requests[-1]['input'], requests[-2]['input']
    internal = [item for item in current if marker in json.dumps(item)]
    assert len(internal) == 1 and internal[0]['role'] == 'developer'
    assert sum(item.get('role') == 'user' for item in current) == sum(item.get('role') == 'user' for item in previous)


@pytest.mark.skipif(shutil.which('codex') is None, reason='No native binary is installed by tests')
def test_real_codex_failed_canonical_receipt_is_also_acknowledged_when_in_model_input(tmp_path, monkeypatch):
    original_response = UsageFixture.response
    def response(self, body):
        self.calls[1] = {**self.calls[1], 'name': 'harness_read_result',
            'arguments': json.dumps({'result_id': 'f' * 32})}
        return original_response(self, body)
    monkeypatch.setattr(UsageFixture, 'response', response)
    test_real_codex_generation_fence_acknowledges_only_receipts_present_in_captured_input(tmp_path)
