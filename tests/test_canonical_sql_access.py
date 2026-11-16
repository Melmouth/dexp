"""Large SQL stays inspectable through original ETL tools and journal references."""
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json

import pytest

from harness.compat import LegacyBridge
from harness.compat.canonical import CanonicalCompatibility, MAX_SCOPED_SQL_BYTES
from harness.context.results import install_result_delivery
from harness.core import Registry, Runtime
from harness.data import DataService
from harness.graph import SIGNAL_KEY, Edge, GraphSnapshot, Node, Provenance

from test_canonical_compat import OPERATION, RAW, TARGET, ingest, snapshot


def inspect(adapter, **arguments):
    result=adapter.call('etl_inspect_processor', {'processor_id': OPERATION, **arguments})
    assert result.ok, result.to_dict()
    return result.data


@pytest.mark.parametrize('size',[33000,126000,180000])
def test_scoped_inspection_retains_full_sql_after_aggregate_preview_limits(tmp_path,size):
    text='SELECT supplier_id FROM raw.suppliers;\n' + '/* observed business transformation */\n'*5000
    text=text[:size]
    service=DataService(tmp_path/'catalog')
    ingest(service,snapshot(sql=text))
    adapter=CanonicalCompatibility(service)
    summary=adapter.call('etl_get_sql', {'table': TARGET}).data['expressions'][0]
    assert summary['sql_truncated'] and len(summary['sql'])==32768
    assert summary['sql_continuation']['tool']=='etl_inspect_processor'
    selector=summary['sql_continuation']['arguments']
    detail=inspect(adapter)
    record=detail['expressions'][0]
    assert record['sql']==text and record['sql_characters']==len(text)
    assert not record['sql_truncated'] and record['sql_next_offset'] is None
    assert record['sha256']==hashlib.sha256(text.encode()).hexdigest()
    pieces=[]
    while selector:
        page=adapter.call('etl_inspect_processor',selector)
        assert page.ok,page.to_dict()
        pieces.append(page.data['expressions'][0]['sql'])
        selector=page.data['expressions'][0].get('sql_continuation',{}).get('arguments')
    assert ''.join(pieces)==text[32768:]
    assert len(json.dumps(detail,ensure_ascii=False).encode())<1_000_000
    lineage=adapter.call('etl_lineage',{'table':TARGET}).data
    assert text not in json.dumps(lineage,ensure_ascii=False)
    assert not lineage['truncated']


def test_scoped_sql_byte_budget_is_shared_but_all_unicode_pages_reconstruct_exactly(tmp_path):
    text='SELECT fournisseur;\n/*' + '🧬é漢字' * 70000 + '*/'
    service=DataService(tmp_path/'catalog')
    ingest(service,snapshot(sql=text))
    adapter=CanonicalCompatibility(service)
    record=inspect(adapter)['expressions'][0]
    assert record['sql_truncated']
    assert len(json.dumps(record['sql'],ensure_ascii=False).encode())<=MAX_SCOPED_SQL_BYTES
    pieces=[record['sql']]
    while record['sql_next_offset'] is not None:
        old_offset=record['sql_next_offset']
        response=adapter.call('etl_inspect_processor',record['sql_continuation']['arguments'])
        assert response.ok,response.to_dict()
        record=response.data['expressions'][0]
        assert record['sql_offset']==old_offset and record['sql_returned_characters']>0
        assert record['sql_offset_unit']=='unicode_codepoints'
        assert record['provenance']['ref']=='fixture:approved-artifact'
        pieces.append(record['sql'])
    assert ''.join(pieces)==text
    assert hashlib.sha256(''.join(pieces).encode()).hexdigest()==record['sha256']


