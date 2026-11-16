"""Explicit resumption can inspect private prior failures without replaying them."""
from copy import deepcopy

import pytest

from harness.product.config import Workspace
from harness.product.investigation_execution import InvestigationExecution, prior_capitalization
from harness.product.methodology_intent import classify_intent
from harness.product.store import ProductStore


REQUEST = 'Reprends les annotations et jointures dont le dépôt a échoué.'


@pytest.fixture
def history(tmp_path):
    store = ProductStore(tmp_path / 'state')
    session = store.create_session('alice', Workspace('main'), 'litellm', '', 'Knowledge')
    previous, _ = store.create_task(session, 'Une analyse', 'prior', per_user=3, total=3)
    store.task_state(previous['id'], 'completed')
    current, _ = store.create_task(session, REQUEST, 'current', per_user=3, total=3)
    binding = {'session_id': session['id'], 'task_id': current['id'], 'user_id': 'alice',
        'permissions': ['knowledge.propose'], 'methodology_intent': classify_intent(REQUEST)}
    def event(payload, *, review=False, audience='alice', task=None):
        return store.event(session['id'], 'internal.methodology.review' if review else 'internal.investigation.action',
            payload, task or previous['id'], audience=audience)
    try:
        yield store, binding, previous, event
    finally:
        store.close()


def failed(key='one'):
    return {'key': key, 'kind': 'annotation_proposal', 'name': 'doc_add', 'status': 'failed',
        'handler_executed': False, 'error_code': 'context_result_budget_exceeded',
        'arguments': {'content': 'PRIVATE BUSINESS DETAIL'}, 'call_id': None}


def test_prior_refusal_is_separate_from_current_work_and_never_carries_private_body(history):
    store, binding, previous, event = history
    event(failed())
    before = deepcopy(binding)
    value = prior_capitalization(store, binding, REQUEST)
    assert binding == before
    assert value['complete'] and value['automatic_retry'] is False
    assert value['items'][0]['status'] == 'admission_refused'
    assert value['items'][0]['task_id'] == previous['id']
    assert 'PRIVATE BUSINESS DETAIL' not in str(value)
    coordinator = InvestigationExecution({**binding, 'prior_capitalization': value},
        review=lambda: None, record=lambda _: None)
    assert coordinator.delivery()['prior_capitalization'] == value
    assert coordinator.delivery()['executed_count'] == 0 and coordinator.delivery()['required_count'] == 0
    from harness.context.results import _investigation_excerpt
    compact = _investigation_excerpt(coordinator.delivery(), '/methodology/investigation')
    assert compact['prior_capitalization']['items_in_window'] == 1
    assert compact['prior_capitalization']['complete'] is False
    assert compact['prior_capitalization']['section']['path'] == '/methodology/investigation/prior_capitalization'


@pytest.mark.parametrize('question,permissions', [
    ('Quel est le montant des factures ?', ['knowledge.propose']),
    ('Propose une annotation sur ce nouveau calcul.', ['knowledge.propose']),
    (REQUEST, []),
    ('Reprends les annotations mais aucun changement.', ['knowledge.propose']),
])
def test_unrelated_turn_or_missing_permission_does_not_read_history(question, permissions):
    class NoRead:
        def read_db(self):
            raise AssertionError('Unrequested history was read')
    binding = {'permissions': permissions, 'methodology_intent': classify_intent(question)}
    assert prior_capitalization(NoRead(), binding, question) is None


def test_latest_review_resolves_earlier_failed_delivery_and_keeps_later_interruption(history):
    store, binding, _, event = history
    event(failed())
    event({'capitalization': {'attempts': [{'key': 'one', 'kind': 'annotation_proposal',
        'status': 'completed', 'call_id': 'a' * 32}]}}, review=True)
    event({'key': 'two', 'kind': 'relation_proposal', 'name': 'km_add', 'status': 'started'})
    value = prior_capitalization(store, binding, REQUEST)
    assert [item['key'] for item in value['items']] == ['two']
    assert value['items'][0]['status'] == 'reconciliation_required'


def test_current_task_other_actor_and_different_audience_are_excluded(history):
    store, binding, previous, event = history
    event(failed('current'), task=binding['task_id'])
    event(failed('other-audience'), audience='bob')
    assert prior_capitalization(store, binding, REQUEST)['items'] == []
    event(failed('other-actor'))
    with store.db() as database:
        database.execute('UPDATE tasks SET user_id=? WHERE id=?', ('bob', previous['id']))
    assert prior_capitalization(store, binding, REQUEST)['items'] == []


def test_historical_window_reports_truncation_instead_of_false_exhaustiveness(history):
    store, binding, _, event = history
    for index in range(66):
        event(failed(str(index)))
    value = prior_capitalization(store, binding, REQUEST)
    assert value['complete'] is False
    assert value['scanned_events'] == value['event_limit'] == 64
    assert len(value['items']) == value['item_limit'] == 32
