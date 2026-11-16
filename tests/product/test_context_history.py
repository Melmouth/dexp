"""Local adversarial request projection; no model or source is contacted."""
from copy import deepcopy
import asyncio
import json
from types import SimpleNamespace

import pytest

from harness.context import BudgetCounter
from harness.product.context_history import anchor_text, build_anchor, evidence_references, history_units, project_history, revalidate_history
from harness.product.native_codex import codex_context_configuration
from harness.product.native_policy import ProviderAdmissionError


def counter():
    return BudgetCounter('fixture-character-units', tokenizer=len, method='fixture-character-units')


def exchange(protocol, identifier, text='measured'):
    result = {'ok': True, 'run_id': 'b' * 32, 'call_id': identifier,
              'evidence_ids': ['c' * 32], 'data': {'supplier_id': 'd' * 32},
              'delivery': {'result_id': identifier, 'reader': 'harness_result_read'}}
    body = json.dumps({'structuredContent': result})
    if protocol == 'responses':
        return [{'type': 'reasoning', 'encrypted_content': 'opaque-signed-reasoning'},
                {'type': 'function_call', 'call_id': identifier, 'name': 'read', 'arguments': '{}'},
                {'type': 'function_call_output', 'call_id': identifier, 'output': body}]
    if protocol == 'chat':
        return [{'role': 'assistant', 'content': text, 'reasoning_content': 'opaque-reasoning',
                 'tool_calls': [{'id': identifier, 'function': {'name': 'read', 'arguments': '{}'}}]},
                {'role': 'tool', 'tool_call_id': identifier, 'content': body}]
    return [{'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': 'opaque-thinking',
                    'signature': 'opaque-signature'}, {'type': 'tool_use', 'id': identifier, 'name': 'read', 'input': {}}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': identifier, 'content': body}]}]


@pytest.mark.parametrize('protocol', ['responses', 'chat', 'anthropic'])
def test_projection_removes_whole_exchanges_keeps_latest_pair_anchor_reservations_and_refs(protocol):
    prior = [{'role': 'user', 'content': 'Objectif métier exact.'},
             {'role': 'assistant', 'content': 'Ancien échange volumineux. ' * 1000},
             {'role': 'user', 'content': 'Période précédente.'},
             {'role': 'assistant', 'content': 'Conclusion conditionnelle. Réserve : couverture partielle et hypothèse non confirmée.'}]
    messages = [*prior, {'role': 'user', 'content': 'Dernière demande exacte.'},
                *exchange(protocol, 'a' * 32), *exchange(protocol, 'e' * 32)]
    original = deepcopy(messages)
    anchor = build_anchor(prior, 'Dernière demande exacte.')
    projection = project_history(messages, anchor=anchor, counter=counter(), input_limit=3000,
        payload=lambda values, root: {'messages': values, 'instructions': anchor_text(root)})
    assert projection.removed_units >= 1 and messages == original
    assert projection.messages[-len(exchange(protocol, 'e' * 32)):] == exchange(protocol, 'e' * 32)
    history_units(projection.messages)  # No call/result/signature is orphaned.
    serialized = json.dumps(projection.anchor, ensure_ascii=False)
    assert 'couverture partielle et hypothèse non confirmée' in serialized
    assert projection.anchor['prior_conclusion']['authority'] == 'prior_assistant_statement'
    assert projection.anchor['user_objective'] == 'Objectif métier exact.'
    assert projection.anchor['latest_user_request'] == 'Dernière demande exacte.'
    assert projection.anchor['omitted_history']['units'] == projection.removed_units
    assert {ref['result_id'] for ref in projection.anchor['evidence_references']} == {'a' * 32, 'e' * 32}
    assert 'd' * 32 not in serialized  # A business identifier is not an evidence ref.


@pytest.mark.parametrize('protocol', ['responses', 'chat', 'anthropic'])
def test_open_or_orphaned_tool_exchange_fails_closed_before_request(protocol):
    pair = exchange(protocol, 'a' * 32)
    current = {'role': 'user', 'content': 'Demande.'}
    for values in ([current, *pair[:-1]], [current, pair[-1]]):
        with pytest.raises(ProviderAdmissionError) as caught:
            history_units(values)
        assert caught.value.code in ('context_tool_exchange_incomplete', 'context_tool_exchange_invalid')


def test_parallel_result_interleaving_never_splits_a_call_from_its_result():
    messages = [{'role': 'user', 'content': 'Demande.'},
        {'type': 'function_call', 'call_id': 'a', 'name': 'read', 'arguments': '{}'},
        {'type': 'function_call', 'call_id': 'b', 'name': 'read', 'arguments': '{}'},
        {'type': 'function_call_output', 'call_id': 'a', 'output': '{}'},
        {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'État intermédiaire.'}]},
        {'type': 'function_call_output', 'call_id': 'b', 'output': '{}'}]
    assert [(unit.start, unit.end) for unit in history_units(messages)] == [(0, 1), (1, 6)]


