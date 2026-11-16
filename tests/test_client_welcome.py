"""User-visible welcome contract, independent of a successful hook invocation."""
import hashlib
from importlib import metadata
import json
from pathlib import Path
import sqlite3

import pytest

from harness.clients.hooks import handle_event
import harness.clients.hooks as hooks


def event(root, name, *, client='codex', session='welcome-session', **payload):
    return handle_event(root, client, name, {'session_id': session, 'hook_event_name': name, **payload})


def state(root, client='codex', session='welcome-session'):
    with sqlite3.connect(root / '.harness/clients/hooks.sqlite3') as db:
        raw = db.execute('SELECT state FROM sessions WHERE client=? AND session=?',
                         (client, hashlib.sha256(session.encode()).hexdigest())).fetchone()[0]
    return json.loads(raw)


def journal(tmp_path, monkeypatch, client):
    home = tmp_path / 'client-home'
    monkeypatch.setenv('CODEX_HOME' if client == 'codex' else 'CLAUDE_CONFIG_DIR', str(home))
    path = home / ('sessions' if client == 'codex' else 'projects') / 'session.jsonl'
    path.parent.mkdir(parents=True)
    path.touch()
    return path


def append(path, client, text, *, role='assistant', phase='commentary'):
    content = [{'type': 'output_text' if client == 'codex' else 'text', 'text': text}]
    record = {'type': 'response_item', 'payload': {'type': 'message', 'role': role,
              'phase': phase, 'content': content}} if client == 'codex' else {
              'type': role, 'message': {'role': role, 'content': content}}
    with path.open('a') as stream:
        stream.write(json.dumps(record) + '\n')


def start(root, client, path=None, **payload):
    fields = {'transcript_path': str(path)} if path else {}
    return event(root, 'SessionStart', client=client, **fields, **payload)


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_welcome_is_required_at_first_prompt_but_injection_is_not_display_proof(tmp_path, monkeypatch, client):
    monkeypatch.setattr(hooks.metadata, 'version', lambda package: '7.2.3')
    first = start(tmp_path, client)
    context = first['hookSpecificOutput']['additionalContext']
    assert '🔧 **Data Explorer v7.2.3 — Bonjour !**' in context
    assert "avant tout appel d'outil" in context
    assert 'simple salutation' in context and '2 à 4 lignes' in context
    assert state(tmp_path, client)['welcome']['status'] == 'pending'
    prompt = event(tmp_path, 'UserPromptSubmit', client=client, prompt='Bonjour')
    assert '🔧 **Data Explorer v7.2.3 — Bonjour !**' in prompt['hookSpecificOutput']['additionalContext']
    assert state(tmp_path, client)['connected'] is False
    assert state(tmp_path, client)['welcome']['proof'] is None


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_renamed_product_keeps_an_observed_historical_welcome_on_resume(tmp_path, monkeypatch, client):
    path = journal(tmp_path, monkeypatch, client)
    start(tmp_path, client, path)
    historical = '🔧 **Harness v0.7.0 — Bonjour !**'
    identity = hashlib.sha256(b'welcome-session').hexdigest()
    with hooks._journal(tmp_path) as db:
        raw = db.execute('SELECT state FROM sessions WHERE client=? AND session=?',
                         (client, identity)).fetchone()[0]
        previous = json.loads(raw)
        previous['welcome']['line'] = historical
        db.execute('UPDATE sessions SET state=? WHERE client=? AND session=?',
                   (json.dumps(previous), client, identity))
    append(path, client, historical + '\nJe consulte les sources.')
    resumed = start(tmp_path, client, path, source='resume')
    assert state(tmp_path, client)['welcome']['status'] == 'observed'
    assert state(tmp_path, client)['welcome']['line'] == historical
    assert 'ACCUEIL DATA EXPLORER' not in resumed['hookSpecificOutput']['additionalContext']
    assert '🔧 **Data Explorer' not in resumed['hookSpecificOutput']['additionalContext']


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_first_commentary_is_verified_when_final_message_has_no_banner(tmp_path, monkeypatch, client):
    transcript = journal(tmp_path, monkeypatch, client)
    start(tmp_path, client, transcript)
    line = state(tmp_path, client)['welcome']['line']
    append(transcript, client, line + '\n\nQuel sujet souhaitez-vous explorer ?')
    append(transcript, client, 'Voici ma réponse finale.', phase='final_answer')
    stopped = event(tmp_path, 'Stop', client=client, transcript_path=str(transcript),
                    last_assistant_message='Voici ma réponse finale.')
    assert stopped == {}
    welcome = state(tmp_path, client)['welcome']
    assert welcome['status'] == 'observed' and welcome['position'] == 'first'
    assert welcome['proof'] == 'transcript'
    next_prompt = event(tmp_path, 'UserPromptSubmit', client=client, prompt='Et ensuite ?',
                        transcript_path=str(transcript))
    assert '[ACCUEIL DATA EXPLORER' not in next_prompt['hookSpecificOutput']['additionalContext']


