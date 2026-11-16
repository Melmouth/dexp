"""Governed guidance never restores chat approval through exports or hooks."""
import json
import subprocess
import sys

import pytest

from harness.clients import export_profiles
from harness.clients import governed
from harness.clients.hooks import handle_event
from harness.clients.policy import PERSONALITY, POLICY
from harness.persistence import connect_local_state


CONTEXT={'knowledge_workflow':'governed','permissions':['knowledge.propose'],'role':'main'}


def test_product_policy_replaces_conflicting_legacy_sections_and_keeps_business_tools():
    text=governed.policy(CONTEXT)
    assert 'ANNOTATION MÉTIER — À VALIDER' not in text
    assert 'short concrete proposal for validation' not in text
    assert 'doc_confirm pour une note équivalente' not in text
    assert 'its action="approve"' not in text
    assert 'la même gate après usage' in text
    assert all(name in text for name in ('execute_sql','etl_lineage','evidence_assess','Mermaid','km_lookup'))
    assert 'knowledge.propose' in text and 'exclusivement dans le panneau du demandeur' in text
    assert governed.policy({})==POLICY
    assert 'ANNOTATION MÉTIER — À VALIDER' in PERSONALITY


def test_governed_capitalization_rejects_the_real_unfinished_historization_case():
    text=governed.policy(CONTEXT)
    insufficient=text.split('Exemple insuffisant — aucun dépôt :',1)[1].split('Exemple recevable',1)[0]
    # The regression was a TODO based only on field names, unexamined SQL and
    # absent data checks. Its future human validation cannot supply the proof.
    assert all(value in insufficient for value in ('is_deleted','supplier_sk','SQL de transformation non consulté',
        'aucun contrôle des données','historisation à confirmer','investigation inachevée'))
    assert 'La seule présence de champs de validité ne justifie pas un warning' in insufficient
    assert 'La validation humaine ultérieure ne dispense pas de ce fondement' in text
    assert 'ne dépose pas une annotation à la place de l’analyse manquante' in text
    assert 'dépose un warning formulé' not in text
    reminder=governed.prefinal(CONTEXT)
    assert 'un SQL nécessaire à l’énoncé non consulté' in reminder and 'aucun dépôt pour les remplacer' in reminder
    assert 'historisation restant à confirmer' not in reminder


def test_governed_capitalization_preserves_a_demonstrated_reusable_warning_with_applicability_and_evidence():
    text=governed.policy(CONTEXT)
    positive=text.split('Exemple recevable — warning :',1)[1].split('Consulte les notes autorisées',1)[0]
    assert all(value in positive for value in ('contrat consulté','SQL examiné','contrôle référencé',
        'multiplication des faits','risque de double comptage','ses conditions','limites de couverture'))
    assert 'N’invente pas une règle de sélection temporelle' in positive
    assert 'category="warning"' in text and 'source="auto"' in text
    assert 'ne prouve pas l’absence de doublons' in text
    assert 'localisateurs réellement reçus' in text
    assert 'Un identifiant ponctuel ambigu' in text
    assert 'ne suffit pas à justifier une annotation' in text
    assert 'proposer les connaissances validées' not in text
    assert 'aucune approbation MCP' in text
    assert 'conditions d’applicabilité' in text
    assert 'distingue déclaré et mesuré' in text
    assert 'Une recommandation peut suivre ce constat ; elle ne le remplace pas' in text


def test_reanalysis_keeps_the_existing_proposals_identity_category_type_and_scope():
    text=governed.policy(CONTEXT)
    assert 'révise le même objet' in text
    assert 'en conservant son type, sa catégorie et sa portée' in text
    assert 'ne justifie pas de choisir la catégorie correction ni de créer une seconde proposition' in text
    assert 'original historique immuable peut produire un nouveau candidat lié' in text


def test_server_managed_welcome_replaces_the_legacy_native_welcome_instruction():
    context=dict(CONTEXT,welcome_managed=True)
    text=governed.policy(context)
    assert 'server has supplied the welcome' in text
    assert 'announce Data Explorer in French' not in text
    assert 'L’accueil de ce tour est fourni par le serveur' in text
    assert governed.snapshot(context)['welcome_managed'] is True
    assert 'announce Data Explorer in French' in governed.policy(CONTEXT)


def test_server_welcome_flag_reaches_every_exported_native_instruction(tmp_path):
    export_profiles(tmp_path,knowledge_workflow='governed',product_permissions=['knowledge.propose'],welcome_managed=True)
    assert governed.load_context(tmp_path)['welcome_managed'] is True
    for name in ('AGENTS.md','CLAUDE.md','PERSONALITY.md','.harness-hooks/routing.md'):
        text=(tmp_path/name).read_text()
        assert 'L’accueil de ce tour est fourni par le serveur' in text
        assert 'announce Data Explorer in French' not in text
    export_profiles(tmp_path,knowledge_workflow='governed',product_permissions=['knowledge.propose'])
    assert 'welcome_managed' not in governed.load_context(tmp_path)
    assert 'announce Data Explorer in French' in (tmp_path/'AGENTS.md').read_text()


