"""The fixed protocol-codec port; no HTTP, retry, tool execution or discovery."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..api_turn import ModelTurn


@dataclass
class DecodingState:
    """Private state for exactly one model turn, never shared by requests."""
    turn: ModelTurn = field(default_factory=ModelTurn)
    items: dict = field(default_factory=dict)
    completed: bool = False
    private_text: str = ''


class ProtocolCodec:
    def __init__(self, profile):
        self.profile = profile

    def request_parameters(self):
        options = dict(self.profile.model_options)
        maximum = options.pop('max_output_tokens', self.profile.default_max_output_tokens)
        effort = options.pop('reasoning_effort', None)
        mode = options.pop('reasoning_mode', None)
        base = {'model': self.profile.model, 'stream': self.profile.model_descriptor.get('supports_streaming', True), **options}
        return base, maximum, effort, mode

    @staticmethod
    def headers(secret):
        return {'Authorization': 'Bearer ' + secret}

    @staticmethod
    def done(state):
        pass

    @staticmethod
    def finish(state):
        pass

    @staticmethod
    def append_turn(messages, turn):
        messages.extend(turn.continuation)