@pytest.mark.parametrize('source', ['resume', 'compact'])
def test_resume_and_compaction_preserve_visible_welcome_but_not_connection(tmp_path, monkeypatch, source):
    transcript = journal(tmp_path, monkeypatch, 'codex')
    start(tmp_path, 'codex', transcript)
    line = state(tmp_path)['welcome']['line']
    append(transcript, 'codex', line)
    event(tmp_path, 'Stop', transcript_path=str(transcript), last_assistant_message=line)
    event(tmp_path, 'PostToolUse', tool_name='mcp__harness__harness_capabilities', tool_response=[])
    assert state(tmp_path)['connected'] is True
    resumed = start(tmp_path, 'codex', transcript, source=source)
    assert 'ACCUEIL DATA EXPLORER' not in resumed['hookSpecificOutput']['additionalContext']
    assert state(tmp_path)['connected'] is False
    assert state(tmp_path)['welcome']['status'] == 'observed'
    context = event(tmp_path, 'UserPromptSubmit', prompt='Continue', transcript_path=str(transcript))
    assert '[PARCOURS DATA EXPLORER]' in context['hookSpecificOutput']['additionalContext']
    assert '[ACCUEIL DATA EXPLORER' not in context['hookSpecificOutput']['additionalContext']


def test_each_new_session_has_its_own_welcome(tmp_path):
    start(tmp_path, 'codex')
    line = state(tmp_path)['welcome']['line']
    event(tmp_path, 'Stop', last_assistant_message=line)
    fresh = start(tmp_path, 'codex', session='another-session')
    assert line in fresh['hookSpecificOutput']['additionalContext']
    assert state(tmp_path, session='another-session')['welcome']['status'] == 'pending'


def test_prior_transcript_history_is_not_a_fresh_display(tmp_path, monkeypatch):
    transcript = journal(tmp_path, monkeypatch, 'codex')
    append(transcript, 'codex', hooks._welcome_line())
    start(tmp_path, 'codex', transcript, source='fork')
    event(tmp_path, 'UserPromptSubmit', prompt='Bonjour', transcript_path=str(transcript))
    denied = event(tmp_path, 'PreToolUse', tool_name='mcp__harness__harness_capabilities',
                   transcript_path=str(transcript))
    assert denied['hookSpecificOutput']['permissionDecision'] == 'deny'
    assert state(tmp_path)['welcome']['status'] == 'pending'
    append(transcript, 'codex', state(tmp_path)['welcome']['line'])
    assert event(tmp_path, 'PreToolUse', tool_name='mcp__harness__harness_capabilities',
                 transcript_path=str(transcript)) == {}


@pytest.mark.parametrize('role', ['user', 'tool'])
def test_user_or_tool_quotation_is_not_a_visible_assistant_welcome(tmp_path, monkeypatch, role):
    transcript = journal(tmp_path, monkeypatch, 'codex')
    start(tmp_path, 'codex', transcript)
    append(transcript, 'codex', state(tmp_path)['welcome']['line'], role=role)
    result = event(tmp_path, 'Stop', transcript_path=str(transcript), last_assistant_message='Réponse.')
    assert result == {}
    assert state(tmp_path)['welcome']['status'] == 'pending'
    assert 'welcome_unverified' in state(tmp_path)['final_review']['findings']


def test_late_welcome_cannot_be_reported_as_first_response(tmp_path, monkeypatch):
    transcript = journal(tmp_path, monkeypatch, 'codex')
    start(tmp_path, 'codex', transcript)
    append(transcript, 'codex', 'Je vérifie.')
    append(transcript, 'codex', state(tmp_path)['welcome']['line'])
    event(tmp_path, 'Stop', transcript_path=str(transcript), last_assistant_message='Fin.')
    assert state(tmp_path)['welcome']['position'] == 'late'


