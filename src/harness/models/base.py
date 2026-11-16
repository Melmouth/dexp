"""Minimal model protocol; provider SDKs never enter the execution core."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ModelResponse:
    content: str = ''
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)


class Model(Protocol):
    def complete(self, messages: list[dict], tools: list[dict]) -> ModelResponse: ...


class ScriptedModel:
    """Deterministic adapter for reproducible integration scenarios, not an LLM."""
    def __init__(self, responses: Iterable[ModelResponse]):
        self._responses = iter(responses)
        self.requests: list[dict] = []

    def complete(self, messages: list[dict], tools: list[dict]) -> ModelResponse:
        import copy
        self.requests.append(copy.deepcopy({'messages': messages, 'tools': tools}))
        try:
            return next(self._responses)
        except StopIteration as exc:
            raise RuntimeError('Scripted model has no remaining response') from exc
