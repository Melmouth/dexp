"""Adversarial welcome checks against public native Codex transcript records."""
import json
import sqlite3

import pytest

from harness.clients import hooks


def _native(text, *, role='assistant', phase='commentary', channel=None):
    message = {'type': 'message', 'role': role, 'phase': phase,
               'content': [{'type': 'output_text', 'text': text}]}
    if channel is not None:
        message['channel'] = channel
    return {'type': 'response_item', 'payload': message}


@pytest.fixture
def transcript(tmp_path, monkeypatch):
    home = tmp_path / '.codex'
    path = home / 'sessions' / '2026' / 'session.jsonl'
    path.parent.mkdir(parents=True)
    path.write_text('')
    monkeypatch.setenv('CODEX_HOME', str(home))
    payload = {'transcript_path': str(path)}
    welcome = hooks._new_welcome('codex', payload)
    return path, payload, welcome


def _write(path, records):
    path.write_text(''.join(json.dumps(record) + '\n' for record in records))


def test_native_commentary_banner_is_observed_even_when_final_answer_omits_it(transcript):
    path, payload, welcome = transcript
    _write(path, [_native(welcome['line'] + '\nJe peux vous aider.'),
                  _native('Voici ma réponse.', phase='final_answer')])
    observed, complete = hooks._observe_welcome('codex', payload, welcome, 'Stop')
    assert observed and complete
    assert welcome['position'] == 'first' and welcome['proof'] == 'transcript'


def test_native_final_banner_after_an_earlier_commentary_is_late(transcript):
    path, payload, welcome = transcript
    _write(path, [_native('Je commence mon analyse.'),
                  _native(welcome['line'] + '\nRéponse.', phase='final_answer')])
    hooks._observe_welcome('codex', payload, welcome, 'Stop')
    assert welcome['status'] == 'observed'
    assert welcome['position'] == 'late'


@pytest.mark.parametrize('internal', [
    {'phase': 'analysis'}, {'phase': 'commentary', 'channel': 'analysis'},
])
def test_internal_reasoning_cannot_prove_visible_welcome(transcript, internal):
    path, payload, welcome = transcript
    _write(path, [_native(welcome['line'], **internal),
                  _native('Réponse sans accueil.', phase='final_answer')])
    observed, _ = hooks._observe_welcome('codex', payload, welcome, 'Stop')
    assert not observed
    assert welcome['status'] == 'pending'


def test_user_and_tool_quoted_banner_do_not_count_as_assistant_welcome(transcript):
    path, payload, welcome = transcript
    _write(path, [_native(welcome['line'], role='user'),
                  {'type': 'response_item', 'payload': {
                      'type': 'custom_tool_call_output', 'output': welcome['line']}},
                  _native('> ' + welcome['line']),
                  _native('```text\n' + welcome['line'] + '\n```', phase='final_answer')])
    observed, complete = hooks._observe_welcome('codex', payload, welcome, 'Stop')
    assert complete and not observed


def test_indented_markdown_code_example_does_not_prove_welcome(transcript):
    path, payload, welcome = transcript
    _write(path, [_native('    ' + welcome['line'] + '\n    Ceci est un exemple.')])
    observed, _ = hooks._observe_welcome('codex', payload, welcome, 'Stop')
    assert not observed


def test_malformed_preceding_record_prevents_claiming_first_position(transcript):
    path, payload, welcome = transcript
    path.write_text('{broken transcript record\n' + json.dumps(_native(welcome['line'])) + '\n')
    observed, complete = hooks._observe_welcome('codex', payload, welcome, 'Stop')
    assert observed and not complete
    assert welcome['position'] != 'first'


def test_last_message_fallback_proves_visibility_but_not_first_position(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / '.codex'))
    welcome = hooks._new_welcome('codex', {})
    observed, complete = hooks._observe_welcome(
        'codex', {'last_assistant_message': welcome['line']}, welcome, 'Stop')
    assert observed and not complete
    assert welcome['position'] == 'unverified'
    assert welcome['proof'] == 'last_assistant_message'


