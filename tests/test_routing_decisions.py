"""Retained decision branches must reach exported hooks and real tool contracts."""
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

from harness.app import create_app
from harness.clients.export import export_profiles
from harness.clients.hooks import handle_event
from harness.clients.policy import POLICY, ROLES
from harness.clients.routing import ROUTING, context
from harness.config import Config
from harness.transports.tool_names import public_capabilities

ROOT = Path(__file__).resolve().parents[1]


def branches(text):
    return {cells[1].strip(): cells[2].strip() for line in text.splitlines()
            if line.startswith('| ') and len(cells := line.split('|')) == 4
            and cells[1].strip() not in {'Type de demande', 'Demande et déclencheurs'}}


# Mapping is anchored in the source snapshot, not in a count of current strings.
BRANCH_MAP = {
    'Analyse de données': ('Analyse de données', ('search_columns', 'profile_table', 'execute_sql')),
    'Documentation métier': ('Documentation métier', ('doc_search', 'doc_lookup', 'doc_confirm', 'doc_add')),
    'Information table/schéma': ('Table ou schéma', ('describe_schema', 'find_columns')),
    'Jointures / KM': ('Jointures / KM', ('km_lookup', 'km_find_path', 'validate_join', 'km_add', 'km_healthcheck')),
    'Visualisation': ('Visualisation', ()),
    'Recette / validation': ('Recette / validation', ()),
    'Audit qualité': ('Audit qualité / analyse approfondie', ('audit_table', 'quality_score', 'km_healthcheck')),
    'ETL / Lineage / Impact': ('ETL / lignage / impact', ('etl_lineage', 'etl_inspect_flow', 'etl_inspect_processor', 'etl_search_sql')),
    'Fichier CSV/Excel': ('Fichier CSV/Excel', ('file_inspect', 'file_read', 'file_search', 'file_write', 'file_join')),
    'Export SQL → fichier': ('Export SQL → fichier', ('export_query_to_file',)),
    'Coût / consommation': ('Coût / consommation individuelle', ('usage_session_cost', 'usage_report', 'usage_top_sessions', 'cost_lookup', 'cost_rse_report')),
    'Consommation flotte / pilotage': ('Consommation flotte / pilotage', ()),
    'Usage du harnais / adoption': ('Usage de Data Explorer / adoption', ()),
    'Score de démontrabilité': ('Évaluation contextuelle / fin d’analyse SQL non triviale', ('evidence_assess', 'demonstrability_score')),
    'Doc technique/fonctionnelle': ('Code / documentation technique ou fonctionnelle', ('repository_search', 'repository_read')),
    'Capacités': ('Capacités', ()),
    'Préprod': ('Préproduction', ('preprod_status', 'preprod_activate', 'preprod_deactivate')),
    'Panne MCP / outils absents': ('Panne MCP / outils absents', ()),
}


def section(label, text=ROUTING):
    # Apostrophes typographic vs ASCII do not change a branch's meaning.
    normalized = label.replace('’', "'")
    return next(value for name, value in branches(text).items()
                if name.replace('’', "'").startswith(normalized))


def test_every_original_branch_has_an_active_decision_and_real_tool_contracts(tmp_path):
    from tools.compatibility_baseline import manifest
    original_branches = set(manifest()['routing_branches'])
    assert original_branches == set(BRANCH_MAP)
    runtime = create_app(Config(tmp_path, tmp_path / 'state', compatibility=True))
    try:
        advertised = {item['mcp_tool_name'] for item in public_capabilities(runtime.registry.describe())}
        for _, (current, tools) in BRANCH_MAP.items():
            decision = section(current)
            assert decision
            for tool in tools:
                assert tool in decision and tool in advertised, (current, tool)
    finally:
        runtime.store.close()


