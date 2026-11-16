"""Local synthetic MCP sequences exercise receipts, discriminants and hooks.

No model or external source is used. The tests prove client guidance composition
and runtime behavior, rather than claiming a prompt alone validates reasoning.
"""
import asyncio
import json
import sqlite3

import pytest
from mcp.types import CallToolResult

from harness.clients import export_profiles
from harness.clients import governed
from harness.clients.empirical import METHODOLOGY, receipt_status
from harness.clients.hooks import handle_event
from harness.core import Capability, Failure, Registry, Result, Runtime
from harness.transports.mcp import make_server
from harness.transports.tool_names import public_capabilities, tool_name


@pytest.fixture
def synthetic_mcp():
    database = sqlite3.connect(':memory:', check_same_thread=False)
    database.executescript("""
        CREATE TABLE facts(id INTEGER, tenant TEXT, entity TEXT, day TEXT, amount INTEGER, deleted INTEGER);
        INSERT INTO facts VALUES (1,'a','x','2026-05-31',10,0),
                                 (2,'a','x','2026-06-01',20,0),
                                 (3,'a','x','2026-06-02',50,1);
        CREATE TABLE versions(tenant TEXT, entity TEXT, start TEXT, end TEXT);
        INSERT INTO versions VALUES ('a','x','2026-01-01','2026-06-01'),
                                    ('a','x','2026-06-01','2027-01-01'),
                                    ('b','x','2026-01-01','2027-01-01');
    """)
    executed = []

    def measurement(label, sql):
        executed.append(label)
        rows = database.execute(sql).fetchall()
        return [list(row) for row in rows]

    def schema(arguments, context):
        return {'resource': 'data://fixture/main/facts', 'columns': ['id', 'tenant', 'entity', 'day', 'amount', 'deleted']}

    def profile(arguments, context):
        return {'row_count': measurement('profile', 'SELECT count(*) FROM facts')[0][0],
                'observed_at': '2025-01-01T00:00:00Z', 'scope': {'population': 'all rows'}}

    def validate(arguments, context):
        definition = arguments['definition']
        if definition['period'] != 'half_open':
            return Result(ok=False, error=Failure('unsupported_condition', 'Calendar predicate is unsupported'))
        if definition['keys'] != [['tenant', 'tenant'], ['entity', 'entity']]:
            return Result(ok=False, error=Failure('incomplete_relation', 'All simultaneous keys are required'))
        return {'before': measurement('before', 'SELECT count(*),sum(amount) FROM facts WHERE deleted=0'),
                'key_only': measurement('key_only', '''SELECT count(*),sum(f.amount) FROM facts f
                    JOIN versions v ON f.entity=v.entity WHERE f.deleted=0'''),
                'complete': measurement('complete', '''SELECT count(*),sum(f.amount) FROM facts f
                    JOIN versions v ON f.tenant=v.tenant AND f.entity=v.entity
                    AND f.day>=v.start AND f.day<v.end WHERE f.deleted=0'''),
                'boundary': measurement('boundary', '''SELECT count(*) FROM facts f JOIN versions v
                    ON f.tenant=v.tenant AND f.entity=v.entity AND f.day>=v.start AND f.day<v.end
                    WHERE f.deleted=0 AND f.day='2026-06-01' '''),
                'deleted_amount': measurement('deleted', 'SELECT sum(amount) FROM facts WHERE deleted=1')}

    registry = Registry()
    registry.register(Capability('legacy.describe_schema', 'Synthetic metadata', schema))
    registry.register(Capability('legacy.profile_table', 'Synthetic cached profile', profile, cache_ttl=60))
    registry.register(Capability('legacy.validate_join', 'Synthetic complete relation checks', validate,
        input_schema={'type': 'object', 'properties': {'definition': {'type': 'object'}},
                      'required': ['definition'], 'additionalProperties': False}))
    runtime = Runtime(registry)
    try:
        yield make_server(runtime), runtime, executed
    finally:
        runtime.store.close()
        database.close()


