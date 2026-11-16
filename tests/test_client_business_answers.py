"""Business answers cite readable sources; execution identifiers remain internal."""
import json
import sqlite3
import tomllib

import pytest

from harness.clients import export_profiles
from harness.clients.hooks import MAX_INTERNAL_IDENTIFIERS, handle_event

RUN, CALL, EVIDENCE = 'a' * 32, 'b' * 32, 'c' * 32


def event(root, name, *, client='codex', session='business-answer', **fields):
    return handle_event(root, client, name, {'session_id': session, **fields})


def receipt(root, *, client='codex', **fields):
    return event(root, 'PostToolUse', client=client, tool_name='mcp__harness__repository_read',
                 tool_input={'path': 'documentation.md'}, tool_response={
                     'ok': True, 'run_id': RUN, 'call_id': CALL, 'evidence_ids': [EVIDENCE],
                     'data': {'text': 'private-source-marker'}}, **fields)


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_business_answer_without_technical_ids_is_accepted_and_receipts_stay_internal(tmp_path, client):
    receipt(tmp_path, client=client)
    assert event(tmp_path, 'Stop', client=client, last_assistant_message=(
        'La documentation consultée décrit silver.d_supplier comme référentiel fournisseurs. '
        'Le grain historique reste à vérifier.')) == {}
    with sqlite3.connect(tmp_path / '.harness/clients/hooks.sqlite3') as db:
        state = json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
    assert {RUN, CALL, EVIDENCE} <= set(state['internal_identifiers'])
    assert state['receipts'][0]['call_id'] == CALL
    assert 'private-source-marker' not in json.dumps(state)


@pytest.mark.parametrize('identifier', [RUN, CALL, EVIDENCE, CALL.upper()])
@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_known_execution_identifier_is_detected_without_a_technical_label(tmp_path, identifier, client):
    receipt(tmp_path, client=client)
    response = event(tmp_path, 'Stop', client=client,
                     last_assistant_message='Fournisseurs vérifiés. Preuve : ' + identifier)
    if client == 'codex':
        assert response == {}
        assert 'internal_identifiers_exposed' in _saved_state(tmp_path)['final_review']['findings']
        assert _saved_state(tmp_path)['stop_requested'] is False
    else:
        assert response['decision'] == 'block'
        assert 'Retire-les de la réponse métier' in response['reason']
        assert 'sources, objets et mesures' in response['reason']
        assert identifier not in response['reason']
    assert event(tmp_path, 'Stop', client=client, last_assistant_message='Encore ' + identifier) == {}


@pytest.mark.parametrize('label', ['run_id', 'evidence_ids', 'call_id', 'audit_run_id', 'since_call_id'])
def test_labelled_execution_identifiers_are_not_presented_as_business_proof(tmp_path, label):
    response = event(tmp_path, 'Stop', last_assistant_message=f'{label}: `{RUN}`')
    assert response == {}
    assert 'internal_identifiers_exposed' in _saved_state(tmp_path)['final_review']['findings']


def test_business_hash_and_supplier_identifiers_are_not_filtered_as_execution_ids(tmp_path):
    receipt(tmp_path)
    assert event(tmp_path, 'Stop', last_assistant_message='Le supplier_id demandé vaut ' + 'd' * 32) == {}
    assert event(tmp_path, 'Stop', last_assistant_message='Le document a pour empreinte SHA256 ' + 'a' * 64) == {}


def test_identifier_guard_survives_turn_change_and_compaction_without_storing_response(tmp_path):
    receipt(tmp_path, turn_id='first')
    event(tmp_path, 'UserPromptSubmit', turn_id='second')
    response = event(tmp_path, 'Stop', turn_id='second', last_assistant_message='Observation ' + CALL)
    assert response == {}
    assert 'internal_identifiers_exposed' in _saved_state(tmp_path)['final_review']['findings']
    event(tmp_path, 'SessionStart', source='compact')
    with sqlite3.connect(tmp_path / '.harness/clients/hooks.sqlite3') as db:
        state = json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])
    assert CALL in state['internal_identifiers']
    assert 'Observation' not in json.dumps(state)