@pytest.mark.parametrize('client', ['codex', 'claude'])
@pytest.mark.parametrize('prompt,label,tool', [
    ('Exporte toutes les lignes en Excel', 'Export SQL → fichier', 'export_query_to_file'),
    ('Rapproche ces deux CSV', 'Fichier CSV/Excel', 'file_join'),
    ('Combien coûte cette session ?', 'Coût / consommation individuelle', 'usage_session_cost'),
    ('Le harnais est-il utilisé dans l’équipe ?', 'Usage de Data Explorer / adoption', 'adoption'),
    ('D’où vient cette colonne ?', 'ETL / lignage / impact', 'etl_inspect_processor'),
])
def test_ordinary_prompts_receive_the_concrete_routes_without_loading_a_skill(tmp_path, client, prompt, label, tool):
    export_profiles(tmp_path, client=client)
    response = handle_event(tmp_path, client, 'UserPromptSubmit', {
        'session_id': 'routing-case', 'turn_id': 'turn-1', 'prompt': prompt})
    injected = response['hookSpecificOutput']['additionalContext']
    assert section(label) in injected and tool in section(label)
    assert 'aucun skill préalable' in injected
    # A new process / post-compaction message sees the same authoritative table.
    resumed = handle_event(tmp_path, client, 'SessionStart', {
        'session_id': 'routing-case', 'source': 'compact'})
    assert resumed['hookSpecificOutput']['additionalContext']
    second = handle_event(tmp_path, client, 'UserPromptSubmit', {
        'session_id': 'routing-case', 'turn_id': 'turn-2', 'prompt': prompt})
    assert section(label) in second['hookSpecificOutput']['additionalContext']


def test_recovery_distinguishes_transient_reads_semantic_errors_and_mutations():
    recovery = ROUTING.split("Reprise bornée après un problème d'outil :", 1)[1].split("Les utilitaires locaux", 1)[0]
    for fact in ('trois tentatives au total', 'dix secondes', 'read-only', 'usage_unavailable',
                 'quality_monitoring_unavailable', "Ne jamais rejouer automatiquement une mutation",
                 "clé d'idempotence", 'client distant', 'configuration locale',
                 'ne prouve', 'pas la santé du backend'):
        assert fact in recovery


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_exported_policy_starts_one_run_per_request_and_preserves_exact_retry_scope(tmp_path, client):
    export_profiles(tmp_path, client=client)
    policy = (tmp_path / 'AGENTS.md').read_text()
    assert 'omit `runtime_context.run_id` on its first business call' in policy
    assert 'Do not carry a run across user requests' in policy
    assert 'Stop-hook continuations and\ncompaction preserve' in policy
    assert 'arguments, run and key; its replay receipt is not new evidence' in policy
    assert 'not the default client workflow' in policy
    assert 'next user request analysed in the same run' not in policy
    route = section('Évaluation contextuelle / fin d’analyse SQL non triviale')
    assert 'Chaque nouvelle demande principale utilise un nouveau run' in route
    assert 'pas le parcours client par défaut' in route


def test_cost_scale_export_and_batch_decisions_do_not_confuse_scopes():
    fleet = section('Consommation flotte / pilotage')
    adoption = section('Usage de Data Explorer / adoption')
    assert 'usage_report est individuel' in fleet
    assert 'aucun usage_* ni montant ne prouve' in adoption
    assert 'pas toutes les lignes en texte' in section('Export SQL → fichier')
    assert 'aucune mesure ni score imposé' in section('Table ou schéma')
    for tool in ('search_columns_batch', 'doc_search_batch', 'execute_sql_batch', 'validate_join', 'audit_table'):
        assert tool in POLICY and tool in ROUTING
    assert 'ops_file, exclusif de ops_json' in ROUTING
    assert 'LIMIT borne la restitution, pas' in ROUTING
    assert 'filtre SCD2' in ROUTING and 'après observation' in ROUTING


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_exported_agents_delegate_reads_and_centralize_knowledge_writes(tmp_path, client):
    export_profiles(tmp_path, client=client)
    assert 'Centralize\nknowledge writes' in (tmp_path / 'AGENTS.md').read_text()
    assert ROUTING in (tmp_path / 'AGENTS.md').read_text()
    for role in ROLES:
        if client == 'codex':
            path = tmp_path / '.codex/agents' / (role + '.toml')
            instructions = tomllib.loads(path.read_text())['developer_instructions']
        else:
            instructions = (tmp_path / '.claude/agents' / (role + '.md')).read_text()
        assert 'write or confirm KM entries' in instructions
        assert 'parent' in instructions and 'without recording' in instructions


def test_missing_exported_table_fallback_keeps_every_decision(tmp_path):
    (tmp_path / '.harness-hooks').mkdir()
    (tmp_path / '.harness-hooks/routing.md').write_bytes(b'\xffinvalid')
    restored = context(tmp_path)
    assert ROUTING in restored
    for current, _ in BRANCH_MAP.values():
        assert section(current) in restored


