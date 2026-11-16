"""Bounded HTTP/SSE transport for the existing API engine.

The transport owns network lifecycle, framing and limits. Closed protocol codecs
own provider payloads and private continuations; neither executes business tools.
"""
from __future__ import annotations

import codecs
import json
import re

import httpx

from .api_codecs import DecodingState, codec_for
from .api_codecs.anthropic import AnthropicCodec
from .api_codecs.responses import ResponsesCodec
from .api_turn import ModelTurn as ModelTurn, ToolCall as ToolCall, strict_json as strict_json, _error
from .native_policy import ProviderAdmissionError
from .native_events import decode_mcp_result


class ContextLengthRejected(ProviderAdmissionError):
    """Only an explicit HTTP rejection before any generation may be retried."""
    request_rejected_before_generation = True

    def __init__(self):
        super().__init__('api_context_length_exceeded',
            'Le moteur a refusé la taille du contexte avant de commencer sa réponse.')


async def _context_length_rejected(response):
    if response.status_code not in (400, 413):
        return False
    # Never retain/log an error body, which can contain prompts or secrets.
    # A generic 413, prose matching, an incomplete stream or a transport loss
    # cannot prove that a request committed no generation.
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > 16_384:
            return False
        body.extend(chunk)
    try:
        value = strict_json(body.decode('utf-8'))
    except (ProviderAdmissionError, UnicodeError):
        return False
    error = value.get('error') if isinstance(value, dict) else None
    return isinstance(error, dict) and error.get('code') == 'context_length_exceeded'


class APITransport:
    def __init__(self, profile, *, http_transport=None):
        self.profile, self.connection = profile, profile.connection
        self.codec = codec_for(profile)
        self.protocol = self.codec.protocol
        self.client = httpx.AsyncClient(timeout=self.connection.timeout_seconds,
            follow_redirects=False, trust_env=False, transport=http_transport)

    async def close(self):
        await self.client.aclose()

    def headers(self):
        return self.codec.headers(self.connection.secret())

    async def _frames(self, payload):
        try:
            async with self.client.stream('POST', self.connection.endpoint,
                                          headers=self.headers(), json=payload) as response:
                if response.status_code != 200:
                    if await _context_length_rejected(response):
                        raise ContextLengthRejected()
                    code = ('api_credentials_rejected' if response.status_code in (401, 403) else
                            'api_rate_limited' if response.status_code == 429 else
                            'api_model_or_endpoint_unavailable' if response.status_code == 404 else
                            'api_unavailable' if response.status_code >= 500 else 'api_request_rejected')
                    # Provider bodies can echo prompts, keys and gateway details.
                    # Never include them in errors or retry an uncertain request.
                    raise _error(code, 'La connexion au moteur n’a pas pu terminer cette demande.')
                decoder = codecs.getincrementaldecoder('utf-8')('strict')
                size, buffer = 0, ''
                sse = response.headers.get('content-type', '').split(';')[0].strip() == 'text/event-stream'
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > self.connection.max_response_bytes:
                        raise _error('api_response_too_large')
                    buffer += decoder.decode(chunk)
                    if sse:
                        # Normalise CRLF without breaking a boundary split across chunks.
                        while match := re.search(r'\r?\n\r?\n', buffer):
                            frame, buffer = buffer[:match.start()], buffer[match.end():]
                            if len(frame.encode()) > 2 * 1024 * 1024:
                                raise _error('api_stream_frame_too_large')
                            data = '\n'.join(line[5:].lstrip(' ') for line in frame.splitlines() if line.startswith('data:'))
                            if data == '[DONE]':
                                yield {'_done': True}
                            elif data:
                                parsed = strict_json(data)
                                if not isinstance(parsed, dict):
                                    raise _error()
                                yield parsed
                        if len(buffer.encode()) > 2 * 1024 * 1024:
                            raise _error('api_stream_frame_too_large')
                buffer += decoder.decode(b'', final=True)
                if sse:
                    if buffer.strip():
                        raise _error('api_stream_truncated')
                else:
                    parsed = strict_json(buffer)
                    if not isinstance(parsed, dict):
                        raise _error()
                    yield {'_json': parsed}
        except httpx.RequestError:
            raise _error('api_transport_interrupted', 'La connexion au moteur a été interrompue. Aucun nouvel essai automatique n’a été lancé.') from None
        except (UnicodeError, RecursionError, KeyError, IndexError, TypeError):
            raise _error() from None

    def initial(self, history, instructions):
        return self.codec.initial(history, instructions)

    def payload(self, messages, instructions, tools):
        return self.codec.payload(messages, instructions, tools)

    async def turn(self, messages, instructions, tools, delta):
        try:
            return await self._turn(messages, instructions, tools, delta)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError):
            raise _error() from None

    async def _turn(self, messages, instructions, tools, delta):
        state = DecodingState()
        async for frame in self._frames(self.payload(messages, instructions, tools)):
            if '_json' in frame:
                self.codec.decode_json(state, frame['_json'])
                if state.turn.text:
                    await delta(state.turn.text)
                state.completed = True
                continue
            if frame.get('_done'):
                self.codec.done(state)
                continue
            # Decoding yields visible deltas at their original point in frame
            # processing, before later malformed tool arguments can fail.
            for value in self.codec.feed(state, frame):
                await delta(value)
        if not state.completed:
            raise _error('api_stream_truncated', 'Le moteur n’a pas terminé sa réponse. Le résultat partiel est conservé.')
        self.codec.finish(state)
        return state.turn.validate()

    # Keep the previous Python helper surface without another implementation.
    _responses_output = staticmethod(ResponsesCodec.output)
    _anthropic_output = staticmethod(AnthropicCodec.output)

    def append_turn(self, messages, turn):
        self.codec.append_turn(messages, turn)

    def append_result(self, messages, call, result, failed=False):
        decoded = decode_mcp_result(result)
        # SDK text + structuredContent mirror one canonical business Result.
        # Keep the original error envelope if decoding would hide its transport
        # error or its non-JSON diagnostic; model delivery never converts that
        # failure into a successful business value.
        ambiguous_error = (isinstance(result, dict) and result.get('isError') is True
                           and not (isinstance(decoded, dict) and decoded.get('ok') is False))
        value = decoded if decoded is not None and not ambiguous_error else result
        content = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        self.codec.append_result(messages, call, content, failed)