def test_claude_internal_agent_handoff_keeps_ids_and_does_not_change_parent_receipts(tmp_path):
    kwargs = {'client': 'claude', 'agent_id': 'reviewer-one', 'agent_type': 'harness_reviewer'}
    receipt(tmp_path, **kwargs)
    assert event(tmp_path, 'Stop', **kwargs, last_assistant_message=f'run_id={RUN}; evidence_ids={EVIDENCE}') == {}
    assert event(tmp_path, 'Stop', client='claude', last_assistant_message='Résultat métier.') == {}
    with sqlite3.connect(tmp_path / '.harness/clients/hooks.sqlite3') as db:
        states = [json.loads(row[0]) for row in db.execute('SELECT state FROM sessions')]
    assert len(states) == 2
    assert len([state for state in states if state['internal_agent']]) == 1
    assert not next(state for state in states if not state['internal_agent'])['receipts']


def test_claude_main_agent_type_alone_does_not_disable_business_guard(tmp_path):
    response = event(tmp_path, 'Stop', client='claude', agent_type='harness_reviewer',
                     last_assistant_message=f'run_id={RUN}')
    assert response['decision'] == 'block'


@pytest.mark.parametrize('matching_session', [False, True])
def test_codex_subagent_exception_requires_matching_native_transcript_metadata(tmp_path, monkeypatch, matching_session):
    codex_root = tmp_path / 'codex'
    journal = codex_root / 'sessions/rollout.jsonl'
    journal.parent.mkdir(parents=True)
    journal.write_text(json.dumps({'type': 'session_meta', 'payload': {
        'id': 'business-answer' if matching_session else 'another-session',
        'source': {'subagent': {'thread_spawn': {'parent_thread_id': 'parent-thread',
                                              'agent_role': 'harness_reviewer'}}}}}) + '\n')
    monkeypatch.setenv('CODEX_HOME', str(codex_root))
    response = event(tmp_path, 'Stop', transcript_path=str(journal), last_assistant_message=f'run_id={RUN}')
    assert response == {}
    saved = _saved_state(tmp_path)
    assert saved['internal_agent'] is matching_session
    assert ('final_review' not in saved) if matching_session else (
        'internal_identifiers_exposed' in saved['final_review']['findings'])


def test_identifier_retention_is_bounded_without_retaining_arbitrary_payload(tmp_path):
    from harness.clients.hooks import _remember_identifiers
    state = {}
    for number in range(MAX_INTERNAL_IDENTIFIERS + 20):
        _remember_identifiers(state, {'run_id': f'{number:032x}', 'data': {'secret': 'never-store'}})
    assert len(state['internal_identifiers']) == MAX_INTERNAL_IDENTIFIERS
    assert 'never-store' not in json.dumps(state)


def test_both_exported_profiles_keep_business_output_clean_and_internal_agent_handoffs_useful(tmp_path):
    export_profiles(tmp_path, 'both')
    for filename in ('AGENTS.md', 'CLAUDE.md', '.agents/skills/harness-investigate/SKILL.md',
                     '.claude/skills/harness-investigate/SKILL.md', '.harness-hooks/routing.md'):
        text = (tmp_path / filename).read_text()
        assert 'Cite the returned `run_id`' not in text
        assert 'citer run_id/evidence_ids' not in text
        assert 'Return findings with run/evidence identifiers' not in text
        assert ('identifiers internal' in text or 'identifiants techniques' in text
                or 'Keep `run_id`' in text)
    for role in ('harness_analyst', 'harness_reviewer'):
        claude = (tmp_path / f'.claude/agents/{role}.md').read_text()
        assert 'tools: mcp__harness__*' in claude and 'harness_execute' not in claude
        codex = tomllib.loads((tmp_path / f'.codex/agents/{role}.toml').read_text())
        assert 'parent agent' in codex['developer_instructions']
        assert 'evidence_ids' in claude and 'evidence_ids' in codex['developer_instructions']


def _business_capabilities(root, *, client='codex'):
    from harness.transports.tool_names import tool_name
    names = ('legacy.describe_schema', 'legacy.execute_sql', 'legacy.doc_search', 'legacy.etl_lineage',
             'legacy.doc_add', 'legacy.demonstrability_score', 'evidence.assess')
    event(root, 'PostToolUse', client=client, tool_name='mcp__harness__harness_capabilities', tool_response=[
        {'name': name, 'mcp_tool_name': tool_name(name), 'read_only': name != 'legacy.doc_add'}
        for name in names])


