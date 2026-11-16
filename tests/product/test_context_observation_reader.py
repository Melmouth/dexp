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
