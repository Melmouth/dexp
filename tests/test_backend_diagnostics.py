"""Invalid producer output is private operator material, never public proof data."""
from contextlib import closing
from copy import deepcopy
import json

import pytest

from harness.compat import LegacyBridge
from harness.context.results import install_result_delivery
from harness.core import Capability, Failure, Registry, Result, Runtime, Store, StoreError
from harness.core.store import digest


PRIVATE = 'PRIVATE_DRIVER_DIAGNOSTIC_SENTINEL_7a9e'


def assert_private(runtime, result, original, *, diagnostic=None):
    journal = runtime.store.get_call(result.call_id)['result']
    assert journal['backend_diagnostic'] == (diagnostic or {'schema_version': 1, 'data': original})
    assert PRIVATE in json.dumps(journal)
    public = result.to_dict()
    assert public['data'] is None
    assert 'backend_diagnostic' not in public
    assert PRIVATE not in json.dumps(public) and PRIVATE not in repr(result)
    assert result.error.details['backend_diagnostic_retained'] is True
    assert result.error.details['backend_diagnostic_sha256'] == digest(journal['backend_diagnostic'])
    for evidence in runtime.store.list_evidence(result.run_id):
        assert PRIVATE not in json.dumps(evidence)
        assert 'backend_diagnostic' not in evidence.get('data', {})
    delivery = install_result_delivery(runtime)
    page = delivery.read({'result_id': result.call_id, 'path': ''})
    assert PRIVATE not in json.dumps(page)
    with pytest.raises(StoreError) as denied:
        delivery.read({'result_id': result.call_id, 'path': '/backend_diagnostic'})
    assert denied.value.code == 'result_path_unavailable'


def test_invalid_write_schema_retains_exact_private_output_and_blocks_reexecution():
    registry = Registry()
    effects = []
    original = {'driver_detail': PRIVATE, 'actual': {'rows': [[123]], 'nullable': None}}
    registry.register(Capability('fixture.write', 'Controlled write',
        lambda args, context: effects.append('committed') or deepcopy(original),
        read_only=False, permission='write', output_schema={'type': 'object', 'required': ['expected']}))
    with closing(Store()) as store:
        runtime = Runtime(registry, store, grants=('read', 'write'))
        result = runtime.call('fixture.write', {}, idempotency_key='write-once')
        assert not result.ok and result.error.code == 'invalid_output_contract'
        assert_private(runtime, result, original)
        replay = runtime.call('fixture.write', {}, idempotency_key='write-once')
        assert replay.error.code == 'outcome_unknown' and effects == ['committed']


def test_invalid_worker_receipt_after_write_remains_private_and_uncertain(tmp_path, monkeypatch):
    # The fake process performs exactly one counted effect, then returns an
    # invalid typed protocol receipt. No SQL, shell worker or model is executed.
    effects = []
    typed = {'format': 'tool_result', 'schema_version': 1, 'tool': 'cost_set_price',
        'family': 'cost', 'status': 'completed', 'data': {'driver_detail': PRIVATE},
        'blocks': [], 'meta': {'executed': 'invalid-boolean'}}
    bridge = LegacyBridge(tmp_path / 'workspace')
    def faulty_service(*args, **kwargs):
        effects.append('committed')
        return Result(data=deepcopy(typed))
    monkeypatch.setattr(bridge.auxiliary, 'call', faulty_service)
    registry = Registry()
    bridge.register(registry)
    with closing(Store()) as store:
        runtime = Runtime(registry, store, grants=('read', 'legacy', 'legacy.write'))
        arguments = {'model_key': 'fixture-model', 'input_per_mtok': 1.2, 'output_per_mtok': 2.4}
        result = runtime.call('legacy.cost_set_price', arguments, idempotency_key='price-once')
        assert not result.ok and result.error.code == 'invalid_output_contract'
        assert_private(runtime, result, typed)
        replay = runtime.call('legacy.cost_set_price', arguments, idempotency_key='price-once')
        assert replay.error.code == 'outcome_unknown' and effects == ['committed']


