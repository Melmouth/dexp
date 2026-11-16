"""Anthropic Messages wire format, thinking blocks and tool-result grouping."""
from __future__ import annotations

from copy import deepcopy

from .base import ProtocolCodec
from ..api_turn import ToolCall, _error, strict_json


class AnthropicCodec(ProtocolCodec):
    protocol = 'anthropic_messages'

    @staticmethod
    def headers(secret):
        return {'x-api-key': secret, 'anthropic-version': '2023-06-01'}

    @staticmethod
    def initial(history, instructions):
        result = []
        for item in history:
            if result and result[-1]['role'] == item['role']:
                result[-1]['content'] += '\n\n' + item['content']
            else:
                result.append(dict(item))
        return result

    def payload(self, messages, instructions, tools):
        base, maximum, effort, _mode = self.request_parameters()
        base.update(messages=messages, system=instructions, max_tokens=maximum,
            tools=[{'name': t['name'], 'description': t.get('description', ''),
                    'input_schema': t['inputSchema']} for t in tools])
        if effort is not None:
            base['output_config'] = {'effort': effort}
        return base

    @staticmethod
    def decode_json(state, data):
        turn = state.turn
        turn.id, turn.model, turn.usage = data.get('id'), data.get('model'), data.get('usage') or {}
        turn.stop_reason = data.get('stop_reason')
        turn.continuation = data.get('content', [])
        AnthropicCodec.output(turn)

    @staticmethod
    def feed(state, frame):
        turn, blocks = state.turn, state.items
        kind = frame.get('type')
        if kind == 'message_start':
            data = frame['message']
            turn.id, turn.model, turn.usage = data.get('id'), data.get('model'), data.get('usage') or {}
        elif kind == 'content_block_start':
            blocks[frame['index']] = deepcopy(frame['content_block'])
        elif kind == 'content_block_delta':
            block, value = blocks[frame['index']], frame['delta']
            delta_kind = value.get('type')
            if delta_kind == 'text_delta':
                block['text'] = block.get('text', '') + value['text']
                turn.text += value['text']
                yield value['text']
            elif delta_kind == 'input_json_delta':
                block['_input_json'] = block.get('_input_json', '') + value['partial_json']
            elif delta_kind == 'thinking_delta':
                block['thinking'] = block.get('thinking', '') + value['thinking']
            elif delta_kind == 'signature_delta':
                block['signature'] = block.get('signature', '') + value['signature']
        elif kind == 'message_delta':
            turn.stop_reason = frame.get('delta', {}).get('stop_reason')
            turn.usage.update(frame.get('usage') or {})
        elif kind == 'message_stop':
            turn.continuation = [blocks[k] for k in sorted(blocks)]
            for block in turn.continuation:
                if '_input_json' in block:
                    block['input'] = strict_json(block.pop('_input_json'))
            AnthropicCodec.output(turn, preserve_text=True)
            state.completed = True
        elif kind == 'error':
            raise _error('api_response_failed')

    @staticmethod
    def output(turn, preserve_text=False):
        text = ''
        for item in turn.continuation:
            if item.get('type') not in ('tool_use', 'text', 'thinking', 'redacted_thinking'):
                raise _error('api_unadvertised_provider_tool', 'Le moteur a proposé une action absente des outils autorisés.')
            if item.get('type') == 'tool_use':
                turn.calls.append(ToolCall(item['id'], item['name'], item['input']))
            elif item.get('type') == 'text':
                text += item['text']
        if not preserve_text:
            turn.text = text
        elif text != turn.text:
            raise _error('api_stream_inconsistent')

    @staticmethod
    def append_turn(messages, turn):
        messages.append({'role': 'assistant', 'content': turn.continuation})

    @staticmethod
    def append_result(messages, call, content, failed):
        block = {'type': 'tool_result', 'tool_use_id': call.id, 'content': content, 'is_error': failed}
        if messages and messages[-1].get('role') == 'user' and isinstance(messages[-1].get('content'), list):
            messages[-1]['content'].append(block)
        else:
            messages.append({'role': 'user', 'content': [block]})