def test_multiple_expressions_preserve_roles_and_have_independent_continuations(tmp_path):
    original=snapshot()
    expressions=[{'language':'sql','expression':'SELECT '+str(index)+';\n'+('SELECT supplier_id FROM raw.suppliers;\n'*6000)[:200000],
                  'name':f'step-{index}','role':role}
                 for index,role in enumerate(('precondition','result','postcondition'))]
    nodes=tuple(replace(node,properties={SIGNAL_KEY:{'version':1,'operation':{'kind':'transformation'}},
        'expressions':expressions}) if node.id==OPERATION else node for node in original.nodes)
    service=DataService(tmp_path/'catalog')
    ingest(service,replace(original,nodes=nodes))
    adapter=CanonicalCompatibility(service)
    detail=inspect(adapter)
    records=detail['expressions']
    assert len(records)==3 and records[-1]['sql_truncated']
    assert sum(len(json.dumps(row['sql'],ensure_ascii=False).encode()) for row in records)<=MAX_SCOPED_SQL_BYTES
    for index,record in enumerate(records):
        assert record['expression_index']==index and record['expression_role']==expressions[index]['role']
        request={'processor_id':OPERATION,'sql_selection':{
            'connector':record['connector'],'snapshot_id':record['snapshot_id'],
            'expression_index':index,'expected_sha256':record['sha256']}}
        pieces=[]
        while request:
            response=adapter.call('etl_inspect_processor',request)
            assert response.ok,response.to_dict()
            page=response.data['expressions'][0]
            pieces.append(page['sql'])
            request=page.get('sql_continuation',{}).get('arguments')
        assert ''.join(pieces)==expressions[index]['expression']


def test_same_operation_and_snapshot_ids_from_different_connectors_are_not_conflated(tmp_path):
    service=DataService(tmp_path/'catalog')
    for producer in ('first','second'):
        ingest(service,replace(snapshot(producer=producer,sql='SELECT '+producer+';\n'+'x'*40000),snapshot_id='shared'))
    adapter=CanonicalCompatibility(service)
    records=adapter.call('etl_get_sql',{'table':TARGET}).data['expressions']
    assert len(records)==2
    first,second=records
    wrong={**first['sql_continuation']['arguments'],'sql_selection':{
        **first['sql_continuation']['arguments']['sql_selection'],'expected_sha256':second['sha256']}}
    rejected=adapter.call('etl_inspect_processor',wrong)
    assert not rejected.ok and rejected.error.code=='sql_observation_pinned_unavailable'
    for record in records:
        page=adapter.call('etl_inspect_processor',record['sql_continuation']['arguments'])
        assert page.ok and page.data['expressions'][0]['connector']==record['connector']


def test_replaced_observation_and_unpinned_continuation_fail_explicitly(tmp_path):
    service=DataService(tmp_path/'catalog')
    ingest(service,snapshot(sql='SELECT original;\n'+'x'*40000))
    adapter=CanonicalCompatibility(service)
    request=adapter.call('etl_get_sql',{'table':TARGET}).data['expressions'][0]['sql_continuation']['arguments']
    no_hash={**request,'sql_selection':{key:value for key,value in request['sql_selection'].items() if key!='expected_sha256'}}
    rejected=adapter.call('etl_inspect_processor',no_hash)
    assert not rejected.ok and rejected.error.code=='sql_continuation_hash_required'
    service.ingest(replace(snapshot(sql='SELECT replacement;'),snapshot_id='new-revision',
        observed_at='2026-01-02T00:00:00Z').to_dict())
    rejected=adapter.call('etl_inspect_processor',request)
    assert not rejected.ok and rejected.error.code=='sql_observation_pinned_unavailable'


def test_expression_inventory_keeps_unlisted_sql_addressable_without_repeating_the_whole_catalog(tmp_path):
    original=snapshot()
    expressions=[{'language':'sql','expression':f'SELECT {index} FROM raw.suppliers;','name':f'item-{index}'}
        for index in range(80)]
    nodes=tuple(replace(node,properties={SIGNAL_KEY:{'version':1,'operation':{'kind':'transformation'}},
        'expressions':expressions}) if node.id==OPERATION else node for node in original.nodes)
    service=DataService(tmp_path/'catalog')
    ingest(service,replace(original,nodes=nodes))
    adapter=CanonicalCompatibility(service)
    report=inspect(adapter)
    assert len(report['expressions'])==50 and report['truncated']
    inventory=report['expression_inventory']['observations'][0]
    assert inventory['sql_expression_indices']==list(range(80))
    selected=inspect(adapter,sql_selection={'connector':inventory['connector'],
        'snapshot_id':inventory['snapshot_id'],'expression_index':70})
    assert selected['expressions'][0]['sql']==expressions[70]['expression']
    assert selected['expressions'][0]['sha256']==hashlib.sha256(expressions[70]['expression'].encode()).hexdigest()


