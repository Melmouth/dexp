"""Client assessment guidance requires server receipts, never a fabricated score."""
from copy import deepcopy
import json
import sqlite3

import pytest

from harness.clients.proofs import (COMPLETE_RESPONSE_REMINDER, MAX_OBSERVED_RUNS,
                                    assessment_status, before_final, begin_turn, observe_execution,
                                    stop_assessment, substantive)

RUN = 'a' * 32
CALL = 'b' * 32
AUDIT = 'c' * 32


def _state():
    return {'capabilities': {'evidence.assess': {'read_only': True}}}


def _analysis(state, *, run=RUN, call=CALL, ok=True):
    return observe_execution(state, 'data.query', {'sql': 'SELECT private_sample'},
                             {'ok': ok, 'run_id': run, 'call_id': call})


def _audit(*, target=RUN, audit_run=RUN, status='traceable', integrity=True):
    return {'ok': True, 'run_id': audit_run, 'call_id': AUDIT, 'evidence_ids': ['d' * 32],
            'cached': False, 'replayed': False,
            'data': {'run_id': target, 'audit_run_id': audit_run, 'audit_call_id': AUDIT,
                     'assessment': {'traceability_score': 100, 'status': status,
                                    'counts': {'calls': 1, 'evidence': 1, 'valid_evidence': 1},
                                    'evaluated_call_ids': [CALL],
                                    'failures': [], 'integrity_valid': integrity,
                                    'limits': ['Traceability is not business correctness.']}}}


def _legacy_audit(*, cursor=CALL, since='', target=RUN):
    return {'ok': True, 'run_id': RUN, 'call_id': AUDIT, 'evidence_ids': ['d' * 32],
            'data': {'format': 'legacy_text', 'tool': 'demonstrability_score',
                     'text': 'Rapport historique avec ses limites.',
                     'assessment_window': {'session_id': target, 'since_call_id': since,
                         'since_call_id_resolved': True, 'last_call_id': cursor, 'calls_in_window': 1}}}


def test_stop_requests_server_ledger_assessment_once_without_storing_sql():
    state = _state()
    assert _analysis(state) == 'assessment_due'
    reason = stop_assessment(state, {})
    assert 'evidence_assess' in reason and RUN in reason
    assert COMPLETE_RESPONSE_REMINDER in reason
    assert 'private_sample' not in json.dumps(state)
    assert stop_assessment(state, {}) is None


def test_successful_fresh_audit_satisfies_current_analysis_but_not_later_one():
    state = _state()
    _analysis(state)
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, _audit()) == 'assessment_observed'
    assert stop_assessment(state, {}) is None
    _analysis(state, call='e' * 32)
    assert stop_assessment(state, {}) is not None


def test_audit_of_closed_run_can_be_performed_inside_another_run():
    state = _state()
    _analysis(state)
    result = _audit(audit_run='e' * 32)
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_observed'
    assert not state['proofs']['runs'][RUN]['pending']


@pytest.mark.parametrize('mutate', [
    lambda value: value.update(ok=False),
    lambda value: value.update(cached=True),
    lambda value: value.update(replayed=True),
    lambda value: value.update(evidence_ids=[]),
    lambda value: value['data'].update(run_id='e' * 32),
    lambda value: value['data'].update(audit_run_id='e' * 32),
    lambda value: value['data'].update(audit_call_id='e' * 32),
    lambda value: value['data']['assessment'].update(integrity_valid='true'),
    lambda value: value['data']['assessment'].update(traceability_score=True),
    lambda value: value['data']['assessment'].update(traceability_score=float('nan')),
    lambda value: value['data']['assessment'].update(status='perfect'),
    lambda value: value['data']['assessment'].pop('traceability_score'),
    lambda value: value['data']['assessment'].update(limits=[{'unstructured': True}]),
    lambda value: value['data']['assessment'].pop('evaluated_call_ids'),
    lambda value: value['data']['assessment'].update(evaluated_call_ids=['not-an-id']),
    lambda value: value['data']['assessment'].update(counts={'calls': True, 'evidence': 1, 'valid_evidence': 1}),
])
def test_unverified_or_stale_audit_cannot_clear_assessment_requirement(mutate):
    state = _state()
    _analysis(state)
    result = _audit()
    mutate(result)
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_unverified'
    assert state['proofs']['runs'][RUN]['pending']


