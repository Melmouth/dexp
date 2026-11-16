"""Storage descriptors materialize the authorized receipt before model delivery."""
from copy import deepcopy
from dataclasses import replace

import pytest

from harness.context.results import _section, install_result_delivery
from harness.core import Capability, Registry, Runtime, StoreError
from harness.results import tool_result_schema


@pytest.fixture
def stored(tmp_path):
    effects=[]
    text='x'*(2*1024*1024)+'THE_EXACT_LAST_BLOCK'
    payload={'format':'tool_result','schema_version':1,'tool':'execute_sql','family':'query',
        'status':'completed','data':{},'blocks':[{'index':0,'label':'packet','status':'completed',
        'columns':['packet'],'rows':[[text]],'total':1,'truncated':False}],
        'meta':{'executed':True,'coverage':{'truncated':False},'limitations':[],'scope':{},
                'claim_availability':{'schema_version':1,'claims':{'observation':True}}}}
    registry=Registry()
    registry.register(Capability('fixture.large','Retained packet',lambda a,c:effects.append(1) or deepcopy(payload),
                                 output_schema=tool_result_schema('execute_sql')))
    runtime=Runtime(registry,tmp_path/'runtime.db',max_result_bytes=1_000_000)
    raw=runtime.call('fixture.large',{})
    assert raw.ok and raw.data['format']=='stored_result'
    assert raw.delivery['original_retained']
    delivery=install_result_delivery(runtime)
    yield runtime,delivery,raw,payload,effects
    runtime.store.close()


def test_real_two_megabyte_storage_descriptor_delivers_and_reads_tail_without_reexecution(stored):
    runtime,delivery,raw,payload,effects=stored
    before=deepcopy(runtime.store.get_call(raw.call_id))
    bounded=delivery.project('fixture.large',{},raw)
    assert bounded.ok and bounded.delivery['complete'] is False
    assert bounded.data.get('format')=='tool_result'
    offset=len(payload['blocks'][0]['rows'][0][0])-len('THE_EXACT_LAST_BLOCK')
    page=delivery.read({'result_id':raw.call_id,'path':'/data/blocks/0/rows/0/0',
        'offset':offset,'limit':100})
    assert page['content']=='THE_EXACT_LAST_BLOCK' and page['complete']
    assert page['source_reexecuted'] is False
    assert effects==[1] and runtime.store.get_call(raw.call_id)==before
    runtime.grants=frozenset()
    with pytest.raises(StoreError) as caught:
        delivery.project('fixture.large',{},raw)
    assert caught.value.code=='permission_denied'


@pytest.mark.parametrize('tamper',['id','hash','retained'])
def test_stored_descriptor_requires_exact_journal_and_call_binding(stored,tamper):
    _,delivery,raw,_,effects=stored
    raw=deepcopy(raw)
    if tamper=='id':raw.data['reference']['result_id']='0'*32
    elif tamper=='hash':raw.data['reference']['journal_sha256']='0'*64
    else:raw.delivery['original_retained']=False
    with pytest.raises(StoreError) as caught:
        delivery.project('fixture.large',{},raw)
    assert caught.value.code in {'result_reference_required','result_view_changed'}
    assert effects==[1]


def test_stored_descriptor_still_rechecks_authorized_view_after_projection(stored,monkeypatch):
    _,delivery,raw,_,effects=stored
    changed=[False]
    def authorize(row,result):
        return replace(result,data={'redacted':True},methodology=None) if changed[0] else result
    delivery.authorize_result=authorize
    original=delivery._project
    def race(*args,**kwargs):
        value=original(*args,**kwargs)
        changed[0]=True
        return value
    monkeypatch.setattr(delivery,'_project',race)
    with pytest.raises(StoreError) as caught:
        delivery.project('fixture.large',{},raw)
    assert caught.value.code=='result_view_changed' and effects==[1]


def test_array_descriptor_shows_bounded_first_object_fields_without_global_schema_claim():
    rows=[42,{'name':'x','outcome':'pass'}, {'different':'present only later'}]
    preview=_section(rows,'/data/checks')['item_fields_preview']
    assert preview=={'scope':'first_object','index':1,'fields':['name','outcome'],
                     'complete_for_object':True,'represents_entire_array':False}
    many=_section([{str(i):i for i in range(30)}],'/data/checks')['item_fields_preview']
    assert len(many['fields'])<=8 and many['complete_for_object'] is False
    assert 'available_fields' not in _section(rows,'/data/checks')
    assert 'item_fields_preview' not in _section([0]*8+[{'secret':'not scanned'}],'/data/checks')


def test_expression_descriptor_prioritizes_observed_content_keys_without_copying_code():
    sql={'operation_id':'op','name':'Step','connector':'etl','sql':'SELECT data FROM source '*4000,
         'sql_characters':96000,'sql_truncated':False,'sha256':'a'*64,'source_field':'compiled_code',
         'source_ref':'artifact:one','expression_role':'result','expression_index':0,'snapshot_id':'snap',
         'observed_at':'2026-11-12T00:00:00Z','provenance':{'ref':'artifact:one'}}
    preview=_section([sql],'/data/expressions')['item_fields_preview']
    assert preview['fields'][0]=='sql' and 'code' not in preview['fields'] and 'language' not in preview['fields']
    assert len(preview['fields'])<=8 and not preview['complete_for_object']
    dax={**sql,'sql':'','code':'SUM(Items[Amount]) '*4000,'language':'dax','code_characters':72000,
         'code_truncated':False,'code_offset':0,'code_offset_unit':'unicode_codepoints'}
    preview=_section([dax],'/data/expressions')['item_fields_preview']
    assert preview['fields'][:3]==['sql','code','language']
    assert dax['code'] not in str(preview) and sql['sql'] not in str(preview)
    assert not preview['represents_entire_array']


@pytest.mark.parametrize('mode',['mutation','cache'])
def test_storage_descriptor_preserves_replay_cache_flags_and_delivery_warnings(tmp_path,mode):
    effects=[]
    registry=Registry()
    registry.register(Capability('fixture.export','Large retained export',
        lambda a,c:effects.append(1) or {'generated':'x'*(2*1024*1024)},
        permission='write' if mode=='mutation' else 'read',read_only=mode!='mutation',
        cache_ttl=60 if mode=='cache' else 0,
        replay_warning=(lambda:'Prior export reused; no new write.') if mode=='mutation' else None))
    runtime=Runtime(registry,tmp_path/'runtime.db',grants={'read','write'})
    delivery=install_result_delivery(runtime)
    try:
        first=runtime.call('fixture.export',{},idempotency_key='export-once')
        assert first.data['format']=='stored_result'
        second=runtime.call('fixture.export',{},idempotency_key='export-once')
        second.warnings.append('Delivery-only qualification warning.')
        projected=delivery.project('fixture.export',{},second)
        assert projected.ok and effects==[1]
        assert projected.replayed is (mode=='mutation')
        assert projected.cached is (mode=='cache')
        assert 'Delivery-only qualification warning.' in projected.warnings
        if mode=='mutation':
            assert 'Prior export reused; no new write.' in projected.warnings
        original=runtime.store.get_call(second.call_id)['result']
        assert 'Delivery-only qualification warning.' not in original['warnings']
    finally:
        runtime.store.close()
