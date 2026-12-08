"""Exact verification targets, real local measurements and durable recovery."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import sqlite3

import pytest

from harness.knowledge import knowledge_scope
from harness.product.context_recovery import claim_recovery
from harness.product.methodology_review import MethodologyReview
from harness.product.verification_contract import VerificationContract, load_contract

from test_knowledge_authority import system  # noqa: F401
from test_reassessment_revisions import following, open_review, relation, seed


def setup_review(system):
    authority, store, data, origin = system
    definition = relation() | {'cardinality': 'unknown', 'source_grain': ['id'], 'target_grain': ['id']}
    item = authority.intercept(origin, 'legacy.km_add', {'definition': definition}, 'unknown')[1]
    job, binding = open_review(system, item)
    return item, job, binding, load_contract(authority, store, binding)


def test_typed_target_overrides_json_document_classification(system):
    _, store, _, _ = system
    item, job, binding, contract = setup_review(system)
    assert contract.snapshot['version_id'] == item['version_id']
    review = MethodologyReview(store, binding | {'_verification_contract': contract}, job['task']['text'])
    assert review.intent['empirical_required']
    assert review.intent['requested_claims'] == ['relation_effects']
    assert review.intent['requested_deliverables'] == []
    result = review.evaluate([], permissions=binding.get('permissions', ()), available_tools=['validate_join'])
    work = next(item for item in result['pending'] if item['kind'] == 'verification_target')
    assert work['blocking_business'] and work['actions'][0]['arguments']['definition'] == contract.snapshot['content']
    with store.read_db() as db:
        visible = db.execute("SELECT payload FROM events WHERE task_id=? AND type='user.message'", (job['task']['id'],)).fetchone()
    assert json.loads(visible['payload'])['text'] == 'Vérifie cette relation et sa cardinalité.'
    assert item['version_id'] in job['task']['text']


def test_regular_json_message_never_acquires_verification_authority(system):
    authority, store, _, binding = system
    assert load_contract(authority, store, binding) is None


def test_followup_in_private_review_keeps_original_target(system):
    authority, store, _, _ = system
    _, job, _, contract = setup_review(system)
    followup = following(system, job)
    assert load_contract(authority, store, followup).snapshot == contract.snapshot


def test_relaxing_expected_cardinality_cannot_hide_a_contradiction(system):
    _, _, _, contract = setup_review(system)
    snapshot = contract.snapshot
    snapshot['content']['cardinality'] = '1:1'
    contract = VerificationContract(json.dumps(snapshot))
    definition = deepcopy(snapshot['content'])
    definition['cardinality'] = 'unknown'
    from harness.relations.models import definition_revision
    report = {'definition': definition, 'relation_revision': definition_revision(definition),
        'status': 'valid', 'source_state': {'read_snapshot': 'measured'}, 'observed_cardinality': 'N:1',
        'measurements': {
            'source_matches': {'rows': 2, 'unmatched_rows': 0, 'single_match_rows': 2,
                'multi_match_rows': 0, 'joined_rows': 2, 'max_matches': 1},
            'target_matches': {'rows': 1, 'unmatched_rows': 0, 'single_match_rows': 0,
                'multi_match_rows': 1, 'joined_rows': 2, 'max_matches': 2}}}
    outcome = contract.assess([{'name': 'legacy.validate_join', 'result': {'ok': True, 'data': report}}])
    assert outcome['status'] == 'contradicted'


@pytest.mark.parametrize('rows', [[], [(1,), (2,)]])
def test_real_measurement_is_required_and_empty_population_is_not_success(system, rows):
    authority, _, data, _ = system
    _, job, binding, contract = setup_review(system)
    with sqlite3.connect(data.sources['business'].location) as db:
        db.executemany('INSERT INTO orders VALUES(?)', rows)
    ctx = authority.context('alice', 'space', job['session_id'], binding['task_id'], 'model')
    with knowledge_scope(ctx):
        report = data.relationships.validate(definition=contract.snapshot['content'])
    record = {'name': 'legacy.validate_join', 'call_id': 'real-local-check',
        'result': {'ok': True, 'data': report, 'evidence_ids': ['local-receipt']}}
    outcome = contract.assess([record])
    assert outcome['status'] == ('performed' if rows else 'partial')
    assert contract.assess([])['status'] == 'blocked'
    changed = deepcopy(record)
    changed['result']['data']['definition']['source_role'] = 'wrong-role'
    assert contract.assess([changed])['status'] == 'blocked'
    changed = deepcopy(record)
    changed['result']['ok'] = False
    assert contract.assess([changed])['status'] == 'blocked'


def test_completed_task_without_receipt_remains_unqualified(system):
    authority, store, _, _ = system
    item = seed(system)
    job, _ = open_review(system, item)
    store.task_state(job['task']['id'], 'completed')
    decorated = authority.decorate(item, authority.context('alice', 'space'))
    assert decorated['verification']['status'] == 'completed'
    assert decorated['verification']['outcome']['status'] == 'unqualified'


def test_context_recovery_is_consumed_once_across_concurrent_reviews(system):
    _, store, _, _ = system
    _, _, binding, _ = setup_review(system)
    candidate = {'refusal_id': 'a'*32, 'handler_executed': False, 'call_allocated': False,
        'observation_revision': 0, 'current_observation_revision': 1, 'result_limit': 4096,
        'tool_name': 'harness_capabilities', 'arguments': {}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: claim_recovery(store, binding, candidate), range(2)))
    assert results.count(True) == 1
    assert not claim_recovery(store, binding, candidate | {'refusal_id': 'b'*32})