def test_anchor_or_latest_pair_over_budget_is_not_truncated_and_unknown_window_not_invented():
    prior = [{'role': 'user', 'content': 'Objectif.'},
             {'role': 'assistant', 'content': 'Constat. ' * 1000 + 'Réserve finale indispensable.'}]
    anchor = build_anchor(prior, 'Demande.')
    messages = [*prior, {'role': 'user', 'content': 'Demande.'}]
    with pytest.raises(ProviderAdmissionError) as caught:
        project_history(messages, anchor=anchor, counter=counter(), input_limit=100,
            payload=lambda values, root: {'messages': values, 'anchor': root})
    assert caught.value.code == 'context_budget_exceeded'
    projection = project_history(messages, anchor=anchor, counter=counter(), input_limit=None,
        payload=lambda values, root: {'messages': values, 'anchor': root})
    assert projection.removed_units == 0 and projection.messages == messages
    assert projection.anchor['prior_conclusion']['text'].endswith('Réserve finale indispensable.')


def test_native_context_settings_use_only_explicit_window_and_qualified_protocol():
    policy = {'output_reserve_tokens': 100, 'safety_margin_tokens': 10, 'tool_response_reserve_tokens': 100}
    profile = SimpleNamespace(version='codex-cli 0.167.0', model='fixture', model_descriptor={'context_tokens': 1000})
    settings, limit, source = codex_context_configuration(profile, {'context_policy': policy}, catalog_limit=900)
    assert settings == {'model_context_window': 1000, 'model_auto_compact_token_limit': 790,
                        'model_auto_compact_token_limit_scope': 'total'}
    assert limit == 790 and source == 'application_context_policy'
    unknown = SimpleNamespace(version='codex-cli 0.167.0', model='fixture')
    assert codex_context_configuration(unknown, {}) == ({}, None, None)
    old = SimpleNamespace(version='codex-cli 0.166.0', model='fixture', model_descriptor={'context_tokens': 1000})
    assert codex_context_configuration(old, {'context_policy': policy}, catalog_limit=900)[0] == {}


def test_evidence_ref_extraction_ignores_plain_messages_and_business_json_cells():
    assert evidence_references([{'role': 'user', 'content': json.dumps({'call_id': 'a' * 32})}]) == []
    assert evidence_references([{'role': 'tool', 'tool_call_id': 'fixture', 'content': json.dumps(
        {'structuredContent': {'ok': True, 'data': {'call_id': 'a' * 32, 'delivery': {'result_id': 'b' * 32}}}})}]) == []


@pytest.mark.parametrize('protocol',['responses','chat','anthropic'])
def test_historic_tool_outputs_are_revalidated_on_request_copy_and_ids_are_preserved(protocol):
    messages=[{'role':'user','content':'Question'},*exchange(protocol,'a'*32)]
    before=deepcopy(messages)
    calls=[]
    async def validator(value):
        calls.append(value)
        return {**value,'data':{'current_shared_metadata':True}}
    projected=asyncio.run(revalidate_history(messages,validator))
    assert len(calls)==1 and calls[0]['call_id']=='a'*32
    assert messages==before
    history_units(projected)
    assert 'current_shared_metadata' in json.dumps(projected)
    assert 'supplier_id' not in json.dumps(projected)


@pytest.mark.parametrize('protocol',['responses','chat','anthropic'])
def test_historic_tool_authority_failure_never_falls_back_to_old_private_payload(protocol):
    from harness.core import StoreError
    messages=[{'role':'user','content':'Question'},*exchange(protocol,'a'*32)]
    def denied(value):
        raise StoreError('permission_denied','Access revoked')
    with pytest.raises(StoreError):
        asyncio.run(revalidate_history(messages,denied))


def test_revalidation_preserves_contradictory_transport_error_as_error():
    envelope={'isError':True,'structuredContent':{'ok':True,'call_id':'a'*32},
              'content':[{'type':'text','text':'transport diagnostic'}]}
    messages=[{'role':'tool','tool_call_id':'one','content':json.dumps(envelope)}]
    def forbidden(value):
        pytest.fail('A contradictory transport error cannot become a business receipt')
    assert asyncio.run(revalidate_history(messages,forbidden))==messages


@pytest.mark.parametrize('protocol',['responses','chat','anthropic'])
def test_latest_intermediate_statement_keeps_its_entire_caveat_in_literal_anchor(protocol):
    messages=[{'role':'user','content':'Question actuelle.'},*exchange(protocol,'a'*32),
        {'role':'assistant','content':'Conclusion intermédiaire. Réserve terminale indispensable.'},
        *exchange(protocol,'b'*32)]
    projected=project_history(messages,anchor=build_anchor([],'Question actuelle.'),counter=counter(),input_limit=None,
        payload=lambda values,root:{'messages':values,'anchor':root})
    statements=projected.anchor['current_statements']
    assert any(item['text'].endswith('Réserve terminale indispensable.') for item in statements)
    assert all(item['authority']=='prior_assistant_statement' for item in statements)