def _business_result(root, name, *, call_id=CALL, run_id=RUN, arguments=None, data=None, **fields):
    return event(root, 'PostToolUse', tool_name='mcp__harness__' + name, tool_input=arguments or {},
        tool_response={'ok': True, 'run_id': run_id, 'call_id': call_id,
                       'evidence_ids': [EVIDENCE], 'data': data or {}}, **fields)


def _saved_state(root):
    with sqlite3.connect(root / '.harness/clients/hooks.sqlite3') as db:
        return json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])


def test_real_prompt_and_first_tool_share_one_turn_without_losing_annotation_refusal(tmp_path):
    _business_capabilities(tmp_path)
    event(tmp_path, 'UserPromptSubmit', turn_id='first',
          prompt='Décris le schéma sans annotations. Réponds uniquement JSON.')
    _business_result(tmp_path, 'describe_schema', arguments={'schema': 'silver'}, turn_id='first')
    assert _saved_state(tmp_path)['knowledge']['opt_out']
    assert event(tmp_path, 'Stop', turn_id='first',
                 last_assistant_message='{"table":"silver.d_supplier","limite":"grain non vérifié"}') == {}


def test_metadata_cursor_survives_resume_but_new_question_uses_a_fresh_run(tmp_path):
    _business_capabilities(tmp_path)
    _business_result(tmp_path, 'describe_schema', arguments={'schema': 'silver'}, turn_id='metadata')
    _business_result(tmp_path, 'doc_search', call_id='d' * 32, arguments={'query': 'fournisseurs'}, turn_id='metadata')
    assert not _saved_state(tmp_path).get('proofs')
    event(tmp_path, 'SessionStart', source='resume')
    assert _saved_state(tmp_path)['legacy_windows']['latest'][RUN] == 'd' * 32
    event(tmp_path, 'UserPromptSubmit', turn_id='measures', prompt='Compte maintenant les fournisseurs.')
    _business_capabilities(tmp_path)
    new_run = 'f' * 32
    measured = _business_result(tmp_path, 'execute_sql', call_id='e' * 32, run_id=new_run,
                     arguments={'sql': 'SELECT COUNT(*) FROM silver.d_supplier'}, turn_id='measures')
    record = _saved_state(tmp_path)['proofs']['runs'][new_run]
    assert record['legacy_window_start'] == ''
    assert RUN not in _saved_state(tmp_path)['proofs']['runs']
    reason = measured['hookSpecificOutput']['additionalContext']
    assert 'evidence_assess' in reason and new_run in reason
    assert 'Appelle demonstrability_score' not in reason
    assert 'since_call_id=' + 'd' * 32 not in reason
    assert event(tmp_path, 'Stop', turn_id='measures', last_assistant_message='80 lignes observées.') == {}
    assert _saved_state(tmp_path)['final_review']['assessments']['legacy_pending'] == []
    assert _saved_state(tmp_path)['final_review']['assessments']['legacy_diagnostic_pending'] == [new_run]


