"""The original MCP names expose complete relation behavior through the runtime."""
import asyncio
from copy import deepcopy
import json
import sqlite3

import pytest

from harness.compat import LegacyBridge
from harness.core import ActionContext, AuthorizationPolicy, Registry, Runtime, StoreError
from harness.data import DataService
from harness.data.sources import Source


@pytest.fixture
def public(tmp_path):
    database = tmp_path / 'client.sqlite'
    with sqlite3.connect(database) as db:
        db.executescript('''
            CREATE TABLE orders(id INTEGER PRIMARY KEY, supplier INTEGER, org TEXT, amount REAL);
            CREATE TABLE suppliers(id INTEGER PRIMARY KEY, supplier INTEGER, org TEXT, deleted BOOLEAN);
            INSERT INTO orders VALUES(1,10,'A',10),(2,10,'B',20);
            INSERT INTO suppliers VALUES(1,10,'A',0),(2,10,'B',0);
        ''')
    service = DataService(tmp_path / 'catalog', [Source('client', 'sqlite', str(database))])
    service.refresh('client')
    bridge = LegacyBridge(tmp_path / 'workspace', data_service=service)
    registry = Registry()
    bridge.register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite', grants=('legacy', 'legacy.write', 'legacy.approve'))
    definition = {'schema_version': 1, 'name': 'supplier_per_org',
        'source': 'data://client/main/orders', 'target': 'data://client/main/suppliers',
        'keys': [{'source': 'supplier', 'target': 'supplier'}, {'source': 'org', 'target': 'org'}],
        'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                       'right': {'type': 'boolean', 'value': False}},
        'source_grain': ['id'], 'target_grain': ['id'], 'cardinality': 'N:1',
        'provenance': {'ref': 'user:specified-business-rule'}}
    yield runtime, service, bridge, definition
    runtime.store.close()


def call(runtime, name, arguments, **kwargs):
    result = runtime.call('legacy.' + name, arguments, **kwargs)
    assert result.ok, result.to_dict()
    return result


def executable_plan(definition, record):
    return {'schema_version': 1, 'base': {'resource': definition['source'], 'alias': 'orders'},
        'joins': [{'relation_id': record['id'], 'revision': record['revision'],
                   'source_alias': 'orders', 'target_alias': 'suppliers'}],
        'select': [{'column': {'alias': 'orders', 'name': 'id'}, 'as': 'order_id'},
                   {'column': {'alias': 'suppliers', 'name': 'id'}, 'as': 'supplier_id'}],
        'order_by': [{'column': 'order_id'}]}


def test_original_named_contracts_register_store_validate_execute_and_retire(public):
    runtime, service, bridge, definition = public
    assert len(runtime.registry.describe()) == 72
    saved = call(runtime, 'km_add', {'definition': definition}, idempotency_key='supplier-rule')
    assert saved.data['definition']['keys'] == [{'source': 'org', 'target': 'org'}, {'source': 'supplier', 'target': 'supplier'}]
    replay = call(runtime, 'km_add', {'definition': definition}, idempotency_key='supplier-rule')
    assert replay.replayed and replay.call_id == saved.call_id
    record = saved.data
    reference = {'relation_id': record['id'], 'revision': record['revision']}
    assert call(runtime, 'validate_join', reference).data['ok']
    assert call(runtime, 'km_lookup', reference).data['definition']['conditions'] == definition['conditions']
    result = call(runtime, 'execute_sql', {'plan': executable_plan(definition, record)})
    assert result.data['rows'] == [[1, 1], [2, 2]] and result.evidence_ids
    assert '_execution_receipts' not in result.data
    with sqlite3.connect(bridge.state_path / 'evidence.sqlite3') as db:
        assert db.execute("SELECT count(*) FROM evidence WHERE call_id=?", (result.call_id,)).fetchone()[0] >= 5
    listed = call(runtime, 'km_list', {'format': 'versioned'}).data
    assert listed['total'] == 1
    approved = call(runtime, 'km_add', {**reference, 'action': 'approve'}, idempotency_key='approve-rule')
    assert approved.data['status'] == 'approved'
    call(runtime, 'km_delete', reference, idempotency_key='retire-rule')
    denied = runtime.call('legacy.execute_sql', {'plan': executable_plan(definition, record)})
    assert not denied.ok and denied.error.code == 'relation_not_current'
    assert service.relationships.get(record['id'])['definition']['conditions'] == definition['conditions']


