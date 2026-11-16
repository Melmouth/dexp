"""Metadata adapters and SQL workers share history without inventing SQL proof."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
import sqlite3
from types import SimpleNamespace

import pytest

from harness.compat import LegacyBridge
from harness.compat.tracing import invoke_canonical
from harness.core import Result
from harness.data import DataService
from harness.graph import GraphSnapshot, Node, Provenance


class Catalog:
    name = 'fixture'
    capabilities = frozenset({'discover'})

    def discover(self):
        pytest.fail('Tracing must never discover sources')


@pytest.fixture
def bridge(tmp_path):
    service = DataService(tmp_path / 'catalog', connectors=[Catalog()])
    nodes = tuple(Node(f'data://warehouse/silver/{name}', 'dataset', name, 'silver',
        {'columns': [{'name': 'id', 'type': 'integer'}]}, Provenance('fixture:approved'))
        for name in ('suppliers', 'orders', 'products', 'invoices', 'items'))
    service.ingest(GraphSnapshot('fixture', 'revision', '2026-01-01T00:00:00Z', nodes, ()).to_dict())
    return LegacyBridge(tmp_path / 'workspace', data_service=service)


def rows(bridge):
    with sqlite3.connect(bridge.state_path / 'evidence.sqlite3') as connection:
        connection.row_factory = sqlite3.Row
        # This fixture asserts the order of persisted calls, not wall-clock
        # monotonicity (the host clock can be corrected during a local test).
        return [dict(row) for row in connection.execute('SELECT * FROM tool_call ORDER BY rowid')]


def access(bridge, run_id, *, table='suppliers', db='warehouse', tool='check_nulls', status='ok'):
    from harness.telemetry import evidence_ledger as ledger
    return ledger.record_tool_call(tool, {'db': db, 'schema': 'silver', 'table': table}, status,
        session_id=run_id, db_path=str(bridge.state_path / 'evidence.sqlite3'), strict=True)


def provenance(bridge, monkeypatch, run_id, **kwargs):
    from harness.telemetry import evidence_ledger as ledger
    from harness.telemetry.demonstrability_score import collect_provenance
    monkeypatch.setattr(ledger, '_get_db_path', lambda: str(bridge.state_path / 'evidence.sqlite3'))
    return collect_provenance(run_id, **kwargs)


def test_canonical_metadata_and_graph_keep_runtime_identities_without_sql_proof(bridge):
    first = bridge.call('describe_schema', {'schema': 'silver'})
    second = bridge.call('etl_snapshot_info', {}, run_id=first.run_id)
    failed = bridge.call('describe_schema', {'schema': 'absent'}, run_id=first.run_id)
    assert first.ok and second.ok and not failed.ok
    records = rows(bridge)
    assert [(row['call_id'], row['session_id'], row['tool'], row['status']) for row in records] == [
        (first.call_id, first.run_id, 'describe_schema', 'ok'),
        (second.call_id, first.run_id, 'etl_snapshot_info', 'ok'),
        (failed.call_id, first.run_id, 'describe_schema', 'error')]
    scope = json.loads(records[0]['args_json'])['_observed_scope']['tables']
    assert len(scope) == 5  # The legacy list summarizer must not erase scopes >3.
    assert '_observed_scope' not in json.loads(records[1]['args_json'])
    assert '_observed_scope' not in json.loads(records[2]['args_json'])
    with sqlite3.connect(bridge.state_path / 'evidence.sqlite3') as connection:
        assert connection.execute('SELECT COUNT(*) FROM evidence').fetchone()[0] == 0
        assert connection.execute('SELECT COUNT(*) FROM measure').fetchone()[0] == 0
    report = bridge.call('perf_report', {}, run_id=first.run_id)
    assert report.ok and 'describe_schema' in report.data['text'] and 'etl_snapshot_info' in report.data['text']


def test_schema_scope_credits_later_access_in_same_run_and_another_turn(bridge, monkeypatch):
    described = bridge.call('describe_schema', {'schema': 'silver'})
    boundary = rows(bridge)[0]['ts']
    access(bridge, described.run_id)
    score = provenance(bridge, monkeypatch, described.run_id, since_ts=boundary)
    assert score.tables_queried == score.tables_profiled == 1
    report = bridge.call('demonstrability_score', {}, run_id=described.run_id)
    assert report.ok and '1/1 accès précédés' in report.data['text']


def test_scope_never_credits_another_table_database_run_or_earlier_access(bridge, monkeypatch):
    run = bridge.call('etl_snapshot_info', {}).run_id
    access(bridge, run, table='suppliers')
    assert bridge.call('describe_schema', {'schema': 'silver'}, run_id=run).ok
    access(bridge, run, table='absent')
    access(bridge, run, db='another_database')
    access(bridge, 'another_run')
    score = provenance(bridge, monkeypatch, run)
    assert (score.tables_queried, score.tables_profiled) == (3, 0)
    other = provenance(bridge, monkeypatch, 'another_run')
    assert (other.tables_queried, other.tables_profiled) == (1, 0)


def test_failed_profile_does_not_establish_provenance(bridge, monkeypatch):
    access(bridge, 'run', tool='profile_table', status='error')
    access(bridge, 'run')
    score = provenance(bridge, monkeypatch, 'run')
    assert (score.tables_queried, score.tables_profiled) == (1, 0)


def test_only_current_returned_tables_are_attested_even_in_compact_overview(tmp_path, bridge):
    data = bridge.call('describe_schema', {'schema': 'silver'}).data
    def table(name, status='current'):
        return {**data['tables'][0], 'resource': 'data://warehouse/silver/' + name,
                'db': 'warehouse', 'schema': 'silver', 'table': name,
                'schema_status': status, 'status': 'active', 'columns': [], 'columns_truncated': True}
    adapter = SimpleNamespace(call=lambda *args: Result(data={**data, 'detail_mode': 'schema_overview',
        'tables': [table('suppliers'), table('unknown', 'unknown'), table('conflicting', 'conflicting'),
                   table('historical', 'historical')], 'returned_datasets': 4, 'truncated': True}))
    context = SimpleNamespace(run_id='run', call_id='call')
    assert invoke_canonical(adapter, 'describe_schema', {'schema': 'silver'}, context, tmp_path).ok
    with sqlite3.connect(tmp_path / 'evidence.sqlite3') as connection:
        arguments = json.loads(connection.execute('SELECT args_json FROM tool_call').fetchone()[0])
    assert arguments['_observed_scope']['tables'] == [
        {'db': 'warehouse', 'schema': 'silver', 'table': 'suppliers'}]


def test_concurrent_adapters_keep_explicit_paths_and_sessions(tmp_path, bridge):
    from harness.telemetry import evidence_ledger as ledger
    original_environment = dict(os.environ)
    original_session, original_context = ledger.session_id(), ledger.current_call_id()
    data = bridge.call('etl_snapshot_info', {}).data
    def invoke(index):
        root = tmp_path / str(index)
        context = SimpleNamespace(run_id=f'run-{index}', call_id=f'call-{index}')
        result = invoke_canonical(SimpleNamespace(call=lambda *args: Result(data=deepcopy(data))),
                                  'etl_snapshot_info', {}, context, root)
        with sqlite3.connect(root / 'evidence.sqlite3') as connection:
            row = connection.execute('SELECT session_id,call_id FROM tool_call').fetchone()
        return result.ok, row
    with ThreadPoolExecutor(max_workers=4) as executor:
        reports = list(executor.map(invoke, range(8)))
    assert reports == [(True, (f'run-{i}', f'call-{i}')) for i in range(8)]
    assert os.environ == original_environment
    assert (ledger.session_id(), ledger.current_call_id()) == (original_session, original_context)


def test_trace_failure_is_visible_without_reclassifying_success(tmp_path, monkeypatch, bridge):
    from harness.telemetry import evidence_ledger as ledger
    data = bridge.call('etl_snapshot_info', {}).data
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError('fixture')
    monkeypatch.setattr(ledger, 'record_tool_call', unavailable)
    result = invoke_canonical(SimpleNamespace(call=lambda *args: Result(data=data)),
        'etl_snapshot_info', {}, SimpleNamespace(run_id='run', call_id='call'), tmp_path)
    assert result.ok and len(result.warnings) == 1 and 'not recorded' in result.warnings[0]


def test_adapter_exception_is_recorded_as_error_and_reraised(tmp_path):
    def failed(*args):
        raise ValueError('fixture')
    with pytest.raises(ValueError, match='fixture'):
        invoke_canonical(SimpleNamespace(call=failed), 'etl_snapshot_info', {},
                         SimpleNamespace(run_id='run', call_id='call'), tmp_path)
    with sqlite3.connect(tmp_path / 'evidence.sqlite3') as connection:
        assert connection.execute('SELECT status FROM tool_call').fetchone()[0] == 'error'


def test_sql_only_history_keeps_explicit_provenance_coverage_limit(bridge, monkeypatch):
    from harness.telemetry import evidence_ledger as ledger
    from harness.telemetry.demonstrability_score import score_provenance
    access(bridge, 'run', tool='profile_table')
    ledger.record_tool_call('execute_sql', {'query': 'SELECT id FROM silver.suppliers'}, 'ok',
        session_id='run', db_path=str(bridge.state_path / 'evidence.sqlite3'), strict=True)
    scored = score_provenance(provenance(bridge, monkeypatch, 'run'))
    assert not scored.applicable and 'execute_sql' in scored.details[0]
