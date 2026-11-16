"""Source-specific quality settings and measurements through actual runtime ports."""
from contextlib import contextmanager
import sqlite3
from types import SimpleNamespace

import pytest

from harness.access import SourceAccessPolicy
from harness.analysis.settings import QualityRegistry
from harness.compat import LegacyBridge
from harness.compat.quality_observations import read_monitoring, score_inputs
from harness.data.service import DataService
from harness.data.sources import Source


@pytest.fixture
def quality(tmp_path):
    path = tmp_path / 'business.sqlite3'
    with sqlite3.connect(path) as connection:
        connection.executescript('''CREATE TABLE orders(id INTEGER, updated_at TEXT, _modified_date TEXT);
            INSERT INTO orders VALUES(1,'2020-01-01T00:00:00Z','2020-01-01T00:00:00Z');
            CREATE TABLE no_date(id INTEGER); INSERT INTO no_date VALUES(1);''')
    service = DataService(tmp_path / 'catalog', sources=[Source('business','sqlite',str(path))])
    service.refresh('business')
    bridge = LegacyBridge(tmp_path / 'workspace', data_service=service)
    return bridge, service, QualityRegistry(str(service.path))


def test_freshness_uses_requested_database_threshold_not_historical_default(quality):
    bridge, _, registry = quality
    registry.set_freshness_override('business', 'main', 'orders', 1, 2, 'fixture')
    registry.set_freshness_override('dwh', 'main', 'orders', 1_000_000, 2_000_000, 'wrong scope')
    result = bridge.call('check_freshness', {'schema':'main','table':'orders','date_column':'updated_at','db':'business'})
    assert result.ok, result.to_dict()
    assessment = result.data['measurements']['freshness_assessment']
    assert assessment['verdict'] == 'CRITIQUE'
    assert any('alerte 1.0h, critique 2.0h' in detail for detail in assessment['details'])


def test_generic_overview_is_unavailable_without_source_io(quality, monkeypatch):
    bridge, service, _ = quality
    monkeypatch.setattr(service.connector_registry.get('business'), 'relation_session',
        lambda: pytest.fail('No implicit monitoring source is authorized'))
    result = bridge.call('quality_overview', {'db':'business'})
    assert not result.ok and result.error.code == 'quality_monitoring_unavailable'


def test_missing_date_never_becomes_freshness_measurement_or_inferred_column(quality):
    bridge, _, _ = quality
    result = bridge.call('quality_score', {'schema':'main','table':'no_date','db':'business'})
    assert result.ok, result.to_dict()
    assert 'freshness' not in result.data['measurements']
    dimension = next(d for d in result.data['measurements']['quality']['dimensions'] if d['name']=='freshness')
    assert dimension['measured'] is False
    assert all('_modified_date' not in block.get('sql','') for block in result.data['blocks'])


def test_selected_date_is_read_on_selected_source_only(quality):
    bridge, _, _ = quality
    result = bridge.call('check_freshness', {'db':'business','schema':'main','table':'orders','date_column':'updated_at'})
    assert result.ok and result.data['db'] == 'business'
    observed = result.data['measurements']['freshness']
    assert observed['date_column'] == 'updated_at'
    assert observed['global_maximum_verified'] is True and observed['delay_hours'] > 0


def test_source_sql_failure_is_not_unmeasured_success(quality, monkeypatch):
    from harness.data.query_session import QuerySession
    bridge, _, _ = quality
    def broken(*args, **kwargs):
        raise sqlite3.OperationalError('private fixture SQL rejected')
    monkeypatch.setattr(QuerySession, 'query', broken)
    result = bridge.call('check_freshness', {'db':'business','schema':'main','table':'orders','date_column':'updated_at'})
    assert not result.ok and result.error.code == 'query_execution_failed'
    assert result.data['claim_availability']['claims']['freshness'] is False
    assert 'private fixture' not in str(result.to_dict())


def test_only_explicit_monitoring_mapping_selects_separate_source():
    from harness.quality_monitoring import FIELDS
    selected, statements = [], []
    class Session:
        snapshot_id = 'recorded-fixture-snapshot'
        receipts = []
        def query(self, sql, parameters=(), limit=1000):
            statements.append(sql)
            return {'columns':list(FIELDS), 'rows':[['main.orders','main','orders','Daily','OK',7,10,9]],
                'truncated':False}
    class Connector:
        name, query_dialect, capabilities = 'observability','postgres',{'relation_session'}
        @contextmanager
        def relation_session(self):
            yield Session()
    service = SimpleNamespace(access_policy=SourceAccessPolicy(),
        connector_registry=SimpleNamespace(get=lambda alias: selected.append(alias) or Connector()))
    rows, _, scope = read_monitoring(service, {'source':'observability','schema':'ops','table':'freshness',
        'columns':{'object_name':'object','updated_at':'at'}}, target=('main','orders'))
    fresh, volume = score_inputs(rows[0])
    assert fresh.delay_hours == 7 and volume.current_rows == 10
    assert selected == ['observability'] and '"ops"."freshness"' in statements[0]
    assert scope['source'] == 'observability' and 'dmt_suivi_prod' not in statements[0]


@pytest.mark.parametrize('tool,arguments,code', [
    ('quality_overview', {}, 'quality_monitoring_unavailable'),
    ('usage_session_cost', {'session_id':'not-an-accessible-session'}, 'usage_unavailable'),
    ('usage_report', {'days':0}, 'usage_unavailable'),
])
def test_semantic_unavailability_survives_runtime_boundary(tmp_path, tool, arguments, code):
    result = LegacyBridge(tmp_path).call(tool, arguments)
    assert not result.ok and result.error.code == code, result.to_dict()


def test_healthcheck_without_connector_fails_without_fabricating_checks(tmp_path):
    bridge = LegacyBridge(tmp_path)
    result = bridge.call('km_healthcheck', {}, grants=('legacy','legacy.write'), idempotency_key='empty-check')
    assert not result.ok
    assert result.error.code == 'source_unavailable'


def test_health_cli_returns_nonzero_on_measurement_errors_without_database_access(tmp_path, monkeypatch, capsys):
    import json
    import psycopg2
    import harness.app
    from harness.cli import main
    runtimes = []
    create = harness.app.create_app
    def configured(*args, **kwargs):
        runtime = create(*args, **kwargs)
        runtimes.append(runtime)
        from harness.knowledge.join_store import JoinCatalog
        catalog = JoinCatalog(str(runtime.data_service.path))
        catalog.add('main', 'orders', 'supplier_id', 'main', 'suppliers', 'id', 'N:1',
            source_db='unconfigured', target_db='unconfigured')
        return runtime
    monkeypatch.setattr(harness.app, 'create_app', configured)
    monkeypatch.setattr(psycopg2, 'connect', lambda *args, **kwargs: pytest.fail('No PostgreSQL source is configured'))
    (tmp_path / 'harness.toml').write_text('[harness]\ncompatibility=true\n'
        '[harness.authorization]\nmode="trusted"\n')
    try:
        status = main(['--workspace', str(tmp_path), '--legacy', '--grant', 'legacy.write',
            'call', 'legacy.km_healthcheck', '--args', '{}', '--idempotency-key', 'health-cli'])
        result = json.loads(capsys.readouterr().out)
        assert status == 1 and result['ok'] is False
        assert result['error']['code'] == 'measurement_unavailable'
    finally:
        for runtime in runtimes:
            runtime.store.close()
