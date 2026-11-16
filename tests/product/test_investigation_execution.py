"""Prepared work is finite, authorized by its tool gate, and never model code."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

from harness.product.investigation_execution import InvestigationExecution, prepared_actions


def verdict(actions=(), *, required=False):
    return {'decision': 'continue' if required else 'complete',
        'pending': [{'kind': 'relation_check', 'key': 'join', 'actions': list(actions)}] if required else [],
        'advisory': [] if required else [{'kind': 'relation_proposal', 'key': 'join', 'actions': list(actions)}]}


def action(name='validate_join', arguments=None):
    return {'name': name, 'arguments': arguments or {'definition': {'revision': 'complete'}}}


def test_prepared_executor_refuses_code_missing_grain_and_unprepared_writes():
    values = [action('execute_sql', {'sql': 'SELECT arbitrary()'}),
        action('file_write', {'path': 'x'}), action('km_add', {'content': 'unsupported'}),
        {**action(), 'requires_arguments': ['source_grain']},
        action('km_add', {'assistance_id': 'server-prepared'})]
    selected = list(prepared_actions(verdict(values)))
    assert [item['name'] for item in selected] == ['km_add']
    assert selected[0]['arguments'] == {'assistance_id': 'server-prepared'}


def test_prepared_measurement_then_proposal_does_not_require_a_model_continuation():
    calls, events = [], []
    states = [verdict([action()], required=True),
        verdict([action('km_add', {'assistance_id': 'measured-relation'})]), verdict()]
    binding = {'task_id': 'task'}
    async def review():
        return deepcopy(states[len(calls)])
    async def execute(name, arguments, key):
        calls.append((name, arguments, key))
        return SimpleNamespace(ok=True, error=None, call_id=str(len(calls)), run_id='run')
    coordinator = InvestigationExecution(binding, review=review, record=events.append)
    result = asyncio.run(coordinator.prepare(execute))
    assert result['decision'] == 'complete'
    assert binding['answer_publication_ready'] is True
    assert [name for name, _, _ in calls] == ['validate_join', 'km_add']
    assert [event['status'] for event in events if event['status'] != 'scope_frozen'] == ['started', 'completed', 'started', 'completed']


def test_same_failed_action_never_causes_a_loop_or_becomes_success():
    calls, events = [], []
    async def review():
        return verdict([action()], required=True)
    async def execute(name, arguments, key):
        calls.append(key)
        return SimpleNamespace(ok=False, error=SimpleNamespace(code='source_unavailable'), call_id='call', run_id='run')
    binding = {'task_id': 'task'}
    coordinator = InvestigationExecution(binding, review=review, record=events.append)
    async def scenario():
        await coordinator.prepare(execute)
        await coordinator.prepare(execute)
    asyncio.run(scenario())
    assert len(calls) == 1
    assert events[-1]['status'] == 'failed'
    assert events[-1]['error_code'] == 'source_unavailable'
    assert binding['answer_publication_ready'] is False


def test_restart_does_not_replay_uncertain_operations():
    events = []
    async def review():
        return verdict([action('km_add', {'assistance_id': 'ready'})])
    async def interrupted(name, arguments, key):
        raise asyncio.CancelledError()
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append)
    async def first():
        try:
            await coordinator.prepare(interrupted)
        except asyncio.CancelledError:
            pass
    asyncio.run(first())
    assert any(event['status'] == 'started' for event in events)
    resumed = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append, history=events)
    async def never(*args):
        raise AssertionError('Uncertain operation was replayed')
    assert asyncio.run(resumed.prepare(never))['decision'] == 'complete'


def test_parallel_deliveries_share_one_prepared_execution():
    events, calls = [], []
    async def review():
        return verdict([action()], required=True)
    async def execute(name, arguments, key):
        await asyncio.sleep(0)
        calls.append(key)
        return SimpleNamespace(ok=True, error=None, call_id='call', run_id='run')
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append)
    async def scenario():
        await asyncio.gather(coordinator.prepare(execute), coordinator.prepare(execute))
    asyncio.run(scenario())
    assert len(calls) == 1


def test_supported_answer_never_executes_optional_source_checks():
    calls=[]
    async def review():return verdict([action(),action('km_add',{'assistance_id':'already-measured'})])
    async def execute(name,arguments,key):
        calls.append(name)
        return SimpleNamespace(ok=True,error=None,call_id='saved',run_id='run')
    binding={'task_id':'task'}
    coordinator=InvestigationExecution(binding,review=review,record=lambda _:None)
    asyncio.run(coordinator.prepare(execute))
    assert calls==['km_add'] and binding['answer_publication_ready']


def test_local_comparison_cannot_grow_an_optional_cascade_after_readiness():
    calls=[]
    async def review():
        return verdict([action('doc_lookup',{'table_name':'original' if not calls else 'new-discovery'})])
    async def execute(name,arguments,key):
        calls.append(arguments)
        return SimpleNamespace(ok=True,error=None,call_id='compared',run_id='run')
    binding={'task_id':'task'}
    coordinator=InvestigationExecution(binding,review=review,record=lambda _:None)
    asyncio.run(coordinator.prepare(execute))
    assert calls==[{'table_name':'original'}] and binding['answer_publication_ready']


def test_frozen_local_opportunity_can_be_deposited_once_after_deduplication():
    calls, events = [], []
    async def review():
        return verdict([action('km_list', {'table_name': 'supplier'})] if not calls
            else [action('data_relate', {'assistance_id': 'renewed-' + str(len(calls))})])
    async def execute(name, arguments, key):
        calls.append(name)
        return SimpleNamespace(ok=True, error=None, call_id='call', run_id='run')
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append)
    asyncio.run(coordinator.prepare(execute))
    asyncio.run(coordinator.prepare(execute))
    assert calls == ['km_list', 'data_relate']
    assert sum(row['status'] == 'scope_frozen' for row in events) == 1


def test_frozen_opportunities_survive_preflights_and_restart():
    calls, events = [], []
    state = {'key': 'original'}
    async def review():
        result = verdict([action('km_add', {'assistance_id': state['key']})])
        result['advisory'][0]['key'] = state['key']
        return result
    async def execute(name, arguments, key):
        calls.append(arguments)
        return SimpleNamespace(ok=True, error=None, call_id='call', run_id='run')
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append)
    asyncio.run(coordinator.prepare(execute))
    state['key'] = 'unrelated-fact'
    asyncio.run(coordinator.prepare(execute))
    restarted = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append, history=events)
    asyncio.run(restarted.prepare(execute))
    assert calls == [{'assistance_id': 'original'}]


def test_failed_proposal_with_rotating_token_is_not_replayed_after_restart():
    calls, events = [], []
    async def review():
        result = verdict([action('km_add', {'assistance_id': 'token-' + str(len(calls))})], required=True)
        result['pending'][0]['kind'] = 'relation_proposal'
        return result
    async def execute(name, arguments, key):
        assert not calls, 'A renewed assistance token replayed the same business operation'
        calls.append(arguments)
        return SimpleNamespace(ok=False, error=SimpleNamespace(code='unavailable'), call_id='call', run_id='run')
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append)
    assert asyncio.run(coordinator.prepare(execute))['decision'] == 'continue'
    restarted = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append, history=events)
    assert asyncio.run(restarted.prepare(execute))['decision'] == 'continue'
    assert len(calls) == 1


def test_new_required_work_takes_priority_over_frozen_optional_scope():
    calls, events = [], []
    state = {'required': False}
    async def review():
        return verdict([action('check_nulls', {'db': 'main', 'table_name': 'invoices'})], required=True) if state['required'] else verdict()
    async def execute(name, arguments, key):
        calls.append(name)
        state['required'] = False
        return SimpleNamespace(ok=True, error=None, call_id='call', run_id='run')
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append)
    asyncio.run(coordinator.prepare(execute))
    state['required'] = True
    asyncio.run(coordinator.prepare(execute))
    assert calls == ['check_nulls']


def test_early_metadata_does_not_suppress_later_relevant_discoveries():
    calls, events = [], []
    state = {'discovered': False}
    async def review():
        return verdict([action('km_add', {'assistance_id': 'verified-later'})]) if state['discovered'] else verdict()
    async def execute(name, arguments, key):
        calls.append(name)
        return SimpleNamespace(ok=True, error=None, call_id='call', run_id='run')
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append)
    async def scenario():
        await coordinator.prepare(execute, seal=False)
        state['discovered'] = True
        await coordinator.prepare(execute, seal=False)
        await coordinator.seal_scope()
    asyncio.run(scenario())
    assert calls == ['km_add']
    assert events[-1]['status'] == 'scope_frozen'


def test_refused_deposit_retains_admission_facts_for_the_current_and_resumed_review():
    events = []
    binding = {'task_id': 'task'}
    async def review():
        return verdict([action('km_add', {'assistance_id': 'measured'})])
    async def execute(*_):
        return SimpleNamespace(ok=False, call_id='', run_id='',
            error=SimpleNamespace(code='context_result_budget_exceeded', details={'handler_executed': False}),
            delivery={'mode': 'admission_refused', 'handler_executed': False})
    coordinator = InvestigationExecution(binding, review=review, record=events.append)
    asyncio.run(coordinator.prepare(execute))
    assert len(binding['investigation_attempts']) == 1
    assert binding['investigation_attempts'][0]['handler_executed'] is False
    assert binding['investigation_attempts'][0]['status'] == 'failed'
    resumed = {'task_id': 'task'}
    InvestigationExecution(resumed, review=review, record=events.append, history=events)
    assert resumed['investigation_attempts'] == binding['investigation_attempts']


def test_annotation_execution_requires_a_closed_offer_and_exact_server_support():
    ref = {'name': 'harness_read_result', 'arguments': {
        'result_id': 'a' * 32, 'view_sha256': 'b' * 64, 'path': '/methodology/review/annotation_review/candidates/0'}}
    proposal = {'name': 'doc_add', 'arguments': {'content': 'A measured durable finding.',
        'evidence': {'call_id': 'a' * 32}}, '_source_reference': deepcopy(ref)}
    state = {'pending': [], 'advisory': [{'kind': 'annotation_proposal', 'key': 'fact-1',
        'fact_id': 'fact-1', 'candidate_reference': ref, 'actions': [proposal]}]}
    assert len(list(prepared_actions(state))) == 1
    forged = deepcopy(state)
    forged['advisory'][0]['candidate_reference']['arguments']['result_id'] = 'c' * 32
    assert not list(prepared_actions(forged))
    del state['advisory'][0]['actions'][0]['_source_reference']
    assert not list(prepared_actions(state))


def test_shared_comparison_freezes_all_original_findings_without_duplicate_reads():
    calls = []
    async def review():
        return {'decision': 'complete', 'pending': [], 'advisory': [
            {'kind': 'relation_proposal', 'key': key, 'actions': [
                action('km_list', {'table_name': 'same-table'}) if not calls else
                action('km_add', {'assistance_id': key})]}
            for key in ('first-fact', 'second-fact')]}
    async def execute(name, arguments, key):
        calls.append((name, arguments))
        return SimpleNamespace(ok=True, error=None, call_id=str(len(calls)), run_id='run')
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=lambda _: None)
    asyncio.run(coordinator.prepare(execute))
    assert [name for name, _ in calls] == ['km_list', 'km_add', 'km_add']
    assert len(coordinator.ready_scope['opportunities']) == 2


def test_selected_proactive_relation_is_measured_and_capitalized_before_composition():
    calls, events = [], []
    reference = {'name': 'harness_read_result', 'arguments': {'result_id': 'measured'}}
    async def review():
        if len(calls) < 2:
            steps = [action('km_list', {'source': 'a', 'target': 'b'})] if not calls else [action()]
            return {'decision': 'complete', 'pending': [], 'advisory': [
                {'kind': 'relational_exploration', 'key': 'selected-predicate', 'actions': steps}]}
        return {'decision': 'complete', 'pending': [], 'advisory': [
            {'kind': 'relation_proposal', 'key': 'selected-predicate', 'actions': [
                {**action('km_add', {'assistance_id': 'measured'}), '_source_reference': reference}]},
            {'kind': 'relational_exploration', 'key': 'unrelated-new-branch', 'actions': [
                action('validate_join', {'definition': {'revision': 'unrelated'}})]},
            {'kind': 'relation_proposal', 'key': 'unrelated-note', 'actions': [
                action('km_add', {'assistance_id': 'unrelated'})]}]}
    async def execute(name, arguments, key):
        calls.append((name, arguments))
        return SimpleNamespace(ok=True, error=None, call_id='measured' if name == 'validate_join' else name, run_id='run')
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=events.append)
    asyncio.run(coordinator.prepare(execute))
    asyncio.run(coordinator.prepare(execute))
    assert [name for name, _ in calls] == ['km_list', 'validate_join', 'km_add']
    assert sum(row['status'] == 'scope_frozen' for row in events) == 1


def test_proactive_source_failure_does_not_retry_or_prevent_supported_answer():
    calls = []
    async def review():
        return {'decision': 'complete', 'pending': [], 'advisory': [
            {'kind': 'relational_exploration', 'key': 'selected', 'actions': [action()]}]}
    async def execute(name, arguments, key):
        calls.append(name)
        return SimpleNamespace(ok=False, error=SimpleNamespace(code='source_unavailable'), call_id='failed', run_id='run')
    binding = {'task_id': 'task'}
    coordinator = InvestigationExecution(binding, review=review, record=lambda _: None)
    asyncio.run(coordinator.prepare(execute))
    asyncio.run(coordinator.prepare(execute))
    assert calls == ['validate_join']
    assert binding['answer_publication_ready'] is True
    assert coordinator.receipts[0]['error_code'] == 'source_unavailable'


def test_no_optional_measurement_can_start_after_composition_is_sealed():
    state = {'advisory': []}
    async def review():
        return {'decision': 'complete', 'pending': [], **state}
    async def never(*args):
        raise AssertionError('Optional source check started after composition')
    coordinator = InvestigationExecution({'task_id': 'task'}, review=review, record=lambda _: None)
    async def scenario():
        await coordinator.prepare(never, seal=False)
        await coordinator.seal_scope()
        state['advisory'] = [{'kind': 'relational_exploration', 'key': 'late', 'actions': [action()]}]
        await coordinator.prepare(never)
    asyncio.run(scenario())