@pytest.mark.parametrize('status,integrity', [('incomplete', True), ('untraceable', False),
                                             ('traceable_with_failures', True)])
def test_an_honest_failed_or_incomplete_assessment_counts_as_performed(status, integrity):
    state = _state()
    _analysis(state, ok=False)
    result = _audit(status=status, integrity=integrity)
    result['data']['assessment']['traceability_score'] = 0
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_observed'
    record = state['proofs']['runs'][RUN]
    assert record['assessment_status'] == status and record['integrity_valid'] is integrity
    assert stop_assessment(state, {}) is None


@pytest.mark.parametrize('capability,arguments,result', [
    ('data.connectors', {}, {'ok': True}), ('data.graph', {}, {'ok': True}),
    ('data.search', {}, {'ok': True}), ('data.refresh', {}, {'ok': True}),
    ('data.investigate', {'measure': 'never'}, {'ok': True, 'data': {'profile': {'status': 'not_requested'}}}),
    ('data.investigate', {}, {'ok': True, 'data': {'profile': {'status': 'unavailable'}}}),
    ('legacy.describe_schema', {}, {'ok': True}),
])
def test_greetings_and_metadata_only_work_do_not_require_a_score(capability, arguments, result):
    state = _state()
    assert observe_execution(state, capability, arguments, result) is None
    assert stop_assessment(state, {}) is None


def test_measured_investigations_and_legacy_analysis_tools_are_substantive():
    assert substantive('data.investigate', {}, {'ok': True, 'data': {'profile': {'status': 'measured'}}})
    assert substantive('data.investigate', {'measure': 'required'}, {'ok': False})
    assert substantive('legacy.validate_join', {}, {'ok': True})
    assert substantive('legacy.execute_sql_batch', {}, {'ok': False})


def test_continuation_and_unavailable_assessor_never_create_stop_loops():
    state = _state()
    _analysis(state)
    assert stop_assessment(state, {'stop_hook_active': True}) is None
    assert not state['proofs']['reminder_requested']
    state['capabilities'] = {}
    assert stop_assessment(state, {}) is None
    assert state['proofs']['assessment_available'] is False


def test_new_audit_for_one_run_does_not_clear_another_runs_analysis():
    state = _state()
    _analysis(state)
    other = 'f' * 32
    _analysis(state, run=other)
    observe_execution(state, 'evidence.assess', {'run_id': RUN}, _audit())
    assert state['proofs']['runs'][other]['pending']
    assert other in stop_assessment(state, {})


def test_invalid_identifiers_and_scope_overflow_are_explicit_and_bounded():
    state = _state()
    assert _analysis(state, run='bad') == 'analysis_unverified'
    for value in range(MAX_OBSERVED_RUNS + 1):
        _analysis(state, run=f'{value:032x}')
    assert len(state['proofs']['runs']) == MAX_OBSERVED_RUNS
    assert state['proofs']['overflow']
    assert 'tronqué' in stop_assessment(state, {})


def test_parallel_audit_returning_later_cannot_cover_a_call_it_saw_only_pending():
    state = _state()
    _analysis(state, call='e' * 32)
    # The audit can return after the query while its earlier snapshot did not
    # inspect that query's terminal result. Arrival order is insufficient.
    result = _audit()
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_outdated'
    assert state['proofs']['runs'][RUN]['pending']
    result['data']['assessment']['evaluated_call_ids'].append('e' * 32)
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_observed'
    assert not state['proofs']['runs'][RUN]['pending']


def test_audit_without_prior_analysis_does_not_create_a_new_requirement():
    state = _state()
    observe_execution(state, 'evidence.assess', {'run_id': RUN}, deepcopy(_audit()))
    assert not state['proofs']['runs']
    assert stop_assessment(state, {}) is None


