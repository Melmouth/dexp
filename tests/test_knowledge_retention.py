"""A retained neighbour is a technical decision, never new knowledge or evidence."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from harness.compat.semantics import for_name
from harness.knowledge import KnowledgeError, install_schema, knowledge_scope
from harness.knowledge.assistance import prepare
from harness.knowledge.context import VerificationTarget
from harness.persistence.alembic.maintenance_0004 import install_catalog_schema
from harness.product.analytical_contract import result_observation

from test_knowledge_governance import STEWARD, USER, actor
from test_knowledge_relation_comparison import old_index
from test_relations_integration import system as relation_system  # noqa: F401


@pytest.fixture(params=[False, True], ids=['legacy-comparison-index', 'current-comparison-index'])
def retention(relation_system, request):
    data, _, definition, _, _ = relation_system
    with data._connect() as db:
        install_schema(db)
        install_catalog_schema(db)
    service = data.knowledge
    context = actor(caller='model', sources={'client'}, permissions=USER | {'source.sample'})
    service.set_workspace_policy(policy={'consult': ['*'], 'exploit': ['*']}, expected_revision=0,
        idempotency_key='retention-policy', context=actor('steward', STEWARD, sources={'client'}))
    existing = deepcopy(definition)
    existing.update(source_role='order', target_role='supplier', name='Existing private relation',
        description='Earlier labels remain a private hypothesis.',
        provenance={'method': 'declared', 'ref': 'existing-source-observation'})
    item = service.propose(kind='relation', content=existing, scope={}, provenance={'ref': 'prior'},
        idempotency_key='existing-proposal', context=context)
    if not request.param:assert old_index(service, item)
    with knowledge_scope(context):report = data.relationships.validate(definition=definition)
    assert report['structural_validity']['status'] == 'valid'
    offer = prepare(service, report, call_id='current-observed-validation', context=context)
    selection = {'id': item['id'], 'version_id': item['version_id'],
        'reason': 'The existing private hypothesis already represents this complete predicate.'}
    return SimpleNamespace(data=data, service=service, context=context, report=report,
        offer=offer, item=item, selection=selection)


def snapshot(fixture, *, receipts=False):
    with fixture.data._connect() as db:
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' "
            "AND name LIKE 'knowledge_%' ORDER BY name")]
        return {table: [tuple(row) for row in db.execute('SELECT * FROM '+table+' ORDER BY 1')]
            for table in tables if receipts or table != 'knowledge_receipts'}


def retain(fixture, *, context=None, selection=None, key='retain-one'):
    return fixture.service.retain_existing(fixture.offer['assistance_id'],
        fixture.selection if selection is None else selection, idempotency_key=key,
        context=fixture.context if context is None else context)


def test_real_measured_role_variant_records_only_a_technical_receipt(retention):
    before = snapshot(retention);raw = deepcopy(retention.report)
    decision = retain(retention)
    assert decision['kind'] == 'capitalization_decision' and decision['outcome'] == 'retained_existing'
    assert decision['retained'] == {'id': retention.item['id'], 'version_id': retention.item['version_id'],
        'status': 'proposed'}
    assert decision['validation_call_id'] == 'current-observed-validation'
    assert decision['definition_revision'] == retention.report['relation_revision']
    assert decision['definition'] == retention.report['definition']
    assert decision['retained_definition'] == retention.item['content']
    assert {item['field'] for item in decision['differences']} == {'source_role', 'target_role'}
    assert all(decision[key] is False for key in ['created', 'new_version', 'equivalence_established',
        'business_acceptance', 'exploitable'])
    assert decision['human_decisions_unchanged'] is True
    assert snapshot(retention) == before and retention.report == raw
    assert retention.service.list(purpose='exploit', context=retention.context)['total'] == 0
    with retention.data._connect() as db:
        assert db.execute("SELECT count(*) FROM knowledge_receipts WHERE operation='retain_existing'").fetchone()[0] == 1
    assert result_observation(for_name('km_add'), decision)['measured'] is False


def test_replay_and_current_check_are_read_only_and_keep_the_same_decision(retention):
    first = retain(retention);before = snapshot(retention, receipts=True)
    again = retain(retention)
    assert again == {**first, 'replayed': True}
    assert retention.service.check_retention(first['decision_id'], context=retention.context) == first
    assert snapshot(retention, receipts=True) == before
    with pytest.raises(KnowledgeError) as error:
        retain(retention, selection={**retention.selection, 'reason': 'A different decision.'})
    assert error.value.code == 'idempotency_conflict'
    assert snapshot(retention, receipts=True) == before


def test_retaining_does_not_refresh_an_old_identity_index(retention):
    with retention.data._connect() as db:
        db.execute('UPDATE knowledge_identity_index SET identity_version=1 WHERE object_id=?',
            (retention.item['id'],))
    before = snapshot(retention)
    retain(retention)
    assert snapshot(retention) == before


@pytest.mark.parametrize('change', [
    {'source_grain': ['supplier_id']}, {'target_grain': ['supplier_id']}, {'cardinality': '1:1'},
    {'keys': [{'source': 'org', 'target': 'org'}]},
    {'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
        'right': {'type': 'boolean', 'value': True}}},
    {'temporal': {'at': {'side': 'source', 'column': 'ordered_at'},
        'start': {'side': 'target', 'column': 'valid_from'},
        'end': {'side': 'target', 'column': 'valid_to'}, 'end_inclusive': True}},
])
def test_full_canonical_differences_cannot_be_discarded_as_role_labels(retention, change):
    candidate = {**deepcopy(retention.report['definition']), **change}
    comparison = retention.service.proposal_candidates(kind='relation', content=candidate,
        scope={}, context=retention.context)
    refs = [{'id': item['id'], 'version_id': item['version_id']}
        for item in comparison['exact'] + comparison['similar']]
    different = retention.service.propose(kind='relation', content=candidate, scope={},
        provenance={'ref': 'different-hypothesis'}, idempotency_key='different-proposal',
        novelty_reason='This fixture preserves a materially different predicate.', compared_versions=refs,
        context=retention.context)
    assert different.get('outcome') != 'comparison_required'
    selection = {**retention.selection, 'id': different['id'], 'version_id': different['version_id']}
    before = snapshot(retention, receipts=True)
    with pytest.raises(KnowledgeError) as error:retain(retention, selection=selection)
    assert error.value.code == 'knowledge_retention_definition_mismatch'
    assert snapshot(retention, receipts=True) == before


@pytest.mark.parametrize('change', ['actor', 'tenant', 'workspace', 'session', 'task', 'sources',
    'permission', 'human', 'operator', 'empty_session', 'empty_task'])
def test_write_and_readback_require_current_actor_scope_origin_and_permission(retention, change):
    first = retain(retention);ctx = retention.context
    changes = {'actor': {'actor_id': 'bob'}, 'tenant': {'tenant_id': 'other'},
        'workspace': {'workspace_id': 'other'}, 'session': {'session_id': 'another-conversation'},
        'task': {'task_id': 'another-task'}, 'sources': {'sources': frozenset()},
        'permission': {'permissions': ctx.permissions - {'knowledge.propose'}},
        'human': {'caller': 'human'}, 'operator': {'caller': 'operator'},
        'empty_session': {'session_id': ''}, 'empty_task': {'task_id': ''}}
    current = replace(ctx, **changes[change]);before = snapshot(retention, receipts=True)
    for operation in [lambda: retain(retention, context=current),
                      lambda: retention.service.check_retention(first['decision_id'], context=current)]:
        with pytest.raises(KnowledgeError):operation()
    assert snapshot(retention, receipts=True) == before


@pytest.mark.parametrize('expired_after_commit', [False, True])
def test_expiry_blocks_new_decisions_replay_and_current_readback(retention, monkeypatch, expired_after_commit):
    decision = retain(retention) if expired_after_commit else None
    before = snapshot(retention, receipts=True)
    class ExpiredDateTime(datetime):
        @classmethod
        def now(cls, tz=None):return datetime.now(tz) + timedelta(seconds=901)
    monkeypatch.setattr('harness.knowledge.assistance.datetime', ExpiredDateTime)
    with pytest.raises(KnowledgeError) as error:retain(retention)
    assert error.value.code == 'knowledge_assistance_expired'
    if decision:
        with pytest.raises(KnowledgeError) as error:
            retention.service.check_retention(decision['decision_id'], context=retention.context)
        assert error.value.code == 'knowledge_assistance_expired'
    assert snapshot(retention, receipts=True) == before


@pytest.mark.parametrize('change', ['schema', 'execution_domain', 'normalization'])
def test_changed_source_contract_invalidates_the_same_retention_receipt(retention, change):
    decision = retain(retention)
    if change == 'schema':
        with retention.data._connect() as db:
            row = db.execute('SELECT columns_json FROM resources WHERE id=?',
                (retention.report['definition']['source'],)).fetchone()
            db.execute('UPDATE resources SET columns_json=? WHERE id=?',
                (row[0].replace('INTEGER', 'BIGINT'), retention.report['definition']['source']))
    elif change == 'execution_domain':retention.service.execution_domain_resolver = lambda _: 'changed-domain'
    else:retention.service.temporal_normalization_resolver = lambda _: 'Europe/Paris'
    before = snapshot(retention, receipts=True)
    for operation in [lambda: retain(retention),
        lambda: retention.service.check_retention(decision['decision_id'], context=retention.context)]:
        with pytest.raises(KnowledgeError):operation()
    assert snapshot(retention, receipts=True) == before


@pytest.mark.parametrize('transition', ['revise', 'refuse', 'archive'])
def test_a_stale_or_inactive_candidate_is_never_retained_again(retention, transition):
    decision = retain(retention);item = retention.item
    if transition == 'revise':
        changed = {**item['content'], 'cardinality': '1:1'}
        retention.service.revise(item['id'], content=changed, expected_revision=item['state_revision'],
            version_id=item['version_id'], idempotency_key='new-head', context=retention.context)
    else:
        permissions = USER | {'knowledge.archive'}
        retention.service.decide(item['id'], decision=transition, expected_revision=item['state_revision'],
            version_id=item['version_id'], idempotency_key='retire-neighbour',
            reason='This previous hypothesis is no longer the current candidate.',
            context=replace(retention.context, caller='human', permissions=permissions))
    before = snapshot(retention, receipts=True)
    for operation in [lambda: retain(retention),
        lambda: retention.service.check_retention(decision['decision_id'], context=retention.context)]:
        with pytest.raises(KnowledgeError) as error:operation()
        assert error.value.code == 'knowledge_retention_candidate_changed'
    assert snapshot(retention, receipts=True) == before


def test_authority_change_at_commit_rolls_back_the_technical_receipt(retention):
    calls = []
    def revalidate(ctx):
        calls.append(ctx)
        return ctx if len(calls) == 1 else replace(ctx, permissions=ctx.permissions - {'knowledge.propose'})
    retention.service.revalidate = revalidate;before = snapshot(retention, receipts=True)
    with pytest.raises(KnowledgeError) as error:retain(retention)
    assert error.value.code == 'knowledge_authority_changed' and len(calls) >= 2
    assert snapshot(retention, receipts=True) == before


@pytest.mark.parametrize('status', ['personal', 'certified'])
def test_retaining_an_already_accepted_head_does_not_grant_any_new_usage(retention, status):
    item = retention.service.decide(retention.item['id'], decision='accept',
        expected_revision=retention.item['state_revision'], version_id=retention.item['version_id'],
        idempotency_key='accept-existing', context=replace(retention.context, caller='human'))
    if status == 'certified':
        item = retention.service.certify(item['id'], expected_revision=item['state_revision'],
            version_id=item['version_id'], idempotency_key='certify-existing',
            context=actor('steward', STEWARD, sources={'client'}))
    before = snapshot(retention)
    decision = retain(retention)
    assert decision['retained']['status'] == status
    assert decision['exploitable'] is False and decision['business_acceptance'] is False
    assert snapshot(retention) == before


def test_verification_context_is_not_a_main_task_capitalization_decision(retention):
    decision = retain(retention);item = retention.item
    target = VerificationTarget(item['id'], item['version_id'], item['state_revision'], 'a' * 64,
        'relation', '', json.dumps(item['scope']), ('client',), ('order', 'supplier'))
    current = replace(retention.context, verification_origin=(item['id'], item['version_id']),
        verification_target=target)
    before = snapshot(retention, receipts=True)
    for operation in [lambda: retain(retention, context=current),
        lambda: retention.service.check_retention(decision['decision_id'], context=current)]:
        with pytest.raises(KnowledgeError):operation()
    assert snapshot(retention, receipts=True) == before


@pytest.mark.parametrize('selection', [None, {}, {'id': 'x', 'version_id': 'v', 'reason': ''},
    {'id': 'x', 'version_id': 'v', 'reason': ' '}, {'id': 'x', 'version_id': 'v', 'reason': 'x' * 801},
    {'id': 'x', 'version_id': 'v', 'reason': 'Why', 'accept': True}])
def test_missing_or_ambiguous_selection_never_creates_a_decision(retention, selection):
    before = snapshot(retention, receipts=True)
    with pytest.raises(KnowledgeError):
        retention.service.retain_existing(retention.offer['assistance_id'], selection,
            idempotency_key='bad-selection', context=retention.context)
    assert snapshot(retention, receipts=True) == before
