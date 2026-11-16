"""Actual connector measurements retain proofs without inventing SQL or coverage."""

from tools.compatibility_baseline import baseline_path
import ast
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from harness.compat import LegacyBridge
from harness.telemetry import evidence_ledger as ledger
from harness.telemetry import demonstrability_score as score
from harness.analysis.measure import mesuree
from harness.data import DataService, Source
from harness.graph import GraphSnapshot, Node, Provenance


DATE = '2026-01-01T00:00:00+00:00'


class ProfileConnector:
    name = 'custom'
    capabilities = frozenset({'discover', 'profile'})

    def __init__(self, extra=None, total=3):
        self.extra, self.total = extra or {}, total

    def discover(self):
        node = Node('data://custom/main/supplier', 'dataset', 'supplier', 'main',
                    {'columns': [{'name': 'id', 'type': 'integer'}]}, Provenance('fixture:profile'))
        return GraphSnapshot(self.name, 'one', DATE, (node,), ())

    def profile(self, resource):
        return {'resource': resource, 'row_count': self.total, 'columns': [{'name': 'id'}],
                'non_null': {'id': self.total}, 'observed_at': DATE, **self.extra}


def custom_bridge(tmp_path, connector):
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    service.ingest(connector.discover().to_dict())
    return LegacyBridge(tmp_path / 'workspace', data_service=service)


def records(bridge, name):
    with sqlite3.connect(bridge.state_path / 'evidence.sqlite3') as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute('SELECT * FROM ' + name + ' ORDER BY id')]


def test_actual_sqlite_profile_records_aggregate_coverage_and_exact_counts(tmp_path, monkeypatch):
    source = tmp_path / 'source.sqlite'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE supplier(id INTEGER, name TEXT)')
        db.executemany('INSERT INTO supplier VALUES (?, ?)', [(1, 'A'), (2, None), (3, 'C')])
    service = DataService(tmp_path / 'catalog', [Source('business', 'sqlite', str(source))])
    service.refresh('business')
    bridge = LegacyBridge(tmp_path / 'workspace', data_service=service)
    environment, session, current = dict(os.environ), ledger.session_id(), ledger.current_call_id()
    response = bridge.call('profile_table', {'schema': 'main', 'table': 'supplier', 'db': 'business'})
    assert response.ok and not response.warnings
    unchanged_environment = dict(os.environ) == environment
    assert unchanged_environment, 'Tracing must preserve the process environment'
    assert (ledger.session_id(), ledger.current_call_id()) == (session, current)
    call = records(bridge, 'tool_call')[0]
    assert (call['session_id'], call['call_id'], call['tool']) == (response.run_id, response.call_id, 'profile_table')
    evidence = records(bridge, 'evidence')
    assert len(evidence) == 1
    proof = evidence[0]
    assert proof['call_id'] == response.call_id and proof['db'] == 'business'
    assert proof['target'] == 'main.supplier' and proof['domain'] == 'sql'
    assert proof['sql'] == response.data['sql']
    assert proof['sql_sha256'] == hashlib.sha256(response.data['sql'].encode()).hexdigest()
    assert proof['row_count'] == 1 and proof['population'] == 3
    assert proof['coverage_known'] == 1 and proof['truncated'] == 0
    measurements = {row['metric']: row for row in records(bridge, 'measure')}
    assert measurements['profile.row_count']['value'] == 3
    assert measurements['profile.non_null.id']['value'] == 3
    assert measurements['profile.non_null.name']['value'] == 2
    assert measurements['profile.completeness_pct.name']['value'] == pytest.approx(200 / 3)
    assert all(row['measured'] == 1 and row['evidence_id'] == proof['id'] for row in measurements.values())
    monkeypatch.setattr(ledger, '_get_db_path', lambda: str(bridge.state_path / 'evidence.sqlite3'))
    info = score.score_information_loss(score.collect_information_loss([response.call_id]))
    assert info.measured and info.score == 100
    report = bridge.call('demonstrability_score', {'session_id': response.run_id})
    assert report.ok and '0/1 requêtes tronquées' in report.data['text']
    assert 'Aucune preuve SQL enregistrée' not in report.data['text']


