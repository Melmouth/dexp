import sqlite3

import pytest

from harness.compat import LegacyBridge


@pytest.fixture
def historical_ledger(tmp_path, monkeypatch):
    from harness.telemetry import evidence_ledger as ledger
    monkeypatch.setattr(ledger, '_get_db_path', lambda: str(tmp_path / 'ordered.sqlite3'))
    return ledger


def _record_at(ledger, call_id, timestamp, *, tool='km_stats', status='ok', session='run', table='items'):
    ledger.record_tool_call(tool, {'db': 'customer', 'schema': 'main', 'table': table}, status,
                            call_id=call_id, session_id=session, strict=True)
    connection = ledger._connect()
    connection.execute('UPDATE tool_call SET ts=? WHERE call_id=?', (timestamp, call_id))
    connection.commit()


@pytest.mark.parametrize('later_time', ['2026-11-05T11:00:00+00:00', '2026-11-05T12:00:00+00:00'])
def test_call_cursor_keeps_later_errors_when_clocks_recede_or_are_equal(historical_ledger, later_time):
    from harness.telemetry import demonstrability_score as scorer
    ledger = historical_ledger
    boundary = '2026-11-05T12:00:00+00:00'
    _record_at(ledger, 'cursor', boundary)
    _record_at(ledger, 'audit', boundary, tool='demonstrability_score')
    _record_at(ledger, 'failed', later_time, tool='check_nulls', status='error')
    report = scorer.collect_from_ledger('run', since_call_id='cursor')
    assert report.since_call_id_resolved is True and report.since_ts == boundary
    assert report.calls_in_window == 2 and report.last_call_id == 'failed'
    assert [row['call_id'] for row in ledger.calls_for_session('run')] == ['failed', 'audit', 'cursor']
    assert ledger._connect().execute('SELECT status FROM tool_call WHERE call_id="failed"').fetchone()[0] == 'error'


def test_provenance_and_all_dimensions_share_one_captured_call_window(historical_ledger, monkeypatch):
    from harness.telemetry import demonstrability_score as scorer
    ledger = historical_ledger
    _record_at(ledger, 'profile', '2026-11-05T18:00:00+00:00', tool='profile_table')
    _record_at(ledger, 'cursor', '2026-11-05T15:00:00+00:00')
    _record_at(ledger, 'observed', '2026-11-05T12:00:00+00:00', tool='check_nulls', status='error')
    # A profile persisted after an access must not retroactively establish it,
    # even if its timestamp sorts before that access.
    _record_at(ledger, 'unprofiled', '2026-11-05T11:00:00+00:00', tool='check_nulls', table='other')
    _record_at(ledger, 'late-profile', '2026-11-05T10:00:00+00:00', tool='profile_table', table='other')
    original_read, original_score = ledger.calls_for_session, scorer.score_session
    original_measurement = scorer.collect_measurement_quality
    original_information = scorer.collect_information_loss
    original_reproducibility = scorer.collect_reproducibility
    captured, reads, populations = {}, [], []
    def capture_once(*args, **kwargs):
        rows = original_read(*args, **kwargs)
        reads.append(None)
        _record_at(ledger, 'arrived-later', '2026-11-05T20:00:00+00:00', tool='check_nulls', table='third')
        return rows
    def capture_score(*args, **kwargs):
        captured.update(kwargs)
        return original_score(*args, **kwargs)
    def collect_with(function):
        def collect(call_ids):
            populations.append(tuple(call_ids))
            return function(call_ids)
        return collect
    monkeypatch.setattr(ledger, 'calls_for_session', capture_once)
    monkeypatch.setattr(scorer, 'score_session', capture_score)
    monkeypatch.setattr(scorer, 'collect_measurement_quality', collect_with(original_measurement))
    monkeypatch.setattr(scorer, 'collect_information_loss', collect_with(original_information))
    monkeypatch.setattr(scorer, 'collect_reproducibility', collect_with(original_reproducibility))
    report = scorer.collect_from_ledger('run', since_call_id='cursor')
    assert len(reads) == 1
    assert report.calls_in_window == 3 and report.last_call_id == 'late-profile'
    assert populations == [('late-profile', 'unprofiled', 'observed')] * 3
    provenance = captured['provenance']
    assert (provenance.tables_queried, provenance.tables_profiled) == (2, 1)
    assert ledger._connect().execute('SELECT COUNT(*) FROM tool_call WHERE call_id="arrived-later"').fetchone()[0] == 1