def test_legacy_score_and_native_audit_have_distinct_requirements_in_one_reminder():
    state = _state()
    state['capabilities']['legacy.demonstrability_score'] = {'read_only': True}
    observe_execution(state, 'legacy.execute_sql', {}, {'ok': True, 'run_id': RUN, 'call_id': CALL})
    # Historical diagnostics retain their scope but do not add a second requirement.
    _analysis(state, call='e' * 32)
    reason = stop_assessment(state, {})
    assert 'demonstrability_score' not in reason and 'evidence_assess' in reason
    assert assessment_status(state)['legacy_diagnostic_pending'] == [RUN]
    assert stop_assessment(state, {}) is None


def test_legacy_score_observation_does_not_claim_the_native_ledger_was_assessed():
    state = _state()
    state['capabilities']['legacy.demonstrability_score'] = {'read_only': True}
    observe_execution(state, 'legacy.execute_sql', {}, {'ok': True, 'run_id': RUN, 'call_id': CALL})
    result = _legacy_audit()
    result['data']['text'] = 'Score non calculable : mesure non disponible.'
    assert observe_execution(state, 'legacy.demonstrability_score', {}, result) == 'legacy_assessment_observed'
    assert not state['proofs']['runs'][RUN]['legacy_pending']
    assert state['proofs']['runs'][RUN]['pending']
    assert 'evidence_assess' in stop_assessment(state, {})


def test_native_audit_does_not_masquerade_as_historical_five_dimension_score():
    state = _state()
    state['capabilities']['legacy.demonstrability_score'] = {'read_only': True}
    observe_execution(state, 'legacy.execute_sql', {}, {'ok': True, 'run_id': RUN, 'call_id': CALL})
    observe_execution(state, 'evidence.assess', {'run_id': RUN}, _audit())
    assert stop_assessment(state, {}) is None
    assert state['proofs']['runs'][RUN]['legacy_pending']
    assert assessment_status(state)['legacy_pending'] == []


@pytest.mark.parametrize('client', ['codex', 'claude'])
@pytest.mark.parametrize('reason', ['internal_ids', 'failed_call', 'missing_receipt', 'assessment', 'combined', 'welcome'])
def test_codex_stop_is_passive_and_claude_keeps_bounded_continuations_for_every_path(tmp_path, client, reason):
    from harness.clients.hooks import handle_event
    def event(name, **payload):
        return handle_event(tmp_path, client, name, {'session_id': 'complete-final-answer', **payload})
    if reason == 'welcome':
        event('SessionStart', source='startup')
    else:
        event('PostToolUse', tool_name='mcp__harness__harness_capabilities', tool_response=[
            {'name': 'data.query', 'read_only': True},
            {'name': 'repository.read', 'read_only': True},
            {'name': 'evidence.assess', 'read_only': True},
        ])
        event('PostToolUse', tool_name='mcp__harness__data_query' if reason in ('assessment', 'combined')
              else 'mcp__harness__repository_read', tool_input={},
              tool_response={'ok': reason != 'failed_call', 'run_id': RUN, 'call_id': CALL,
                             'evidence_ids': ['d' * 32] if reason not in ('failed_call', 'missing_receipt') else []})
    text = RUN + ' ' + 'd' * 32 if reason in ('internal_ids', 'combined') else 'Business findings already presented.'
    result = event('Stop', last_assistant_message=text)
    if client == 'codex':
        assert result == {}
        with sqlite3.connect(tmp_path / '.harness/clients/hooks.sqlite3') as db:
            saved = json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
            status = db.execute('SELECT status FROM events ORDER BY rowid DESC LIMIT 1').fetchone()[0]
        expected = {'internal_ids': 'internal_identifiers_exposed', 'failed_call': 'failure_unacknowledged',
                    'assessment': 'assessment_missing', 'combined': 'assessment_missing',
                    'welcome': 'welcome_unverified', 'missing_receipt': 'execution_evidence_missing'}
        assert expected[reason] in saved['final_review']['findings']
        assert status == 'final_review_incomplete'
        assert saved['stop_requested'] is False
        assert not saved.get('proofs', {}).get('reminder_requested')
        assert not saved.get('welcome') or not saved['welcome']['correction_requested']
    else:
        assert result['decision'] == 'block'
        assert result['reason'].count(COMPLETE_RESPONSE_REMINDER) == 1
        assert 'réponse finale complète et autonome' in result['reason']
        assert 'résultats, conclusions, sources et objets vérifiés' in result['reason']
        assert 'limites qui changent leur interprétation' in result['reason']
    assert event('Stop', last_assistant_message=text, stop_hook_active=True) == {}


