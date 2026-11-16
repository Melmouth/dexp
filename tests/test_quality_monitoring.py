"""Operator quality mappings and real runtime policy; PostgreSQL responses are fixtures."""
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import pytest

from harness.access import SourceAccessPolicy
from harness.analysis.errors import AnalysisError
from harness.analysis.quality import QualityEngine
from harness.analysis.settings import QualityRegistry
from harness.compat.quality_observations import read_monitoring, score_inputs, overview
from harness.quality_monitoring import (
    FIELDS, MAX_OVERVIEW_ROWS, monitoring_query, monitoring_rows, validate_quality_monitoring,
)


def test_referential_health_does_not_mix_homonymous_sources_or_other_join_ends(tmp_path):
    import sqlite3
    from harness.analysis.quality_history import relationship_history
    from harness.data import DataService, Source
    from harness.relations.store import RelationStore
    path = tmp_path / 'source.sqlite3'
    with sqlite3.connect(path) as database:
        database.executescript('CREATE TABLE orders(id INTEGER); CREATE TABLE suppliers(id INTEGER); '
            'CREATE TABLE unrelated(id INTEGER);')
    service = DataService(tmp_path / 'catalog', [Source(alias, 'sqlite', str(path))
        for alias in ('business', 'homonymous')])
    service.refresh('business'); service.refresh('homonymous')
    selected = None
    for alias, table, healthy in [('business', 'orders', True),
            ('homonymous', 'orders', False), ('business', 'unrelated', False)]:
        definition = {'schema_version': 1, 'name': alias + '-' + table,
            'source': f'data://{alias}/main/{table}', 'target': f'data://{alias}/main/suppliers',
            'keys': [{'source': 'id', 'target': 'id'}],
            'provenance': {'method': 'declared', 'ref': 'scope-fixture'}}
        record = service.relationships.save(definition)
        if healthy:
            selected = record['id']
        report = {'relation_revision': record['revision'], 'status': 'valid' if healthy else 'invalid',
            'ok': healthy, 'measurements': {'source_matches': {'rows': 10,
                'unmatched_rows': 0 if healthy else 10}}}
        with service._connect() as database:
            RelationStore(database).record_validation(record['id'], record['revision'], report)
    result, _ = relationship_history(service, 'data://business/main/orders', QualityEngine(None))
    assert [item['relation_id'] for item in result['observations']] == [selected]
    assert result['measured_relations'] == 1 and result['historical_score']['score'] == 100
    assert result['counted_in_current_quality_score'] is False


SOURCES = {'business': {'driver': 'postgres', 'dsn_env': 'BUSINESS_DSN'},
           'observability': {'driver': 'postgres', 'dsn_env': 'OBSERVABILITY_DSN'}}
MAPPING = {'source': 'observability', 'schema': 'monitoring', 'table': 'load_log',
           'columns': {'schema_name': 'target_schema', 'table_name': 'target_table',
                       'updated_at': 'finished_at', 'frequency': 'cadence', 'row_count': 'records'},
           'filters': {'source_alias': 'business', 'is_current': True}}


def row(*, schema='public', table='orders', delay=Decimal('36'), count=10, previous=None):
    return (None, schema, table, 'Daily', None, delay, count, previous)


def test_configuration_is_detached_and_never_resolves_environment_or_connects(monkeypatch):
    import os
    import socket
    monkeypatch.setattr(os, 'getenv', lambda *args: pytest.fail('No credential lookup during validation'))
    monkeypatch.setattr(socket, 'create_connection', lambda *args: pytest.fail('No connection during validation'))
    settings = deepcopy(MAPPING)
    normalized = validate_quality_monitoring({'business': settings}, SOURCES)
    settings['columns']['updated_at'] = 'changed'
    assert normalized['business']['columns']['updated_at'] == 'finished_at'



@pytest.mark.parametrize('change', [
    {'source': 'missing'}, {'source': 'non_sql'}, {'schema': ''}, {'table': 'x\x00y'},
    {'columns': {}}, {'columns': {'updated_at': 'date', 'schema_name': 'namespace'}},
    {'columns': {'updated_at': 'date', 'object_name': 'name', 'table_name': 'table'}},
    {'columns': {'updated_at': 'date', 'object_name': 'name', 'free_sql': 'SELECT 1'}},
    {'columns': {'updated_at': 'é' * 32, 'object_name': 'name'}},
    {'filters': []}, {'filters': {'current': None}}, {'filters': {'current': 1.5}},
    {'filters': {'current': 'bad\x00value'}}, {'query': 'SELECT * FROM unknown'},
])
def test_invalid_operator_mappings_fail_closed(change):
    settings = deepcopy(MAPPING)
    settings.update(change)
    with pytest.raises(ValueError):
        validate_quality_monitoring({'business': settings}, {**SOURCES, 'non_sql': {'driver': 'sqlite'}})