def test_same_columns_different_conditions_coexist_and_cas_preserves_old_revision(public):
    runtime, _, _, definition = public
    first = call(runtime, 'km_add', {'definition': definition}, idempotency_key='first').data
    other = deepcopy(definition)
    other['conditions']['right']['value'] = True
    second = call(runtime, 'km_add', {'definition': other}, idempotency_key='second').data
    assert first['id'] != second['id']
    updated = call(runtime, 'km_add', {'definition': other, 'relation_id': first['id'],
        'expected_revision': first['revision']}, idempotency_key='update').data
    assert updated['id'] == first['id'] and updated['revision'] != first['revision']
    stale = runtime.call('legacy.km_add', {'definition': definition, 'relation_id': first['id'],
        'expected_revision': first['revision']}, idempotency_key='stale')
    assert not stale.ok and stale.error.code == 'relation_conflict'
    historical = call(runtime, 'km_lookup', {'relation_id': first['id'], 'revision': first['revision']}).data
    assert historical['definition']['conditions']['right']['value'] is False
    assert historical['status'] == 'historical'


@pytest.mark.parametrize('extra', [{'sql': 'SELECT 1'}, {'db': 'client'}, {'python': 'print(1)'}])
def test_plan_mode_rejects_free_sql_and_executable_extras(public, extra):
    runtime, _, _, definition = public
    record = call(runtime, 'km_add', {'definition': definition}, idempotency_key='rule').data
    result = runtime.call('legacy.execute_sql', {'plan': executable_plan(definition, record), **extra})
    assert not result.ok and result.error.code == 'invalid_arguments'


def test_failed_measurement_is_not_a_successful_business_result(public):
    runtime, _, _, definition = public
    bad = deepcopy(definition)
    bad['conditions']['right']['value'] = True
    saved = call(runtime, 'km_add', {'definition': bad}, idempotency_key='rule').data
    plan = executable_plan(bad, saved)
    plan.pop('select')
    plan.pop('order_by')
    plan['measures'] = [{'function': 'sum', 'column': {'alias': 'orders', 'name': 'amount'}, 'as': 'total'}]
    result = runtime.call('legacy.execute_sql', {'plan': plan})
    assert not result.ok and result.error.code == 'unsafe_aggregation'
    assert result.data['validations'][0]['receipt']['revision'] == saved['revision']
    assert result.data['validations'][0]['status'] == 'invalid'


def test_runtime_requires_exact_user_authorization_for_relation_mutation(public):
    runtime, service, _, definition = public
    runtime.authorization = AuthorizationPolicy()
    context = ActionContext('business-user', 'explicit-request')
    args = {'definition': definition}
    refused = runtime.call('legacy.km_add', args, idempotency_key='rule', action_context=context)
    assert refused.error.code == 'authorization_required'
    assert service.relationships.list()['total'] == 0
    runtime.authorize_action('legacy.km_add', args, idempotency_key='rule', action_context=context,
                             approved_by='business-user')
    saved = call(runtime, 'km_add', args, idempotency_key='rule', action_context=context)
    assert saved.data['definition']['provenance']['method'] == 'declared'
    changed = deepcopy(args)
    changed['definition']['name'] = 'Changed after authorization'
    rejected = runtime.call('legacy.km_add', changed, idempotency_key='different', action_context=context)
    assert rejected.error.code == 'authorization_required'
    assert service.relationships.list()['total'] == 1