def test_governed_export_replaces_all_managed_variants_and_keeps_user_text(tmp_path):
    (tmp_path/'AGENTS.md').write_text('My own instruction.\n')
    export_profiles(tmp_path,knowledge_workflow='governed',product_permissions=['knowledge.propose'])
    assert (tmp_path/'AGENTS.md').read_text().startswith('My own instruction.\n')
    paths=[tmp_path/'AGENTS.md',tmp_path/'CLAUDE.md',tmp_path/'PERSONALITY.md',tmp_path/'.harness-hooks/routing.md',
           *tmp_path.glob('.agents/skills/*/SKILL.md'),*tmp_path.glob('.claude/skills/*/SKILL.md')]
    for path in paths:
        text=path.read_text()
        assert 'ANNOTATION MÉTIER — À VALIDER' not in text,str(path)
        assert 'bandeau « 💾' not in text,str(path)
        assert 'doc_confirm pour une note équivalente' not in text,str(path)
    assert governed.load_context(tmp_path)==CONTEXT
    assert export_profiles(tmp_path,knowledge_workflow='governed',product_permissions=['knowledge.propose'])['changed']==[]
    export_profiles(tmp_path)
    assert governed.load_context(tmp_path) is None
    assert 'ANNOTATION MÉTIER — À VALIDER' in (tmp_path/'PERSONALITY.md').read_text()


@pytest.mark.parametrize('client',['codex','claude'])
def test_product_hooks_private_deposit_requires_permission_but_never_chat_approval(tmp_path,client):
    export_profiles(tmp_path,client=client,knowledge_workflow='governed',product_permissions=['knowledge.propose'])
    def event(name,**fields):
        return handle_event(tmp_path,client,name,{'session_id':'governed-session',**fields})
    capabilities=[{'name':'legacy.doc_add','mcp_tool_name':'doc_add','read_only':False},
                  {'name':'legacy.doc_confirm','mcp_tool_name':'doc_confirm','read_only':False}]
    event('PostToolUse',tool_name='mcp__harness__harness_capabilities',
          tool_response={'structuredContent':{'result':capabilities}})
    arguments={'content':'Scoped note','runtime_context':{'idempotency_key':'one'}}
    allowed=event('PreToolUse',tool_name='mcp__harness__doc_add',tool_input=arguments)
    assert allowed['hookSpecificOutput'].get('permissionDecision')!='deny'
    assert 'dépôt privé' in allowed['hookSpecificOutput']['additionalContext']
    assert 'ANNOTATION MÉTIER — À VALIDER' not in json.dumps(allowed,ensure_ascii=False)
    denied=event('PreToolUse',tool_name='mcp__harness__doc_confirm',tool_input=arguments)
    assert denied['hookSpecificOutput']['permissionDecision']=='deny'
    export_profiles(tmp_path,client=client,knowledge_workflow='governed',product_permissions=[])
    denied=event('PreToolUse',tool_name='mcp__harness__doc_add',tool_input=arguments)
    assert denied['hookSpecificOutput']['permissionDecision']=='deny'


@pytest.mark.parametrize('client',['codex','claude'])
def test_reading_validity_fields_reaches_quality_review_without_instructing_a_todo_deposit_or_stop_feedback(tmp_path,client):
    export_profiles(tmp_path,client=client,knowledge_workflow='governed',product_permissions=['knowledge.propose'])
    def event(name,**fields):
        return handle_event(tmp_path,client,name,{'session_id':'validity-investigation',**fields})
    capabilities=[{'name':'legacy.doc_add','mcp_tool_name':'doc_add','read_only':False},
                  {'name':'legacy.describe_schema','mcp_tool_name':'describe_schema','read_only':True}]
    event('PostToolUse',tool_name='mcp__harness__harness_capabilities',
          tool_response={'structuredContent':{'result':capabilities}})
    result=event('PostToolUse',tool_name='mcp__harness__describe_schema',
        tool_input={'db':'business','schema':'main','table':'orders'},
        tool_response={'structuredContent':{'ok':True,'data':{
            'resource':'data://business/main/orders','columns':[{'name':'valid_from'},{'name':'valid_to'}]}}})
    guidance=result['hookSpecificOutput']['additionalContext']
    assert 'historisation restant à confirmer' not in guidance
    assert 'une historisation inconnue ou des champs de dates présents' in guidance
    assert 'aucun dépôt pour les remplacer' in guidance
    assert 'conditions d’applicabilité, preuves et limites' in guidance
    assert 'Aucune carte à valider dans le chat' in guidance
    if client=='codex':
        stopped=event('Stop',last_assistant_message='Les règles d’historisation restent à confirmer.')
        assert not stopped.get('decision') and not stopped.get('systemMessage')
        assert 'hookSpecificOutput' not in stopped


