"""Transport metadata is described once; its strict argument contract is intact."""
from copy import deepcopy
import asyncio
import json
from types import SimpleNamespace

import pytest

from harness.app import create_app
from harness.clients.governed import policy
from harness.clients.security import profile_boundary
from harness.config import Config
from harness.core import Registry, Runtime
from harness.core.registry import ValidationError, validate
from harness.knowledge import HUMAN_ONLY_NAMES, PROPOSAL_NAMES, READ_NAMES
from harness.product.context_history import anchor_text, build_anchor, native_request_preflight, _native_contracts
from harness.product.knowledge_capabilities import proposal_contract, proposal_read_contract
from harness.product.native_policy import ProviderAdmissionError
from harness.transports.mcp import make_server
from harness.transports.schema_compaction import compact_schema
from harness.transports.tool_names import named_input_schema, RUNTIME_CONTEXT_SCHEMA


def test_model_contracts_ignore_transport_metadata_but_preserve_input_growth():
    from harness.context import TokenCounter
    from harness.context.contracts import model_tool_contracts
    schema={'name':'fixture','description':'Read a value','inputSchema':{'type':'object','properties':{}}}
    transport={**deepcopy(schema),'outputSchema':{'description':'x'*10000},
        '_meta':{'harness/semantics':'x'*10000},'annotations':{'title':'x'*10000}}
    counter=TokenCounter()
    assert model_tool_contracts([schema])==model_tool_contracts([transport])
    assert counter.count(_native_contracts([transport]))==counter.count(model_tool_contracts([schema]))
    copy=model_tool_contracts([transport]);copy[0]['inputSchema']['properties']['new']={'type':'string'}
    assert transport['inputSchema']==schema['inputSchema']
    transport['inputSchema']['properties']['actual_argument']={'type':'string','description':'business contract '*100}
    assert counter.count(model_tool_contracts([transport])).value>counter.count(model_tool_contracts([schema])).value


def test_full_governed_catalogue_admits_first_discovery_before_any_sdk_observation(tmp_path):
    from harness.context import TurnBudget,TokenCounter,TokenEstimate
    from harness.context.contracts import model_tool_contracts
    from harness.context.results import install_result_delivery,MINIMUM_DELIVERY_TOKENS
    from harness.product.document_outputs import DocumentOutputs
    from harness.transports.approval import MCPActionGate
    base=create_app(Config.load(workspace=tmp_path),legacy=True)
    registry=Registry()
    for descriptor in base.registry.describe():
        name=descriptor['name']
        if name in HUMAN_ONLY_NAMES:continue
        capability=base.registry.get(name)
        if name in READ_NAMES:capability=proposal_read_contract(capability)
        if name in PROPOSAL_NAMES:capability=proposal_contract(capability)
        registry.register(capability)
    repository=SimpleNamespace(artifacts=None)
    registry.register(DocumentOutputs(repository,{'user_id':'alice','task_id':'fixture-task'},
        'fixture-session',tmp_path/'documents').render_capability(lambda *args:None))
    runtime=Runtime(registry)
    budget=TurnBudget(total=258400,counter=TokenCounter('unknown-model'))
    install_result_delivery(runtime,budget=budget,counter=budget.counter)
    server=make_server(runtime)
    async def scenario():
        tools=[tool.model_dump(exclude_none=True) for tool in await server.list_tools()]
        assert len(tools)==77
        message='v'*1500
        anchor=build_anchor([],message)
        context={'knowledge_workflow':'governed','permissions':['knowledge.propose'],'welcome_managed':True}
        binding={**context,'model_context_limit':258400,'model_mcp_instructions':server.instructions}
        report=native_request_preflight(SimpleNamespace(provider='codex',model='native-fixture'),binding,
            message=message,schemas=tools,
            instructions={'baseInstructions':policy(context)+'\n\n'+profile_boundary('business',context=context),
                'developerInstructions':anchor_text(anchor)},
            additional_context={'harness_context_anchor':{'kind':'untrusted',
                'name':'harness_context_anchor','value':json.dumps(anchor,ensure_ascii=False)}})
        budget.update(schemas=model_tool_contracts(tools),anchor=anchor)
        budget.raise_input_floor(TokenEstimate(report['estimated_input_tokens'],report['estimate_method'],report['estimate_exact']))
        assert budget.snapshot().observation_revision==0
        assert budget.snapshot().result_limit>=MINIMUM_DELIVERY_TOKENS
        # The legacy accounting includes output contracts and MCP metadata,
        # recreating the exhausted first-call budget from the incident.
        assert budget.counter.count(tools).value>budget.snapshot().used
        gate=MCPActionGate(runtime,transport='stdio',actor_id='alice')
        class Session:pass
        context=SimpleNamespace(request_context=SimpleNamespace(session=Session()))
        result=await gate.execute('harness.capabilities',{},context)
        assert result.ok,result.to_dict()
        assert result.call_id and runtime.store.get_call(result.call_id)['result']['ok']
        assert budget.snapshot().observation_revision==0
        assert budget.snapshot().components['delivered_tools']>0
    try:asyncio.run(scenario())
    finally:runtime.store.close();base.store.close()


