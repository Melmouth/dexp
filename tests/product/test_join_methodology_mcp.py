"""The named MCP path measures, prepares and proposes one exact private relation."""
import asyncio
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from harness.compat import LegacyBridge
from harness.core import ActionContext, AuthorizationPolicy, Registry, Runtime
from harness.knowledge import knowledge_scope
from harness.persistence import migration_context
from harness.persistence.security import state_scope
from harness.product.knowledge_capabilities import proposal_contract
from harness.product.knowledge_delivery import project_delivery
from harness.product.tool_methodology import wrap
from harness.transports.mcp import make_server

from test_tool_methodology import base_system, observed, system  # noqa: F401


@pytest.fixture
def mcp_app(observed, tmp_path_factory):
    authority, _, data, binding, _, _ = observed
    # Keep transport evidence local while the business authority fixture also
    # exercises PostgreSQL with its separate app and migration identities.
    transport_root = tmp_path_factory.mktemp('join-mcp-transport')
    with migration_context(), state_scope(service=True):
        bridge = LegacyBridge(transport_root, data_service=data)
    original = Registry()
    bridge.register(original)
    registry, invocations = Registry(), []

    def actor():
        return authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')

    def validate_authority(name, arguments=None):
        actor()

    for name in ('legacy.validate_join', 'legacy.km_add'):
        capability = original.get(name)
        previous = capability.handler
        if name == 'legacy.km_add':
            capability = proposal_contract(capability)
        def governed(arguments, execution, name=name, previous=previous):
            invocations.append(name)
            if name == 'legacy.km_add':
                handled, result = authority.intercept(binding, name, arguments, execution.idempotency_key)
                assert handled
                return result
            return previous(arguments, execution)
        previous_guard = capability.execution_guard
        @contextmanager
        def guard(arguments, previous_guard=previous_guard):
            with knowledge_scope(actor()), (previous_guard(arguments) if previous_guard else nullcontext()):
                yield
        registry.register(replace(capability, handler=wrap(authority, binding, name, governed),
            execution_guard=guard, cache_ttl=0))
    runtime = Runtime(registry, grants=('legacy', 'knowledge.propose'),
        authorization=AuthorizationPolicy(technical_capabilities=('legacy.km_add',)))
    runtime.delivery_projection = lambda name, arguments, result: project_delivery(
        authority, binding, name, arguments, result)
    caller = lambda key: ActionContext('alice', 'trusted-task:' + str(key), 'main')
    server = make_server(runtime, actor_id='alice', caller_context=caller, validate_authority=validate_authority)
    yield SimpleNamespace(server=server, runtime=runtime, invocations=invocations,
        authority=authority, data=data, actor=actor, report=observed[-1])
    runtime.store.close()


def decode(received):
    return received.structuredContent or json.loads(received.content[0].text)