def test_target_is_an_existing_postgresql_alias_and_monitoring_is_explicit():
    assert validate_quality_monitoring({}, SOURCES) == {}
    with pytest.raises(ValueError, match='declared PostgreSQL'):
        validate_quality_monitoring({'unknown': MAPPING}, SOURCES)
    with pytest.raises(ValueError, match='table keyed'):
        validate_quality_monitoring([], SOURCES)



def test_select_quotes_all_mapped_identifiers_and_filter_literals():
    settings = deepcopy(MAPPING)
    settings.update(schema='Custom schema', table='my"loads')
    settings['columns']['updated_at'] = 'date chargée'
    settings['filters'] = {'filter"name': "some'\\value", 'current': False, 'sequence': 7}
    sql = monitoring_query(settings)
    assert 'FROM "Custom schema"."my""loads"' in sql
    assert 'CURRENT_TIMESTAMP - "date chargée"' in sql
    assert '"filter""name" = E\'some\'\'\\\\value\'' in sql
    assert '"current" = FALSE' in sql and '"sequence" = 7' in sql
    assert sql.endswith(f'LIMIT {MAX_OVERVIEW_ROWS + 1}')
    assert 'date_dernier_update' not in sql and 'fl_cour' not in sql



def test_separate_and_qualified_object_names_support_targeted_collection():
    sql = monitoring_query(MAPPING, target=('public', 'orders'))
    assert '"target_schema" = E\'public\'' in sql and '"target_table" = E\'orders\'' in sql
    assert sql.endswith('LIMIT 2')
    combined = {**MAPPING, 'columns': {'object_name': 'resource', 'updated_at': 'loaded'}}
    sql = monitoring_query(combined, target=('public', 'orders'))
    assert '"resource" = E\'public.orders\'' in sql
    observations = monitoring_rows(list(FIELDS), [('public.orders', None, None, None, None, None, None, None)])
    assert observations[0]['schema_name'] == 'public' and observations[0]['delay_hours'] is None



@pytest.mark.parametrize('observation', [row(delay=float('nan')), row(delay=True), row(delay=-1), row(count=-1),
                                          row(count=Decimal('1.2')), row(count=True), row(table=None)])
def test_malformed_observations_are_explicit_failures(observation):
    with pytest.raises(ValueError):
        monitoring_rows(list(FIELDS), [observation])



def test_previous_count_requires_current_count_and_refuses_invalid_observations():
    config = {**MAPPING, 'columns': {'updated_at': 'at', 'object_name': 'name', 'previous_row_count': 'old'}}
    with pytest.raises(ValueError, match='requires row_count'):
        validate_quality_monitoring({'business': config}, SOURCES)
    with pytest.raises(ValueError, match='nonnegative integers'):
        monitoring_rows(list(FIELDS), [row(previous=-2)])



class RecordedMonitoring:
    """The source-session port records only explicit SQL against its alias."""
    name, query_dialect, capabilities = 'observability','postgres',{'relation_session'}
    def __init__(self):
        self.rows, self.calls, self.error = [row()], [], None
    @contextmanager
    def relation_session(self):
        owner = self
        class Session:
            snapshot_id, receipts = 'recorded-monitoring', []
            def query(self, sql, parameters=(), limit=1000):
                owner.calls.append((sql,owner.name,limit))
                if owner.error is not None:
                    raise owner.error
                return {'columns':list(FIELDS),'rows':owner.rows[:limit],'truncated':len(owner.rows)>limit}
        yield Session()


@pytest.fixture
def quality(tmp_path):
    registry = QualityRegistry(str(tmp_path/'quality.sqlite3'))
    registry.set_freshness_override('business','public','orders',12,24,'fixture')
    connector = RecordedMonitoring()
    service = SimpleNamespace(access_policy=SourceAccessPolicy(),connector_registry=SimpleNamespace(
        get=lambda alias: connector if alias=='observability' else pytest.fail('Unexpected source selected')))
    mapping = deepcopy(MAPPING)
    return SimpleNamespace(service=service,registry=registry,source=connector,mapping=mapping,
        overview=partial(overview,service,'business',mapping,registry),
        read=partial(read_monitoring,service,mapping,target=('public','orders')))