def test_before_final_is_pure_and_does_not_consume_a_stop_reminder_or_claim_an_audit():
    state = _state()
    _analysis(state)
    saved = deepcopy(state)
    context = before_final(state)
    assert 'réémets' not in context
    assert 'avant de rédiger la réponse finale' in context
    assert 'evidence_assess' in context and RUN in context
    assert COMPLETE_RESPONSE_REMINDER not in context
    assert before_final(state) == context
    assert assessment_status(state)['pending'] == [RUN]
    assert state == saved


@pytest.mark.parametrize('legacy', [False, True])
def test_failed_assessment_is_reported_without_repeated_assessment_instructions(legacy):
    state = _state()
    state['capabilities']['legacy.demonstrability_score'] = {'read_only': True}
    observe_execution(state, 'legacy.execute_sql' if legacy else 'data.query', {},
                      {'ok': True, 'run_id': RUN, 'call_id': CALL})
    capability = 'legacy.demonstrability_score' if legacy else 'evidence.assess'
    arguments = {'session_id' if legacy else 'run_id': RUN}
    observe_execution(state, capability, arguments,
                      {'ok': False, 'run_id': RUN, 'call_id': AUDIT, 'evidence_ids': []})
    saved = deepcopy(state)
    context = before_final(state)
    if not legacy:
        assert 'Ne la relance pas automatiquement' in context
    else:
        assert 'Appelle evidence_assess' in context
    assert ('Appelle demonstrability_score' if legacy else 'Appelle evidence_assess') not in context
    assert state == saved
    assert state['proofs']['runs'][RUN]['legacy_pending' if legacy else 'pending']
    # A new measurement needs its own audit, independently of the earlier failure.
    observe_execution(state, 'legacy.execute_sql' if legacy else 'data.query', {},
                      {'ok': True, 'run_id': RUN, 'call_id': 'e' * 32})
    assert 'Appelle evidence_assess' in before_final(state)
    assert 'Appelle demonstrability_score' not in before_final(state)


def test_prefinal_context_preserves_exact_historical_windows_and_distinct_assessments():
    state = _state()
    state['capabilities']['legacy.demonstrability_score'] = {'read_only': True}
    observe_execution(state, 'legacy.execute_sql', {},
                      {'ok': True, 'run_id': RUN, 'call_id': CALL, 'evidence_ids': ['d' * 32]})
    observe_execution(state, 'legacy.demonstrability_score', {'session_id': RUN}, _legacy_audit())
    begin_turn(state)
    observe_execution(state, 'legacy.execute_sql', {},
                      {'ok': True, 'run_id': RUN, 'call_id': 'e' * 32, 'evidence_ids': ['d' * 32]})
    context = before_final(state)
    assert state['proofs']['runs'][RUN]['legacy_window_start'] == CALL
    assert 'evidence_assess' in context and 'Appelle demonstrability_score' not in context
    native = _audit()
    native['data']['assessment']['evaluated_call_ids'].append('e' * 32)
    observe_execution(state, 'evidence.assess', {'run_id': RUN}, native)
    assert before_final(state) is None
    assert state['proofs']['runs'][RUN]['legacy_pending']
    observe_execution(state, 'legacy.demonstrability_score', {'session_id': RUN, 'since_call_id': CALL},
                      _legacy_audit(cursor='e' * 32, since=CALL))
    assert before_final(state) is None


def test_prefinal_context_reports_unavailable_and_truncated_scope_without_inventing_scores():
    state = _state()
    assert before_final(state) is None
    _analysis(state)
    state['capabilities'] = {}
    state['proofs']['overflow'] = True
    saved = deepcopy(state)
    context = before_final(state)
    assert 'n’est pas annoncée' in context and 'tronqué' in context
    assert 'Appelle evidence_assess' not in context
    assert state == saved


