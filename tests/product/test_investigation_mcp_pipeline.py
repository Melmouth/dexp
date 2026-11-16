"""No model: named MCP -> measurement -> prepared proposal -> durable evidence."""
import asyncio
from dataclasses import replace

from harness.core import ActionContext
from harness.product.investigation_execution import InvestigationExecution
from harness.product.methodology_review import MethodologyReview
from harness.transports.mcp import make_server

from test_join_methodology_mcp import mcp_app, decode  # noqa: F401
from test_tool_methodology import base_system, system, observed  # noqa: F401
from test_methodology_review import MemoryStore


def test_prepared_relation_is_proposed_through_the_same_mcp_gate_without_model_or_chat_consent(mcp_app):
    from mcp.shared.memory import create_connected_server_and_client_session
    app = mcp_app
    ctx = app.actor()
    binding = {'task_id': 'pipeline', 'session_id': ctx.session_id, 'user_id': 'alice',
        'workspace_id': 'space', 'role': 'main'}
    events = []
    reviewer = MethodologyReview(MemoryStore(), binding, 'Vérifie la relation orders suppliers.')
    def observations():
        with app.runtime.store._lock:
            ids = [row[0] for row in app.runtime.store._connection.execute(
                "SELECT id FROM calls WHERE status IN ('completed','failed') ORDER BY started_at,id")]
        rows = [app.runtime.store.get_call(identifier) for identifier in ids]
        return [{'name': row['capability'], 'arguments': row['arguments'], 'result': row['result'],
            'call_id': row['id'], 'run_id': row['run_id']} for row in rows]
    async def review():
        return reviewer.evaluate(observations(), permissions=ctx.permissions,
            available_tools={'validate_join', 'km_add'}, preflight=True)
    coordinator = InvestigationExecution(binding, review=review, record=events.append)
    async def observer(name, arguments, result, execute):
        if name != 'legacy.validate_join' or not result.ok:
            return result
        async def public(tool, values, key):
            return await execute('legacy.' + tool, values, key)
        await coordinator.prepare(public)
        return replace(result, methodology={**result.methodology, 'investigation': coordinator.delivery()})
    server = make_server(app.runtime, actor_id='alice',
        caller_context=lambda key: ActionContext('alice', 'pipeline:' + str(key), 'main'),
        validate_authority=lambda *args: app.actor(), result_observer=observer)
    async def scenario():
        async with create_connected_server_and_client_session(server) as client:
            result = decode(await client.call_tool('validate_join', {'definition': app.report['definition']}))
            assert result['ok'], result.get('error')
            assert result['methodology']['investigation']['executed_count'] == 1
            investigation = result['methodology']['investigation']
            if 'executed_results' not in investigation:
                page = decode(await client.call_tool('harness_read_result', {
                    'result_id': result['call_id'], 'path': '/methodology/investigation'}))
                assert page['ok']
                investigation = page['data']['content']
            assert investigation['executed_results'][0]['tool'] == 'km_add'
            assert investigation['executed_results'][0]['status'] == 'completed'
            read = investigation['executed_results'][0]['read']
            receipt = decode(await client.call_tool(read['name'], read['arguments']))
            assert receipt['ok']
    asyncio.run(scenario())
    assert app.invocations == ['legacy.validate_join', 'legacy.km_add']
    with app.authority.service('space')._db(app.actor()) as database:
        assert database.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 1
        assert database.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0] == 1
    assert app.authority.service('space').list(purpose='exploit', context=app.actor())['total'] == 0
    assert app.runtime.store._connection.execute('SELECT count(*) FROM action_authorizations').fetchone()[0] == 0
