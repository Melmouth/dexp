"""OpenAI Responses wire format and private continuation reduction."""
from __future__ import annotations

from .base import ProtocolCodec
from ..api_turn import ToolCall, _error


class ResponsesCodec(ProtocolCodec):
    protocol = 'openai_responses'

    @staticmethod
    def initial(history, instructions):
        return [{'role': item['role'], 'content': item['content']} for item in history]

    def payload(self, messages, instructions, tools):
        base, maximum, effort, mode = self.request_parameters()
        base.update(input=messages, instructions=instructions, store=False, max_output_tokens=maximum,
            include=['reasoning.encrypted_content'],
            tools=[{'type': 'function', 'name': t['name'], 'description': t.get('description', ''),
                    'parameters': t['inputSchema']} for t in tools])
        if effort is not None or mode is not None:
            base['reasoning'] = {**({'effort': effort} if effort is not None else {}),
                                 **({'mode': mode} if mode is not None else {})}
        return base

    @staticmethod
    def decode_json(state, data):
        if data.get('status') not in (None, 'completed'):
            raise _error('api_response_incomplete')
        turn = state.turn
        turn.id, turn.model, turn.usage = data.get('id'), data.get('model'), data.get('usage') or {}
        turn.continuation = data.get('output', [])
        ResponsesCodec.output(turn)

    @staticmethod
    def feed(state, frame):
        turn = state.turn
        kind = frame.get('type')
        if kind == 'response.output_text.delta':
            value = frame.get('delta', '')
            if not isinstance(value, str):
                raise _error()
            turn.text += value
            yield value
        if kind == 'response.output_item.done':
            state.items[frame['output_index']] = frame['item']
        elif kind in ('response.failed', 'error', 'response.incomplete'):
            raise _error('api_response_incomplete')
        elif kind == 'response.completed':
            data = frame['response']
            turn.id, turn.model, turn.usage = data.get('id'), data.get('model'), data.get('usage') or {}
            turn.continuation = data.get('output') or [state.items[k] for k in sorted(state.items)]
            ResponsesCodec.output(turn, preserve_text=True)
            state.completed = data.get('status', 'completed') == 'completed'

    @staticmethod
    def output(turn, preserve_text=False):
        text = ''
        for item in turn.continuation:
            if item.get('type') not in ('function_call', 'message', 'reasoning'):
                raise _error('api_unadvertised_provider_tool', 'Le moteur a proposé une action absente des outils autorisés.')
            if item.get('type') == 'function_call':
                turn.calls.append(ToolCall(item['call_id'], item['name'], item['arguments']))
            elif item.get('type') == 'message':
                for content in item.get('content', []):
                    if content.get('type') == 'output_text':
                        text += content['text']
                    elif content.get('type') == 'refusal':
                        turn.stop_reason = 'refusal'
        if not preserve_text:
            turn.text = text
        elif text and turn.text != text:
            raise _error('api_stream_inconsistent')

    @staticmethod
    def append_result(messages, call, content, failed):
        messages.append({'type': 'function_call_output', 'call_id': call.id, 'output': content})
