from tools.check_welcome_transcript import verify

BANNER = '🔧 **Data Explorer v0.1.1 — Bonjour !**'


def message(text, *, role='assistant', phase='commentary'):
    return {'type': 'response_item', 'payload': {'type': 'message', 'role': role,
            'phase': phase, 'content': [{'type': 'output_text', 'text': text}]}}


def completed(turn):
    return {'type': 'event_msg', 'payload': {'type': 'task_complete', 'root_turn_id': turn}}


def test_real_visible_commentary_before_tools_then_second_turn():
    records = [message('Welcome instruction: ' + BANNER, role='developer'),
               message(BANNER + '\n\nJe vais consulter les sources.'),
               {'type': 'response_item', 'payload': {'type': 'custom_tool_call'}},
               message('Résultat.', phase='final_answer'), completed('one'),
               message('Deuxième réponse.', phase='final_answer'), completed('two')]
    assert verify(records, '0.1.1')['ok']


def test_injected_user_tool_or_late_welcome_is_not_first_response_proof():
    records = [message(BANNER, role='developer'), message(BANNER, role='user'),
               {'type': 'response_item', 'payload': {'type': 'custom_tool_call_output', 'output': BANNER}},
               message('Bonjour sans bandeau.'), message(BANNER), completed('one'), completed('two')]
    result = verify(records, '0.1.1')
    assert not result['ok']
    assert not result['checks']['first_visible_message_starts_with_welcome']


def test_tool_before_greeting_or_repetition_fails():
    records = [{'type': 'response_item', 'payload': {'type': 'function_call'}},
               message(BANNER), completed('one'), message(BANNER), completed('two')]
    result = verify(records, '0.1.1')
    assert not result['checks']['welcome_before_any_model_tool']
    assert not result['checks']['welcome_occurs_once']


def test_single_turn_repeated_completion_and_unknown_capture_fail():
    assert not verify([message(BANNER), completed('one'), completed('one')], '0.1.1')['ok']
    assert not verify([{'type': 'unknown'}], '0.1.1')['ok']
    assert not verify([message(BANNER), completed('one'), completed('two')], '0.1.0')['ok']