@pytest.mark.parametrize('sql', [None, 'SELECT count(*) FROM main.supplier'])
def test_custom_profiles_keep_measures_without_inventing_sql_or_return_coverage(tmp_path, monkeypatch, sql):
    bridge = custom_bridge(tmp_path, ProfileConnector({'sql': sql} if sql is not None else None))
    result = bridge.call('profile_table', {'schema': 'main', 'table': 'supplier', 'db': 'custom'})
    assert result.ok and not result.warnings
    assert len(records(bridge, 'measure')) == 3
    evidence = records(bridge, 'evidence')
    if sql is None:
        assert evidence == []
        assert all(row['evidence_id'] is None for row in records(bridge, 'measure'))
    else:
        assert len(evidence) == 1 and evidence[0]['sql'] == sql
        assert evidence[0]['coverage_known'] == 0
        assert evidence[0]['row_count'] is None and evidence[0]['population'] is None
    monkeypatch.setattr(ledger, '_get_db_path', lambda: str(bridge.state_path / 'evidence.sqlite3'))
    information = score.score_information_loss(score.collect_information_loss([result.call_id]))
    assert not information.measured and information.verdict == 'N/A'
    if sql is None:
        assert 'ne prouve pas' in information.reason
    else:
        assert 'Couverture non observée' in information.details[0]


def test_empty_population_is_measured_zero_but_completeness_remains_unknown(tmp_path):
    bridge = custom_bridge(tmp_path, ProfileConnector(total=0))
    result = bridge.call('profile_table', {'schema': 'main', 'table': 'supplier', 'db': 'custom'})
    assert result.ok
    measures = {row['metric']: row for row in records(bridge, 'measure')}
    assert measures['profile.row_count']['value'] == 0 and measures['profile.row_count']['measured'] == 1
    ratio = measures['profile.completeness_pct.id']
    assert ratio['value'] is None and ratio['measured'] == 0 and ratio['reason']


def test_original_ledger_migrates_without_changing_existing_worker_receipts(tmp_path):
    original = baseline_path('scripts/data_analysis/evidence_ledger.py')
    parsed = ast.parse(original.read_text())
    schema = next(ast.literal_eval(node.value) for node in parsed.body if isinstance(node, ast.Assign)
                  and any(isinstance(target, ast.Name) and target.id == '_SCHEMA' for target in node.targets))
    path = str(tmp_path / 'old.sqlite')
    with sqlite3.connect(path) as db:
        db.executescript(schema)
        db.execute("INSERT INTO evidence(call_id,ts,domain,db,target,sql,row_count,truncated,population) "
                   "VALUES('old','2026-01-01','sql','warehouse','main.supplier','SELECT 1',1,0,1)")
    command = [sys.executable, '-I', '-c',
               'import sys; from harness.telemetry import evidence_ledger as ledger; '
               'ledger._connect(sys.argv[1])', path]
    with ThreadPoolExecutor(max_workers=3) as workers:
        results = list(workers.map(lambda _: subprocess.run(command, capture_output=True, text=True, timeout=15), range(3)))
    assert all(result.returncode == 0 for result in results), [result.stderr for result in results]
    ledger.record_evidence('new', 'sql', 'main.supplier', sql='SELECT 2', row_count=1,
                           population=1, db_path=path, strict=True)
    ledger.record_measure('new', 'count', mesuree(1), db_path=path, strict=True)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT call_id,sql,coverage_known FROM evidence ORDER BY id').fetchall() == [
            ('old', 'SELECT 1', 1), ('new', 'SELECT 2', 1)]
        assert db.execute('SELECT metric,value FROM measure').fetchall() == [('count', 1.0)]


def test_explicit_query_receipt_supplies_its_own_sql_without_a_second_copy(tmp_path):
    receipt = {'sql': 'SELECT count(*) FROM main.supplier', 'returned_rows': 1,
               'truncated': False, 'population': 3}
    bridge = custom_bridge(tmp_path, ProfileConnector({'query_evidence': receipt}))
    result = bridge.call('profile_table', {'schema': 'main', 'table': 'supplier', 'db': 'custom'})
    assert result.ok and result.data['sql'] == receipt['sql']
    assert records(bridge, 'evidence')[0]['coverage_known'] == 1