def test_every_governed_export_keeps_both_semantic_examples_and_reanalysis_contract(tmp_path):
    export_profiles(tmp_path,knowledge_workflow='governed',product_permissions=['knowledge.propose'])
    paths=[tmp_path/'AGENTS.md',tmp_path/'CLAUDE.md',tmp_path/'PERSONALITY.md',tmp_path/'.harness-hooks/routing.md',
        *tmp_path.glob('.agents/skills/*/SKILL.md'),*tmp_path.glob('.claude/skills/*/SKILL.md')]
    for path in paths:
        text=path.read_text()
        assert 'Exemple insuffisant — aucun dépôt' in text,str(path)
        assert 'Exemple recevable — warning' in text,str(path)
        assert 'révise le même objet' in text,str(path)
        assert 'dépose un warning formulé' not in text,str(path)


def test_subagents_and_missing_permission_never_receive_a_positive_proposal_instruction():
    for context in ({'knowledge_workflow':'governed','permissions':[]},dict(CONTEXT,role='subagent')):
        assert 'proposition de connaissance n’est pas autorisée' in governed.guidance(context)
        assert governed.forbidden_tool(context,'legacy.doc_add',{})
    assert not governed.forbidden_tool({},'legacy.doc_confirm',{})


def test_api_instructions_do_not_replay_old_checkpoint_chat_approval_guidance():
    from harness.product.api_engine import APIEngine
    engine=APIEngine.__new__(APIEngine)
    engine.binding=dict(CONTEXT)
    text=engine._instructions({'lifecycle':{'capabilities':{}},'guidance':['OLD CHECKPOINT: display an annotation banner']})
    assert 'OLD CHECKPOINT' not in text
    assert 'ANNOTATION MÉTIER — À VALIDER' not in text
    assert 'exclusivement dans le panneau du demandeur' in text


@pytest.mark.parametrize('failure', ['input_json', 'sqlite', 'journal_json', 'structure'])
def test_governed_claude_stop_cli_errors_remain_passive_with_local_failure_diagnostic(tmp_path, failure):
    profile = tmp_path / governed.PROFILE_FILE
    profile.parent.mkdir()
    profile.write_text(json.dumps(dict(CONTEXT, welcome_managed=True)))
    payload = json.dumps({'session_id': 'passive-error', 'last_assistant_message': 'private-answer-sentinel'})
    if failure == 'input_json':
        payload = 'private-input-sentinel'
    elif failure == 'sqlite':
        journal = tmp_path / '.harness/clients/hooks.sqlite3'
        journal.parent.mkdir(parents=True)
        journal.write_bytes(b'private-sqlite-sentinel')
    else:
        handle_event(tmp_path, 'claude', 'SessionStart', {'session_id': 'passive-error'})
        with connect_local_state(tmp_path / '.harness/clients/hooks.sqlite3', logical_name='clients/hooks.sqlite3') as connection:
            broken = 'private-json-sentinel' if failure == 'journal_json' else '["private-structure-sentinel"]'
            connection.execute('UPDATE sessions SET state=?', (broken,))
    result = subprocess.run([sys.executable, '-m', 'harness.clients.hooks', '--workspace', str(tmp_path),
        '--client', 'claude', '--event', 'Stop'], input=payload, capture_output=True, text=True)
    assert result.returncode == 1
    assert json.loads(result.stdout) == {}
    assert result.stderr.startswith('Data Explorer hook could not validate' if failure != 'structure'
                                    else 'Data Explorer Stop hook failed (AttributeError).')
    assert 'sentinel' not in result.stdout + result.stderr
    assert 'Traceback' not in result.stderr


@pytest.mark.parametrize('failure', ['input_json', 'sqlite'])
def test_standalone_claude_stop_cli_keeps_its_existing_error_feedback(tmp_path, failure):
    payload = 'private-input-sentinel'
    if failure == 'sqlite':
        journal = tmp_path / '.harness/clients/hooks.sqlite3'
        journal.parent.mkdir(parents=True)
        journal.write_bytes(b'private-sqlite-sentinel')
        payload = json.dumps({'session_id': 'standalone-error', 'last_assistant_message': 'private-answer-sentinel'})
    result = subprocess.run([sys.executable, '-m', 'harness.clients.hooks', '--workspace', str(tmp_path),
        '--client', 'claude', '--event', 'Stop'], input=payload, capture_output=True, text=True)
    assert result.returncode == 1
    assert 'could not validate' in json.loads(result.stdout)['systemMessage']
    assert result.stderr == ''
    assert 'sentinel' not in result.stdout + result.stderr
