"""Local SQL and governance checks for expected versus observed cardinality."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from harness.knowledge import KnowledgeError, install_schema, knowledge_scope
from harness.knowledge.assistance import prepare
from harness.knowledge.context import VerificationTarget
from harness.knowledge.service import canonical
from harness.persistence.alembic.maintenance_0004 import install_catalog_schema

from test_knowledge_governance import STEWARD, USER, actor
from test_relations_integration import system as relation_system  # noqa: F401


@pytest.fixture
def fixture(relation_system):
    data, path, definition, _, _ = relation_system
    with data._connect() as db:
        install_schema(db)
        install_catalog_schema(db)
    service = data.knowledge
    ctx = actor(caller='model', sources={'client'}, permissions=USER | {'source.sample', 'conversation.execute'})
    steward = actor('steward', STEWARD, sources={'client'})
    service.set_workspace_policy(policy={'consult': ['*'], 'exploit': ['*']}, expected_revision=0,
        idempotency_key='cardinality-policy', context=steward)
    return SimpleNamespace(data=data, path=path, service=service, ctx=ctx,
        human=replace(ctx, caller='human'), steward=steward, definition={**definition, 'cardinality': 'unknown'})


def proposal(fixture, *, assisted=False, definition=None):
    definition = definition or fixture.definition
    if assisted:
        with knowledge_scope(fixture.ctx):
            report = fixture.data.relationships.validate(definition=definition)
        offer = prepare(fixture.service, report, call_id='initial-control', context=fixture.ctx)
        return fixture.service.propose_assisted(offer['assistance_id'], idempotency_key='initial', context=fixture.ctx)
    return fixture.service.propose(kind='relation', content=definition, scope={}, provenance={'ref': 'declared'},
        idempotency_key='initial', context=fixture.ctx)


def accept(fixture, item, key='accept'):
    return fixture.service.decide(item['id'], decision='accept', expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key=key, context=fixture.human)


def measured(fixture, item):
    with knowledge_scope(fixture.ctx):
        return fixture.data.relationships.validate(relation_id=item['id'], revision=item['revision'])


def verification(fixture, item):
    target = VerificationTarget(item['id'], item['version_id'], item['state_revision'], item['revision'],
        'relation', '', canonical(item['scope']), tuple(item['sources']),
        tuple(item['content'][key] for key in ('source_role', 'target_role')))
    return replace(fixture.ctx, session_id='verification', task_id='verification-task',
        verification_origin=(item['id'], item['version_id']), verification_target=target)


def completion_offer(fixture, item, *, definition=None, ctx=None):
    ctx = ctx or verification(fixture, item)
    definition = definition or {**item['content'], 'cardinality': 'N:1'}
    with knowledge_scope(ctx):
        report = fixture.data.relationships.validate(definition=definition)
    offer = prepare(fixture.service, report, call_id='completion-control', context=ctx)
    return offer, ctx


def test_absent_measurement_and_untrusted_model_evidence_are_not_observations(fixture):
    with knowledge_scope(fixture.ctx):
        report = fixture.data.relationships.validate(definition=fixture.definition)
    item = fixture.service.propose(kind='relation', content=fixture.definition, scope={},
        provenance={'ref': 'model-supplied', '_harness_assistance': 'forged'}, evidence=report,
        idempotency_key='forged', context=fixture.ctx)
    assert item['relation_cardinality'] == {
        'expected': 'unknown', 'status': 'unmeasured', 'observation': None, 'can_complete': False}
    assert '_harness_assistance' not in item['provenance']


def test_assistance_observation_is_persisted_exact_bounded_and_survives_offer_expiry(fixture, monkeypatch):
    item = proposal(fixture, assisted=True)
    qualification = item['relation_cardinality']
    observation = qualification['observation']
    assert qualification['status'] == 'observed' and qualification['expected'] == 'unknown'
    assert observation['cardinality'] == 'N:1'
    assert observation['version_id'] == item['version_id'] and observation['relation_revision'] == item['revision']
    assert observation['current_version'] and observation['freshness'] == 'not_assumed'
    assert observation['scope']['source_rows'] == 3 and observation['scope']['target_rows'] == 2
    assert observation['scope']['predicate']['temporal'] == item['content']['temporal']
    assert observation['scope']['predicate']['conditions'] == item['content']['conditions']
    assert 'read_snapshot' not in canonical(qualification) and 'execution_domain' not in canonical(qualification)
    with fixture.data._connect() as db:
        saved = db.execute('SELECT validation_json FROM knowledge_assistance').fetchone()
        assert json.loads(saved[0])['observed_cardinality'] == 'N:1'
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(seconds=901)
    monkeypatch.setattr('harness.knowledge.assistance.datetime', Later)
    assert fixture.service.get(item['id'], context=fixture.human)['relation_cardinality']['observation'] == observation


def test_server_validation_overrides_offer_and_reports_conflicting_constraints(fixture):
    item = accept(fixture, proposal(fixture, definition={**fixture.definition, 'cardinality': '1:1'}))
    report = measured(fixture, item)
    qualification = fixture.service.get(item['id'], context=fixture.human)['relation_cardinality']
    assert report['status'] == 'invalid' and qualification['status'] == 'contradictory'
    assert qualification['expected'] == '1:1' and qualification['observation']['cardinality'] == 'N:1'
    assert qualification['observation']['reference'] == 'validation:' + report['receipt']['id']


def test_historical_assistance_derives_cardinality_only_from_complete_counts(fixture):
    with knowledge_scope(fixture.ctx):
        report = fixture.data.relationships.validate(definition=fixture.definition)
    for key in ('observed_cardinality', 'expected_cardinality', 'scope', 'freshness'):
        report.pop(key, None)
    offer = prepare(fixture.service, report, call_id='historical-control', context=fixture.ctx)
    item = fixture.service.propose_assisted(offer['assistance_id'], idempotency_key='historical', context=fixture.ctx)
    assert item['relation_cardinality']['observation']['cardinality'] == 'N:1'
    assert item['relation_cardinality']['expected'] == 'unknown'


def test_idempotent_replay_projects_current_observation_not_the_old_receipt(fixture):
    initial = proposal(fixture)
    assert initial['relation_cardinality']['status'] == 'unmeasured'
    current = accept(fixture, initial)
    measured(fixture, current)
    replay = proposal(fixture)
    assert replay['replayed']
    assert replay['relation_cardinality']['status'] == 'observed'
    assert replay['relation_cardinality']['observation']['cardinality'] == 'N:1'


def test_idempotent_replay_removes_an_ancestor_measurement_after_access_revocation(fixture, monkeypatch):
    initial = accept(fixture, proposal(fixture))
    measured(fixture, initial)
    args = {'content': initial['content'], 'expected_revision': initial['state_revision'],
        'version_id': initial['version_id'], 'idempotency_key': 'revision-before-revocation', 'context': fixture.ctx}
    revised = fixture.service.revise(initial['id'], **args)
    assert revised['relation_cardinality']['status'] == 'previous_version'
    original = fixture.service._source_allowed
    # Model a source-authority change affecting only the earlier version's
    # dependencies, while retaining access to the new version itself.
    monkeypatch.setattr(fixture.service, '_source_allowed',
        lambda version, ctx: version['id'] != initial['version_id'] and original(version, ctx))
    replay = fixture.service.revise(initial['id'], **args)
    assert replay['replayed'] and replay['version_id'] == revised['version_id']
    assert replay['relation_cardinality']['status'] == 'unmeasured'
    assert replay['relation_cardinality']['observation'] is None


def test_narrower_observation_is_not_a_conflicting_business_rule(fixture):
    item = accept(fixture, proposal(fixture, definition={**fixture.definition, 'cardinality': 'N:M'}))
    measured(fixture, item)
    qualification = fixture.service.get(item['id'], context=fixture.human)['relation_cardinality']
    assert qualification['status'] == 'observed' and qualification['observation']['cardinality'] == 'N:1'


@pytest.mark.parametrize('change', ['empty', 'no_snapshot', 'missing_counter', 'inconsistent_totals', 'false_derived'])
def test_missing_or_inconsistent_counts_never_become_a_measurement(fixture, change):
    item = accept(fixture, proposal(fixture))
    with knowledge_scope(fixture.ctx):
        report = fixture.data.relationships.validate(definition=item['content'])
    if change == 'empty':
        for side in ('source_matches', 'target_matches'):
            report['measurements'][side] = {key: 0 for key in report['measurements'][side]}
    elif change == 'no_snapshot':
        report['source_state'].pop('read_snapshot')
    elif change == 'missing_counter':
        report['measurements']['source_matches'].pop('multi_match_rows')
    elif change == 'inconsistent_totals':
        report['measurements']['source_matches']['joined_rows'] += 1
    else:
        report['observed_cardinality'] = '1:1'
    with fixture.service._db(fixture.ctx, write=True) as db:
        fixture.service.record_validation(db, item['id'], item['revision'], report,
            source_state=report['source_state'], context=fixture.ctx)
    qualification = fixture.service.get(item['id'], context=fixture.human)['relation_cardinality']
    assert qualification['status'] == 'inconclusive' and qualification['observation']['cardinality'] == 'unknown'


def test_equal_definition_new_version_does_not_inherit_validation_as_current(fixture):
    first = accept(fixture, proposal(fixture))
    measured(fixture, first)
    revised = fixture.service.revise(first['id'], content=first['content'],
        expected_revision=first['state_revision'], version_id=first['version_id'],
        idempotency_key='equal-revision', context=fixture.ctx)
    qualification = revised['relation_cardinality']
    assert revised['revision'] == first['revision'] and revised['version_id'] != first['version_id']
    assert qualification['status'] == 'previous_version'
    assert qualification['observation']['version_id'] == first['version_id']
    assert not qualification['observation']['current_version']


def test_published_reader_cannot_observe_new_private_measurements_or_private_ancestors(fixture):
    first = accept(fixture, proposal(fixture, assisted=True))
    revised = fixture.service.revise(first['id'], content={**first['content'], 'cardinality': 'N:1'},
        expected_revision=first['state_revision'], version_id=first['version_id'],
        idempotency_key='publish-new-definition', context=fixture.ctx)
    second = accept(fixture, revised, 'accept-v2')
    published = fixture.service.certify(second['id'], expected_revision=second['state_revision'],
        version_id=second['version_id'], idempotency_key='certify-v2', context=fixture.steward)
    shared = replace(fixture.ctx, shared=True)
    assert fixture.service.get(published['id'], purpose='exploit', context=shared)['relation_cardinality']['status'] == 'unmeasured'
    stranger = replace(fixture.human, actor_id='bob')
    assert fixture.service.get(published['id'], context=stranger)['relation_cardinality']['status'] == 'unmeasured'
    private = fixture.service.revise(published['id'], content=published['content'],
        expected_revision=published['state_revision'], version_id=published['version_id'],
        idempotency_key='new-private-head', context=fixture.ctx)
    assert private['version_id'] != published['version_id']
    assert fixture.service.get(published['id'], context=stranger)['relation_cardinality']['status'] == 'unmeasured'


def test_completion_is_an_assisted_proposal_preserving_published_and_personal_heads(fixture):
    accepted = accept(fixture, proposal(fixture))
    published = fixture.service.certify(accepted['id'], expected_revision=accepted['state_revision'],
        version_id=accepted['version_id'], idempotency_key='certify-unknown', context=fixture.steward)
    assert fixture.service.get(published['id'], context=fixture.human)['relation_cardinality']['can_complete']
    offer, ctx = completion_offer(fixture, published)
    completed = fixture.service.propose_assisted(offer['assistance_id'], idempotency_key='complete', context=ctx)
    assert completed['content'] == {**published['content'], 'cardinality': 'N:1'}
    assert completed['status'] == 'proposed' and completed['acceptance_status'] == 'proposed'
    assert completed['certification_status'] == 'none'
    assert completed['heads']['personal'] == completed['heads']['certified'] == published['version_id']
    assert completed['relation_cardinality']['observation']['version_id'] == completed['version_id']
    assert fixture.service.propose_assisted(offer['assistance_id'], idempotency_key='another-model-key',
        context=ctx)['replayed']
    assert len(fixture.service.history(completed['id'], context=fixture.human)['items']) == 2
    assert fixture.service.get(published['id'], purpose='exploit', context=fixture.human)['content']['cardinality'] == 'unknown'


def test_completion_can_add_missing_grains_but_never_rewrite_existing_predicate(fixture):
    definition = {**fixture.definition, 'source_grain': [], 'target_grain': []}
    item = accept(fixture, proposal(fixture, definition=definition))
    completed_definition = {**item['content'], 'cardinality': 'N:1', 'source_grain': ['id'], 'target_grain': ['version_id']}
    offer, ctx = completion_offer(fixture, item, definition=completed_definition)
    completed = fixture.service.propose_assisted(offer['assistance_id'], idempotency_key='complete-grains', context=ctx)
    assert completed['content'] == completed_definition


@pytest.mark.parametrize('changed', ['predicate', 'grain', 'unmeasured'])
def test_accepted_completion_rejects_unmeasured_or_changed_definitions(fixture, changed):
    item = accept(fixture, proposal(fixture))
    ctx = verification(fixture, item)
    definition = {**deepcopy(item['content']), 'cardinality': 'N:1'}
    if changed == 'predicate':
        definition['temporal']['end_inclusive'] = True
    if changed == 'grain':
        definition['source_grain'] = ['id', 'org']
    if changed == 'unmeasured':
        operation = lambda: fixture.service.propose(kind='relation', content=definition, scope={},
            provenance={'ref': 'unmeasured'}, idempotency_key='unsupported', context=ctx)
    else:
        offer, ctx = completion_offer(fixture, item, definition=definition, ctx=ctx)
        operation = lambda: fixture.service.propose_assisted(offer['assistance_id'], idempotency_key='unsupported', context=ctx)
    with pytest.raises(KnowledgeError) as error:
        operation()
    assert error.value.code == 'knowledge_cardinality_completion_invalid'
    assert fixture.service.get(item['id'], context=fixture.human)['version_id'] == item['version_id']


def test_completion_requires_owner_permissions_and_exact_revision(fixture):
    item = accept(fixture, proposal(fixture))
    denied = replace(fixture.human, permissions=fixture.human.permissions - {'knowledge.propose'})
    assert not fixture.service.get(item['id'], context=denied)['capabilities']['can_verify']
    assert not fixture.service.get(item['id'], context=fixture.steward)['relation_cardinality']['can_complete']
    offer, ctx = completion_offer(fixture, item)
    fixture.service.change_policy(item['id'], policy={'consult': ['alice'], 'exploit': ['alice']},
        expected_revision=item['state_revision'], idempotency_key='concurrent-policy', context=fixture.steward)
    with pytest.raises(KnowledgeError) as error:
        fixture.service.propose_assisted(offer['assistance_id'], idempotency_key='stale-completion', context=ctx)
    assert error.value.code == 'knowledge_revision_conflict'
    assert len(fixture.service.history(item['id'], context=fixture.human)['items']) == 1


def test_pending_verification_does_not_advertise_completion_without_proposal_permission(fixture):
    item = proposal(fixture)
    denied = replace(fixture.human, permissions=fixture.human.permissions - {'knowledge.propose'})
    result = fixture.service.get(item['id'], context=denied)
    assert result['capabilities']['can_verify']
    assert not result['relation_cardinality']['can_complete']
