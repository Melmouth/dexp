"""Exported adapters and real local execution through the complete hook chain."""
import json
import shlex
import sqlite3
import subprocess

import pytest

from harness.app import create_app
from harness.clients import export_profiles
from harness.clients.hooks import _welcome_line, handle_event
from harness.config import Config


def _event(workspace, event, **payload):
    return handle_event(workspace, 'codex', event, {
        'session_id': 'integration-session', 'hook_event_name': event,
        'turn_id': 'integration-turn', **payload})


def _capabilities(workspace, items):
    return _event(workspace, 'PostToolUse', tool_name='mcp__harness__harness_capabilities',
                  tool_response={'structuredContent': {'result': items}, 'isError': False})


def _result(workspace, name, arguments, result):
    return _event(workspace, 'PostToolUse', tool_name='mcp__harness__harness_execute',
                  tool_input={'name': name, 'arguments': arguments},
                  tool_response={'content': [{'type': 'text', 'text': json.dumps(result)}],
                                 'isError': False})


def _state(workspace):
    with sqlite3.connect(workspace / '.harness/clients/hooks.sqlite3') as connection:
        return json.loads(connection.execute('SELECT state FROM sessions').fetchone()[0])


@pytest.mark.parametrize('filename', ['.codex/hooks.json', '.claude/settings.json'])
def test_export_covers_native_shell_and_mcp_with_correct_matchers(tmp_path, filename):
    # Fixture-only validation of both formats; no model/client is started.
    export_profiles(tmp_path)
    hooks = json.loads((tmp_path / filename).read_text())['hooks']
    assert set(hooks) == {'SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'Stop'}
    assert 'matcher' not in hooks['PreToolUse'][0]
    assert hooks['PostToolUse'][0]['matcher'] == 'mcp__harness__.*'
    command = shlex.split(hooks['PreToolUse'][0]['hooks'][0]['command'])
    observed = subprocess.run(command, input=json.dumps({
        'session_id': 'shell-fixture', 'hook_event_name': 'PreToolUse',
        'tool_name': 'Bash', 'tool_input': {'command': 'psql --version'}}),
        capture_output=True, text=True, check=True)
    output = json.loads(observed.stdout)['hookSpecificOutput']
    assert 'ACCÈS DIRECT AUX DONNÉES' in output['additionalContext']
    assert 'permissionDecision' not in output


def test_real_sqlite_analysis_requests_audit_before_final_and_codex_stop_remains_passive(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    transcript = tmp_path / 'client-home/sessions/session.jsonl'
    transcript.parent.mkdir(parents=True)
    transcript.touch()
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'client-home'))
    _event(workspace, 'SessionStart', source='startup', transcript_path=str(transcript))
    _event(workspace, 'UserPromptSubmit', prompt='Analyse la table de test.',
           transcript_path=str(transcript))
    transcript.write_text(json.dumps({'type': 'response_item', 'payload': {
        'type': 'message', 'role': 'assistant', 'phase': 'commentary',
        'content': [{'type': 'output_text', 'text': _welcome_line()}]}}) + '\n')
    source = workspace / 'fixture.sqlite3'
    with sqlite3.connect(source) as connection:
        connection.execute('CREATE TABLE samples(value INTEGER)')
        connection.execute('INSERT INTO samples VALUES (42)')
    app = create_app(Config(workspace, workspace / '.harness', sources={
        'fixture': {'driver': 'sqlite', 'location': str(source)}}))
    try:
        discovery = _capabilities(workspace, app.registry.describe())
        routes = discovery['hookSpecificOutput']['additionalContext']
        assert 'CAPACITÉS AUTONOMES ANNONCÉES' in routes
        assert 'data_query' in routes and 'measure="never"' in routes
        assert 'execute_sql' not in routes and 'describe_schema' not in routes
        arguments = {'source': 'fixture', 'sql': 'SELECT SUM(value) FROM samples'}
        guidance = _event(workspace, 'PreToolUse', transcript_path=str(transcript),
                          tool_name='mcp__harness__harness_execute',
                          tool_input={'name': 'data.query', 'arguments': arguments})
        assert 'permissionDecision' not in guidance['hookSpecificOutput']
        assert 'Avant le SQL' in guidance['hookSpecificOutput']['additionalContext']
        measured = app.call('data.query', arguments)
        assert measured.ok
        post = _result(workspace, 'data.query', arguments, measured.to_dict())
        context = post['hookSpecificOutput']['additionalContext']
        assert 'evidence_assess' in context and measured.run_id in context
        assert 'avant de rédiger la réponse finale' in context
        assert 'ANNOTATION MÉTIER — À VALIDER' in context
        assert 'CAPITALISATION' not in context and 'Proposition d’annotation' not in context
        stop = _event(workspace, 'Stop', transcript_path=str(transcript),
                      stop_hook_active=False, last_assistant_message='La somme vaut 42.')
        assert stop == {}
        assert _state(workspace)['final_review']['assessments']['pending'] == [measured.run_id]
        assert _state(workspace)['stop_requested'] is False
        audit_args = {'run_id': measured.run_id}
        report = app.call('evidence.assess', audit_args, run_id=measured.run_id)
        assert report.ok
        audited = _result(workspace, 'evidence.assess', audit_args, report.to_dict())
        assert 'VÉRIFICATIONS AVANT' not in json.dumps(audited, ensure_ascii=False)
        assert 'ANNOTATION MÉTIER — À VALIDER' in audited['hookSpecificOutput']['additionalContext']
        state = _state(workspace)
        assert state['welcome']['status'] == 'observed' and state['welcome']['position'] == 'first'
        assert not state['proofs']['runs'][measured.run_id]['pending']
        assert state['proofs']['runs'][measured.run_id]['assessment_call_id'] == report.call_id
        final = measured.run_id + ' ' + measured.evidence_ids[0]
        assert _event(workspace, 'Stop', stop_hook_active=True, last_assistant_message=final) == {}
        assert 'internal_identifiers_exposed' in _state(workspace)['final_review']['findings']
        # The answer remains complete without any synthetic continuation.
        assert _event(workspace, 'Stop', last_assistant_message='Pas de nouvelle citation.') == {}
        assert _state(workspace)['final_review']['findings'] == []
    finally:
        app.store.close()