def test_failed_or_misdirected_historical_score_does_not_clear_legacy_requirement():
    state = _state()
    observe_execution(state, 'legacy.execute_sql', {}, {'ok': True, 'run_id': RUN, 'call_id': CALL})
    result = {'ok': False, 'run_id': RUN, 'call_id': AUDIT, 'evidence_ids': []}
    assert observe_execution(state, 'legacy.demonstrability_score', {}, result) == 'legacy_assessment_unverified'
    assert state['proofs']['runs'][RUN]['legacy_pending']


def test_historical_assessment_windows_follow_user_requests_including_failed_measurements():
    state = _state()
    state['capabilities']['legacy.demonstrability_score'] = {'read_only': True}
    observe_execution(state, 'legacy.check_nulls', {}, {'ok': True, 'run_id': RUN, 'call_id': CALL})
    assert stop_assessment(state, {})
    assert observe_execution(state, 'legacy.demonstrability_score', {}, _legacy_audit()) == 'legacy_assessment_observed'
    begin_turn(state)
    next_call = 'e' * 32
    observe_execution(state, 'legacy.check_nulls', {}, {'ok': False, 'run_id': RUN, 'call_id': next_call})
    reason = stop_assessment(state, {})
    assert state['proofs']['runs'][RUN]['legacy_window_start'] == CALL
    assert 'evidence_assess' in reason and 'demonstrability_score' not in reason
    # A successful whole-session report must not replace the requested second window.
    assert observe_execution(state, 'legacy.demonstrability_score', {},
                             _legacy_audit(cursor=next_call)) == 'legacy_assessment_wrong_window'
    assert state['proofs']['runs'][RUN]['legacy_pending']
    correct = _legacy_audit(cursor=next_call, since=CALL)
    assert observe_execution(state, 'legacy.demonstrability_score', {'since_call_id': CALL},
                             correct) == 'legacy_assessment_observed'
    record = state['proofs']['runs'][RUN]
    assert not record['legacy_pending'] and record['legacy_cursor'] == next_call
    assert record['legacy_cursor'] != correct['call_id']  # Cursor excludes the assessment itself.


def test_a_late_historical_report_cannot_cover_a_newer_legacy_call():
    state = _state()
    observe_execution(state, 'legacy.check_nulls', {}, {'ok': True, 'run_id': RUN, 'call_id': CALL})
    observe_execution(state, 'legacy.check_duplicates', {}, {'ok': True, 'run_id': RUN, 'call_id': 'e' * 32})
    assert observe_execution(state, 'legacy.demonstrability_score', {}, _legacy_audit()) == 'legacy_assessment_outdated'
    assert state['proofs']['runs'][RUN]['legacy_pending']
    observe_execution(state, 'legacy.describe_schema', {}, {'ok': True, 'run_id': RUN, 'call_id': 'f' * 32})
    assert observe_execution(state, 'legacy.demonstrability_score', {},
                             _legacy_audit(cursor='f' * 32)) == 'legacy_assessment_observed'


@pytest.mark.parametrize('last_tool', ['legacy.describe_schema', 'legacy.doc_search',
                                      'legacy.etl_lineage', 'legacy.doc_add'])
def test_first_metadata_or_knowledge_request_sets_next_measurement_window_without_a_score(last_tool):
    state = _state()
    state['capabilities']['legacy.demonstrability_score'] = {'read_only': True}
    prior_call = 'e' * 32
    observe_execution(state, last_tool, {},
                      {'ok': True, 'run_id': RUN, 'call_id': prior_call, 'evidence_ids': ['f' * 32]})
    assert stop_assessment(state, {}) is None
    begin_turn(state)
    observe_execution(state, 'legacy.execute_sql', {},
                      {'ok': False, 'run_id': RUN, 'call_id': CALL, 'evidence_ids': ['d' * 32]})
    reason = stop_assessment(state, {})
    assert state['proofs']['runs'][RUN]['legacy_window_start'] == prior_call
    assert 'evidence_assess' in reason and 'demonstrability_score' not in reason
    assert observe_execution(state, 'legacy.demonstrability_score', {},
                             _legacy_audit()) == 'legacy_assessment_wrong_window'
    assert observe_execution(state, 'legacy.demonstrability_score', {'since_call_id': prior_call},
                             _legacy_audit(since=prior_call)) == 'legacy_assessment_observed'