def test_business_approval_requires_distinct_permission_before_consent_and_replay(public):
    runtime, service, _, definition = public
    runtime.grants = frozenset({'legacy', 'legacy.write'})
    record = call(runtime, 'km_add', {'definition': definition}, idempotency_key='rule').data
    args = {'relation_id': record['id'], 'revision': record['revision'], 'action': 'approve'}
    rejected = runtime.call('legacy.km_add', args, idempotency_key='approve')
    assert rejected.error.code == 'permission_denied'
    assert service.relationships.get(record['id'])['status'] == 'proposed'
    runtime.authorization = AuthorizationPolicy()
    context = ActionContext('business-user', 'approval-request')
    with pytest.raises(StoreError) as caught:
        runtime.authorize_action('legacy.km_add', args, idempotency_key='approve',
                                 action_context=context, approved_by='business-user')
    assert caught.value.code == 'permission_denied'
    runtime.grants |= {'legacy.approve'}
    runtime.authorize_action('legacy.km_add', args, idempotency_key='approve',
                             action_context=context, approved_by='business-user')
    approved = call(runtime, 'km_add', args, idempotency_key='approve', action_context=context)
    assert approved.data['status'] == 'approved'
    runtime.grants -= {'legacy.approve'}
    replay = runtime.call('legacy.km_add', args, idempotency_key='approve', action_context=context)
    assert replay.error.code == 'permission_denied' and not replay.replayed


def test_unbounded_integer_literal_is_rejected_before_execution_without_overflow(public):
    runtime, service, _, definition = public
    definition['conditions']['right'] = {'type': 'integer', 'value': 2**10000}
    result = runtime.call('legacy.km_add', {'definition': definition}, idempotency_key='oversized-literal')
    assert not result.ok and result.error.code == 'invalid_arguments'
    assert service.relationships.list()['total'] == 0


def test_original_pair_tools_and_sql_still_work_through_same_runtime(public):
    runtime, _, _, _ = public
    added = call(runtime, 'km_add', {'source_schema': 'main', 'source_table': 'orders', 'source_column': 'supplier',
        'target_schema': 'main', 'target_table': 'suppliers', 'target_column': 'supplier',
        'source_db': 'client', 'target_db': 'client', 'cardinality': 'N:1'}, idempotency_key='old-pair')
    assert 'ajoutée' in added.data['text']
    stats = call(runtime, 'km_stats', {}).data
    assert 'Total : 1' in stats['text']
    assert stats['versioned_relations']['relations'][0]['definition']['source_grain'] == []
    queried = call(runtime, 'execute_sql', {'db': 'client', 'sql': 'SELECT SUM(amount) AS amount FROM orders'})
    assert queried.data['blocks'][0]['rows'] == [[30]]


def test_real_mcp_named_calls_offer_one_user_approval_and_keep_all_tools(public):
    pytest.importorskip('mcp')
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import ElicitResult
    from harness.transports.mcp import make_server
    runtime, _, _, definition = public
    runtime.authorization = AuthorizationPolicy()
    approvals = []

    async def approve(context, params):
        approvals.append(params.message)
        return ElicitResult(action='accept', content={})

    def decoded(result):
        return result.structuredContent or json.loads(result.content[0].text)

    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=approve) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert names == {tool['name'] for tool in LegacyBridge.manifest()} | {
                'harness_capabilities','harness_read_result'}
            assert not any(name.startswith('relation') for name in names)
            args = {'definition': definition, 'runtime_context': {'idempotency_key': 'mcp-rule'}}
            saved = decoded(await client.call_tool('km_add', args))
            assert saved['ok'], saved
            replay = decoded(await client.call_tool('km_add', args))
            assert replay['replayed'] and len(approvals) == 1
            plan = executable_plan(definition, saved['data'])
            result = decoded(await client.call_tool('execute_sql', {'plan': plan}))
            assert result['ok'] and result['data']['rows'] == [[1, 1], [2, 2]]
    asyncio.run(scenario())


def scoped_rule(service, definition, *, identifier, source_schema='public', target_schema='public',
                source_db='client', target_db='client'):
    from harness.relations import RelationStore
    from harness.data.sources import resource_id
    rule = deepcopy(definition)
    rule['source'] = resource_id(source_db, source_schema, 'orders')
    rule['target'] = resource_id(target_db, target_schema, 'suppliers')
    with service._connect() as db:
        for uri, source, schema, table in ((rule['source'], source_db, source_schema, 'orders'),
                                           (rule['target'], target_db, target_schema, 'suppliers')):
            db.execute('INSERT OR IGNORE INTO resources(id,source,namespace,name,columns_json,observed_at) '
                       'VALUES(?,?,?,?,?,?)', (uri, source, schema, table, '[]', '2026-01-01T00:00:00Z'))
        return RelationStore(db).put(rule, relation_id=identifier)