def test_real_quality_engine_uses_configured_observations_without_fabricating_global_grade(quality):
    result = quality.overview()
    assert result.ok and 'public.orders' in result.data['text'] and 'CRITIQUE' in result.data['text']
    assert '25%' in result.data['text'] and 'Score moyen : non calculable' in result.data['text']
    report = result.data['data']['reports'][0]
    assert report['global_score'] is None and report['coverage'] == .25
    assert len(quality.source.calls)==1 and quality.source.calls[0][1:]==('observability',501)
    assert '"source_alias" = E\'business\'' in quality.source.calls[0][0]


def test_missing_measurement_never_becomes_current_or_zero_rows(quality):
    quality.source.rows=[row(delay=None,count=None)]
    result=quality.overview()
    assert result.ok and result.data['data']['reports'][0]['coverage']==0
    values,_,_=quality.read()
    assert score_inputs(values[0])==(None,None)


def test_configured_freshness_has_no_business_date_fallback(quality):
    quality.source.rows=[]
    values,_,_=quality.read()
    assert values==[] and score_inputs(None)==(None,None)
    assert len(quality.source.calls)==1


def test_targeted_freshness_preserves_typed_hours_and_scope(quality):
    values,_,_=quality.read()
    fresh,_=score_inputs(values[0])
    assert fresh.delay_hours==36 and fresh.frequency=='Daily'
    assert quality.source.calls[0][1:]==('observability',2)
    quality.source.rows=[row(table='another')]
    with pytest.raises(AnalysisError,match='outside the requested'):
        quality.read()


@pytest.mark.parametrize('denied',['business','observability'])
def test_both_target_and_monitoring_source_must_pass_gate_before_sql(quality,denied):
    quality.service.access_policy=SourceAccessPolicy({denied:'production'})
    with pytest.raises(PermissionError):
        quality.overview()
    assert not quality.source.calls


def test_alias_does_not_inherit_another_environments_monitoring(quality):
    result=overview(quality.service,'business_preprod',None,quality.registry)
    assert not result.ok and result.error.code=='quality_monitoring_unavailable'
    assert not quality.source.calls


def test_bounded_overview_discloses_coverage_before_output_truncation(quality):
    quality.source.rows=[row(table=f'orders_{index:03}') for index in range(501)]
    result=quality.overview()
    assert result.ok and len(result.data['data']['reports'])==500
    assert result.data['meta']['coverage']['truncated'] is True
    assert any('not a global severity ranking' in text for text in result.data['meta']['limitations'])


def test_duplicate_observations_do_not_make_random_freshness_selection(quality):
    quality.source.rows=[row(delay=1),row(delay=100)]
    for read in (quality.overview,quality.read):
        with pytest.raises(ValueError,match='duplicate current observations'):
            read()


def test_query_failures_are_not_reported_as_empty_or_healthy(quality):
    quality.source.error=RuntimeError('PRIVATE_SOURCE_DIAGNOSTIC')
    for read in (quality.overview,quality.read):
        with pytest.raises(AnalysisError) as error:
            read()
        assert error.value.code=='query_execution_failed'
        assert 'PRIVATE' not in str(error.value)


def test_operator_toml_reaches_runtime_and_cannot_bypass_monitoring_gate(tmp_path,monkeypatch):
    from dataclasses import replace
    from pathlib import Path
    import socket
    from harness.app import create_app
    from harness.config import Config
    from harness.connectors import SqlConnector
    config_path=tmp_path/'harness.toml'
    config_path.write_text((Path(__file__).parents[1]/'examples/quality-monitoring.toml').read_text())
    config=Config.load(config_path)
    source=RecordedMonitoring()
    @contextmanager
    def session(connector):
        assert connector.name=='observability'
        with source.relation_session() as value:
            yield value
    monkeypatch.setattr(SqlConnector,'relation_session',session)
    monkeypatch.setattr(socket,'create_connection',lambda *a,**k:pytest.fail('No real source is authorized'))
    for options,expected in (({},None),({'protected_sources':{'observability':'business'}},'access_denied'),
        ({'quality_monitoring':{}},'quality_monitoring_unavailable'),({'grants':('read',)},'permission_denied')):
        runtime=create_app(replace(config,**options))
        try:
            result=runtime.call('legacy.quality_overview',{'db':'business'})
            if expected is None:
                assert result.ok,result.to_dict()
                assert result.data['data']['reports'][0]['table']=='orders'
            else:
                assert not result.ok and result.error.code==expected,result.to_dict()
        finally:
            runtime.store.close()
    assert len(source.calls)==1 and '"finished_at"' in source.calls[0][0]
    assert '"ops"."table_loads"' in source.calls[0][0]


