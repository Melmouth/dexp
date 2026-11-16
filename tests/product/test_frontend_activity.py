"""The business timeline uses actual runtime receipts and invocation identity."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading

from harness.core.contracts import Capability
from harness.core.registry import Registry
from harness.core.runtime import Runtime
from harness.product.config import Workspace
from harness.product.presentation_history import PresentationHistory
from harness.product.projection import RuntimeProjection, safe_details
from harness.product.native_events import project_mcp_result
from harness.product.store import ProductStore


def test_parallel_identical_names_have_independent_runtime_verdicts_and_timings(tmp_path):
    product = ProductStore(tmp_path / 'product')
    session = product.create_session('alice', Workspace('main'), 'codex', 'personal', 'Test')
    registry, barrier = Registry(), threading.Barrier(4)
    def handler(arguments, context):
        barrier.wait(timeout=5)
        if arguments['number'] == 2:
            raise ValueError('fixture failure')
        # This is ordinary business data, not the runtime execution verdict.
        return {'number': arguments['number'], 'ok': False}
    registry.register(Capability('legacy.execute_sql', 'Fixture', handler))
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3')
    runtime.subscribe('*', RuntimeProjection(product, runtime, {
        'session_id': session['id'], 'task_id': 'task-one', 'workspace_id': 'main'}))
    try:
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda number: runtime.call('legacy.execute_sql', {'number': number}), range(4)))
        assert [value.ok for value in results] == [True, True, False, True]
        events = product.events(session['id'])
        assert not any(value['type'] == 'projection.unavailable' for value in events)
        items = PresentationHistory(product).page(session['id'], 'alice')['items']
        activities = [value for value in items if value['kind'] == 'activity']
        assert len(activities) == 4 and len({value['id'] for value in activities}) == 4
        assert sum(value['status'] == 'failed' for value in activities) == 1
        assert all(value['origin'] == value['authority'] == 'runtime' for value in activities)
        assert all(value['label'] == 'Interroger les données' for value in activities)
        assert all(value['duration_ms'] >= 0 for value in activities)
        assert all(value['first_sequence'] < value['last_sequence'] for value in activities)
    finally:
        runtime.store.close()
        product.close()


def test_idempotent_replay_is_a_distinct_activity_and_never_repeats_effect(tmp_path):
    product = ProductStore(tmp_path / 'product')
    session = product.create_session('alice', Workspace('main'), 'codex', 'personal', 'Test')
    effects = []
    registry = Registry()
    registry.register(Capability('fixture.write', 'Fixture', lambda arguments, context: effects.append(1) or {'done': True},
                                 read_only=False, permission='write'))
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=('write',))
    runtime.subscribe('*', RuntimeProjection(product, runtime, {
        'session_id': session['id'], 'task_id': 'task-one', 'workspace_id': 'main'}))
    try:
        first = runtime.call('fixture.write', {}, idempotency_key='same')
        second = runtime.call('fixture.write', {}, idempotency_key='same')
        assert first.ok and second.ok and second.replayed and effects == [1]
        activities = [value for value in PresentationHistory(product).page(session['id'], 'alice')['items']
                      if value['kind'] == 'activity']
        assert len(activities) == 2 and len({value['id'] for value in activities}) == 2
        assert sum(value['replayed'] for value in activities) == 1
        assert all(value['status'] == 'completed' for value in activities)
    finally:
        runtime.store.close()
        product.close()


def test_timeline_detail_redacts_secrets_and_bounds_nested_or_large_content():
    result = safe_details({'arguments': {'password': 'hidden', 'dsn': 'hidden'},
                           'connection': 'postgresql://person:private@server/db',
                           'environment': {'TOKEN': 'hidden'}, 'traceback': 'private'})
    assert 'private' not in str(result) and 'hidden' not in str(result)
    assert 'environment' not in result and 'traceback' not in result
    assert safe_details({'text': 'a' * 40_000})['content_state'] == 'too_large'


def test_large_business_receipt_remains_complete_in_runtime_without_native_or_public_duplicate(tmp_path):
    product = ProductStore(tmp_path / 'product')
    session = product.create_session('alice', Workspace('main'), 'codex', 'personal', 'Test')
    registry = Registry()
    business = {'rows': [{'description': 'COMPLETE-BUSINESS-PROOF' * 6000}], 'amount': 120}
    registry.register(Capability('legacy.execute_sql', 'Fixture', lambda arguments, context: business))
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3')
    projection = RuntimeProjection(product, runtime, {'session_id': session['id'], 'task_id': 'task-one',
                                                     'workspace_id': 'main'})
    runtime.subscribe('*', projection)
    try:
        result = runtime.call('legacy.execute_sql', {})
        assert result.ok and result.data == business
        saved = projection._receipt(result.call_id)
        assert saved['result']['data'] == business
        assert 32_000 < len(json.dumps(saved['result']).encode()) < 1_000_000
        assert project_mcp_result('harness', 'execute_sql', {'structuredContent': saved['result']},
            canonical_runtime_events=True, transport_metadata_only=True, native_call_id='duplicate') == []
        events = product.events(session['id'])
        completed = [e for e in events if e['type'] == 'tool.completed']
        assert len(completed) == 1 and completed[0]['payload']['authority'] == 'runtime'
        assert completed[0]['payload']['details']['content_state'] == 'too_large'
        assert all(len(json.dumps(e['payload']).encode()) < 1_000_000 for e in events)
        assert 'COMPLETE-BUSINESS-PROOF' not in json.dumps(events)
    finally:
        runtime.store.close()
        product.close()


def test_restart_closes_unfinished_activity_and_late_receipt_does_not_hide_interruption(tmp_path):
    product = ProductStore(tmp_path / 'product')
    workspace = Workspace('main')
    session = product.create_session('alice', workspace, 'codex', 'personal', 'Test')
    task, _ = product.create_task(session, 'Lire', 'one', per_user=1, total=1)
    sid, tid = session['id'], task['id']
    product.event(sid, 'tool.started', {'activity_id': 'call-one', 'status': 'running'}, tid)
    product.event(sid, 'tool.started', {'activity_id': 'call-done', 'status': 'running'}, tid)
    product.event(sid, 'tool.completed', {'activity_id': 'call-done', 'status': 'completed'}, tid)
    product.close()
    product = ProductStore(tmp_path / 'product')
    try:
        product.recover()
        history = PresentationHistory(product)
        items = {value['id']: value for value in history.page(sid, 'alice')['items']}
        assert items['call-one']['status'] == 'interrupted'
        assert items['call-one']['task_status'] == 'interrupted'
        assert items['call-one']['last_sequence'] == items['call-one']['terminal_sequence']
        assert items['call-done']['status'] == 'completed'  # Its receipt preceded restart.
        product.event(sid, 'tool.completed', {'activity_id': 'call-one', 'status': 'completed',
                                            'details': {'effect_observed': True}}, tid)
        late = next(value for value in history.page(sid, 'alice')['items'] if value['id'] == 'call-one')
        assert late['status'] == 'interrupted' and late['late_result']
        assert late['observed_status'] == 'completed' and late['details'] == {'effect_observed': True}
        live = history.stream_events(sid, late['last_sequence'] - 1)[0]
        assert live['payload']['status'] == 'interrupted' and live['payload']['observed_status'] == 'completed'
    finally:
        product.close()


def test_completed_task_does_not_manufacture_missing_tool_success(tmp_path):
    product = ProductStore(tmp_path / 'product')
    session = product.create_session('alice', Workspace('main'), 'codex', 'personal', 'Test')
    task, _ = product.create_task(session, 'Lire', 'one', per_user=1, total=1)
    try:
        product.event(session['id'], 'tool.started', {'activity_id': 'call-one', 'status': 'running'}, task['id'])
        product.task_state(task['id'], 'completed')
        activity = next(value for value in PresentationHistory(product).page(session['id'], 'alice')['items']
                        if value['kind'] == 'activity')
        assert activity['status'] == 'incomplete' and activity['observed_status'] == 'running'
    finally:
        product.close()