def test_legacy_lookup_enrichment_respects_exact_source_target_schema_and_database(public):
    runtime, service, _, definition = public
    scoped_rule(service, definition, identifier='public')
    scoped_rule(service, definition, identifier='private', source_schema='private', target_schema='private')
    scoped_rule(service, definition, identifier='mixed', target_schema='private')
    scoped_rule(service, definition, identifier='another-db', source_db='another', target_db='another')
    result = call(runtime, 'km_lookup', {'source_table': 'orders', 'source_schema': 'public',
                                       'target_table': 'suppliers', 'target_schema': 'public'}).data['versioned_relations']
    assert {row['id'] for row in result['relations']} == {'public', 'another-db'}
    assert result['total'] == 2 and result['truncated'] is False
    qualified = call(runtime, 'km_lookup', {'source_table': 'client.public.orders',
                                          'target_table': 'client.private.suppliers'}).data['versioned_relations']
    assert [row['id'] for row in qualified['relations']] == ['mixed']
    uri = call(runtime, 'km_lookup', {'source_table': 'data://client/private/orders',
                                    'target_schema': 'private'}).data['versioned_relations']
    assert [row['id'] for row in uri['relations']] == ['private']


def test_filtering_precedes_first_page_and_versioned_continuation_preserves_scope(public):
    runtime, service, _, definition = public
    for index in range(105):
        scoped_rule(service, definition, identifier=f'a-unrelated-{index:03d}', source_schema='private', target_schema='private')
    scoped_rule(service, definition, identifier='z-desired')
    result = call(runtime, 'km_lookup', {'source_table': 'orders', 'source_schema': 'public'}).data['versioned_relations']
    assert [row['id'] for row in result['relations']] == ['z-desired']
    assert result['total'] == 1 and result['truncated'] is False
    for index in range(3):
        scoped_rule(service, definition, identifier=f'z-desired-{index}')
    first = call(runtime, 'km_list', {'format': 'versioned', 'source_schema': 'public',
                                     'target_schema': 'public', 'limit': 2}).data
    assert first['total'] == 4 and first['truncated'] and first['next_page']['offset'] == 2
    second = call(runtime, 'km_list', first['next_page']).data
    assert second['total'] == 4 and not second['truncated'] and second['next_page'] is None
    assert {row['id'] for row in [*first['relations'], *second['relations']]} == {
        'z-desired', 'z-desired-0', 'z-desired-1', 'z-desired-2'}
    assert second['filters'] == first['filters']


def test_closed_protected_sources_are_excluded_before_scope_counts(public):
    runtime, service, _, definition = public
    scoped_rule(service, definition, identifier='public')
    scoped_rule(service, definition, identifier='private-source', source_db='restricted', target_db='restricted')
    service.access_policy.protected_sources['restricted'] = 'client'
    result = call(runtime, 'km_list', {'format': 'versioned', 'schema': 'public'}).data
    assert result['total'] == 1 and [row['id'] for row in result['relations']] == ['public']
    hidden = call(runtime, 'km_lookup', {'source_table': 'restricted.public.orders'}).data['versioned_relations']
    assert hidden['total'] == 0 and not hidden['relations']


def test_historical_confidence_and_context_filters_are_not_falsely_applied_to_versioned_rules(public):
    runtime, service, _, definition = public
    scoped_rule(service, definition, identifier='public')
    result = call(runtime, 'km_list', {'schema': 'public', 'context': 'high-confidence-only',
                                     'min_confidence': 4.0}).data['versioned_relations']
    assert result['total'] == 1
    assert result['not_applied_filters'] == ['context', 'min_confidence']
    assert any('do not apply' in limit for limit in result['limits'])