def test_assessment_itself_and_replayed_mutation_do_not_move_metadata_cursor_backwards():
    state = _state()
    observe_execution(state, 'legacy.doc_search', {},
                      {'ok': True, 'run_id': RUN, 'call_id': CALL, 'evidence_ids': ['d' * 32]})
    observe_execution(state, 'legacy.demonstrability_score', {}, _legacy_audit())
    observe_execution(state, 'legacy.doc_add', {},
                      {'ok': True, 'run_id': RUN, 'call_id': 'e' * 32,
                       'evidence_ids': ['d' * 32], 'replayed': True})
    begin_turn(state)
    observe_execution(state, 'legacy.execute_sql', {},
                      {'ok': True, 'run_id': RUN, 'call_id': 'f' * 32, 'evidence_ids': ['d' * 32]})
    assert state['proofs']['runs'][RUN]['legacy_window_start'] == CALL


@pytest.mark.parametrize('mutate', [
    lambda data: data.pop('assessment_window'),
    lambda data: data['assessment_window'].update(session_id='e' * 32),
    lambda data: data['assessment_window'].update(since_call_id_resolved=False),
    lambda data: data['assessment_window'].update(calls_in_window=True),
    lambda data: data['assessment_window'].update(last_call_id='invalid'),
])
def test_unverified_historical_window_cannot_clear_the_assessment_requirement(mutate):
    state = _state()
    observe_execution(state, 'legacy.check_nulls', {}, {'ok': True, 'run_id': RUN, 'call_id': CALL})
    report = _legacy_audit()
    mutate(report['data'])
    assert observe_execution(state, 'legacy.demonstrability_score', {}, report) == 'legacy_assessment_unverified'
    assert state['proofs']['runs'][RUN]['legacy_pending']


@pytest.mark.parametrize('closed', [False, True])
def test_real_sqlite_runtime_assessment_satisfies_client_guard(tmp_path, closed):
    from harness.app import create_app
    from harness.config import Config
    source = tmp_path / 'fixture.sqlite3'
    with sqlite3.connect(source) as conn:
        conn.execute('CREATE TABLE example(value INTEGER)')
        conn.execute('INSERT INTO example VALUES (42)')
    app = create_app(Config(tmp_path, tmp_path / '.harness', sources={
        'fixture': {'driver': 'sqlite', 'location': str(source)}}))
    try:
        result = app.call('data.query', {'source': 'fixture', 'sql': 'SELECT SUM(value) FROM example'})
        assert result.ok
        state = _state()
        assert observe_execution(state, 'data.query', {}, result.to_dict()) == 'assessment_due'
        if closed:
            app.store.set_run_status(result.run_id, 'completed')
        arguments = {'run_id': result.run_id}
        report = app.call('evidence.assess', arguments, run_id=None if closed else result.run_id)
        assert report.ok and report.data['assessment']['traceability_score'] == 100
        assert observe_execution(state, 'evidence.assess', arguments, report.to_dict()) == 'assessment_observed'
        assert not state['proofs']['runs'][result.run_id]['pending']
        assert stop_assessment(state, {}) is None
    finally:
        app.store.close()


def _contextual_audit(*, status='ready', evaluated=None):
    result = _audit()
    result['data']['assessment']['counts']['pending'] = 0
    ids = [CALL] if evaluated is None else evaluated
    result['data']['assurance'] = {
        'schema_version': 1, 'status': status, 'report_id': '1' * 64, 'policy_version': 'client-policy-v1',
        'scope': {'run_id': RUN, 'watermark': {'call_sequence': 4, 'event_sequence': 8}, 'call_ids': [CALL]},
        'evaluated_call_ids': ids, 'checks': [], 'claims': [], 'business_summary': {},
        'diagnostics': {}, 'operation_summary': {}}
    return result


