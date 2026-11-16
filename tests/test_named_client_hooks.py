"""Named MCP tools keep native and historical hook contracts in both clients."""
import json
import sqlite3

import pytest

from harness.app import create_app
from harness.clients.hooks import handle_event
from harness.clients.policy import POLICY, PROCEDURE
from harness.clients.routing import ROUTING
from harness.config import Config
from harness.core import Capability, Registry, Runtime
from harness.transports.tool_names import public_capabilities, split_arguments, tool_name


def event(root, client, name, **fields):
    return handle_event(root, client, name, {'session_id': 'named-session', **fields})


def envelope(client, value):
    return ({'structuredContent': {'result': value}} if client == 'codex' else
            {'content': [{'type': 'text', 'text': json.dumps(value)}]})


def discover(root, client, capabilities):
    return event(root, client, 'PostToolUse', tool_name='mcp__harness__harness_capabilities',
                 tool_response=envelope(client, capabilities))


def named(root, client, hook, capability, arguments, result=None):
    fields = {'tool_name': 'mcp__harness__' + tool_name(capability), 'tool_input': arguments}
    if result is not None:
        fields['tool_response'] = envelope(client, result)
    return event(root, client, hook, **fields)


def state(root):
    with sqlite3.connect(root / '.harness/clients/hooks.sqlite3') as db:
        return json.loads(db.execute('SELECT state FROM sessions').fetchone()[0])


@pytest.mark.parametrize('client',['codex','claude'])
def test_stored_result_bound_rejection_exposes_only_public_repair_constraints(tmp_path,client):
    result=event(tmp_path,client,'PreToolUse',tool_name='mcp__harness__harness_read_result',
        tool_input={'result_id':'a'*32,'limit':24000,'PRIVATE_SECRET_NAME':'PRIVATE_SECRET_VALUE'})
    feedback=result['hookSpecificOutput']
    assert feedback['permissionDecision']=='deny'
    text=feedback['permissionDecisionReason']
    assert '$.limit' in text and '"maximum":16384' in text and 'number_bounds' in text
    assert 'PRIVATE_SECRET' not in text and '24000' not in text
    allowed=event(tmp_path,client,'PreToolUse',tool_name='mcp__harness__harness_read_result',
        tool_input={'result_id':'a'*32,'limit':16384})
    assert 'permissionDecision' not in allowed.get('hookSpecificOutput',{})


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_named_tools_require_discovery_and_nested_mutation_key(tmp_path, client):
    arguments = {'scope': 'table', 'content': 'Fixture'}
    denied = named(tmp_path, client, 'PreToolUse', 'legacy.doc_add', arguments)
    assert denied['hookSpecificOutput']['permissionDecision'] == 'deny'
    discover(tmp_path, client, [{'name': name, 'read_only': read_only, 'mcp_tool_name': tool_name(name)}
                               for name, read_only in [('legacy.doc_add', False), ('legacy.doc_search', True)]])
    denied = named(tmp_path, client, 'PreToolUse', 'legacy.doc_add',
                   {**arguments, 'idempotency_key': 'wrong-level'})
    assert denied['hookSpecificOutput']['permissionDecision'] == 'deny'
    assert 'idempotency_key' in denied['hookSpecificOutput']['permissionDecisionReason']
    allowed = named(tmp_path, client, 'PreToolUse', 'legacy.doc_add',
                    {**arguments, 'runtime_context': {'idempotency_key': 'annotation-1'}})
    assert 'permissionDecision' not in allowed['hookSpecificOutput']
    assert 'doc_search' in allowed['hookSpecificOutput']['additionalContext']
    assert 'legacy.' not in allowed['hookSpecificOutput']['additionalContext']


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_named_assessment_keeps_business_target_run_separate_from_execution_run(tmp_path, client):
    source = tmp_path / 'business.db'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE sample(value INTEGER)')
        db.execute('INSERT INTO sample VALUES(42)')
    app = create_app(Config(tmp_path, tmp_path / 'state',
                            sources={'fixture': {'driver': 'sqlite', 'location': str(source)}}))
    try:
        guidance = discover(tmp_path, client, public_capabilities(app.registry.describe()))
        text = guidance['hookSpecificOutput']['additionalContext']
        assert 'data_query' in text and 'measure="never"' in text
        assert 'refresh_catalog' in text and 'execute_sql' not in text
        args = {'source': 'fixture', 'sql': 'SELECT SUM(value) FROM sample'}
        sql_guidance = named(tmp_path, client, 'PreToolUse', 'data.query', args)
        assert 'permissionDecision' not in sql_guidance['hookSpecificOutput']
        assert 'Avant le SQL' in sql_guidance['hookSpecificOutput']['additionalContext']
        result = app.call('data.query', args)
        assert result.ok and result.data['rows'] == [[42]]
        named(tmp_path, client, 'PostToolUse', 'data.query', args, result.to_dict())
        app.complete(result.run_id)
        audit_run = app.create_run('Separate audit run')
        audit_args = {'run_id': result.run_id, 'runtime_context': {'run_id': audit_run}}
        assert named(tmp_path, client, 'PreToolUse', 'evidence.assess', audit_args) == {}
        business, context = split_arguments(audit_args)
        report = app.call('evidence.assess', business, **context)
        assert report.ok and report.run_id == audit_run
        named(tmp_path, client, 'PostToolUse', 'evidence.assess', audit_args, report.to_dict())
        observed = state(tmp_path)['proofs']['runs'][result.run_id]
        assert not observed['pending'] and observed['assessment_call_id'] == report.call_id
        assert named(tmp_path, client, 'PreToolUse', 'data.query',
                     {**args, 'runtime_context': {'run_id': True}})['hookSpecificOutput']['permissionDecision'] == 'deny'
    finally:
        app.store.close()


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_named_metadata_tools_do_not_request_measurement_scores(tmp_path, client):
    names = ('legacy.describe_schema', 'legacy.find_columns', 'legacy.search_columns', 'evidence.assess')
    discover(tmp_path, client, [{'name': name, 'read_only': True, 'mcp_tool_name': tool_name(name)} for name in names])
    for name in names[:-1]:
        named(tmp_path, client, 'PostToolUse', name, {'schema': 'main'},
              {'ok': True, 'run_id': 'a' * 32, 'call_id': 'b' * 32, 'evidence_ids': ['c' * 32],
               'data': {'format': 'legacy_text', 'text': 'Observed metadata'}})
    assert not state(tmp_path).get('proofs')
    final = ('Le schéma main a été consulté. Pas de nouvelle connaissance durable à capitaliser : '
             'les observations décrivent uniquement les métadonnées actuellement exposées.')
    assert event(tmp_path, client, 'Stop', last_assistant_message=final) == {}


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_named_permission_failure_remains_a_failure_in_receipts_and_workflow(tmp_path, client):
    registry = Registry()
    registry.register(Capability('legacy.profile_table', 'Restricted profile', lambda a, c: {},
                                  input_schema={'type': 'object'}, permission='legacy'))
    runtime = Runtime(registry, grants=('read',))
    try:
        discover(tmp_path, client, public_capabilities(registry.describe()))
        assert named(tmp_path, client, 'PreToolUse', 'legacy.profile_table', {}) == {}
        result = runtime.call('legacy.profile_table', {})
        assert not result.ok and result.error.code == 'permission_denied'
        post = named(tmp_path, client, 'PostToolUse', 'legacy.profile_table', {}, result.to_dict())
        assert 'pas une panne globale' in post['hookSpecificOutput']['additionalContext']
        assert 'Ne réessaie pas' in post['hookSpecificOutput']['additionalContext']
        assert state(tmp_path)['receipts'][-1]['ok'] is False
        stop = event(tmp_path, client, 'Stop', last_assistant_message='Terminé.')
        if client == 'codex':
            assert stop == {}
            assert 'failure_unacknowledged' in state(tmp_path)['final_review']['findings']
        else:
            assert 'failed harness operation' in stop['reason']
    finally:
        runtime.store.close()