@pytest.mark.parametrize('properties,conflict', [({}, False), ({'columns': [{'name': 'id'}]}, True)])
def test_targeted_unknown_or_conflicting_schema_never_credits_later_table_access(tmp_path, monkeypatch, properties, conflict):
    connector = ProfileConnector()
    service = DataService(tmp_path / 'catalog', connectors=[connector])
    snapshot = connector.discover()
    service.ingest(replace(snapshot, nodes=(replace(snapshot.nodes[0], properties=properties),)).to_dict())
    if conflict:
        class Other(ProfileConnector):
            name = 'other'
        service.connector_registry.bind(Other())
        other = replace(snapshot.nodes[0], properties={'columns': [{'name': 'different'}]})
        service.ingest(GraphSnapshot('other', 'two', DATE, (other,), ()).to_dict())
    bridge = LegacyBridge(tmp_path / 'workspace', data_service=service)
    result = bridge.call('describe_schema', {'schema': 'main', 'table': 'supplier', 'db': 'custom'})
    assert result.ok and result.data['tables'][0]['schema_status'] == ('conflicting' if conflict else 'unknown')
    path = str(bridge.state_path / 'evidence.sqlite3')
    args = {'db': 'custom', 'schema': 'main', 'table': 'supplier'}
    ledger.record_tool_call('check_nulls', args, 'ok', session_id=result.run_id, db_path=path, strict=True)
    monkeypatch.setattr(ledger, '_get_db_path', lambda: path)
    observed = score.collect_provenance(result.run_id)
    assert observed.tables_queried == 1 and observed.tables_profiled == 0
    # Historical worker receipts have no canonical scope and retain their contract.
    ledger.record_tool_call('describe_schema', args, 'ok', session_id='old-session', db_path=path, strict=True)
    ledger.record_tool_call('check_nulls', args, 'ok', session_id='old-session', db_path=path, strict=True)
    original = score.collect_provenance('old-session')
    assert original.tables_profiled == original.tables_queried == 1


@pytest.mark.parametrize('change', [
    {'returned_rows': True}, {'returned_rows': -1}, {'returned_rows': 5_000_001},
    {'truncated': 'false'}, {'population': 4}, {'population': True},
    {'sql': 'SELECT different'}, {'extra': 'unsupported'},
])
def test_connector_query_receipts_are_validated_before_exposing_profile(tmp_path, change):
    sql = 'SELECT count(*) FROM main.supplier'
    receipt = {'sql': sql, 'returned_rows': 1, 'truncated': False, 'population': 3, **change}
    bridge = custom_bridge(tmp_path, ProfileConnector({'sql': sql, 'query_evidence': receipt}))
    result = bridge.call('profile_table', {'schema': 'main', 'table': 'supplier', 'db': 'custom'})
    assert not result.ok and result.error.code == 'profile_failed'
    assert records(bridge, 'evidence') == records(bridge, 'measure') == []


def test_partial_historical_ledger_write_is_explicit_and_never_reexecutes_source(tmp_path, monkeypatch):
    bridge = custom_bridge(tmp_path, ProfileConnector())
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError('Fixture write failure')
    monkeypatch.setattr(ledger, 'record_measure', unavailable)
    result = bridge.call('profile_table', {'schema': 'main', 'table': 'supplier', 'db': 'custom'})
    assert result.ok and any('not recorded in full' in warning for warning in result.warnings)
    assert len(records(bridge, 'tool_call')) == 1
    assert records(bridge, 'measure') == []


def test_large_integer_counts_keep_exact_observation_and_flag_real_storage_rounding(tmp_path):
    total = 2 ** 53 + 1
    bridge = custom_bridge(tmp_path, ProfileConnector(total=total))
    result = bridge.call('profile_table', {'schema': 'main', 'table': 'supplier', 'db': 'custom'})
    assert result.ok and not result.warnings
    count = next(row for row in records(bridge, 'measure') if row['metric'] == 'profile.row_count')
    assert count['approximate'] == 1
    assert json.loads(count['thresholds_json'])['observed_count'] == total


@pytest.mark.parametrize('operation', ['record_evidence', 'record_measure'])
def test_explicit_ledger_writes_support_strict_failure_without_changing_old_soft_api(monkeypatch, operation):
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError('Fixture ledger failure')
    monkeypatch.setattr(ledger, '_connect', unavailable)
    failures = []
    monkeypatch.setattr(ledger, '_marquer_degrade', failures.append)
    args = ('call', 'sql', 'main.supplier') if operation == 'record_evidence' else ('call', 'count', mesuree(0))
    method = getattr(ledger, operation)
    assert method(*args) is None
    with pytest.raises(sqlite3.OperationalError):
        method(*args, db_path='unused-explicit-path', strict=True)
    assert len(failures) == 2