def test_contextual_ready_is_a_performed_report_not_automatic_business_validation():
    from harness.assessment.contracts import assertion_hash
    state = _state()
    _analysis(state)
    report = _contextual_audit()
    claim = {'id': 'claim-1', 'kind': 'value', 'call_id': CALL, 'evidence_id': 'd' * 32,
             'fact': 'row_count', 'operator': 'eq', 'expected': 4, 'label': 'PRIVATE_CLAIM_PROSE'}
    report['data']['assurance']['claims'] = [{key: claim[key] for key in ('id', 'kind', 'call_id', 'evidence_id')}
                                            | {'status': 'contradicted', 'assertion_sha256': assertion_hash(claim)}]
    arguments = {'run_id': RUN, 'claims': [claim]}
    assert observe_execution(state, 'evidence.assess', arguments, report) == 'assessment_observed'
    record = state['proofs']['runs'][RUN]
    assert not record['pending'] and record['assurance_status'] == 'ready'
    assert record['assurance_receipt']['report_id'] == '1' * 64
    assert 'PRIVATE_CLAIM_PROSE' not in json.dumps(state)
    assert 'claims' not in record and 'business_valid' not in record


@pytest.mark.parametrize('change', [
    lambda report: report.clear(),
    lambda report: report.append(dict(report[0])),
    lambda report: report[0].update(id='another-claim'),
    lambda report: report[0].update(assertion_sha256='0' * 64),
    lambda report: report[0].update(call_id='e' * 32),
    lambda report: report[0].update(evidence_id='e' * 32),
    lambda report: report[0].update(kind='no_violations'),
    lambda report: report[0].update(status='certainly_true'),
])
def test_contextual_receipt_cannot_skip_duplicate_or_misdirect_submitted_assertions(change):
    from harness.assessment.contracts import assertion_hash
    state = _state()
    _analysis(state)
    claim = {'id': 'claim-1', 'kind': 'value', 'call_id': CALL, 'evidence_id': 'd' * 32,
             'fact': 'row_count', 'operator': 'eq', 'expected': 4}
    report = _contextual_audit()
    report['data']['assurance']['claims'] = [{key: claim[key] for key in ('id', 'kind', 'call_id', 'evidence_id')}
                                            | {'status': 'supported', 'assertion_sha256': assertion_hash(claim)}]
    change(report['data']['assurance']['claims'])
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN, 'claims': [claim]}, report) == 'assessment_unverified'
    assert state['proofs']['runs'][RUN]['pending']


def test_contextual_receipt_does_not_accept_unsolicited_assertions():
    from harness.assessment.contracts import assertion_hash
    state = _state()
    _analysis(state)
    claim = {'id': 'claim-1', 'kind': 'value', 'call_id': CALL, 'evidence_id': 'd' * 32,
             'fact': 'row_count', 'operator': 'eq', 'expected': 4}
    report = _contextual_audit()
    report['data']['assurance']['claims'] = [{key: claim[key] for key in ('id', 'kind', 'call_id', 'evidence_id')}
                                            | {'status': 'supported', 'assertion_sha256': assertion_hash(claim)}]
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, report) == 'assessment_unverified'


@pytest.mark.parametrize('change', [
    lambda value: value.update(schema_version=True),
    lambda value: value.update(schema_version=2),
    lambda value: value.update(status='business_valid'),
    lambda value: value.update(report_id='unverified'),
    lambda value: value.update(policy_version=''),
    lambda value: value['scope'].update(run_id='e' * 32),
    lambda value: value['scope'].update(watermark={'call_sequence': True, 'event_sequence': 1}),
    lambda value: value['scope'].update(watermark={'call_sequence': 1}),
    lambda value: value['scope'].update(call_ids=[CALL, CALL]),
    lambda value: value.update(evaluated_call_ids=['e' * 32]),
    lambda value: value.update(checks='not structured'),
    lambda value: value.update(claims=[None]),
    lambda value: value.update(business_summary='untrusted prose'),
])
def test_contextual_report_headers_and_scope_cannot_be_forged_or_misdirected(change):
    state = _state()
    _analysis(state)
    result = _contextual_audit()
    change(result['data']['assurance'])
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_unverified'
    assert state['proofs']['runs'][RUN]['pending']