@pytest.mark.parametrize('capabilities', [
    [{'name': 'data.query', 'read_only': True, 'mcp_tool_name': 'execute_sql'}],
    [{'name': 'data.query', 'read_only': True}, {'name': 'legacy.data_query', 'read_only': True}],
    [{'name': 'data.query', 'read_only': True}, {'name': 'data.query', 'read_only': True}],
])
def test_ambiguous_or_misdirected_public_names_do_not_establish_connectivity(tmp_path, capabilities):
    output = discover(tmp_path, 'codex', capabilities)
    assert 'not verified' in output['hookSpecificOutput']['additionalContext']
    assert state(tmp_path)['connected'] is False
    assert state(tmp_path)['capabilities'] == {}


def test_policy_uses_named_business_tools_and_inline_procedure_without_backend_or_skill_detour():
    assert PROCEDURE in POLICY
    for tool in ('search_columns', 'describe_schema', 'doc_lookup', 'profile_table', 'etl_lineage', 'etl_refresh_snapshot'):
        assert tool in POLICY and tool in ROUTING
    for text in (POLICY, PROCEDURE, ROUTING):
        assert all(word not in text for word in ('harness_execute', 'harness-investigate',
                                                 'data.connectors', 'data.refresh', 'data.snapshots',
                                                 'data_investigate', 'data_graph', 'data_lineage', 'refresh_catalog'))
        assert 'runtime_context' in text


@pytest.mark.parametrize('client', ['codex', 'claude'])
@pytest.mark.parametrize('compact', [False, True])
def test_full_business_facade_never_injects_competing_native_routes(tmp_path, client, compact):
    app = create_app(Config(tmp_path, tmp_path / 'state', compatibility=True))
    try:
        capabilities = public_capabilities(app.registry.describe())
        if compact:
            capabilities = [{key: value[key] for key in ('name', 'read_only', 'mcp_tool_name')}
                            for value in capabilities]
        assert discover(tmp_path, client, capabilities) == {}
        announced = state(tmp_path)['capabilities']
        assert 'legacy.etl_refresh_snapshot' in announced
        assert not any(name.startswith('data.') or name == 'catalog.refresh' for name in announced)
        result = named(tmp_path, client, 'PostToolUse', 'catalog.status', {},
                       {'ok': True, 'data': {'status': 'uninitialized'}})
        text = result['hookSpecificOutput']['additionalContext']
        assert 'etl_refresh_snapshot' in text and 'idempotence' in text
        assert 'refresh_catalog' not in text
    finally:
        app.store.close()