def test_audit_reminder_does_not_force_annotations_and_preserves_voluntary_proposal_refusal(tmp_path):
    _business_capabilities(tmp_path)
    measured = _business_result(tmp_path, 'execute_sql', arguments={'sql': 'SELECT COUNT(*) FROM silver.d_supplier'})
    first = event(tmp_path, 'Stop', last_assistant_message='La table silver.d_supplier contient 80 lignes.')
    assert first == {}
    context = measured['hookSpecificOutput']['additionalContext']
    assert 'evidence_assess' in context and 'Appelle demonstrability_score' not in context
    assert 'Proposition d’annotation' not in context
    assert 'CAPITALISATION' not in context
    assert 'avant de rédiger la réponse finale' in context
    assert 'ANNOTATION MÉTIER — À VALIDER' in context
    assert 'accord explicite' in context and 'portée exacts' in context
    _business_result(tmp_path, 'evidence_assess', call_id='d' * 32, arguments={'run_id': RUN}, data={
        'run_id': RUN, 'audit_run_id': RUN, 'audit_call_id': 'd' * 32,
        'assessment': {'traceability_score': 100, 'status': 'traceable', 'integrity_valid': True,
            'counts': {'calls': 1, 'evidence': 1, 'valid_evidence': 1}, 'evaluated_call_ids': [CALL],
            'failures': [], 'limits': ['La traçabilité ne valide pas le raisonnement métier.']}})
    assessed = _business_result(tmp_path, 'demonstrability_score', call_id='e' * 32, arguments={'session_id': RUN}, data={
        'format': 'legacy_text', 'tool': 'demonstrability_score', 'text': 'Rapport historique avec limites.',
        'assessment_window': {'session_id': RUN, 'since_call_id': '', 'last_call_id': CALL,
                              'since_call_id_resolved': True, 'calls_in_window': 1}})
    assessed_context = assessed['hookSpecificOutput']['additionalContext']
    assert 'ANNOTATION MÉTIER — À VALIDER' in assessed_context
    assert 'VÉRIFICATIONS AVANT' not in assessed_context
    _business_result(tmp_path, 'doc_search', call_id='f' * 32, arguments={'query': 'fournisseurs historiques'}, data={
        'format': 'legacy_text', 'text': 'Aucune annotation correspondante.'})
    final = ('La table silver.d_supplier contient 80 lignes ; le contrôle ne sélectionne pas les fournisseurs actifs. '
             'Proposition d’annotation — à valider : pour silver.d_supplier, catégorie avertissement, '
             'conserver la distinction entre versions historiques et fournisseurs actifs, documentée dans son SQL dbt. '
             'Cette proposition reste non enregistrée ; le décompte actuel ne constitue pas une règle durable.')
    assert event(tmp_path, 'Stop', last_assistant_message=final, stop_hook_active=True) == {}
    assert _saved_state(tmp_path)['knowledge']['status'] == 'proposed'
    event(tmp_path, 'UserPromptSubmit', turn_id='second', prompt='Non. Réponds uniquement JSON.')
    _business_result(tmp_path, 'describe_schema', call_id='1' * 32,
                     arguments={'schema': 'silver'}, turn_id='second')
    assert _saved_state(tmp_path)['knowledge']['declined']
    assert event(tmp_path, 'Stop', turn_id='second',
                 last_assistant_message='{"table":"silver.d_supplier","annotation":"refusée"}') == {}


@pytest.mark.parametrize('client', ['codex', 'claude'])
@pytest.mark.parametrize('name', ['describe_schema', 'etl_lineage', 'doc_add'])
def test_annotation_observation_never_blocks_a_final_response(tmp_path, client, name):
    _business_capabilities(tmp_path, client=client)
    _business_result(tmp_path, name, client=client, arguments={'schema': 'silver', 'table': 'supplier'})
    final = 'Le référentiel fournisseurs décrit les entreprises ; leurs versions actives restent à vérifier.'
    assert event(tmp_path, 'Stop', client=client, last_assistant_message=final) == {}
    observed = _saved_state(tmp_path)
    assert observed['stop_requested'] is False
    assert observed['knowledge']['status'] == ('write_summary_needed' if name == 'doc_add'
                                               else 'analysis_observed')


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_a_business_banner_is_observed_without_a_followup_message_and_refusal_is_preserved(tmp_path, client):
    _business_capabilities(tmp_path, client=client)
    _business_result(tmp_path, 'describe_schema', client=client, arguments={'schema': 'silver'})
    _business_result(tmp_path, 'doc_search', client=client, call_id='d' * 32,
                     arguments={'query': 'fournisseurs historiques'})
    final = ('Les versions archivées restent accessibles.\n\n'
             '> 💾 **ANNOTATION MÉTIER — À VALIDER**\n'
             '> **📋 rule — Règle métier · Fournisseurs**\n'
             '> Le référentiel conserve les versions archivées.\n'
             '> **Fondement :** documentation de la table silver.supplier ; application non mesurée.\n'
             '> *Valider, modifier ou ignorer — rien n’est enregistré.*')
    assert event(tmp_path, 'Stop', client=client, last_assistant_message=final) == {}
    assert _saved_state(tmp_path)['knowledge']['status'] == 'proposed'
    event(tmp_path, 'UserPromptSubmit', client=client, prompt='Non merci.')
    assert _saved_state(tmp_path)['knowledge']['declined']
    assert event(tmp_path, 'Stop', client=client, last_assistant_message='{"message":"D’accord."}') == {}
