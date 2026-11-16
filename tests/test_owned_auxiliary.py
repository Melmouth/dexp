"""Owned services preserve storage, actor isolation and unavailable measurements."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import sqlite3

import pytest

from harness.access import SourceAccessPolicy
from harness.compat.auxiliary import CanonicalAuxiliary
from harness.results.contracts import validate_tool_result
from harness.telemetry.context import TelemetryContext, context_scope, current_context, current_actor, state_path


def adapter(tmp_path):
    return CanonicalAuxiliary(None, tmp_path, tmp_path / 'state', SourceAccessPolicy())


def test_nested_contexts_restore_after_failure_and_threads_are_isolated(tmp_path):
    left = TelemetryContext(tmp_path, tmp_path/'alice', 'alice')
    right = replace(left, state=tmp_path/'bob', actor_id='bob')
    assert current_context() is None
    with context_scope(left):
        with pytest.raises(RuntimeError), context_scope(right):
            assert current_actor() == 'bob'
            raise RuntimeError('fixture')
        assert current_actor() == 'alice'
        def observe(scope):
            with context_scope(scope):
                return current_actor(), str(state_path('evidence.sqlite3'))
        with ThreadPoolExecutor(2) as pool:
            values = list(pool.map(observe, [left,right]))
        assert [row[0] for row in values] == ['alice','bob']
        assert values[0][1] != values[1][1]
    assert current_context() is None
    with pytest.raises(ValueError):
        state_path('evidence.sqlite3')


def test_environment_cannot_seed_catalog_or_redirect_registry(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_CONTEXT_PACK', 'hlk')
    monkeypatch.setenv('COST_REGISTRY_PATH', str(tmp_path/'forbidden.sqlite3'))
    monkeypatch.setenv('HLK_EVIDENCE_PATH', str(tmp_path/'forbidden-evidence.sqlite3'))
    service = adapter(tmp_path)
    for name in ('km_stats','cost_lookup','demonstrability_score'):
        result = service.call(name,{})
        assert result.ok
        validate_tool_result(result.data)
    assert service.call('km_stats',{}).data['data']['stats']['summary']['total'] == 0
    assert service.call('cost_lookup',{}).data['data']['prices'] == []
    assert not (tmp_path/'forbidden.sqlite3').exists()
    assert not (tmp_path/'forbidden-evidence.sqlite3').exists()


def test_custom_sources_and_annotation_duplicate_are_lossless(tmp_path):
    service = adapter(tmp_path)
    args = dict(scope='table',db='custom-warehouse',schema_name='domain',table_name='orders',
        category='rule',content='A durable relation uses a shared business key.')
    first, second = service.call('doc_add',args),service.call('doc_add',args)
    assert first.ok and second.ok
    assert first.data['data']['mutation']['outcome'] == 'created'
    assert second.data['data']['mutation']['outcome'] == 'already_exists'
    fresh = adapter(tmp_path).call('doc_search',{'query':'durable','db':'custom-warehouse'})
    assert fresh.ok and len(fresh.data['data']['searches'][0]['matches']) == 1
    assert fresh.data['data']['searches'][0]['matches'][0]['content'] == args['content']


def test_usage_missing_is_unavailable_and_cost_mutation_survives_restart(tmp_path):
    service = adapter(tmp_path)
    missing = service.call('usage_report',{'days':0})
    assert not missing.ok and missing.data['status'] == 'unavailable'
    assert missing.error.code == 'usage_unavailable'
    write = service.call('cost_set_price',dict(model_key='custom-model',input_per_mtok=2,output_per_mtok=10,source='fixture'))
    assert write.ok
    read = adapter(tmp_path).call('cost_lookup',dict(model='custom-model'))
    assert read.ok and read.data['data']['price']['value']['per_mtok']['input'] == 2
    assert read.data['data']['price']['value']['source'] == 'fixture'
    unpriced = service.call('cost_lookup',dict(model='unknown'))
    assert unpriced.ok and unpriced.data['data']['price']['available'] is False
    assert 'zero' in unpriced.data['meta']['limitations'][0]


def test_homonymous_pair_paths_are_not_combined_between_sources(tmp_path):
    from harness.knowledge.join_store import JoinCatalog
    service = adapter(tmp_path)
    catalog=JoinCatalog(service.catalog_path)
    catalog.add('public','orders','key','public','customers','key','N:1',source_db='one',target_db='one')
    catalog.add('public','customers','other','public','countries','key','N:1',source_db='two',target_db='two')
    result = service.call('km_find_path',dict(source_table='orders',target_table='countries'))
    assert not result.ok and result.error.code == 'ambiguous_resource'


def test_health_unavailable_preserves_previous_evidence(tmp_path):
    service=adapter(tmp_path)
    created=service.call('km_add',dict(source_schema='public',source_table='orders',source_column='customer',
        target_schema='public',target_table='customers',target_column='id',cardinality='N:1'))
    assert created.ok
    with sqlite3.connect(service.catalog_path) as conn:
        conn.execute("UPDATE join_catalog SET healthy=1,health_details='previous evidence',last_checked_at='2026-01-01'")
    result=service.call('km_healthcheck',{})
    assert not result.ok
    with sqlite3.connect(service.catalog_path) as conn:
        assert conn.execute('SELECT healthy,health_details,last_checked_at FROM join_catalog').fetchone() == (1,'previous evidence','2026-01-01')
    assert 'previous evidence' not in json.dumps(result.to_dict())


@pytest.mark.parametrize('code',['run_closed','deadline_exceeded','permission_denied'])
def test_batch_control_failure_stops_remaining_searches_and_preserves_runtime_code(tmp_path,monkeypatch,code):
    from harness.core import StoreError
    from types import SimpleNamespace
    service=adapter(tmp_path);calls=[]
    def search(**arguments):
        calls.append(arguments['query'])
        raise StoreError(code,'Trusted runtime control failure')
    monkeypatch.setattr(service,'_index',lambda:SimpleNamespace(search=search))
    with pytest.raises(StoreError) as failure:
        service.call('search_columns_batch',{'queries':['first','must not run']})
    assert failure.value.code==code and calls==['first']


@pytest.mark.parametrize('code',['run_closed','deadline_exceeded','query_timeout'])
def test_health_control_failure_stops_before_other_relationships(tmp_path,monkeypatch,code):
    from harness.core import StoreError
    from harness.results.query_errors import QueryFailure
    from harness.knowledge.join_store import JoinCatalog
    from types import SimpleNamespace
    service=adapter(tmp_path);service.service=SimpleNamespace(path=tmp_path/'catalog.db',sources={'one':{}})
    catalog=JoinCatalog(service.catalog_path)
    for target in ('customers','suppliers'):
        catalog.add('main','orders','id','main',target,'id','N:1',source_db='one',target_db='one')
    calls=[]
    def interrupted(self,request):
        calls.append(request)
        raise QueryFailure(code) if code=='query_timeout' else StoreError(code,'Stopped')
    monkeypatch.setattr('harness.compat.query_broker.QueryDispatcher.execute',interrupted)
    with pytest.raises(StoreError) as failure:
        service.call('km_healthcheck',{})
    assert failure.value.code==code and len(calls)==1
    with sqlite3.connect(service.catalog_path) as database:
        assert database.execute('SELECT healthy FROM join_catalog').fetchall()==[(None,),(None,)]