class ClientSequence:
    def __init__(self, root, client, server, runtime, *, permission=True):
        self.root, self.client, self.server, self.run = root, client, server, None
        export_profiles(root, client=client, knowledge_workflow='governed', welcome_managed=True,
                        product_permissions=['knowledge.propose'] if permission else [])
        self.event('UserPromptSubmit', prompt='Vérifie les montants et le rapprochement réel.')
        self.event('PostToolUse', tool_name='mcp__harness__harness_capabilities',
                   tool_response={'structuredContent': {'result': public_capabilities(runtime.registry.describe())}})

    def event(self, event, **fields):
        return handle_event(self.root, self.client, event, {'session_id': 'empirical', **fields})

    def invoke(self, capability, arguments):
        name = tool_name(capability)
        inputs = dict(arguments)
        if self.run:
            inputs['runtime_context'] = {'run_id': self.run}
        before = self.event('PreToolUse', tool_name='mcp__harness__' + name, tool_input=inputs)
        assert before.get('hookSpecificOutput', {}).get('permissionDecision') != 'deny'
        result = asyncio.run(self.server.call_tool(name, inputs))
        assert isinstance(result,CallToolResult)
        result=result.structuredContent or json.loads(result.content[0].text)
        assert isinstance(result,dict) and type(result.get('ok')) is bool
        self.run = self.run or result['run_id']
        after = self.event('PostToolUse', tool_name='mcp__harness__' + name, tool_input=inputs,
                           tool_response={'structuredContent': result})
        return result, after.get('hookSpecificOutput', {}).get('additionalContext', '')

    def state(self):
        with sqlite3.connect(self.root / '.harness/clients/hooks.sqlite3') as connection:
            return json.loads(connection.execute('SELECT state FROM sessions').fetchone()[0])


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_same_turn_metadata_old_profile_and_complete_checks_keep_contradictions_visible(tmp_path, synthetic_mcp, client):
    server, runtime, executed = synthetic_mcp
    sequence = ClientSequence(tmp_path, client, server, runtime)
    _, metadata_guidance = sequence.invoke('legacy.describe_schema', {})
    assert executed == []
    assert not sequence.state().get('proofs')
    assert 'même tour' in metadata_guidance and 'documentation pure' in metadata_guidance

    profile, profile_guidance = sequence.invoke('legacy.profile_table', {})
    assert profile['data']['row_count'] == 3
    assert 'profil/count seul' in profile_guidance
    definition = {'keys': [['tenant', 'tenant'], ['entity', 'entity']], 'period': 'half_open'}
    checked, guidance = sequence.invoke('legacy.validate_join', {'definition': definition})
    assert checked['ok']
    assert checked['data']['before'] == [[2, 30]]
    assert checked['data']['key_only'] == [[6, 90]]
    assert checked['data']['complete'] == [[2, 30]]
    assert checked['data']['boundary'] == [[1]]
    assert checked['data']['deleted_amount'] == [[50]]
    assert executed == ['profile', 'before', 'key_only', 'complete', 'boundary', 'deleted']
    assert 'contradiction' in guidance and 'conditions, bornes' in guidance
    assert 'attends son choix' not in guidance and 'explicitement autorisé cette inscription' not in guidance
    assert sequence.state()['proofs']['runs'][sequence.run]['pending']
    # No modifying tool is exposed or invoked, and Stop records a local gap
    # without generating a user turn, even if the final answer is deficient.
    assert all(item['read_only'] for item in runtime.registry.describe())
    assert sequence.event('Stop', last_assistant_message='Terminé.') == {}
    assert 'assessment_missing' in sequence.state()['final_review']['findings']


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_cache_and_unsupported_conditions_never_create_fresh_measurement_or_fallback(tmp_path, synthetic_mcp, client):
    server, runtime, executed = synthetic_mcp
    sequence = ClientSequence(tmp_path, client, server, runtime, permission=False)
    first, _ = sequence.invoke('legacy.profile_table', {})
    cached, guidance = sequence.invoke('legacy.profile_table', {})
    assert not first['cached'] and cached['cached'] and executed == ['profile']
    assert receipt_status(cached) == 'historical'
    assert 'pas une nouvelle mesure' in guidance and 'source, population, période, état et fraîcheur' in guidance
    failure, guidance = sequence.invoke('legacy.validate_join', {'definition': {
        'keys': [['tenant', 'tenant'], ['entity', 'entity']], 'period': 'business_calendar'}})
    assert not failure['ok'] and failure['error']['code'] == 'unsupported_condition'
    assert executed == ['profile']
    assert 'aucun contournement par SQL réécrit' in guidance
    assert sequence.state()['receipts'][-1]['ok'] is False
    assert not sequence.state()['knowledge']['writes']
    denied = sequence.event('PreToolUse', tool_name='mcp__harness__execute_sql', tool_input={'sql': 'replacement'})
    assert denied['hookSpecificOutput']['permissionDecision'] == 'deny'
    assert sequence.event('Stop', last_assistant_message='La condition reste non vérifiée.') == {}


@pytest.mark.parametrize('result,status', [
    ({'ok': False}, 'failed'),
    ({'ok': True, 'data': {'ok': False}}, 'failed'),
    ({'ok': True, 'data': {'error': 'unavailable'}}, 'failed'),
    ({'ok': True, 'cached': True}, 'historical'),
    ({'ok': True, 'replayed': True}, 'historical'),
    ({'ok': True, 'data': {'truncated': True}}, 'partial'),
    ({'ok': True, 'data': {'traceability_score': 100, 'business_claim': False}}, 'observed'),
])
def test_receipt_status_describes_availability_without_deciding_business_truth(result, status):
    assert receipt_status(result) == status


def test_governed_exports_share_the_method_and_keep_product_tools_and_concise_provenance(tmp_path):
    export_profiles(tmp_path, knowledge_workflow='governed', product_permissions=['knowledge.propose'])
    paths = [tmp_path / name for name in ('AGENTS.md', 'CLAUDE.md', 'PERSONALITY.md')]
    paths += [*tmp_path.glob('.agents/skills/*/SKILL.md'), *tmp_path.glob('.claude/skills/*/SKILL.md')]
    for path in paths:
        content = path.read_text()
        if path.parent.name != 'harness-investigate':
            assert METHODOLOGY in content, str(path)
        else:
            assert 'discriminating checks' in content and 'same turn' in content
        assert all(category in content for category in ('warning', 'rule', 'deprecation', 'alias', 'tip', 'correction'))
        assert '100 mots et 800 caractères' in content
        assert 'evidence' in content and 'summary' in content
        assert 'ANNOTATION MÉTIER — À VALIDER' not in content
        assert 'python -I' not in content
    routing = (tmp_path / '.harness-hooks/routing.md').read_text()
    assert 'code arbitraire' in routing and 'python -I' not in routing


@pytest.mark.parametrize('name', ['legacy.profile_table', 'legacy.validate_join', 'legacy.doc_add'])
def test_governed_embedded_failure_is_preserved_without_positive_success_guidance(name):
    guidance = governed.after_tool({'knowledge_workflow': 'governed', 'permissions': ['knowledge.propose']},
        name, {}, {'ok': True, 'data': {'error': {'code': 'unsupported_condition'}}}, {})
    assert 'cet échec réel' in guidance and 'aucun dépôt' in guidance
    assert 'dépose une proposition structurée' not in guidance
