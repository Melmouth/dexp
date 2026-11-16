"""Real worker boundaries: persistence, logical failures and shared evidence."""
import json
import sqlite3
import pytest

from harness.compat import LegacyBridge


def test_recovered_ledger_and_perf_follow_runtime_call_ids(tmp_path):
    bridge = LegacyBridge(tmp_path)
    first = bridge.call('km_stats', {})
    assert first.ok, first.to_dict()
    with sqlite3.connect(bridge.state_path / 'evidence.sqlite3') as db:
        row = db.execute('SELECT session_id,call_id,tool,status FROM tool_call').fetchone()
    assert row == (first.run_id, first.call_id, 'km_stats', 'ok')
    report = bridge.call('perf_report', {}, run_id=first.run_id)
    assert report.ok and 'km_stats' in report.data['text']
    score = bridge.call('demonstrability_score', {}, run_id=first.run_id)
    assert score.ok
    with sqlite3.connect(bridge.state_path / 'evidence.sqlite3') as db:
        sessions = db.execute('SELECT DISTINCT session_id FROM tool_call').fetchall()
    assert sessions == [(first.run_id,)]


def test_cost_exception_is_failed_and_persisted_as_error(tmp_path):
    bridge = LegacyBridge(tmp_path)
    result = bridge.call('cost_set_price', {
        'model_key': 'fixture', 'input_per_mtok': -1, 'output_per_mtok': 1,
    }, grants=('legacy.write',), idempotency_key='invalid-price')
    assert not result.ok
    assert result.error.code == 'legacy_operation_failed'
    with sqlite3.connect(bridge.state_path / 'evidence.sqlite3') as db:
        assert db.execute('SELECT status FROM tool_call').fetchone()[0] == 'error'
    events = [json.loads(line) for p in (bridge.state_path / 'logs').glob('mcp_*.jsonl')
              for line in p.read_text().splitlines()]
    assert events[-1]['event'] == 'error'


def test_missing_price_is_a_valid_unknown_not_an_execution_failure(tmp_path):
    result = LegacyBridge(tmp_path).call('cost_lookup', {'model': 'unpriced-fixture'})
    assert result.ok, result.to_dict()


def test_sql_proof_context_is_installed_and_reset(tmp_path):
    from harness.telemetry import evidence_ledger as ledger
    from harness.telemetry.context import TelemetryContext, context_scope, current_context
    outer=TelemetryContext(tmp_path,tmp_path/'outer',session_id='previous-session')
    inner=TelemetryContext(tmp_path,tmp_path/'inner',session_id='fixture-run',call_id='fixture-call')
    with context_scope(outer):
        with context_scope(inner):
            assert ledger.current_call_id()=='fixture-call'
            ledger.record_tool_call('query_fixture',{},'ok',strict=True)
            ledger.record_evidence('fixture-call','sql','main.orders',sql='SELECT COUNT(*) FROM orders',row_count=1,population=1)
        assert ledger.current_call_id()=='' and ledger.session_id()=='previous-session'
    assert current_context() is None
    with sqlite3.connect(inner.state/'evidence.sqlite3') as db:
        assert db.execute('SELECT call_id FROM evidence').fetchone()[0]=='fixture-call'
        assert db.execute('SELECT session_id FROM tool_call').fetchone()[0]=='fixture-run'


def test_worker_preserves_log_retention(tmp_path):
    bridge = LegacyBridge(tmp_path)
    logs = bridge.state_path / 'logs'
    logs.mkdir(parents=True)
    stale = logs / 'mcp_2000-01-01.jsonl'
    stale.write_text('{}\n')
    assert bridge.call('km_stats', {}).ok
    assert not stale.exists()


def test_adapter_failure_is_never_a_success_in_ledger(tmp_path):
    from types import SimpleNamespace
    from harness.compat.tracing import invoke_canonical
    from harness.telemetry.context import current_context
    def fail(*args,**kwargs): raise ValueError('render failed')
    adapter=SimpleNamespace(call=fail)
    context=SimpleNamespace(call_id='call',run_id='run')
    with pytest.raises(ValueError):
        invoke_canonical(adapter,'render_fixture',{},context,tmp_path)
    assert current_context() is None
    with sqlite3.connect(tmp_path/'evidence.sqlite3') as db:
        assert db.execute('SELECT status FROM tool_call').fetchone()[0]=='error'
