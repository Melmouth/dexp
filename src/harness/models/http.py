"""Explicitly configured Chat Completions compatible HTTP transport."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .base import ModelResponse, ToolCall


class ModelTransportError(RuntimeError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        # urllib normally copies Authorization onto redirected requests. Refuse
        # every redirect so credentials can never cross an origin implicitly.
        return None


def _alias(name: str) -> str:
    return name if re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name) else 'h_' + hashlib.sha256(name.encode()).hexdigest()[:40]


class ChatCompletionsModel:
    """Compatible servers can be local or remote; no implicit provider is selected.

    base_url includes the server's API prefix, e.g. http://127.0.0.1:8080/v1.
    No retries: an HTTP retry can double inference cost. API keys stay in memory.
    """
    def __init__(self, base_url: str, model: str, api_key: str | None = None,
                 timeout: float = 30, max_response_bytes: int = 2_000_000,
                 max_output_tokens: int = 2048, token_parameter: str = 'max_tokens'):
        url = urlsplit(base_url)
        if url.scheme not in ('http', 'https') or not url.netloc or url.username or url.password or url.query or url.fragment:
            raise ValueError('base_url must be an HTTP(S) API URL without credentials, query or fragment')
        if not model or timeout <= 0 or max_response_bytes < 256 or max_output_tokens < 1:
            raise ValueError('Invalid model transport configuration')
        if token_parameter not in ('max_tokens', 'max_completion_tokens'):
            raise ValueError('Unsupported output token parameter')
        self.base_url, self.model, self.api_key = base_url.rstrip('/'), model, api_key
        self.timeout, self.max_response_bytes = timeout, max_response_bytes
        self.max_output_tokens, self.token_parameter = max_output_tokens, token_parameter

    def complete(self, messages: list[dict], tools: list[dict]) -> ModelResponse:
        import copy
        aliases = {_alias(tool['name']): tool['name'] for tool in tools}
        if len(aliases) != len(tools):
            raise ValueError('Tool alias collision')
        wire_messages = copy.deepcopy(messages)
        for message in wire_messages:
            for call in message.get('tool_calls', []):
                call['function']['name'] = _alias(call['function']['name'])
        payload = {'model': self.model, 'messages': wire_messages,
                   self.token_parameter: self.max_output_tokens}
        if tools:
            payload['tools'] = [{'type': 'function', 'function': {
                'name': _alias(tool['name']), 'description': tool.get('description', ''),
                'parameters': tool.get('input_schema') or {'type': 'object'},
            }} for tool in tools]
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        if self.api_key:
            headers['Authorization'] = 'Bearer ' + self.api_key
        request = Request(self.base_url + '/chat/completions',
                          data=json.dumps(payload, allow_nan=False).encode(), headers=headers, method='POST')
        try:
            with build_opener(_NoRedirect()).open(request, timeout=self.timeout) as response:
                raw = response.read(self.max_response_bytes + 1)
        except HTTPError as exc:
            code = exc.code
            try:
                exc.close()
            finally:
                raise ModelTransportError(f'Model server returned HTTP {code}') from None
        except (URLError, TimeoutError, OSError):
            raise ModelTransportError('Model server could not be reached') from None
        if len(raw) > self.max_response_bytes:
            raise ModelTransportError('Model response exceeded the configured byte limit')
        try:
            data = json.loads(raw)
            message = data['choices'][0]['message']
            content = message.get('content') or ''
            if not isinstance(content, str):
                raise ValueError('Expected textual assistant content')
            calls = []
            identifiers = set()
            for call in message.get('tool_calls') or []:
                call_id = call['id']
                if not isinstance(call_id, str) or not call_id or call_id in identifiers:
                    raise ValueError('Tool call IDs must be unique nonempty strings')
                identifiers.add(call_id)
                function = call['function']
                arguments = json.loads(function['arguments'])
                if not isinstance(arguments, dict) or function['name'] not in aliases:
                    raise ValueError('Invalid tool call')
                calls.append(ToolCall(call_id, aliases[function['name']], arguments))
            usage = data.get('usage') or {}
            if not isinstance(usage, dict):
                raise ValueError('Invalid usage')
            return ModelResponse(content, calls, usage)
        except (ValueError, TypeError, KeyError, IndexError):
            raise ModelTransportError('Model server returned a malformed completion') from None
