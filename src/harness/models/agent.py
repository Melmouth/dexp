"""Bounded tool loop with durable checkpoints and runtime-enforced permissions."""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any
from uuid import uuid4

from harness.core import Runtime
from harness.core.store import encode
from harness.transports.tool_names import public_capabilities
from .base import Model

DEFAULT_INSTRUCTIONS = (
    'Use tools to establish facts and state uncertainty. In the user-facing answer, '
    'cite readable source and object names. Keep run, call and evidence identifiers '
    'in the internal execution record; do not display them in business answers.'
)


@dataclass
class AgentOutcome:
    run_id: str
    answer: str
    steps: int
    evidence_ids: list[str]


class Agent:
    def __init__(self, runtime: Runtime, model: Model, *, max_steps: int = 20,
                 max_context_characters: int = 100_000,
                 instructions: str = DEFAULT_INSTRUCTIONS):
        if type(max_steps) is not int or max_steps < 1 or max_context_characters < 1:
            raise ValueError('Agent budgets must be positive')
        self.runtime, self.model = runtime, model
        self.max_steps, self.max_context_characters = max_steps, max_context_characters
        self.instructions = instructions

    def _save(self, run_id: str, messages: list[dict], steps: int, pending: list[dict], evidence: list[str],
              answer: str | None = None) -> None:
        self.runtime.store.save_checkpoint(run_id, {'messages': messages, 'steps': steps,
                                                   'pending': pending, 'evidence_ids': evidence,
                                                   'answer': answer})

    def run(self, objective: str = '', *, run_id: str | None = None) -> AgentOutcome:
        if run_id is None:
            run_id = self.runtime.create_run(objective)
            messages = [{'role': 'system', 'content': self.instructions}, {'role': 'user', 'content': objective}]
            steps, pending, evidence = 0, [], []
            self._save(run_id, messages, steps, pending, evidence)
        else:
            state = self.runtime.store.get_checkpoint(run_id)
            if state is None:
                raise ValueError('Run has no agent checkpoint')
            messages, steps, pending, evidence = state['messages'], state['steps'], state['pending'], state['evidence_ids']
            if state.get('answer') is not None:
                self.runtime.complete(run_id)
                return AgentOutcome(run_id, state['answer'], steps, evidence)
        while True:
            self.runtime.store.check_active(run_id)
            while pending:
                call = pending[0]
                exposed_names = {tool['name'] for tool in public_capabilities(self.runtime.registry.describe())}
                # Check again at execution, including checkpoints created before
                # this public boundary existed. Filtering the advertised list
                # alone does not stop hallucinated or resumed operator calls.
                if call['name'] not in exposed_names:
                    result = self.runtime._reject('capability_not_exposed',
                        'This capability is available only to the deployment operator.',
                        run_id, uuid4().hex, call['name'])
                else:
                    result = self.runtime.call(call['name'], call['arguments'], run_id=run_id,
                                               idempotency_key=f"{run_id}:{steps}:{call['id']}")
                messages.append({'role': 'tool', 'tool_call_id': call['id'], 'content': encode(result.to_dict())})
                evidence.extend(e for e in result.evidence_ids if e not in evidence)
                pending = pending[1:]
                self._save(run_id, messages, steps, pending, evidence)
            if steps >= self.max_steps:
                self.runtime.emit('agent.budget_exceeded', {'budget': 'model_steps'}, run_id)
                raise RuntimeError('Agent model-step budget exhausted; run remains resumable')
            # Discovery and execution share the current MCP visibility policy,
            # including registries updated while the model was producing a call.
            tools = [tool for tool in public_capabilities(self.runtime.registry.describe())
                     if tool['permission'] in self.runtime.grants or '*' in self.runtime.grants]
            if len(encode({'messages': messages, 'tools': tools})) > self.max_context_characters:
                self.runtime.emit('agent.budget_exceeded', {'budget': 'context_characters'}, run_id)
                raise RuntimeError('Agent context budget exhausted; no silent truncation was performed')
            response = self.model.complete(messages, tools)
            steps += 1
            self.runtime.emit('model.completed', {'usage': response.usage, 'step': steps}, run_id)
            if not response.tool_calls:
                messages.append({'role': 'assistant', 'content': response.content})
                self._save(run_id, messages, steps, [], evidence, answer=response.content)
                self.runtime.complete(run_id)
                return AgentOutcome(run_id, response.content, steps, evidence)
            identifiers = [call.id for call in response.tool_calls]
            if len(set(identifiers)) != len(identifiers) or any(not isinstance(i, str) or not i or len(i) > 128 for i in identifiers):
                raise ValueError('Model tool call IDs must be unique, nonempty and at most 128 characters')
            messages.append({'role': 'assistant', 'content': response.content or None, 'tool_calls': [
                {'id': call.id, 'type': 'function', 'function': {'name': call.name, 'arguments': encode(call.arguments)}}
                for call in response.tool_calls]})
            pending = [{'id': call.id, 'name': call.name, 'arguments': call.arguments} for call in response.tool_calls]
            self._save(run_id, messages, steps, pending, evidence)