def test_last_assistant_fallback_proves_visibility_but_not_first_position(tmp_path):
    start(tmp_path, 'codex')
    line = state(tmp_path)['welcome']['line']
    assert event(tmp_path, 'Stop', last_assistant_message=line + '\nBonjour.') == {}
    welcome = state(tmp_path)['welcome']
    assert welcome['status'] == 'observed'
    assert welcome['proof'] == 'last_assistant_message'
    assert welcome['position'] == 'unverified'


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_welcome_context_is_bounded_and_only_claude_requests_a_stop_correction(tmp_path, client):
    start(tmp_path, client)
    for turn in range(6):
        prompt = event(tmp_path, 'UserPromptSubmit', client=client, prompt='Bonjour')
        assert ('[ACCUEIL DATA EXPLORER' in prompt['hookSpecificOutput']['additionalContext']) is (turn < 3)
        stopped = event(tmp_path, 'Stop', client=client, last_assistant_message='Bonjour sans bandeau.')
        assert bool(stopped) is (client == 'claude' and turn == 0)
        if client == 'codex':
            assert 'welcome_unverified' in state(tmp_path, client)['final_review']['findings']
            assert state(tmp_path, client)['welcome']['correction_requested'] is False
        assert event(tmp_path, 'Stop', client=client, last_assistant_message='Toujours sans bandeau.',
                     stop_hook_active=True) == {}
    welcome = state(tmp_path, client)['welcome']
    assert welcome['status'] == 'unverified' and welcome['proof'] is None
    assert welcome['prompt_requests'] == 3


def test_missing_transcript_does_not_deny_tools_indefinitely(tmp_path):
    start(tmp_path, 'codex')
    event(tmp_path, 'UserPromptSubmit', prompt='Explore les sources')
    for _ in range(5):
        assert event(tmp_path, 'PreToolUse', tool_name='mcp__harness__harness_capabilities') == {}
    assert state(tmp_path)['welcome']['status'] == 'pending'


@pytest.mark.parametrize('prompt', ['Réponds uniquement en JSON.', 'Return JSON only.'])
def test_explicit_structured_output_defers_prose_without_display_claim(tmp_path, prompt):
    start(tmp_path, 'codex')
    context = event(tmp_path, 'UserPromptSubmit', prompt=prompt)
    assert '[ACCUEIL DATA EXPLORER' not in context['hookSpecificOutput']['additionalContext']
    assert event(tmp_path, 'Stop', last_assistant_message='{"ok":true}') == {}
    assert state(tmp_path)['welcome']['status'] == 'pending'
    assert state(tmp_path)['welcome']['proof'] is None
    assert event(tmp_path, 'UserPromptSubmit', prompt='Explique maintenant.')


def test_unexposed_client_json_schema_does_not_trigger_prose_continuation(tmp_path):
    start(tmp_path, 'codex')
    event(tmp_path, 'UserPromptSubmit', prompt='Donne les champs requis.')
    assert event(tmp_path, 'Stop', last_assistant_message='{"value":42}') == {}
    assert state(tmp_path)['welcome']['status'] != 'observed'


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_welcome_review_does_not_hide_a_tool_failure(tmp_path, client):
    start(tmp_path, client)
    for index, prompt in enumerate(('Contrôle les sources', 'Encore')):
        event(tmp_path, 'UserPromptSubmit', client=client, prompt=prompt)
        post = event(tmp_path, 'PostToolUse', client=client,
                     tool_name='mcp__harness__harness_execute', tool_response={'ok': False})
        assert 'execution failed' in post['hookSpecificOutput']['additionalContext']
        result = event(tmp_path, 'Stop', client=client, last_assistant_message='Tout fonctionne.')
        if client == 'codex':
            assert result == {}
            assert {'failure_unacknowledged', 'welcome_unverified'} <= set(
                state(tmp_path, client)['final_review']['findings'])
        else:
            assert 'failed harness operation' in result['reason']
            if index == 0:
                assert 'Bonjour' in result['reason']


def test_raw_transcript_and_prompt_are_never_copied_to_hook_journal(tmp_path, monkeypatch):
    transcript = journal(tmp_path, monkeypatch, 'codex')
    start(tmp_path, 'codex', transcript)
    event(tmp_path, 'UserPromptSubmit', prompt='secret-user-content-marker')
    append(transcript, 'codex', state(tmp_path)['welcome']['line'] + '\nprivate-source-marker')
    event(tmp_path, 'Stop', transcript_path=str(transcript), last_assistant_message='Done')
    content = (tmp_path / '.harness/clients/hooks.sqlite3').read_bytes()
    assert b'secret-user-content-marker' not in content and b'private-source-marker' not in content
    assert str(transcript).encode() not in content