def test_volume_uses_only_explicit_comparable_reference_and_preserves_unknown(quality):
    quality.mapping['columns']['previous_row_count']='comparable_records'
    quality.source.rows=[row(count=100,previous=125)]
    values,_,_=quality.read();_,volume=score_inputs(values[0])
    assert volume.current_rows==100 and volume.previous_rows==125
    assert '"comparable_records" AS "previous_row_count"' in quality.source.calls[0][0]
    for rows in ([row(count=None,previous=10)],[]):
        quality.source.rows=rows
        values,_,_=quality.read()
        assert score_inputs(values[0] if values else None)[1] is None


def test_volume_does_not_swallow_source_gate_or_query_errors(quality):
    quality.service.access_policy=SourceAccessPolicy({'observability':'production'})
    with pytest.raises(PermissionError):quality.read()
    assert not quality.source.calls
    quality.service.access_policy=SourceAccessPolicy()
    quality.source.error=RuntimeError('private unavailable')
    with pytest.raises(AnalysisError):quality.read()


def test_generic_volume_reference_does_not_invent_yesterdays_date(quality):
    quality.source.rows=[row(count=100,previous=125)]
    values,_,_=quality.read();_,volume=score_inputs(values[0])
    dimension=QualityEngine(quality.registry).score_volume(volume)
    assert volume.reference_label=='référence configurée'
    assert dimension.measured and dimension.verdict=='OK' and 'J-1' not in str(dimension.details)
    quality.source.rows=[row(count=100)]
    values,_,_=quality.read();_,volume=score_inputs(values[0])
    dimension=QualityEngine(quality.registry).score_volume(volume)
    assert not dimension.measured and 'référence configurée' in dimension.reason


def test_overview_uses_available_reference_without_claiming_other_dimensions(quality):
    quality.source.rows=[row(count=100,previous=125)]
    result=quality.overview();report=result.data['data']['reports'][0]
    assert report['coverage']==.40 and report['global_score'] is None
    assert {d['name'] for d in report['dimensions'] if d['measured']}=={'freshness','volume'}


@pytest.mark.parametrize('start,end',[(False,False),(True,False),(False,True),(True,True)])
@pytest.mark.parametrize('alias',['business','dwh'])
def test_absent_temporal_convention_never_proves_non_scd2(start,end,alias):
    from harness.connectors.postgres_analysis import PostgresAnalysis
    from tests.test_analytical_read_plans import RecordedPostgres
    class Session(RecordedPostgres):
        def columns(self,*args):
            return [{'name':n,'type':'timestamp'} for n in ['id']+
                (['_record_start_date'] if start else [])+(['_record_end_date'] if end else [])]
        def query(self,sql,parameters=(),limit=1000):
            self.statements.append(sql)
            return {'columns':['total_rows','incoherent_dates'],'rows':[[3,0]],'truncated':False}
    session=Session();analysis=PostgresAnalysis(session,alias,'public','orders',f'data://{alias}/public/orders',None)
    result=analysis.consistency()
    if start and end:
        assert result.is_scd2 and result.dates_checked
    else:
        assert result is None and not session.statements


def test_completeness_current_filter_does_not_depend_on_historical_alias(tmp_path):
    import sqlite3
    from harness.data import Source
    from harness.data.query_session import query_session
    from harness.connectors.sqlite_analysis import SqliteAnalysis
    path=tmp_path/'business.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript('''CREATE TABLE orders(amount REAL,_record_end_date TEXT);
            INSERT INTO orders VALUES(12,NULL),(NULL,NULL),(99,'2020-01-01');''')
    with query_session(Source('business','sqlite',str(path))) as session:
        analysis=SqliteAnalysis(session,'business','main','orders','data://business/main/orders',None)
        total,rates=analysis.completeness(['amount'])
        assert total==2 and rates=={'amount':50}
        assert 'WHERE "_record_end_date" IS NULL' in session.receipts[0]['sql']
