"""Check the visible welcome contract in a real Codex session transcript.

This consumes a local JSONL capture, never invokes a model, and does not mistake
hook instructions or tool output for an assistant message. The supported wire
format is qualified against Codex CLI 0.166; unknown captures fail explicitly.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re


def verify(records, version, *, minimum_turns=2):
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:[A-Za-z0-9.+-]*)?', version):
        raise ValueError('Expected a package version')
    expected = f'🔧 **Data Explorer v{version} — Bonjour !**'
    visible, sequence, completed = [], [], set()
    for record in records:
        payload = record.get('payload', {})
        if not isinstance(payload, dict):
            continue
        if record.get('type') == 'event_msg' and payload.get('type') == 'task_complete':
            turn = payload.get('root_turn_id') or payload.get('turn_id')
            if isinstance(turn, str) and turn:
                completed.add(turn)
        if record.get('type') != 'response_item':
            continue
        if payload.get('type') in {'function_call', 'custom_tool_call'}:
            sequence.append('tool')
        if (payload.get('type') != 'message' or payload.get('role') != 'assistant'
                or payload.get('channel') == 'analysis'
                or payload.get('phase') not in (None, 'commentary', 'final', 'final_answer')):
            continue
        content = payload.get('content')
        if not isinstance(content, list):
            continue
        text = ''.join(part.get('text', '') for part in content
                       if isinstance(part, dict) and part.get('type') in {'output_text', 'text'}
                       and isinstance(part.get('text'), str)).strip()
        if text:
            visible.append(text)
            sequence.append('assistant')
    checks = {
        'first_visible_message_starts_with_welcome': bool(visible) and visible[0].startswith(expected),
        'welcome_before_any_model_tool': bool(sequence) and sequence[0] == 'assistant',
        'welcome_occurs_once': sum(text.count(expected) for text in visible) == 1,
        'multiple_turns_completed': len(completed) >= minimum_turns,
    }
    return {'ok': all(checks.values()), 'checks': checks, 'expected_banner': expected,
            'completed_turns': len(completed), 'visible_messages': len(visible),
            'first_assistant_message': visible[0][:2000] if visible else None}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('transcript', type=Path)
    p.add_argument('--version', required=True)
    p.add_argument('--minimum-turns', type=int, default=2)
    args = p.parse_args()
    if args.minimum_turns < 1:
        p.error('--minimum-turns must be positive')
    with args.transcript.open(encoding='utf-8') as stream:
        result = verify((json.loads(line) for line in stream if line.strip()), args.version,
                        minimum_turns=args.minimum_turns)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
