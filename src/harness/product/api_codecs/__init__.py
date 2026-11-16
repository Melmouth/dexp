"""Closed protocol selection for the existing API engine; no model providers."""
from .anthropic import AnthropicCodec
from .base import DecodingState
from .chat import ChatCodec
from .responses import ResponsesCodec


_CODECS = {'responses': ResponsesCodec, 'messages': AnthropicCodec, 'chat_completions': ChatCodec}


def codec_for(profile):
    return _CODECS[profile.connection.protocol](profile)


__all__ = ['DecodingState', 'codec_for']