def test_recommended_fleet_command_exists_and_accepts_all_documented_flags(tmp_path):
    process = subprocess.run([sys.executable, '-I', '-m',
                              'harness.telemetry.fleet_cost_report', '--help'],
                             cwd=tmp_path, text=True, capture_output=True, timeout=15)
    assert process.returncode == 0, process.stderr
    for argument in ('--csv-dir', '--transcripts-root', '--output-md', '--output-html', '--pdf'):
        assert argument in process.stdout and argument in ROUTING


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_tool_boundary_guidance_uses_actual_advertised_capabilities(tmp_path, client):
    from harness.transports.tool_names import tool_name
    contracts = [{'name': name, 'read_only': read_only, 'mcp_tool_name': tool_name(name)}
                 for name, read_only in (
                     ('data.query', True), ('legacy.export_query_to_file', False),
                     ('legacy.file_write', False), ('legacy.etl_lineage', True),
                     ('legacy.etl_get_sql', True), ('legacy.usage_report', True))]
    handle_event(tmp_path, client, 'PostToolUse', {'session_id': 'boundaries',
                 'tool_name': 'mcp__harness__harness_capabilities',
                 'tool_response': {'structuredContent': {'result': contracts}}})
    def event(hook, name, arguments=None, result=None):
        return handle_event(tmp_path, client, hook, {
            'session_id': 'boundaries', 'tool_name': 'mcp__harness__' + name,
            'tool_input': arguments or {},
            'tool_response': {'structuredContent': {'result': result}}})
    sql = event('PreToolUse', 'data_query', {'source': 'fixture', 'sql': 'SELECT 1'})
    text = sql['hookSpecificOutput']['additionalContext']
    assert 'export_query_to_file' in text and 'profile_table' not in text
    assert 'permissionDecision' not in sql['hookSpecificOutput']
    denied = event('PreToolUse', 'file_write', {'path': 'fixture.csv', 'ops_file': 'operations.json'})
    assert denied['hookSpecificOutput']['permissionDecision'] == 'deny'
    allowed = event('PreToolUse', 'file_write', {'path': 'fixture.csv', 'ops_file': 'operations.json',
                    'runtime_context': {'idempotency_key': 'fixture-operation'}})
    assert 'ops_file' in allowed['hookSpecificOutput']['additionalContext']
    assert 'permissionDecision' not in allowed['hookSpecificOutput']
    lineage = event('PostToolUse', 'etl_lineage', {'table': 'fixture'}, {'ok': True})
    text = lineage['hookSpecificOutput']['additionalContext']
    assert 'etl_get_sql' in text and 'etl_inspect_flow' not in text
    unavailable = event('PostToolUse', 'usage_report', {},
                        {'ok': False, 'error': {'code': 'usage_unavailable', 'message': 'PRIVATE ERROR'}})
    text = unavailable['hookSpecificOutput']['additionalContext']
    assert 'PRIVATE ERROR' not in text and 'pas une panne globale' in text
    assert 'Ne réessaie pas' in text
    exported = event('PostToolUse', 'export_query_to_file', {},
                     {'ok': True, 'data': {'truncated': True}})
    assert 'Un export partiel reste partiel' in exported['hookSpecificOutput']['additionalContext']


def test_unknown_ambiguous_sources_refusal_and_partial_coverage_remain_decision_inputs():
    for condition in ("source ou l'objet est inconnu ou ambigu", 'ne pas choisir arbitrairement',
                      'Respecter un refus', 'permission absente', 'couverture partielle'):
        assert condition in POLICY and condition in ROUTING


@pytest.mark.parametrize('compatibility', [False, True])
def test_protected_environment_decision_names_the_family_advertised_by_the_real_runtime(tmp_path, compatibility):
    sources = {alias: {'driver': 'sqlite', 'location': str(tmp_path / (alias + '.db'))}
               for alias in ('production', 'validation')}
    runtime = create_app(Config(tmp_path, tmp_path / 'state', sources=sources,
                                compatibility=compatibility,
                                protected_sources={'validation': 'production'}))
    try:
        named = {item['mcp_tool_name'] for item in public_capabilities(runtime.registry.describe())}
        prefix = 'preprod' if compatibility else 'access'
        for operation in ('status', 'activate', 'deactivate'):
            name = prefix + '_' + operation
            assert name in named and name in section('Préproduction')
        assert 'famille annoncée' in section('Préproduction')
        assert "reçu d'activation rejoué ne prouve pas" in section('Préproduction')
    finally:
        runtime.store.close()
