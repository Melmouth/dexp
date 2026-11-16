"""Storage and model delivery are independent; reading never replays a source."""
from contextlib import closing
from copy import deepcopy
import json

import pytest

from harness.config import Config
from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Runtime, Store, StoreError
from harness.core.store import digest


def test_default_large_result_is_retained_and_pages_survive_restart_and_revocation(tmp_path):
    payload = {'rows': [{'id': i, 'text': 'é漢字' * 160} for i in range(1250)],
               'coverage': {'complete': False, 'reason': 'Declared source boundary'}}
    assert len(json.dumps(payload, ensure_ascii=False).encode()) > 1_000_000
    called = []
    registry = Registry()
    registry.register(Capability('example.big', 'Read', lambda args, ctx: called.append(1) or deepcopy(payload)))
    runtime = Runtime(registry, tmp_path/'runtime.db')
    result = runtime.call('example.big', {})
    assert result.ok and result.data['format'] == 'stored_result'
    assert result.delivery['original_retained'] is True and not result.delivery['complete']
    canonical = runtime.store.get_call(result.call_id)['result']
    assert canonical['data'] == payload
    assert digest(canonical) == result.delivery['journal_sha256']
    assert runtime.store.get_evidence(result.evidence_ids[-1])['data']['data'] == payload
    runtime.store.close()
    runtime = Runtime(registry, tmp_path/'runtime.db')
    try:
        delivery = install_result_delivery(runtime)
        rows = []; offset = 0
        while offset is not None:
            page = delivery.read({'result_id': result.call_id, 'path': '/data/rows',
                                  'offset': offset, 'limit': 200, 'fields': ['id']})
            rows.extend(page['content']); offset = page['next_offset']
        assert rows == [{'id': row['id']} for row in payload['rows']]
        assert called == [1]
        def denied(row, original):
            raise StoreError('permission_denied', 'Revoked')
        delivery.authorize_result = denied
        with pytest.raises(StoreError, match='Revoked'):
            delivery.read({'result_id': result.call_id, 'path': '/data'})
        assert called == [1]
    finally:
        runtime.store.close()


def test_large_mutation_replay_and_cache_keep_original_without_new_effects():
    registry = Registry(); called = []
    registry.register(Capability('example.write', 'Write', lambda a,c: called.append('write') or {'value': '漢'*1000},
        permission='write', read_only=False))
    registry.register(Capability('example.cached', 'Read', lambda a,c: called.append('read') or {'value': 'é'*1000},
        cache_ttl=60))
    with closing(Store()) as store:
        runtime = Runtime(registry, store, grants=('read','write'), max_result_bytes=512)
        written = runtime.call('example.write', {}, idempotency_key='once')
        replay = runtime.call('example.write', {}, idempotency_key='once')
        assert written.ok and replay.ok and replay.replayed and replay.call_id == written.call_id
        first = runtime.call('example.cached', {})
        second = runtime.call('example.cached', {})
        assert first.ok and second.ok and second.cached
        assert store.get_call(second.call_id)['result']['data'] == {'value': 'é'*1000}
        assert called == ['write','read']


def test_invalid_output_contract_retains_actual_output_and_mutation_stays_uncertain():
    registry = Registry(); effects = []
    registry.register(Capability('example.write','Write',lambda a,c: effects.append(1) or {'actual': 42},
        permission='write',read_only=False,output_schema={'type':'object','required':['expected']}))
    with closing(Store()) as store:
        runtime = Runtime(registry,store,grants=('write',))
        result = runtime.call('example.write',{},idempotency_key='once')
        assert not result.ok and result.error.code == 'invalid_output_contract'
        journal = store.get_call(result.call_id)['result']
        assert journal['data'] is None
        assert journal['backend_diagnostic'] == {'schema_version': 1, 'data': {'actual': 42}}
        assert 'backend_diagnostic' not in result.to_dict()
        retry = runtime.call('example.write',{},idempotency_key='once')
        assert retry.error.code == 'outcome_unknown' and effects == [1]


def test_explicit_storage_ceiling_does_not_claim_a_successful_complete_result():
    registry = Registry()
    registry.register(Capability('example.read','Read',lambda a,c: {'text':'漢'*1000}))
    with closing(Store()) as store:
        runtime = Runtime(registry,store,max_result_bytes=512,max_stored_result_bytes=1024)
        result = runtime.call('example.read',{})
        assert not result.ok and result.error.code == 'result_storage_limit'
        assert result.error.details['bytes'] > 1024 and len(result.error.details['sha256']) == 64
        assert store.get_call(result.call_id)['status'] == 'failed'


@pytest.mark.parametrize('policy', [
    {'inline_max_bytes':True}, {'stored_max_bytes':0}, {'unreviewed':1},
    {'inline_max_bytes':1024, 'stored_max_bytes':512}, {'stored_max_bytes':129*1024*1024}])
def test_invalid_operator_storage_policy_fails_closed(tmp_path,policy):
    with pytest.raises(ValueError):
        Config(tmp_path,tmp_path/'state',result_storage=policy)


def test_operator_storage_policy_loads_without_changing_the_call_budget(tmp_path):
    config = tmp_path/'harness.toml'
    config.write_text('[harness.result_storage]\ninline_max_bytes=4096\nstored_max_bytes=8388608\n')
    loaded = Config.load(config)
    assert loaded.max_calls == 0
    assert loaded.result_storage == {'inline_max_bytes':4096,'stored_max_bytes':8388608}


def test_cache_reuses_validated_backend_output_without_revalidating_server_metadata():
    registry=Registry();called=[]
    schema={'type':'object','properties':{'value':{'type':'integer'}},'required':['value'],'additionalProperties':False}
    registry.register(Capability('example.cached','Read',lambda a,c:called.append(1) or {'value':1},
        cache_ttl=60,output_schema=schema))
    with closing(Store()) as store:
        runtime=Runtime(registry,store,result_metadata=lambda r,c:{'assessment_facts':{'server':True}})
        first=runtime.call('example.cached',{})
        second=runtime.call('example.cached',{})
        assert first.ok and second.ok and second.cached
        assert first.data==second.data and called==[1]
        assert second.data['assessment_facts']=={'server':True}
        # A changed backend contract cannot inherit the earlier cache entry.
        schema['properties']['value']['type']='string'
        invalid=runtime.call('example.cached',{})
        assert invalid.error.code=='invalid_output_contract' and called==[1,1]