def test_transcript_outside_client_sessions_cannot_supply_welcome(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / '.codex'))
    path = tmp_path / 'untrusted.jsonl'
    path.write_text(json.dumps(_native(hooks._welcome_line())) + '\n')
    payload = {'transcript_path': str(path)}
    welcome = hooks._new_welcome('codex', payload)
    observed, complete = hooks._observe_welcome('codex', payload, welcome, 'Stop')
    assert not observed and not complete


def test_transcript_path_switch_cannot_borrow_another_sessions_welcome(transcript):
    path, payload, welcome = transcript
    other = path.with_name('other-session.jsonl')
    other.write_text(json.dumps(_native(welcome['line'])) + '\n')
    observed, complete = hooks._observe_welcome(
        'codex', {**payload, 'transcript_path': str(other)}, welcome, 'Stop')
    assert not observed and not complete


def test_unrelated_previous_history_is_outside_new_session_capture(transcript):
    path, payload, _ = transcript
    _write(path, [_native('Historique antérieur sans accueil.')])
    welcome = hooks._new_welcome('codex', payload)
    with path.open('a') as stream:
        stream.write(json.dumps(_native(welcome['line'])) + '\n')
    observed, complete = hooks._observe_welcome('codex', payload, welcome, 'Stop')
    assert observed and complete and welcome['position'] == 'first'


def _state(workspace):
    with sqlite3.connect(workspace / '.harness/clients/hooks.sqlite3') as conn:
        return json.loads(conn.execute('SELECT state FROM sessions').fetchone()[0])


@pytest.mark.parametrize('source', ['resume', 'compact'])
def test_observed_welcome_survives_native_resume_and_compaction(transcript, tmp_path, source):
    path, payload, welcome = transcript
    workspace = tmp_path / 'workspace'
    common = {**payload, 'session_id': 'visible-session'}
    hooks.handle_event(workspace, 'codex', 'SessionStart', {**common, 'source': 'startup'})
    _write(path, [_native(welcome['line']), _native('Question traitée.', phase='final_answer')])
    hooks.handle_event(workspace, 'codex', 'Stop', {**common, 'last_assistant_message': 'Question traitée.'})
    assert _state(workspace)['welcome']['status'] == 'observed'
    start = hooks.handle_event(workspace, 'codex', 'SessionStart', {**common, 'source': source})
    assert welcome['line'] not in json.dumps(start, ensure_ascii=False)
    prompt = hooks.handle_event(workspace, 'codex', 'UserPromptSubmit', {**common, 'prompt': 'La suite.'})
    assert welcome['line'] not in json.dumps(prompt, ensure_ascii=False)
    assert '[PARCOURS DATA EXPLORER]' in prompt['hookSpecificOutput']['additionalContext']
    assert _state(workspace)['welcome']['position'] == 'first'


@pytest.mark.parametrize('client', ['codex', 'claude'])
@pytest.mark.parametrize('source', ['resume', 'compact'])
def test_interruption_before_stop_recovers_display_proof_before_startup_context(
        tmp_path, monkeypatch, client, source):
    """A visible message survives even when the process missed its closing hook."""
    home = tmp_path / 'client-home'
    monkeypatch.setenv('CODEX_HOME' if client == 'codex' else 'CLAUDE_CONFIG_DIR', str(home))
    path = home / ('sessions' if client == 'codex' else 'projects') / 'session.jsonl'
    path.parent.mkdir(parents=True)
    path.touch()
    workspace = tmp_path / 'workspace'
    common = {'session_id': 'interrupted-session', 'transcript_path': str(path)}
    hooks.handle_event(workspace, client, 'SessionStart', {**common, 'source': 'startup'})
    line = _state(workspace)['welcome']['line']
    record = _native(line) if client == 'codex' else {
        'type': 'assistant', 'message': {'role': 'assistant',
                                        'content': [{'type': 'text', 'text': line}]}}
    _write(path, [record])
    # Simulate termination after displaying the message, before any hook can
    # acknowledge it. The SQLite receipt is still pending; the transcript is not.
    assert _state(workspace)['welcome']['status'] == 'pending'
    restarted = hooks.handle_event(workspace, client, 'SessionStart', {**common, 'source': source})
    assert '[ACCUEIL DATA EXPLORER' not in restarted['hookSpecificOutput']['additionalContext']
    recovered = _state(workspace)
    assert recovered['welcome']['status'] == 'observed'
    assert recovered['welcome']['position'] == 'first'
    assert recovered['welcome']['proof'] == 'transcript'
    assert recovered['connected'] is False
    next_prompt = hooks.handle_event(workspace, client, 'UserPromptSubmit', {
        **common, 'prompt': 'Continue la conversation.'})
    assert '[ACCUEIL DATA EXPLORER' not in next_prompt['hookSpecificOutput']['additionalContext']
    assert '[PARCOURS DATA EXPLORER]' in next_prompt['hookSpecificOutput']['additionalContext']


