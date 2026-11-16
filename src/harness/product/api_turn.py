"""Protocol-neutral model turns and strict provider-value validation.

These values carry wire results, not permissions, workspace state or runtime
authority. Provider-specific private continuations remain opaque to the UI.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import re

from .native_policy import ProviderAdmissionError


def _error(code='api_response_invalid', message='Le moteur a renvoyé une réponse inexploitable.'):
    return ProviderAdmissionError(code, message)


def strict_json(raw):
    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError('nonfinite')
        return result
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_float=finite_float,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite')))
    except (ValueError, TypeError, RecursionError):
        raise _error() from None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str | dict

    def validate(self):
        if (not isinstance(self.id, str) or not 1 <= len(self.id) <= 256 or any(ord(c)<32 for c in self.id)
                or not isinstance(self.name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,127}', self.name)):
            raise _error()
        if isinstance(self.arguments, str):
            if len(self.arguments.encode()) > 1024 * 1024:
                raise _error('api_tool_arguments_too_large')
            self.arguments = strict_json(self.arguments)
        if not isinstance(self.arguments, dict):
            raise _error('api_tool_arguments_invalid')
        return self


@dataclass
class ModelTurn:
    text: str = ''
    calls: list[ToolCall] = field(default_factory=list)
    continuation: list[dict] = field(default_factory=list)
    model: str | None = None
    usage: dict = field(default_factory=dict)
    id: str | None = None
    stop_reason: str | None = None

    def validate(self):
        for value, maximum in ((self.model,256),(self.id,512)):
            if value is not None and (not isinstance(value,str) or not value or len(value)>maximum
                                      or any(ord(c)<32 for c in value)):
                raise _error()
        if len(self.calls) > 256 or len({call.id for call in self.calls}) != len(self.calls):
            raise _error('api_tool_calls_invalid')
        for call in self.calls:
            call.validate()
        if self.stop_reason in {'length', 'max_tokens', 'incomplete', 'content_filter', 'refusal'}:
            raise _error('api_response_incomplete', 'Le moteur n’a pas terminé sa réponse. Le résultat partiel est conservé.')
        return self
