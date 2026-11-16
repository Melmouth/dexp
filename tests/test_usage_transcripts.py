"""Real client JSONL shapes, without personal transcript content or network access."""
from dataclasses import asdict
from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest

from harness.telemetry import harness_usage as usage
from harness.telemetry.usage_tracker import (
    UsageDataUnavailable, UsageTracker,
)


def write_lines(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(json.dumps(row) for row in rows) + '\n')
    return path


def claude(tool, ident, minute, arguments=None):
    return {'type': 'assistant', 'timestamp': f'2026-11-03T12:{minute:02d}:00Z',
            'message': {'id': 'streaming-message', 'content': [
                {'type': 'tool_use', 'id': ident, 'name': tool, 'input': arguments or {}}]}}


def codex(tool, ident, minute, *, server='harness', arguments=None):
    # Shape observed in the actual installed Codex acceptance transcript.
    return {'type': 'event_msg', 'timestamp': f'2026-11-03T12:{minute:02d}:00Z',
            'payload': {'type': 'item_completed', 'thread_id': 'fixture-thread',
                        'turn_id': 'fixture-turn', 'item': {
                            'type': 'McpToolCall', 'id': ident, 'server': server,
                            'tool': tool, 'arguments': arguments or {},
                            'readOnlyHint': True, 'status': 'completed',
                            'result': {'content': 'PRIVATE RESULT'}, 'duration': {}}}}


@pytest.mark.parametrize('client', ['claude', 'codex'])
def test_named_calls_and_gateway_preserve_workflow_families_and_privacy(tmp_path, client):
    account = tmp_path / 'alice'
    base = account / '.claude/projects/project' if client == 'claude' else account / '.codex/sessions/2026/11/03'
    build = (lambda name, *args, **kw: claude('mcp__harness__' + name, *args, **kw)) if client == 'claude' else codex
    rows = [build('search_columns', 'search', 1), build('describe_schema', 'schema', 2),
            build('harness_execute', 'sql', 3, arguments={'name': 'legacy.execute_sql',
                  'arguments': {'sql': 'PRIVATE QUERY'}}),
            build('doc_add', 'note', 4, arguments={'text': 'PRIVATE NOTE'})]
    rows.append(rows[0])  # Streaming/replayed completion must count only once.
    path = write_lines(base / 'session.jsonl', rows)
    scanner = usage.HarnessUsageScanner(tmp_path)
    assert scanner.accounts() == ['alice']
    observed = scanner.scan().accounts['alice']
    assert observed.harness_calls == 4 and observed.other_mcp_calls == 0
    assert observed.capitalisation_calls == 1
    assert observed.sql_sessions == observed.compliant_sessions == 1
    assert observed.tools == {'search_columns': 1, 'describe_schema': 1, 'execute_sql': 1, 'doc_add': 1}
    events = usage.read_transcript(path)
    assert all(set(asdict(e)) == {'tool', 'timestamp', 'session', 'key'} for e in events)
    assert 'PRIVATE' not in repr(events)
    assert scanner.scan().accounts['alice'].harness_calls == 4  # Cached scan unchanged.


def test_codex_structured_completion_deduplicates_function_call_but_never_interprets_exec(tmp_path):
    direct = {'type': 'response_item', 'timestamp': '2026-11-03T12:00:00Z', 'payload': {
        'type': 'function_call', 'call_id': 'call-1', 'name': 'search_columns',
        'namespace': 'harness', 'arguments': '{"term":"PRIVATE"}'}}
    opaque = {'type': 'response_item', 'timestamp': '2026-11-03T12:03:00Z', 'payload': {
        'type': 'custom_tool_call', 'call_id': 'exec-1', 'name': 'exec',
        'input': 'await tools.mcp__harness__execute_sql({sql: "PRIVATE"})'}}
    path = write_lines(tmp_path / 'trace.jsonl', [direct, codex('search_columns', 'call-1', 1), opaque])
    events = usage.read_transcript(path)
    assert [(e.key, e.tool) for e in events] == [('call-1', 'mcp__harness__search_columns'), ('exec-1', 'exec')]
    assert events[0].timestamp == datetime(2026, 11, 3, 12, tzinfo=timezone.utc)


def test_historical_namespace_and_unrelated_mcp_remain_distinct(tmp_path):
    rows = [claude('mcp__data_analysis__search_columns', 'old', 1),
            claude('mcp__harness__harness_execute', 'native', 2, {'name': 'data.query'}),
            claude('mcp__harness__harness_execute', 'unknown', 3, {'name': 'PRIVATE NONCAPABILITY'}),
            codex('search_columns', 'other', 4, server='unrelated')]
    write_lines(tmp_path / 'alice/.claude/projects/p/s.jsonl', rows)
    result = usage.HarnessUsageScanner(tmp_path).scan().accounts['alice']
    assert result.harness_calls == 3 and result.other_mcp_calls == 1
    assert result.sql_sessions == 1 and result.scoped_sessions == 1
    assert result.compliant_sessions == 0
    assert result.tools == {'search_columns': 1, 'data_query': 1, 'harness_execute': 1}


def test_fleet_collector_counts_current_and_historical_names():
    from harness.telemetry import fleet_cost_report as fleet
    report = SimpleNamespace(data=SimpleNamespace(tools=[
        {'Tool': 'mcp__harness__search_columns', 'User': 'alice', 'Calls': '2'},
        {'Tool': 'mcp__data_analysis__execute_sql', 'User': 'alice', 'Calls': '1'},
        {'Tool': 'Read', 'User': 'alice', 'Calls': '3'},
    ]))
    assert fleet.harness_adoption(report) == {'harness': 3, 'total': 6, 'share': 50.0}


@pytest.mark.parametrize('contents', ['absent', 'codex', 'wrong_session'])
def test_cost_missing_or_unsupported_evidence_is_unavailable_never_measured_zero(tmp_path, contents):
    if contents == 'codex':
        write_lines(tmp_path / 'p/session.jsonl', [{'type': 'token_usage_record', 'payload': {
            'usage': {'input_tokens': 2345, 'output_tokens': 100}, 'session_id': 'session'}}])
    elif contents == 'wrong_session':
        write_lines(tmp_path / 'p/other-session.jsonl', [claude('mcp__harness__search_columns', 'a', 1)])
    tracker = UsageTracker(registry=SimpleNamespace(), projects_dir=tmp_path)
    for invoke in (lambda: tracker.session_usage('session'), lambda: tracker.session_usage(),
                   lambda: tracker.report(days=0), lambda: tracker.by_session(days=0)):
        with pytest.raises(UsageDataUnavailable, match='Codex') as exc:
            invoke()
        assert exc.value.code == 'usage_unavailable'
    assert tracker.scan_stats()['codex_cost_supported'] is False
