"""The model reads captured public signals, including ephemeral observations."""
from copy import deepcopy

import pytest

from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Runtime, StoreError
from harness.data.observations import _record
from harness.graph import GraphSnapshot, Node, Provenance


@pytest.mark.parametrize('fragmented',[False,True])
def test_full_observation_is_reassembled_without_source_or_model_code(tmp_path,fragmented):
    observed='2026-01-01T00:00:00Z'
    sql='-- é漢字\nSELECT fournisseur FROM facture;\n'*220
    snapshot=GraphSnapshot('fixture','v1',observed,
        (Node('etl://fixture/operations/one','operation','one',
            properties={'expression':sql,'language':'sql'},provenance=Provenance('fixture:declared',method='declared')),),())
    calls=[]
    def handler(arguments,context):
        calls.append(arguments)
        collection=_record(snapshot,context)
        return {'sql':'only a preview','collection':collection,'sql_truncated':True}
    registry=Registry()
    registry.register(Capability('example.inspect','Recorded signal',handler))
    runtime=Runtime(registry,tmp_path/'journal.sqlite3',grants={'read'},
                    max_result_bytes=4096 if fragmented else 1000000)
    try:
        result=runtime.call('example.inspect',{})
        assert result.ok
        delivery=install_result_delivery(runtime)
        evidence_id=next(identifier for identifier in result.evidence_ids
                         if runtime.store.get_evidence(identifier)['source'].startswith('connector.observation'))
        parts,offset=[],0
        while offset is not None:
            page=delivery.read({'result_id':result.call_id,'evidence_id':evidence_id,
                'path':'/observation/nodes/0/properties/expression','offset':offset,'limit':16384})
            assert page['observation_sha256']==snapshot.digest
            assert page['observed_at']==snapshot.observed_at and not page['freshness_rechecked']
            parts.append(page['content'])
            offset=page['next_offset']
        assert ''.join(parts)==sql
        assert calls==[{}]
        stored=runtime.store.get_call(result.call_id)
        assert stored['result']['data']['sql']=='only a preview'
        with pytest.raises(StoreError) as error:
            delivery.read({'result_id':result.call_id,'evidence_id':result.evidence_ids[-1]})
        assert error.value.code=='observation_unavailable'
        foreign=runtime.store.record_evidence(result.run_id,None,{'unrelated':True},source='connector.observation')
        with pytest.raises(StoreError) as error:
            delivery.read({'result_id':result.call_id,'evidence_id':foreign})
        assert error.value.code=='evidence_scope_denied'
        denied=deepcopy(result)
        denied.evidence_ids=[]
        delivery.authorize_result=lambda row,current:denied
        with pytest.raises(StoreError) as error:
            delivery.read({'result_id':result.call_id,'evidence_id':evidence_id})
        assert error.value.code=='evidence_scope_denied'
    finally:
        runtime.store.close()


@pytest.mark.parametrize('path', [
    '/observation/nodes/0/properties/columns',
    '/observation/nodes/0/properties/columns/0',
])
def test_field_repair_keeps_observation_identity_and_view_without_reexecuting_source(tmp_path, path):
    snapshot = GraphSnapshot('fixture', 'v1', '2026-01-01T00:00:00Z',
        (Node('data://fixture/main/orders', 'dataset', 'orders', namespace='main',
              properties={'columns': [{'name': 'identifier', 'type': 'integer'}]},
              provenance=Provenance('fixture:declared', method='declared')),), ())
    calls = []
    def handler(arguments, context):
        calls.append(arguments)
        return {'collection': _record(snapshot, context)}
    registry = Registry()
    registry.register(Capability('example.inspect', 'Recorded signal', handler))
    runtime = Runtime(registry, tmp_path / 'journal.sqlite3', grants={'read'})
    try:
        result = runtime.call('example.inspect', {})
        evidence = next(identifier for identifier in result.evidence_ids
                        if runtime.store.get_evidence(identifier)['source'] == 'connector.observation')
        delivery = install_result_delivery(runtime)
        initial = delivery.read({'result_id': result.call_id, 'evidence_id': evidence, 'path': path})
        original = deepcopy(runtime.store.get_call(result.call_id))
        request = {'result_id': result.call_id, 'evidence_id': evidence, 'path': path,
                   'view_sha256': initial['view_sha256'], 'fields': ['name', 'data_type']}
        with pytest.raises(StoreError) as invalid:
            delivery.read(request)
        assert invalid.value.code == 'result_field_unavailable'
        repair = invalid.value.details['next_action']
        assert repair == {'name': 'harness_read_result', 'arguments': {
            'result_id': result.call_id, 'evidence_id': evidence, 'path': path,
            'view_sha256': initial['view_sha256'], 'limit': 1}}
        recovered = delivery.read(repair['arguments'])
        assert recovered['evidence_id'] == evidence
        assert recovered['view_sha256'] == initial['view_sha256']
        assert recovered['observation_sha256'] == snapshot.digest
        assert not recovered['source_reexecuted']
        assert 'data_type' not in str(recovered)
        assert runtime.store.get_call(result.call_id) == original and calls == [{}]
        denied = deepcopy(result)
        denied.evidence_ids = []
        delivery.authorize_result = lambda row, current: denied
        with pytest.raises(StoreError) as revoked:
            delivery.read(repair['arguments'])
        assert revoked.value.code == 'evidence_scope_denied'
        assert calls == [{}]
    finally:
        runtime.store.close()
