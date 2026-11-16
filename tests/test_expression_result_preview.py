"""Field discovery is actionable without weakening authorized projections."""
from copy import deepcopy

import pytest

from harness.context.results import install_result_delivery
from harness.core import Capability,Registry,Runtime,StoreError


def rig(tmp_path,rows):
    effects=[]
    registry=Registry()
    registry.register(Capability('fixture.expressions','Observed code',
        lambda a,c:effects.append(1) or {'expressions':deepcopy(rows)}))
    runtime=Runtime(registry,tmp_path/'runtime.db')
    raw=runtime.call('fixture.expressions',{})
    return runtime,install_result_delivery(runtime),raw,effects


def sql_record():
    return {'operation_id':'operation','name':'Observed expression','connector':'etl','sql':'SELECT 42',
            'sql_characters':9,'sql_truncated':False,'sha256':'a'*64,'source_field':'compiled_code',
            'source_ref':'artifact:one','expression_role':'result','expression_index':0,'snapshot_id':'snapshot',
            'observed_at':'2026-11-12T00:00:00Z','provenance':{'method':'declared','ref':'artifact:one'}}


def test_sql_only_preview_shows_sql_and_refuses_unobserved_code_fields(tmp_path):
    runtime,delivery,raw,effects=rig(tmp_path,[sql_record()])
    original=deepcopy(runtime.store.get_call(raw.call_id))
    arguments={'result_id':raw.call_id,'path':'/data/expressions','limit':1}
    try:
        with pytest.raises(StoreError) as rejected:
            delivery.read({**arguments,'fields':['sql','code','language']})
        assert rejected.value.code=='result_field_unavailable'
        repaired=delivery.read(arguments)
        preview=repaired['section']['item_fields_preview']['fields']
        assert preview[0]=='sql' and 'code' not in preview and 'language' not in preview
        assert 'code' not in repaired['section']['field_coverage']['available_fields']
        projected=delivery.read({**arguments,'fields':['sql']})
        assert projected['content']==[{'sql':'SELECT 42'}]
        assert effects==[1] and runtime.store.get_call(raw.call_id)==original
    finally:runtime.store.close()


def test_mixed_expression_fields_keep_missing_keys_explicit_and_original_code_exact(tmp_path):
    sql=sql_record()
    dax={**sql,'sql':'','code':'SUM(Items[Amount])','language':'dax'}
    runtime,delivery,raw,effects=rig(tmp_path,[sql,dax])
    try:
        page=delivery.read({'result_id':raw.call_id,'path':'/data/expressions','fields':['sql','code','language']})
        assert page['section']['field_coverage']['available_fields'][:3]==['sql','code','language']
        assert page['content']==[{'sql':'SELECT 42'},{'sql':'','code':'SUM(Items[Amount])','language':'dax'}]
        assert page['missing_fields']==[{'index':0,'fields':['code','language']}]
        assert effects==[1] and raw.data['expressions']==[sql,dax]
    finally:runtime.store.close()