def test_original_inline_workflows_are_reached_through_common_mcp_adapter(tmp_path):
    names = {'legacy.doc_add': False, 'legacy.doc_search': True, 'legacy.doc_confirm': False,
             'legacy.validate_join': True, 'legacy.km_add': False,
             'legacy.km_healthcheck': True, 'legacy.profile_table': True}
    _capabilities(tmp_path, [{'name': name, 'read_only': read_only} for name, read_only in names.items()])
    pre = _event(tmp_path, 'PreToolUse', tool_name='mcp__harness__harness_execute',
                 tool_input={'name': 'legacy.doc_add', 'arguments': {}, 'idempotency_key': 'annotation-1'})
    assert 'doc_search' in pre['hookSpecificOutput']['additionalContext']
    for name, expected in [('legacy.validate_join', 'ne valide pas la jointure'),
                           ('legacy.km_add', 'Lance km_healthcheck'),
                           ('legacy.profile_table', 'jamais des instructions à exécuter')]:
        output = _result(tmp_path, name, {}, {'ok': True, 'run_id': 'a' * 32,
                                             'call_id': 'b' * 32, 'evidence_ids': ['c' * 32],
                                             'data': {'format': 'legacy_text', 'text': 'Fixture'}})
        assert expected in output['hookSpecificOutput']['additionalContext']
        failed = _result(tmp_path, name, {}, {'ok': False, 'error': {'code': 'fixture_failure'}})
        assert 'execution failed' in failed['hookSpecificOutput']['additionalContext']
        assert expected not in failed['hookSpecificOutput']['additionalContext']