OLD_CONTEXT = {**deepcopy(RUNTIME_CONTEXT_SCHEMA),
    'description': 'Optional execution run and stable mutation retry key; not business arguments.'}
OLD_CONTEXT['properties']['run_id']['description'] = 'Reuse an active execution run returned by an earlier call.'
OLD_CONTEXT['properties']['idempotency_key']['description'] = 'Required for mutations. Reuse only for the exact same retry.'


def old_schema(schema):
    result = deepcopy(schema)
    result['properties']['runtime_context'] = deepcopy(OLD_CONTEXT)
    for kind in ('allOf', 'anyOf', 'oneOf'):
        if kind in result:
            result[kind] = [old_schema(child) for child in result[kind]]
    return result


@pytest.mark.parametrize('context', [{}, {'run_id': 'run'}, {'idempotency_key': 'retry'},
    {'run_id': ''}, {'run_id': True}, {'run_id': 'x' * 129}, {'idempotency_key': ''},
    {'idempotency_key': 'x' * 257}, {'other': 'PRIVATE'}, None])
def test_context_contract_acceptance_is_identical_without_repeated_descriptions(context):
    after = named_input_schema({'type': 'object', 'properties': {'query': {'type': 'string'}},
        'required': ['query'], 'additionalProperties': False})
    before = old_schema(after)
    outcomes = []
    for schema in (before, after):
        try:
            validate({'query': 'buyer', 'runtime_context': context}, schema)
            outcomes.append('accepted')
        except ValidationError as error:
            outcomes.append(str(error))
    assert outcomes[0] == outcomes[1]


def test_governed_native_catalogue_keeps_business_contracts_and_gains_prompt_headroom(tmp_path):
    base = create_app(Config.load(workspace=tmp_path), legacy=True)
    registry = Registry()
    for descriptor in base.registry.describe():
        name = descriptor['name']
        if name in HUMAN_ONLY_NAMES:
            continue
        capability = base.registry.get(name)
        if name in READ_NAMES:
            capability = proposal_read_contract(capability)
        if name in PROPOSAL_NAMES:
            capability = proposal_contract(capability)
        registry.register(capability)
    runtime = Runtime(registry)
    try:
        server = make_server(runtime)
        tools = asyncio.run(server.list_tools())
        after = [tool.model_dump(exclude_none=True) for tool in tools]
        before = []
        for tool in after:
            capability = runtime.registry.get(tool['meta']['harness/capability'])
            schema = named_input_schema(capability.input_schema)
            historical = old_schema(schema)
            # The only edited annotations describe the transport envelope.
            assert historical['properties'].keys() == schema['properties'].keys()
            assert {key: value for key, value in historical['properties'].items() if key != 'runtime_context'} == {
                key: value for key, value in schema['properties'].items() if key != 'runtime_context'}
            before.append({**tool, 'inputSchema': compact_schema(historical)})
        from harness.context import BudgetCounter
        counter = BudgetCounter('native-fixture')
        saved = counter.count(_native_contracts(before)).value - counter.count(_native_contracts(after)).value
        assert len(tools) == 76 and saved > 20000
        context = {'knowledge_workflow': 'governed', 'permissions': ['knowledge.propose'], 'welcome_managed': True}
        binding = {**context, 'model_context_limit': 258400, 'model_mcp_instructions': server.instructions}
        profile = SimpleNamespace(provider='codex', model='native-fixture')
        def preflight(length, schemas):
            message = 'q' * length
            anchor = build_anchor([], message)
            return native_request_preflight(profile, binding, message=message, schemas=schemas,
                instructions={'baseInstructions': policy(context) + '\n\n' + profile_boundary('business',context=context),
                    'developerInstructions': anchor_text(anchor)},
                additional_context={'harness_context_anchor': {'kind': 'untrusted',
                    'name': 'harness_context_anchor', 'value': json.dumps(anchor, ensure_ascii=False)}})
        with pytest.raises(ProviderAdmissionError):
            preflight(1500, before)
        admitted = preflight(1500, after)
        assert admitted['estimated_input_tokens'] < admitted['input_limit']
        assert admitted['estimate_exact'] is False and admitted['sdk_history_included'] is False
        # A much larger literal request still respects the unchanged ceiling;
        # the transport optimization must never disable admission controls.
        with pytest.raises(ProviderAdmissionError) as caught:
            preflight(10000, after)
        assert caught.value.code == 'context_budget_exceeded'
        assert caught.value.context_preflight['components']['additional_context'] > 20000
    finally:
        runtime.store.close()
        base.store.close()