def test_named_mcp_control_to_assistance_and_new_delivery_deduplicates_without_human_decisions(mcp_app):
    from mcp.shared.memory import create_connected_server_and_client_session
    app = mcp_app
    async def scenario():
        async with create_connected_server_and_client_session(app.server) as client:
            tools = (await client.list_tools()).tools
            names = [tool.name for tool in tools]
            assert names.count('validate_join') == names.count('km_add') == 1
            assert set(names) == {'validate_join', 'km_add', 'harness_capabilities', 'harness_read_result'}
            proposal_schema = next(tool.inputSchema for tool in tools if tool.name == 'km_add')
            assert 'action' not in proposal_schema.get('properties', {})
            measured = decode(await client.call_tool('validate_join', {'definition': app.report['definition']}))
            assert measured['ok'] and measured['data']['status'] == 'valid'
            if measured.get('delivery',{}).get('complete') is False:
                # The model can recover the exact supporting sections without
                # rerunning validation or submitting another source query.
                for field in ('definition','measurements','source_state'):
                    restored,offset={},0
                    while offset is not None:
                        page=decode(await client.call_tool('harness_read_result',{
                            'result_id':measured['call_id'],'path':'/data/'+field,'offset':offset,
                            'view_sha256':measured['delivery']['view_sha256']}))
                        assert page['ok'] and not page['data'].get('content_deferred')
                        restored.update(page['data']['content'])
                        offset=page['data']['next_offset']
                    measured['data'][field]=restored
            assert measured['evidence_ids'] and '_execution_receipts' not in measured['data']
            offer = measured['data']['capitalization']['assistance']
            assert measured['data']['capitalization']['catalogue_checked'] is True
            assert offer['next_action']['name'] == 'km_add'
            arguments = offer['next_action']['arguments']
            assert arguments == {'assistance_id': offer['assistance_id']}
            with app.authority.service('space')._db(app.actor()) as database:
                assert database.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 0
            first = decode(await client.call_tool('km_add', {**arguments,
                'runtime_context': {'idempotency_key': 'first-deposit'}}))
            second = decode(await client.call_tool('km_add', {**arguments,
                'runtime_context': {'idempotency_key': 'new-delivery-same-relation'}}))
            assert first['ok'] and second['ok']
            assert first['call_id'] != second['call_id'] and second['replayed'] is False
            item, duplicate = first['data'], second['data']
            if 'provenance' not in item and first.get('delivery',{}).get('complete') is False:
                # Additive methodology contracts may defer larger proposal DTOs;
                # support remains available under the original authorized receipt.
                restored,offset={},0
                while offset is not None:
                    page=decode(await client.call_tool('harness_read_result',{
                        'result_id':first['call_id'],'path':'/data/provenance','offset':offset,
                        'view_sha256':first['delivery']['view_sha256']}))
                    assert page['ok'] and not page['data'].get('content_deferred')
                    restored.update(page['data']['content'])
                    offset=page['data']['next_offset']
                item['provenance']=restored
            assert duplicate['outcome'] == 'already_exists' and duplicate['id'] == item['id']
            assert duplicate['version_id'] == item['version_id']
            assert item['status'] == item['acceptance_status'] == 'proposed'
            assert item['certification_status'] == 'none'
            assert item['content'] == measured['data']['definition']
            assert item['provenance']['support']['measurements'] == measured['data']['measurements']
            assert item['provenance']['support']['source_state'] == measured['data']['source_state']
            assert item['provenance']['support']['business_approval'] is False
            assert first['methodology']['human_decisions_unchanged'] is True
    asyncio.run(scenario())
    assert app.invocations == ['legacy.validate_join', 'legacy.km_add', 'legacy.km_add']
    assert app.authority.service('space').list(purpose='exploit', context=app.actor())['total'] == 0
    with app.authority.service('space')._db(app.actor()) as database:
        assert database.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 1
        assert database.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0] == 1
        assert database.execute('SELECT count(*) FROM knowledge_outbox WHERE topic=?', ('knowledge.proposed',)).fetchone()[0] == 1
    inbox = app.authority.inbox('alice', 'space')
    assert inbox['pending_count'] == len(inbox['notifications']) == 1
    assert app.runtime.store._connection.execute('SELECT count(*) FROM action_authorizations').fetchone()[0] == 0


def test_named_mcp_invalid_definition_reports_multiple_repairs_before_any_measurement(mcp_app):
    from mcp.shared.memory import create_connected_server_and_client_session
    app = mcp_app
    value = deepcopy(app.report['definition'])
    value['keys'][0]['source'] = 17
    value['provenance'].pop('ref')
    submitted = deepcopy(value)
    async def scenario():
        async with create_connected_server_and_client_session(app.server) as client:
            rejected = decode(await client.call_tool('validate_join', {'definition': value}))
            assert not rejected['ok'] and rejected['error']['code'] == 'invalid_arguments'
            details = rejected['error']['details']
            assert details['repair_policy'] == 'repair_reported_paths_preserve_other_arguments'
            assert {('$.definition.keys[0].source', 'type'), ('$.definition.provenance.ref', 'required')} <= {
                (issue['path'], issue['code']) for issue in details['issues']}
            assert rejected['evidence_ids'] == []
    asyncio.run(scenario())
    assert value == submitted and app.invocations == []
    with app.authority.service('space')._db(app.actor()) as database:
        assert database.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0] == 0
        assert database.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 0