def test_contextual_scope_must_cover_the_last_measurement_even_if_core_traceability_does():
    state = _state()
    _analysis(state, call='e' * 32)
    result = _contextual_audit()
    result['data']['assessment']['evaluated_call_ids'].append('e' * 32)
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_outdated'
    assert state['proofs']['runs'][RUN]['pending']


def test_contextual_scope_covers_every_concurrent_observation_not_just_the_last():
    state = _state()
    _analysis(state, call='e' * 32)
    _analysis(state)
    result = _contextual_audit()
    result['data']['assessment']['evaluated_call_ids'].append('e' * 32)
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_outdated'
    result['data']['assurance']['scope']['call_ids'].append('e' * 32)
    result['data']['assurance']['evaluated_call_ids'].append('e' * 32)
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_observed'
    assert state['proofs']['runs'][RUN]['pending_call_ids'] == []


def test_rejected_attempt_can_be_covered_without_a_successful_operation_row():
    state = _state()
    _analysis(state, ok=False)
    result = _contextual_audit()
    result['data']['assessment']['status'] = 'traceable_with_failures'
    result['data']['assessment']['failures'] = [{'call_id': CALL, 'error_code': 'permission_denied'}]
    scope = result['data']['assurance']['scope']
    scope.update(call_ids=[], attempt_ids=[CALL])
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_observed'
    assert state['proofs']['runs'][RUN]['assessment_status'] == 'traceable_with_failures'


def test_unavailable_contextual_report_is_an_observed_limit_not_an_automatic_retry():
    state = _state()
    _analysis(state)
    result = _contextual_audit(status='unavailable')
    result['data']['assessment'].update(status='untraceable', integrity_valid=False)
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_observed'
    record = state['proofs']['runs'][RUN]
    assert record['assurance_status'] == 'unavailable' and record['integrity_valid'] is False
    assert before_final(state) is None and stop_assessment(state, {}) is None


@pytest.mark.parametrize('integrity,pending', [(False, 0), (True, 1)])
def test_ready_contextual_report_cannot_hide_invalid_integrity_or_running_operations(integrity, pending):
    state = _state()
    _analysis(state)
    result = _contextual_audit()
    result['data']['assessment']['integrity_valid'] = integrity
    result['data']['assessment']['counts']['pending'] = pending
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_unverified'
    assert state['proofs']['runs'][RUN]['pending']


def test_actual_in_progress_work_waits_for_an_observation_without_polling_or_stop_retry():
    state = _state()
    _analysis(state)
    result = _contextual_audit(status='in_progress')
    result['data']['assessment']['status'] = 'incomplete'
    result['data']['assessment']['counts']['pending'] = 1
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, result) == 'assessment_in_progress'
    assert state['proofs']['runs'][RUN]['pending']
    context = before_final(state)
    assert 'encore en cours' in context and 'Appelle evidence_assess' not in context
    assert 'Appelle evidence_assess' not in stop_assessment(state, {})
    _analysis(state, call='e' * 32)
    assert 'Appelle evidence_assess' in before_final(state)


def test_traceability_only_server_is_explicitly_not_contextual_assurance():
    state = _state()
    _analysis(state)
    assert observe_execution(state, 'evidence.assess', {'run_id': RUN}, _audit()) == 'assessment_observed'
    record = state['proofs']['runs'][RUN]
    assert record['assurance_status'] == 'not_provided'
    assert record['assurance_receipt'] == {'status': 'not_provided'}


def test_preexisting_legacy_journal_remains_diagnostic_without_fabricated_completion():
    state = _state()
    observe_execution(state, 'legacy.execute_sql', {}, {'ok': True, 'run_id': RUN, 'call_id': CALL})
    observe_execution(state, 'evidence.assess', {'run_id': RUN}, _audit())
    original = deepcopy(state['proofs']['runs'][RUN])
    assert original['legacy_pending'] is True
    assert before_final(state) is None and stop_assessment(state, {}) is None
    assert assessment_status(state)['legacy_diagnostic_pending'] == [RUN]
    assert state['proofs']['runs'][RUN] == original