def test_runtime_storage_frame_is_fitted_using_json_bytes_and_preserves_all_unicode_sql(tmp_path):
    text='SELECT fournisseur; /*'+'é漢字🧬'*60000+'*/'
    service=DataService(tmp_path/'catalog')
    ingest(service,snapshot(sql=text))
    registry=Registry()
    LegacyBridge(tmp_path/'workspace',data_service=service).register(registry)
    runtime=Runtime(registry,tmp_path/'runtime.sqlite3',grants=('legacy',),max_result_bytes=160000)
    try:
        request={'processor_id':OPERATION}
        pieces=[]
        while request:
            result=runtime.call('legacy.etl_inspect_processor',request)
            assert result.ok,result.to_dict()
            assert len(json.dumps(result.to_dict(),ensure_ascii=False,separators=(',',':')).encode())<160000
            record=result.data['expressions'][0]
            stored=runtime.store.get_call(result.call_id)['result']['data']['expressions'][0]
            assert stored['sql']==record['sql']
            assert record['sql_returned_characters']>0
            pieces.append(record['sql'])
            request=record.get('sql_continuation',{}).get('arguments')
        assert ''.join(pieces)==text
        assert hashlib.sha256(''.join(pieces).encode()).hexdigest()==record['sha256']
    finally:
        runtime.store.close()


@pytest.mark.parametrize('needle,source',[('strasse','Straße'),('i\u0307','İ'),('é漢字','é漢字')])
def test_sql_search_shows_late_match_context_with_exact_original_unicode_offsets(tmp_path,needle,source):
    prefix='SELECT supplier_id FROM raw.suppliers;\n'*3000
    text=prefix+'/* '+source+' : règle à examiner */'
    service=DataService(tmp_path/'catalog')
    ingest(service,snapshot(sql=text))
    adapter=CanonicalCompatibility(service)
    result=adapter.call('etl_search_sql',{'pattern':needle})
    assert result.ok,result.to_dict()
    match=result.data['matches'][0]
    context=match['match_context'][0]
    start=text.index(source)
    assert context['match_start']==start and context['match_end']==start+len(source)
    assert context['sql']==text[context['excerpt_start']:context['excerpt_end']]
    assert source in context['sql'] and context['match_fully_in_excerpt']
    assert len(context['sql'])<=1024 and context['source_sql_executed'] is False
    assert source not in match['expressions'][0]['sql']
    exact=adapter.call('etl_inspect_processor',context['inspect_match']['arguments'])
    assert exact.ok
    record=exact.data['expressions'][0]
    assert record['sql_offset']==context['excerpt_start'] and record['sha256']==context['sha256']
    assert source in record['sql']


def test_sql_match_context_limit_is_explicit_and_duplicate_fold_points_are_not_repeated(tmp_path):
    service=DataService(tmp_path/'catalog')
    text='/* ß, s, s, s, s */ SELECT supplier_id FROM raw.suppliers;'
    ingest(service,snapshot(sql=text))
    adapter=CanonicalCompatibility(service)
    report=adapter.call('etl_search_sql',{'pattern':'s'}).data
    context=report['matches'][0]['match_context']
    coverage=report['matches'][0]['match_context_coverage']
    assert len(context)==3 and len({(item['match_start'],item['match_end']) for item in context})==3
    assert coverage['additional_occurrences'] is True and coverage['complete'] is False
    assert report['truncated']
    absent=adapter.call('etl_search_sql',{'pattern':'unrecorded-condition'}).data
    assert absent['matches']==[] and absent['truncated'] is False


