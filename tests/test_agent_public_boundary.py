"""Internal model loops use the same public boundary as the MCP adapter."""
import json

import pytest

from harness.core import Capability, Registry, Runtime
from harness.models import Agent, ModelResponse, ScriptedModel, ToolCall
from harness.transports.tool_names import PUBLIC_EXCLUDED, is_public_capability


def runtime():
    registry = Registry()
    calls = []
    for name in PUBLIC_EXCLUDED:
        registry.register(Capability(name, 'Operator backend',
            lambda arguments, context, name=name: calls.append(name) or {'private': 'backend-result'},
            permission='operator', read_only=False))
    registry.register(Capability('data.search', 'Public search', lambda arguments, context: {'matches': []}))
    registry.register(Capability('catalog.refresh', 'Public catalog refresh',
        lambda arguments, context: {'status': 'ready'}, permission='operator', read_only=False))
    return Runtime(registry, grants=('*',)), calls


def test_all_operator_capabilities_are_hidden_even_with_wildcard_grants():
    subject, calls = runtime()
    model = ScriptedModel([ModelResponse('Ready')])
    try:
        Agent(subject, model).run('Inspect available functions')
        names = {item['name'] for item in model.requests[0]['tools']}
        assert names == {'data.search', 'catalog.refresh'}
        assert all(is_public_capability(name) for name in names)
        assert calls == []
    finally:
        subject.store.close()


@pytest.mark.parametrize('name', sorted(PUBLIC_EXCLUDED))
def test_hallucinated_operator_call_is_rejected_and_journaled_without_execution(name):
    subject, calls = runtime()
    model = ScriptedModel([ModelResponse(tool_calls=[ToolCall('hidden', name, {})]), ModelResponse('Rejected')])
    try:
        outcome = Agent(subject, model).run('Request an operator function')
        result = json.loads(model.requests[1]['messages'][-1]['content'])
        assert not result['ok'] and result['error']['code'] == 'capability_not_exposed'
        assert result['run_id'] == outcome.run_id and len(result['call_id']) == 32
        assert result['evidence_ids'] == [] and not result['replayed']
        assert calls == [] and subject.store.list_calls(outcome.run_id) == []
        event = subject.store.latest_event('call.rejected', outcome.run_id)
        assert event['payload'] == {'capability': name, 'code': 'capability_not_exposed'}
        assert not subject.store.get_checkpoint(outcome.run_id)['pending']
    finally:
        subject.store.close()


@pytest.mark.parametrize('name', sorted(PUBLIC_EXCLUDED))
def test_resuming_an_old_pending_operator_call_cannot_execute_or_replay_it(name):
    subject, calls = runtime()
    model = ScriptedModel([ModelResponse('Recovered without backend execution')])
    agent = Agent(subject, model)
    run = subject.create_run('Old operator checkpoint')
    pending = {'id': 'old-call', 'name': name, 'arguments': {}}
    messages = [{'role': 'user', 'content': 'Continue'}, {'role': 'assistant', 'content': None,
                 'tool_calls': [{'id': pending['id'], 'type': 'function',
                                 'function': {'name': name, 'arguments': '{}'}}]}]
    try:
        # Simulate a process that committed a backend call before the checkpoint
        # advanced. The new model boundary must not return that private replay.
        original = subject.call(name, {}, run_id=run, idempotency_key=f'{run}:1:old-call')
        assert original.ok and calls == [name]
        agent._save(run, messages, 1, [pending], [])
        outcome = agent.run(run_id=run)
        result = json.loads(model.requests[0]['messages'][-1]['content'])
        assert not result['ok'] and result['error']['code'] == 'capability_not_exposed'
        assert result['data'] is None and not result['replayed']
        assert calls == [name] and len(subject.store.list_calls(run)) == 1
        assert outcome.evidence_ids == []
    finally:
        subject.store.close()


def test_native_public_names_and_public_refresh_remain_compatible():
    subject, calls = runtime()
    model = ScriptedModel([
        ModelResponse(tool_calls=[ToolCall('search', 'data.search', {}),
                                  ToolCall('refresh', 'catalog.refresh', {})]),
        ModelResponse('Done'),
    ])
    try:
        outcome = Agent(subject, model).run('Use public functions')
        results = [json.loads(message['content']) for message in model.requests[1]['messages']
                   if message['role'] == 'tool']
        assert all(result['ok'] for result in results)
        assert [call['capability'] for call in subject.store.list_calls(outcome.run_id)] == [
            'data.search', 'catalog.refresh']
        assert calls == []
    finally:
        subject.store.close()