def test_clear_does_not_reuse_an_observed_welcome_from_previous_history(transcript, tmp_path):
    path, payload, welcome = transcript
    workspace = tmp_path / 'workspace'
    common = {**payload, 'session_id': 'cleared-session'}
    hooks.handle_event(workspace, 'codex', 'SessionStart', {**common, 'source': 'startup'})
    _write(path, [_native(welcome['line'])])
    hooks.handle_event(workspace, 'codex', 'Stop', {**common, 'last_assistant_message': welcome['line']})
    hooks.handle_event(workspace, 'codex', 'SessionStart', {**common, 'source': 'clear'})
    assert _state(workspace)['welcome']['status'] == 'pending'
    with path.open('a') as stream:
        stream.write(json.dumps(_native('Réponse sans le nouvel accueil.')) + '\n')
    result = hooks.handle_event(workspace, 'codex', 'Stop', {
        **common, 'last_assistant_message': 'Réponse sans le nouvel accueil.'})
    assert result == {}
    assert _state(workspace)['welcome']['status'] != 'observed'
    assert 'welcome_unverified' in _state(workspace)['final_review']['findings']
    assert _state(workspace)['stop_requested'] is False


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_welcome_and_proof_follow_client_specific_final_review(tmp_path, client):
    workspace = tmp_path / 'workspace'
    common = {'session_id': 'limited-session'}
    hooks.handle_event(workspace, client, 'SessionStart', {**common, 'source': 'startup'})
    hooks.handle_event(workspace, client, 'UserPromptSubmit', {**common, 'prompt': 'Analyse ces données.'})
    hooks.handle_event(workspace, client, 'PostToolUse', {
        **common, 'tool_name': 'mcp__harness__harness_execute',
        'tool_response': {'ok': True, 'run_id': 'a' * 32, 'evidence_ids': ['b' * 32]}})
    final_payload = {**common, 'last_assistant_message': 'Résultat sans accueil. Preuve : ' + 'b' * 32}
    first = hooks.handle_event(workspace, client, 'Stop', final_payload)
    if client == 'codex':
        assert first == {}
        findings = {'welcome_unverified', 'internal_identifiers_exposed'}
        assert set(_state(workspace)['final_review']['findings']) == findings
        assert hooks.handle_event(workspace, client, 'Stop', {
            **final_payload, 'stop_hook_active': True}) == {}
        state = _state(workspace)
        assert set(state['final_review']['findings']) == findings
        assert state['stop_requested'] is False
        assert state['welcome']['correction_requested'] is False
        assert state['welcome']['status'] != 'observed'
        return
    assert first['decision'] == 'block'
    assert 'Retire-les de la réponse métier' in first['reason'] and 'accueil' in first['reason']
    # A native continuation may be represented by a new user prompt and turn id.
    hooks.handle_event(workspace, client, 'UserPromptSubmit', {
        **common, 'prompt': first['reason'], 'turn_id': 'continued-turn'})
    continued = hooks.handle_event(workspace, client, 'Stop', {
        **common, 'stop_hook_active': True, 'turn_id': 'continued-turn',
        'last_assistant_message': 'Toujours absent.'})
    assert continued == {}
    assert _state(workspace)['welcome']['correction_requested'] is True