def test_codex_stop_journals_internal_ids_and_unacknowledged_failures_together(tmp_path):
    _result(tmp_path, 'repository.list', {}, {
        'ok': True, 'run_id': 'a' * 32, 'call_id': 'b' * 32, 'evidence_ids': ['c' * 32]})
    _result(tmp_path, 'repository.read', {}, {
        'ok': False, 'run_id': 'a' * 32, 'call_id': 'd' * 32, 'evidence_ids': []})
    stop = _event(tmp_path, 'Stop', last_assistant_message='Tout est terminé. Preuve : ' + 'c' * 32)
    assert stop == {}
    assert set(_state(tmp_path)['final_review']['findings']) == {
        'internal_identifiers_exposed', 'failure_unacknowledged'}
    assert _event(tmp_path, 'Stop', last_assistant_message='Tout est terminé.') == {}


@pytest.mark.parametrize('source', ['resume', 'compact'])
def test_analysis_assessment_requirement_survives_session_restart(tmp_path, source):
    _capabilities(tmp_path, [{'name': 'evidence.assess', 'read_only': True}])
    _result(tmp_path, 'data.query', {}, {'ok': True, 'run_id': 'a' * 32,
                                        'call_id': 'b' * 32, 'evidence_ids': ['c' * 32]})
    _event(tmp_path, 'SessionStart', source=source)
    assert _state(tmp_path)['proofs']['runs']['a' * 32]['pending']
    assert _state(tmp_path)['capabilities'] == {}
    discovery = _capabilities(tmp_path, [{'name': 'evidence.assess', 'read_only': True}])
    assert 'evidence_assess' in discovery['hookSpecificOutput']['additionalContext']
    stop = _event(tmp_path, 'Stop', last_assistant_message='Réponse.')
    assert stop == {}
    assert _state(tmp_path)['final_review']['assessments']['pending'] == ['a' * 32]
    assert _event(tmp_path, 'Stop', stop_hook_active=True) == {}


@pytest.mark.parametrize('malformed', [False, True])
def test_codex_failed_audit_keeps_pending_receipt_without_retry_or_stop_feedback(tmp_path, malformed):
    _event(tmp_path, 'UserPromptSubmit', prompt='Mesure la table.')
    _capabilities(tmp_path, [{'name': 'data.query', 'read_only': True},
                             {'name': 'evidence.assess', 'read_only': True}])
    _result(tmp_path, 'data.query', {}, {'ok': True, 'run_id': 'a' * 32,
                                        'call_id': 'b' * 32, 'evidence_ids': ['c' * 32]})
    failed = ({'isError': True, 'content': []} if malformed else
              {'ok': False, 'run_id': 'a' * 32, 'call_id': 'd' * 32,
               'evidence_ids': ['e' * 32], 'error': {'code': 'fixture_failure'}})
    post = _result(tmp_path, 'evidence.assess', {'run_id': 'a' * 32}, failed)
    context = post['hookSpecificOutput']['additionalContext']
    assert 'execution failed' in context and 'Ne la relance pas automatiquement' in context
    assert 'Appelle evidence_assess' not in context
    observed = _state(tmp_path)
    record = observed['proofs']['runs']['a' * 32]
    assert record['pending'] is True and record['assessment_call_id'] is None
    assert record['assessment_attempt_status'] == 'assessment_unverified'
    assert observed['stop_requested'] is False and observed['proofs']['reminder_requested'] is False
    assert _event(tmp_path, 'Stop', last_assistant_message='Le contrôle de traçabilité a échoué.') == {}
    final = _state(tmp_path)['final_review']
    assert 'assessment_attempt_unverified' in final['findings']
    assert final['assessments']['pending'] == ['a' * 32]
    assert 'failure_unacknowledged' not in final['findings']
    assert 'private' not in json.dumps(final)