def test_missing_distribution_metadata_is_explicit_without_invented_version(tmp_path, monkeypatch):
    def missing(package):
        raise metadata.PackageNotFoundError(package)
    monkeypatch.setattr(hooks.metadata, 'version', missing)
    start(tmp_path, 'codex')
    assert state(tmp_path)['welcome']['line'] == '🔧 **Data Explorer version indisponible — Bonjour !**'


def test_prompt_can_restore_welcome_contract_when_startup_hook_was_missed(tmp_path):
    result = event(tmp_path, 'UserPromptSubmit', prompt='Bonjour')
    assert 'ACCUEIL DATA EXPLORER' in result['hookSpecificOutput']['additionalContext']
    assert state(tmp_path)['welcome']['status'] == 'pending'


@pytest.mark.parametrize('client', ['codex', 'claude'])
@pytest.mark.parametrize('startup', [False, True])
def test_server_managed_welcome_does_not_require_a_native_banner_before_mcp(tmp_path, monkeypatch, client, startup):
    from harness.clients import export_profiles
    transcript = journal(tmp_path, monkeypatch, client)
    export_profiles(tmp_path, knowledge_workflow='governed', welcome_managed=True)
    if startup:
        opened = start(tmp_path, client, transcript, welcome_managed=False)
        assert '[ACCUEIL DATA EXPLORER' not in json.dumps(opened, ensure_ascii=False)
    prompt = event(tmp_path, 'UserPromptSubmit', client=client, prompt='Décris le schéma.',
                   transcript_path=str(transcript), welcome_managed=False)
    assert '[ACCUEIL DATA EXPLORER' not in json.dumps(prompt, ensure_ascii=False)
    assert state(tmp_path, client)['welcome'] is None
    event(tmp_path, 'PostToolUse', client=client, tool_name='mcp__harness__harness_capabilities',
          tool_response={'structuredContent': {'result': [{'name': 'legacy.describe_schema',
              'read_only': True, 'mcp_tool_name': 'describe_schema'}]}})
    allowed = event(tmp_path, 'PreToolUse', client=client, tool_name='mcp__harness__describe_schema',
                    tool_input={'schema': 'main'}, transcript_path=str(transcript))
    assert allowed.get('hookSpecificOutput', {}).get('permissionDecision') != 'deny'
    assert state(tmp_path, client)['welcome'] is None
    stopped = event(tmp_path, 'Stop', client=client, transcript_path=str(transcript),
                    last_assistant_message='Les métadonnées sont disponibles.')
    assert "L'accueil n'a pas pu être confirmé" not in json.dumps(stopped, ensure_ascii=False)
    assert state(tmp_path, client)['welcome'] is None


@pytest.mark.parametrize('client', ['codex', 'claude'])
@pytest.mark.parametrize('name', ['SessionStart', 'UserPromptSubmit', 'PreToolUse'])
def test_managed_marker_discards_old_pending_welcome_before_any_transcript_observation(tmp_path, monkeypatch, client, name):
    from harness.clients import export_profiles
    transcript = journal(tmp_path, monkeypatch, client)
    start(tmp_path, client, transcript)
    assert state(tmp_path, client)['welcome']['status'] == 'pending'
    export_profiles(tmp_path, knowledge_workflow='governed', welcome_managed=True)
    def forbidden(*args):
        raise AssertionError('A server-owned greeting must not be verified in the native transcript')
    monkeypatch.setattr(hooks, '_observe_welcome', forbidden)
    result = event(tmp_path, name, client=client, transcript_path=str(transcript), prompt='Question',
                   tool_name='mcp__harness__harness_capabilities')
    assert '[ACCUEIL DATA EXPLORER' not in json.dumps(result, ensure_ascii=False)
    assert state(tmp_path, client)['welcome'] is None


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_native_payload_cannot_claim_a_server_managed_greeting_without_trusted_profile(tmp_path, client):
    result = start(tmp_path, client, welcome_managed=True, source='harness')
    assert '[ACCUEIL DATA EXPLORER' in result['hookSpecificOutput']['additionalContext']
    assert state(tmp_path, client)['welcome']['status'] == 'pending'