def test_private_diagnostic_counts_towards_storage_ceiling():
    registry = Registry()
    diagnostic = {'schema_version': 1, 'data': {'driver_detail': PRIVATE, 'body': '漢' * 1000}}
    registry.register(Capability('fixture.read', 'Controlled invalid response',
        lambda args, context: Result(ok=False, error=Failure('legacy_protocol', 'Invalid response'),
            backend_diagnostic=diagnostic)))
    with closing(Store()) as store:
        runtime = Runtime(registry, store, max_result_bytes=256, max_stored_result_bytes=1024)
        result = runtime.call('fixture.read', {})
        assert result.error.code == 'result_storage_limit'
        assert result.error.details['backend_diagnostic_retained'] is False
        assert result.error.details['bytes'] > 1024
        assert 'backend_diagnostic' not in store.get_call(result.call_id)['result']
        assert PRIVATE not in json.dumps(result.to_dict())


def test_successful_results_never_cache_or_retain_an_accidental_private_diagnostic():
    registry = Registry()
    calls = []
    registry.register(Capability('fixture.read', 'Controlled response',
        lambda args, context: calls.append(1) or Result(data={'value': 7},
            backend_diagnostic={'schema_version': 1, 'data': PRIVATE}), cache_ttl=60))
    with closing(Store()) as store:
        runtime = Runtime(registry, store)
        first = runtime.call('fixture.read', {})
        second = runtime.call('fixture.read', {})
        assert first.ok and second.ok and second.cached and calls == [1]
        assert first.backend_diagnostic is None and second.backend_diagnostic is None
        assert 'backend_diagnostic' not in store.get_call(first.call_id)['result']
        assert PRIVATE not in json.dumps(store.get_call(second.call_id)['result'])


def test_public_serialization_does_not_traverse_private_objects_and_old_records_roundtrip():
    class PrivateObject(dict):
        def __deepcopy__(self, memo):
            pytest.fail('Public serialization traversed the private diagnostic')

    result = Result(data={'visible': True}, backend_diagnostic=PrivateObject(secret=PRIVATE))
    assert PRIVATE not in repr(result)
    assert result.to_dict() == Result(data={'visible': True}).to_dict()
    old = Result(ok=False, error=Failure('old_failure', 'Historical failure')).to_dict()
    assert Result.from_dict(old).to_dict() == old
    assert Result.from_dict(old).to_journal_dict() == old
    assert 'backend_diagnostic' not in old


def test_metadata_callbacks_do_not_receive_private_backend_material():
    seen = []
    registry = Registry()
    registry.register(Capability('fixture.read', 'Controlled invalid response',
        lambda args, context: Result(ok=False, error=Failure('legacy_protocol', 'Invalid response'),
            backend_diagnostic={'schema_version': 1, 'data': PRIVATE})))
    with closing(Store()) as store:
        def metadata(result, context):
            seen.append(result.backend_diagnostic)
            return {}
        result = Runtime(registry, store, result_metadata=metadata).call('fixture.read', {})
        assert not result.ok and seen == [None]
        assert PRIVATE in json.dumps(store.get_call(result.call_id)['result'])


def test_real_private_mcp_and_its_result_reader_cannot_expose_the_operator_diagnostic():
    from starlette.testclient import TestClient
    from harness.transports.mcp import make_server
    from mcp_protocol import initialize, rpc_result

    registry = Registry()
    effects = []
    registry.register(Capability('fixture.read', 'Controlled invalid response',
        lambda args, context: effects.append(1) or {'driver_detail': PRIVATE},
        output_schema={'type': 'object', 'required': ['expected']}))
    with closing(Store()) as store:
        runtime = Runtime(registry, store)
        install_result_delivery(runtime)
        token = 'local-diagnostic-qualification-token-123456789'
        server = make_server(runtime, transport='streamable-http', token=token)
        headers = {'Accept': 'application/json, text/event-stream', 'Authorization': 'Bearer ' + token}
        with TestClient(server.streamable_http_app(), base_url='http://127.0.0.1:8000') as client:
            initialize(client, headers)
            def call(name, arguments):
                raw = rpc_result(client.post('/mcp', headers=headers, json={'jsonrpc': '2.0',
                    'id': 2, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}}))
                assert PRIVATE not in json.dumps(raw)
                return raw.get('structuredContent') or json.loads(raw['content'][0]['text'])
            result = call('fixture_read', {})
            assert not result['ok'] and result['error']['code'] == 'invalid_output_contract'
            page = call('harness_read_result', {'result_id': result['call_id'], 'path': ''})
            assert page['ok'] and 'backend_diagnostic' not in page['data']['content']
            denied = call('harness_read_result', {'result_id': result['call_id'], 'path': '/backend_diagnostic'})
            assert not denied['ok'] and denied['error']['code'] == 'result_path_unavailable'
            assert effects == [1]
