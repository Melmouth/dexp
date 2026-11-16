"""Native confirmation shows the actual business content, not opaque IDs."""
import asyncio
import json

import pytest

from harness.core import AuthorizationPolicy
from harness.transports.mcp import make_server
from test_relations_public import public  # Shared local catalog fixture; no external service.


def test_relation_approval_and_retirement_show_server_resolved_definition(public):
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import ElicitResult
    runtime, service, _, definition = public
    record = service.relationships.save(definition)
    runtime.authorization = AuthorizationPolicy()
    runtime.grants |= {'legacy.approve'}
    messages = []

    async def accept(context, params):
        messages.append(params.message)
        return ElicitResult(action='accept', content={})

    def decoded(result):
        return result.structuredContent or json.loads(result.content[0].text)

    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=accept) as client:
            approved = decoded(await client.call_tool('km_add', {'action': 'approve', 'relation_id': record['id'],
                'revision': record['revision'], 'runtime_context': {'idempotency_key': 'review'}}))
            assert approved['ok'], approved
            retired = decoded(await client.call_tool('km_delete', {'relation_id': record['id'],
                'revision': record['revision'], 'runtime_context': {'idempotency_key': 'retire'}}))
            assert retired['ok'], retired
    asyncio.run(scenario())
    assert len(messages) == 2
    for message in messages:
        assert definition['name'] in message
        assert 'main.orders' in message and 'main.suppliers' in message
        assert 'org = org' in message and 'deleted' in message
        assert 'Cardinalité attendue' in message and 'Provenance' in message
        assert record['id'] not in message and record['revision'] not in message
    assert 'Approuver la relation' in messages[0] and 'Retirer la relation' in messages[1]


def test_failed_preview_never_obtains_consent_or_changes_status(public):
    from dataclasses import replace
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import ElicitResult
    runtime, service, _, definition = public
    record = service.relationships.save(definition)
    runtime.authorization = AuthorizationPolicy()
    runtime.grants |= {'legacy.approve'}
    capability = runtime.registry.get('legacy.km_add')
    def unavailable(args):
        raise ValueError('PRIVATE_SOURCE_DETAIL')
    # This is a trusted adapter failure, never a value supplied by the model.
    runtime.registry._capabilities['legacy.km_add'] = replace(capability, approval_preview=unavailable)

    async def forbidden(*args):
        pytest.fail('An unreadable action must not request consent')
        return ElicitResult(action='accept', content={})

    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=forbidden) as client:
            result = await client.call_tool('km_add', {'action': 'approve', 'relation_id': record['id'],
                'revision': record['revision'], 'runtime_context': {'idempotency_key': 'unreadable'}})
            value = result.structuredContent or json.loads(result.content[0].text)
            assert not value['ok'] and value['error']['code'] == 'authorization_preview_failed'
            assert 'PRIVATE_SOURCE_DETAIL' not in json.dumps(value)
    asyncio.run(scenario())
    assert service.relationships.get(record['id'])['status'] == 'proposed'