class FreshSqlSource:
    name='workflow'
    capabilities=frozenset({'discover','observe'})
    def __init__(self,text):
        self.text=text
        self.calls=0
    def document(self,revision,observed):
        provenance=Provenance('fixture:source-observation',method='declared')
        raw=Node(RAW,'dataset','suppliers','raw',provenance=provenance)
        target=Node(TARGET,'dataset','suppliers','mart',provenance=provenance)
        operation=Node(OPERATION,'operation','normalize',properties={'language':'sql','expression':self.text},provenance=provenance)
        # Deliberately noncanonical order proves coordinates match the actual
        # unfragmented object and the sorted fragmented representation.
        return GraphSnapshot(self.name,revision,observed,(target,operation,raw),(
            Edge('urn:read',RAW,OPERATION,'reads',provenance=provenance),
            Edge('urn:write',OPERATION,TARGET,'writes',provenance=provenance)))
    def discover(self):
        return self.document('stored','2026-01-01T00:00:00Z')
    def observe(self):
        self.calls+=1
        return self.document('live-'+str(self.calls),datetime.now(timezone.utc).isoformat())


@pytest.mark.parametrize('maximum,fragmented',[(1_000_000,False),(60000,True)])
def test_fresh_preview_references_complete_evidenced_sql_after_overlay_disappears(tmp_path,maximum,fragmented):
    text='SELECT fournisseur;\n'+'/* référentiel */\n'*4000
    connector=FreshSqlSource(text)
    service=DataService(tmp_path/'catalog',connectors=[connector])
    service.ingest(connector.discover().to_dict())
    registry=Registry()
    LegacyBridge(tmp_path/'workspace',data_service=service).register(registry)
    runtime=Runtime(registry,tmp_path/'runtime.sqlite3',grants=('legacy',),max_result_bytes=maximum)
    try:
        result=runtime.call('legacy.etl_get_sql',{'table':TARGET})
        assert result.ok,result.to_dict()
        record=result.data['expressions'][0]
        reference=record['sql_journal_reference']
        assert reference['tool']=='harness_read_result'
        assert reference['arguments']['result_id']==result.call_id
        assert reference['arguments']['evidence_id'] in result.evidence_ids
        entry=runtime.store.get_evidence(reference['arguments']['evidence_id'])
        assert (entry['source']=='connector.observation.fragment') is fragmented
        assert '_sql_locations' not in json.dumps(result.to_dict())
        reader=install_result_delivery(runtime)
        request={**reference['arguments'],'limit':16384}
        parts=[]
        while request:
            page=reader.read(request)
            assert page['source_reexecuted'] is False and page['freshness_rechecked'] is False
            parts.append(page['content'])
            request=({**request,'offset':page['next_offset'],'view_sha256':page['view_sha256']}
                     if page['next_offset'] is not None else None)
        assert ''.join(parts)==text
        assert hashlib.sha256(''.join(parts).encode()).hexdigest()==record['sha256']
        assert connector.calls==1
        # A pinned catalog read never obtains a replacement fresh observation.
        unavailable=runtime.call('legacy.etl_inspect_processor',{'processor_id':OPERATION,
            'sql_selection':{'connector':'workflow','snapshot_id':'live-1','expression_index':0,
                             'expected_sha256':record['sha256'],'offset':32768}})
        assert not unavailable.ok and unavailable.error.code=='sql_observation_pinned_unavailable'
        assert connector.calls==1
    finally:
        runtime.store.close()


def test_fresh_search_context_has_a_journal_reference_at_its_exact_source_position(tmp_path):
    text='SELECT supplier_id FROM raw.suppliers;\n'*3000+'/* condition_finale : Straße */'
    connector=FreshSqlSource(text)
    service=DataService(tmp_path/'catalog',connectors=[connector])
    service.ingest(connector.discover().to_dict())
    registry=Registry()
    LegacyBridge(tmp_path/'workspace',data_service=service).register(registry)
    runtime=Runtime(registry,tmp_path/'runtime.sqlite3',grants=('legacy',))
    try:
        result=runtime.call('legacy.etl_search_sql',{'pattern':'strasse'})
        assert result.ok,result.to_dict()
        context=result.data['matches'][0]['match_context'][0]
        reference=context['sql_journal_reference']
        assert reference['arguments']['result_id']==result.call_id
        assert reference['arguments']['evidence_id'] in result.evidence_ids
        page=install_result_delivery(runtime).read({**reference['arguments'],
            'offset':context['excerpt_start'],'limit':len(context['sql'])})
        assert page['content']==context['sql'] and 'Straße' in page['content']
        assert connector.calls==1 and page['source_reexecuted'] is False
    finally:
        runtime.store.close()
