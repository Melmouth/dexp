"""Byte-level protocol vectors captured from the immutable installed 0.6.1."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace

import httpx

from harness.product.api_transport import APITransport
from harness.product.native_policy import ProviderAdmissionError


FIXTURE = Path(__file__).parents[1] / 'fixtures/architecture/api-transport-0.6.1.json'
HISTORY = [{'role': 'user', 'content': 'Commande à vérifier'},
           {'role': 'assistant', 'content': 'Je vérifie.'},
           {'role': 'assistant', 'content': 'Précision intermédiaire.'}]
TOOLS = [{'name': 'catalog_read', 'description': 'Consulter le catalogue',
          'inputSchema': {'type': 'object', 'properties': {'id': {'type': 'string'}},
                          'required': ['id'], 'additionalProperties': False}}]


def vectors():
    text = 'Résultat vérifié — 日本語'
    response = {'id': 'resp-fixture', 'model': 'fixture-model', 'status': 'completed',
        'usage': {'input_tokens': 12, 'output_tokens': 8},
        'output': [{'type': 'reasoning', 'id': 'reasoning-fixture', 'encrypted_content': 'fixture-private-reasoning'},
                   {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]},
                   {'type': 'function_call', 'call_id': 'call-1', 'name': 'catalog_read', 'arguments': '{"id":"é"}'}]}
    response_frames = [{'type': 'response.output_text.delta', 'delta': text},
                       *[{'type': 'response.output_item.done', 'output_index': i, 'item': item}
                         for i, item in enumerate(response['output'])],
                       {'type': 'response.completed', 'response': response}]
    anthropic = {'id': 'message-fixture', 'model': 'fixture-model', 'stop_reason': 'tool_use',
        'usage': {'input_tokens': 12, 'output_tokens': 8},
        'content': [{'type': 'text', 'text': text},
                    {'type': 'thinking', 'thinking': 'fixture-private-reasoning', 'signature': 'fixture-signature'},
                    {'type': 'redacted_thinking', 'data': 'fixture-opaque'},
                    {'type': 'tool_use', 'id': 'call-1', 'name': 'catalog_read', 'input': {'id': 'é'}}]}
    anthropic_frames = [{'type': 'message_start', 'message': {'id': 'message-fixture', 'model': 'fixture-model',
                          'usage': {'input_tokens': 12}}},
        {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': text}},
        {'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'thinking', 'thinking': ''}},
        {'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'thinking_delta', 'thinking': 'fixture-private-reasoning'}},
        {'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'signature_delta', 'signature': 'fixture-signature'}},
        {'type': 'content_block_start', 'index': 2, 'content_block': {'type': 'tool_use', 'id': 'call-1', 'name': 'catalog_read'}},
        {'type': 'content_block_delta', 'index': 2, 'delta': {'type': 'input_json_delta', 'partial_json': '{"id":'}},
        {'type': 'content_block_delta', 'index': 2, 'delta': {'type': 'input_json_delta', 'partial_json': '"é"}'}},
        {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 8}},
        {'type': 'message_stop'}]
    chat = {'id': 'chat-fixture', 'model': 'fixture-model', 'usage': {'prompt_tokens': 12, 'completion_tokens': 8},
        'choices': [{'index': 0, 'finish_reason': 'tool_calls', 'message': {'role': 'assistant', 'content': text,
            'reasoning_content': 'fixture-private-reasoning', 'tool_calls': [{'id': 'call-1', 'type': 'function',
                'function': {'name': 'catalog_read', 'arguments': '{"id":"é"}'}}]}}]}
    chat_frames = [{'id': 'chat-fixture', 'model': 'fixture-model', 'choices': [{'index': 0, 'delta': {
        'content': text, 'reasoning_content': 'fixture-private-',
        'tool_calls': [{'index': 0, 'id': 'call-', 'function': {'name': 'catalog_', 'arguments': '{"id":'}}]}}]},
        {'choices': [{'index': 0, 'delta': {'reasoning_content': 'reasoning',
            'tool_calls': [{'index': 0, 'id': '1', 'function': {'name': 'read', 'arguments': '"é"}'}}]},
            'finish_reason': 'tool_calls'}]},
        {'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 8}}]
    return [
        {'id': 'responses-json', 'protocol': 'responses', 'json': response},
        {'id': 'responses-fragmented', 'protocol': 'responses', 'frames': response_frames},
        {'id': 'responses-empty-delta', 'protocol': 'responses', 'frames': [
            {'type': 'response.output_text.delta', 'delta': ''}, *response_frames]},
        {'id': 'responses-output-fallback', 'protocol': 'responses', 'frames': [
            *response_frames[:-1], {'type': 'response.completed', 'response': {k: v for k, v in response.items() if k != 'output'}}]},
        {'id': 'responses-inconsistent', 'protocol': 'responses', 'frames': [
            {'type': 'response.output_text.delta', 'delta': 'Other text'}, response_frames[-1]]},
        {'id': 'responses-incomplete', 'protocol': 'responses', 'json': {**response, 'status': 'incomplete'}},
        {'id': 'responses-truncated', 'protocol': 'responses', 'frames': response_frames[:-1]},
        {'id': 'responses-private-tool-refused', 'protocol': 'responses', 'json': {**response, 'output': [{'type': 'code_interpreter_call'}]}},
        {'id': 'anthropic-json', 'protocol': 'messages', 'json': anthropic},
        {'id': 'anthropic-fragmented', 'protocol': 'messages', 'frames': anthropic_frames},
        {'id': 'anthropic-provider-error', 'protocol': 'messages', 'frames': [{'type': 'error'}]},
        {'id': 'anthropic-limited', 'protocol': 'messages', 'json': {**anthropic, 'stop_reason': 'max_tokens'}},
        {'id': 'anthropic-private-tool-refused', 'protocol': 'messages', 'json': {**anthropic, 'content': [{'type': 'server_tool_use'}]}},
        {'id': 'chat-json', 'protocol': 'chat_completions', 'json': chat},
        {'id': 'chat-fragmented', 'protocol': 'chat_completions', 'frames': chat_frames, 'done': True},
        {'id': 'chat-no-done', 'protocol': 'chat_completions', 'frames': chat_frames},
        {'id': 'chat-multiple-choices', 'protocol': 'chat_completions', 'frames': [{'choices': [{'index': 1, 'delta': {}}]}]},
        {'id': 'chat-content-filter', 'protocol': 'chat_completions', 'json': {**chat, 'choices': [
            {**chat['choices'][0], 'finish_reason': 'content_filter'}]}},
        *[{'id': 'http-'+str(status), 'protocol': 'responses', 'status': status, 'json': {'error': 'fixture-only'}}
          for status in (400, 401, 403, 404, 429, 500)],
        {'id': 'invalid-utf8', 'protocol': 'responses', 'raw': b'\xff'},
        {'id': 'duplicate-json-keys', 'protocol': 'responses', 'raw': b'{"id":"a","id":"b"}'},
        {'id': 'bounded-response', 'protocol': 'responses', 'json': response, 'max_response_bytes': 32},
        {'id': 'stream-unclosed-frame', 'protocol': 'responses', 'raw': b'data: {"type":"response.created"}', 'sse': True},
    ]


async def observe_vector(spec):
    protocol = spec['protocol']
    profile = SimpleNamespace(model='fixture-model', model_options={'temperature': 0.2, 'reasoning_effort': 'high',
        **({'reasoning_mode': 'pro'} if protocol == 'responses' else {})}, default_max_output_tokens=2048,
        model_descriptor={'supports_streaming': 'frames' in spec})
    profile.connection = SimpleNamespace(protocol=protocol, timeout_seconds=2, endpoint='http://fixture.invalid/v1/test',
        max_response_bytes=spec.get('max_response_bytes', 1024 * 1024), secret=lambda: 'fixture-gateway-only')
    if 'frames' in spec:
        wire = ''.join('data: '+json.dumps(frame, ensure_ascii=False)+'\r\n\r\n' for frame in spec['frames'])
        if spec.get('done'):
            wire += 'data: [DONE]\r\n\r\n'
        content = wire.encode()
    elif 'raw' in spec:
        content = spec['raw']
    else:
        content = json.dumps(spec['json'], ensure_ascii=False).encode()

    class Fragments(httpx.AsyncByteStream):
        async def __aiter__(self):
            for offset in range(0, len(content), 7):
                yield content[offset:offset+7]

    payloads = []

    def provider(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(spec.get('status', 200), stream=Fragments(), headers={
            'Content-Type': 'text/event-stream' if 'frames' in spec or spec.get('sse') else 'application/json'})

    adapter = APITransport(profile, http_transport=httpx.MockTransport(provider))
    messages = adapter.initial(HISTORY, 'Initial system policy')
    deltas = []

    async def emit(value):
        deltas.append(value)

    result = {'initial': json.loads(json.dumps(messages))}
    try:
        turn = await adapter.turn(messages, 'Updated system policy', TOOLS, emit)
        result['turn'] = asdict(turn)
        adapter.append_turn(messages, turn)
        for index, call in enumerate(turn.calls):
            adapter.append_result(messages, call, {'value': 'é', 'ordinal': index}, failed=True)
        result['continued_messages'] = messages
        result['continued_payload'] = adapter.payload(messages, 'Post-tool system policy', TOOLS)
    except ProviderAdmissionError as error:
        result['error'] = {'code': error.code, 'message': str(error)}
    finally:
        await adapter.close()
    result.update(deltas=deltas, payloads=payloads)
    return result


def transport_behavior():
    async def collect():
        return {spec['id']: await observe_vector(spec) for spec in vectors()}
    return asyncio.run(collect())


def test_protocol_bytes_and_continuations_match_installed_061():
    expected = json.loads(FIXTURE.read_text())
    assert expected['source_version'] == '0.6.1' and expected['source_kind'] == 'immutable_installed_wheel'
    assert transport_behavior() == expected['behavior']
