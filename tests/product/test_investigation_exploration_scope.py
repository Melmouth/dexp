"""Proactive preparation keeps all selected predicates and cannot widen itself."""
import asyncio
from types import SimpleNamespace

from harness.product.investigation_execution import InvestigationExecution


def item(key, action):
    return {'kind': 'relational_exploration', 'key': key, 'actions': [action]}


def action(name, **arguments):
    return {'name': name, 'arguments': arguments}


def success(number):
    return SimpleNamespace(ok=True, error=None, call_id=str(number), run_id='run')


def test_shared_comparison_preserves_two_selected_predicates_for_distinct_measurements():
    calls = []
    async def review():
        return {'decision': 'complete', 'pending': [], 'advisory': [item(predicate,
            action('km_list', source='orders', target='suppliers') if not calls else
            action('validate_join', definition={'predicate': predicate}))
            for predicate in ('by_organisation', 'by_company')]}
    async def execute(name, arguments, key):
        calls.append((name, arguments))
        return success(len(calls))
    coordinator = InvestigationExecution({'task_id': 'current'}, review=review, record=lambda _: None)
    asyncio.run(coordinator.prepare(execute))
    assert [name for name, _ in calls] == ['km_list', 'validate_join', 'validate_join']
    assert {arguments['definition']['predicate'] for name, arguments in calls if name == 'validate_join'} == {
        'by_organisation', 'by_company'}


def test_incomplete_answer_does_not_admit_a_new_proactive_predicate_during_preparation():
    calls = []
    async def review():
        pending = [{'kind': 'empirical', 'key': 'necessary',
            'actions': [action('profile_table', table_name='orders')]}] if not calls else []
        return {'decision': 'continue', 'pending': pending,
            'advisory': [item('original' if not calls else 'unrelated',
                action('validate_join', definition={'predicate': 'original' if not calls else 'unrelated'}))]}
    async def execute(name, arguments, key):
        calls.append((name, arguments))
        return success(len(calls))
    coordinator = InvestigationExecution({'task_id': 'current'}, review=review, record=lambda _: None)
    asyncio.run(coordinator.prepare(execute))
    assert [name for name, _ in calls] == ['profile_table']


def test_unrelated_candidate_receipts_cannot_extend_capitalization_after_measurement():
    calls = []
    async def review():
        return {'decision': 'complete', 'pending': [], 'advisory': [
            item('original', action('validate_join', definition={'predicate': 'original'}))] if not calls else [
            {'kind': 'relation_proposal', 'key': 'unrelated', 'actions': [{
                **action('km_add', assistance_id='old-unrelated'),
                '_source_reference': {'name': 'harness_read_result', 'arguments': {'result_id': 'other-call'}}}]}]}
    async def execute(name, arguments, key):
        calls.append(name)
        return success(len(calls))
    coordinator = InvestigationExecution({'task_id': 'current'}, review=review, record=lambda _: None)
    asyncio.run(coordinator.prepare(execute))
    assert calls == ['validate_join']


def test_selected_missing_grain_delays_composition_until_measured_without_requiring_capitalization():
    from copy import deepcopy

    from test_investigation_plan import controller, evaluate, world
    from test_methodology_review import record, validated
    from test_relational_opportunities import candidate

    question = 'How are encounters related to patients? Show the model in Mermaid.'
    missing = candidate('encounters', 'patients', grains=False)
    missing['completion_action'] = {'name': 'validate_join',
        'arguments': {'definition': deepcopy(missing['definition'])},
        'requires_arguments': ['definition.source_grain', 'definition.target_grain']}
    incidental = candidate('encounters', 'currencies', grains=False)
    source = world(question, [missing, incidental])
    reviewer = controller(question)
    initial = evaluate(reviewer, [source], preflight=True)
    assert initial['decision'] == 'continue'
    assert initial['investigation_plan']['answer_composition_allowed'] is False
    assert len(initial['pending']) == 1
    work = initial['pending'][0]
    assert work['kind'] == 'grain_completion' and work['key'] == missing['predicate_key']
    assert work['requires_arguments'] == ['definition.source_grain', 'definition.target_grain']
    assert work['definition_reference']['arguments']['result_id'] == source['call_id']
    assert work['completion_action_reference']['arguments']['path'].endswith('/relations/0/completion_action')
    comparison = record('km_list', args=deepcopy(missing['next_actions'][0]['arguments']),
        data={'items': []}, call='c' * 32)
    compared = evaluate(reviewer, [source, comparison], preflight=True)
    assert compared['decision'] == 'continue'
    completed = candidate('encounters', 'patients', grains=True)
    completed['status'] = 'validated'
    measured = validated(completed, eligible=True)
    measured['call_id'] = measured['result']['call_id'] = 'd' * 32
    measured['result']['data'].update(
        definition=deepcopy(completed['definition']),
        structural_validity={'status': 'valid'}, coverage={'status': 'complete'},
        aggregation_safety={'source_rows_multiplied': False},
        source_state={'read_snapshot': 'measured-snapshot'})
    replayed = deepcopy(measured)
    replayed['result']['replayed'] = True
    assert evaluate(controller(question), [source, comparison, replayed], preflight=True)['decision'] != 'complete'
    final = evaluate(reviewer, [source, comparison, measured], preflight=True)
    assert final['decision'] == 'complete'
    assert final['investigation_plan']['answer_composition_allowed'] is True
    assert final['pending'] == []
    assert any(item['kind'] == 'relation_proposal' for item in final['advisory'])
    assert all(item['kind'] != 'grain_completion' for item in final['advisory'])
    assert incidental['predicate_key'] not in str(final['pending']) + str(final['advisory'])


def test_historical_missing_grain_receipt_does_not_invent_an_absent_completion_reference():
    from test_investigation_plan import controller, evaluate, world
    from test_relational_opportunities import candidate

    question = 'How are encounters related to patients? Show the model.'
    missing = candidate('encounters', 'patients', grains=False)
    assert 'completion_action' not in missing
    state = evaluate(controller(question), [world(question, [missing])], preflight=True)
    assert state['decision'] == 'continue'
    assert state['pending'][0]['definition_reference'] is not None
    assert state['pending'][0]['completion_action_reference'] is None
