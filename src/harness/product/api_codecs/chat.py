"""Chat Completions wire format and fragmented function-call reconstruction."""
from __future__ import annotations

from copy import deepcopy

from .base import ProtocolCodec
from ..api_turn import ToolCall, _error


class ChatCodec(ProtocolCodec):
    protocol = 'litellm'

    @staticmethod
    def initial(history, instructions):
        return [{'role': 'system', 'content': instructions}, *deepcopy(history)]

    def payload(self, messages, instructions, tools):
        base, maximum, effort, _mode = self.request_parameters()
        rooted = deepcopy(messages)
        if rooted and rooted[0].get('role') == 'system':
            rooted[0]['content'] = instructions
        else:
            rooted.insert(0, {'role': 'system', 'content': instructions})
        base.update(messages=rooted, max_tokens=maximum,
            tools=[{'type': 'function', 'function': {'name': t['name'], 'description': t.get('description', ''),
                     'parameters': t['inputSchema']}} for t in tools])
        if base['stream']:
            base['stream_options'] = {'include_usage': True}
        if effort is not None:
            base['reasoning_effort'] = effort
        return base

    @staticmethod
    def decode_json(state, data):
        choice = data['choices'][0]
        turn = state.turn
        turn.id, turn.model, turn.usage = data.get('id'), data.get('model'), data.get('usage') or {}
        turn.stop_reason = choice.get('finish_reason')
        message = choice['message']
        turn.continuation = [message]
        turn.text = message.get('content') or ''
        turn.calls = [ToolCall(item['id'], item['function']['name'], item['function']['arguments'])
                      for item in message.get('tool_calls', [])]

    @staticmethod
    def done(state):
        if state.turn.stop_reason is not None:
            state.completed = True

    @staticmethod
    def feed(state, frame):
        turn, calls = state.turn, state.items
        turn.id = frame.get('id', turn.id)
        turn.model = frame.get('model', turn.model)
        if frame.get('usage'):
            turn.usage = frame['usage']
        for choice in frame.get('choices', []):
            if choice.get('index', 0) != 0:
                raise _error('api_multiple_choices_not_supported')
            value = choice.get('delta') or {}
            if value.get('reasoning_content') is not None:
                if not isinstance(value['reasoning_content'], str):
                    raise _error()
                state.private_text += value['reasoning_content']
            if value.get('content'):
                turn.text += value['content']
                yield value['content']
            for item in value.get('tool_calls', []):
                call = calls.setdefault(item['index'], {'id': '', 'name': '', 'arguments': ''})
                if item.get('id'):
                    call['id'] += item['id']
                fn = item.get('function') or {}
                call['name'] += fn.get('name') or ''
                call['arguments'] += fn.get('arguments') or ''
            if choice.get('finish_reason'):
                turn.stop_reason = choice['finish_reason']
        if len(calls) > 256:
            raise _error('api_tool_calls_invalid')

    @staticmethod
    def finish(state):
        turn, calls = state.turn, state.items
        if calls:
            turn.calls = [ToolCall(**calls[k]) for k in sorted(calls)]
            turn.continuation = [{'role': 'assistant', 'content': turn.text or None,
                'tool_calls': [{'id': c.id, 'type': 'function', 'function': {'name': c.name, 'arguments': c.arguments}}
                               for c in turn.calls]}]
        elif not turn.continuation:
            turn.continuation = [{'role': 'assistant', 'content': turn.text}]
        if state.private_text:
            turn.continuation[0]['reasoning_content'] = state.private_text

    @staticmethod
    def append_result(messages, call, content, failed):
        messages.append({'role': 'tool', 'tool_call_id': call.id, 'content': content})