def test_explicit_timestamp_filter_keeps_its_legacy_selection(historical_ledger):
    from harness.telemetry import demonstrability_score as scorer
    ledger = historical_ledger
    boundary = '2026-11-05T12:00:00+00:00'
    _record_at(ledger, 'cursor', boundary, tool='profile_table')
    _record_at(ledger, 'future', '2026-11-05T13:00:00+00:00', tool='check_nulls')
    _record_at(ledger, 'past', '2026-11-05T11:00:00+00:00', tool='check_nulls')
    _record_at(ledger, 'equal', boundary, tool='check_nulls')
    assert [row['call_id'] for row in ledger.calls_for_session('run', since_ts=boundary)] == ['future']
    provenance = scorer.collect_provenance('run', since_ts=boundary)
    assert (provenance.tables_queried, provenance.tables_profiled) == (1, 1)
    report = scorer.collect_from_ledger('run', since_call_id='cursor')
    assert report.calls_in_window == 3 and report.last_call_id == 'equal'
    assert ledger.call_ts('cursor', session_id='run') == boundary


def test_cursor_resolution_remains_session_scoped_and_handles_empty_window(historical_ledger):
    from harness.telemetry import demonstrability_score as scorer
    ledger = historical_ledger
    _record_at(ledger, 'first', '2026-11-05T12:00:00+00:00')
    _record_at(ledger, 'foreign', '2026-11-05T13:00:00+00:00', session='another')
    empty = scorer.collect_from_ledger('run', since_call_id='first')
    assert empty.since_call_id_resolved and empty.calls_in_window == 0 and empty.last_call_id == ''
    for cursor in ('foreign', 'missing'):
        report = scorer.collect_from_ledger('run', since_call_id=cursor)
        assert report.since_call_id_resolved is False and report.calls_in_window == 1
        assert report.last_call_id == 'first' and report.since_ts == ''
        assert 'SESSION COMPLÈTE' in scorer.format_report(report)


def test_real_worker_exposes_exact_window_and_resolves_cursor_only_in_its_run(tmp_path):
    bridge = LegacyBridge(tmp_path)
    first = bridge.call('km_stats', {})
    initial = bridge.call('demonstrability_score', {}, run_id=first.run_id)
    assert initial.ok, initial.to_dict()
    window = initial.data['assessment_window']
    assert window == {'session_id': first.run_id, 'since_call_id': '',
                      'since_call_id_resolved': True, 'last_call_id': first.call_id,
                      'calls_in_window': 1}
    # A later failed analysis must be inside the next window, not hidden behind
    # an earlier assessment. The window contains the prior assessment receipt too.
    failed = bridge.call('file_read', {'path': str(tmp_path / 'missing.csv')}, run_id=first.run_id)
    assert not failed.ok
    current = bridge.call('demonstrability_score', {'since_call_id': window['last_call_id']},
                          run_id=first.run_id)
    assert current.ok, current.to_dict()
    assert current.data['assessment_window'] == {
        'session_id': first.run_id, 'since_call_id': first.call_id,
        'since_call_id_resolved': True, 'last_call_id': failed.call_id,
        'calls_in_window': 2}
    other = bridge.call('km_stats', {})
    assert other.run_id != first.run_id
    wrong = bridge.call('demonstrability_score', {'since_call_id': other.call_id}, run_id=first.run_id)
    assert wrong.ok and wrong.data['assessment_window']['since_call_id_resolved'] is False
    assert 'SESSION COMPLÈTE' in wrong.data['text']
    with sqlite3.connect(bridge.state_path / 'evidence.sqlite3') as db:
        assert db.execute('SELECT status FROM tool_call WHERE call_id=?', (failed.call_id,)).fetchone() == ('error',)


def test_failed_score_collection_cannot_be_a_successful_warning_receipt(tmp_path, monkeypatch):
    from harness.telemetry import demonstrability_score as scorer
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError('controlled unavailable ledger')
    monkeypatch.setattr(scorer,'collect_from_ledger',unavailable)
    bridge=LegacyBridge(tmp_path/'public',state_path=tmp_path/'state')
    result=bridge.call('demonstrability_score',{})
    assert not result.ok and result.error.code=='assessment_unavailable'
    assert result.data['status']=='unavailable' and not result.data['text']
    assert result.data['meta']['claim_availability']['claims']['observation'] is False
    with sqlite3.connect(bridge.state_path/'evidence.sqlite3') as db:
        assert db.execute('SELECT status FROM tool_call WHERE call_id=?',(result.call_id,)).fetchone()==('error',)
