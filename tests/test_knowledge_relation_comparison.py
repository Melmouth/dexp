"""Physical neighbours require comparison without changing semantic identity."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import sqlite3

import pytest

from harness.knowledge import KnowledgeError, KnowledgeService, install_schema
from harness.knowledge.identity import IDENTITY_VERSION, identity_hash, scope_hash
from harness.persistence.alembic.maintenance_0004 import install_catalog_schema
from test_knowledge_governance import STEWARD, actor


@pytest.fixture(params=[False, True], ids=['unindexed-domain', 'maintained-index'])
def service(tmp_path, request):
    @contextmanager
    def connect():
        with sqlite3.connect(tmp_path/'knowledge.sqlite3') as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            yield db
    with connect() as db:
        install_schema(db)
        if request.param:
            install_catalog_schema(db)
    value = KnowledgeService(connect)
    value.set_workspace_policy(policy={'consult': ['*'], 'exploit': ['*']}, expected_revision=0,
        idempotency_key='policy', context=actor('steward', STEWARD))
    return value


def relation(**changes):
    return {'schema_version': 1, 'name': 'Event references an entity',
        'source': 'data://business/main/events', 'target': 'data://business/main/entities',
        'source_role': 'event', 'target_role': 'entity', 'source_grain': ['event_id'],
        'target_grain': ['entity_id'], 'keys': [{'source': 'entity_id', 'target': 'entity_id'}],
        'cardinality': 'N:1', 'provenance': {'method': 'observed', 'ref': 'observed-operation'}, **changes}


def propose(service, definition, key='proposal', ctx=None, **kwargs):
    return service.propose(kind='relation', content=definition, scope={},
        provenance={'ref': 'observed-control'}, idempotency_key=key,
        context=ctx or actor(caller='model'), **kwargs)


def compare(service, definition, ctx=None):
    return service.proposal_candidates(kind='relation', content=definition, scope={},
        context=ctx or actor(caller='model'))


def ledger(service):
    with service.connect_factory() as db:
        return {table: [tuple(row) for row in db.execute('SELECT * FROM '+table+' ORDER BY 1')]
            for table in ['knowledge_objects', 'knowledge_versions', 'knowledge_version_states',
                'knowledge_policies', 'knowledge_events', 'knowledge_outbox']}


def old_index(service, item):
    """Pin the real v1 materialization, including its role-specific bucket."""
    with service.connect_factory() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_identity_index'").fetchone():
            return False
        content = item['content']
        old_scope = hashlib.sha256(json.dumps(['relation', [content['source'], content['target'],
            content['source_role'], content['target_role']]], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        db.execute('UPDATE knowledge_identity_index SET identity_version=1,scope_hash=? '
            'WHERE object_id=? AND version_id=?', (old_scope, item['id'], item['version_id']))
        return True


def test_generic_roles_cannot_bypass_a_known_physical_key_pair_even_with_a_v1_index(service):
    first = propose(service, relation())
    indexed = old_index(service, first)
    before = ledger(service)
    generic = relation(source_role='source', target_role='target', cardinality='unknown')
    preview = compare(service, generic)
    assert not preview['exact'] and [item['id'] for item in preview['similar']] == [first['id']]
    assert preview['similar'][0]['definition']['source_role'] == 'event'
    assert preview['similarity_is_equivalence'] is False and ledger(service) == before
    if indexed:
        with service.connect_factory() as db:
            assert db.execute('SELECT identity_version FROM knowledge_identity_index WHERE object_id=?',
                (first['id'],)).fetchone()[0] == 1  # A reader performs no maintenance write.
    blocked = propose(service, generic, 'generic')
    assert blocked['outcome'] == 'comparison_required' and blocked['created'] is False
    assert blocked['compared_versions'] == [{'id': first['id'], 'version_id': first['version_id']}]
    assert ledger(service) == before  # Neither a new version nor a notification.
    if indexed:
        with service.connect_factory() as db:
            row = db.execute('SELECT * FROM knowledge_identity_index WHERE object_id=?', (first['id'],)).fetchone()
            assert row['identity_version'] == 2
            assert row['identity_hash'] == identity_hash('relation', first['content'], first['scope'])
            assert row['scope_hash'] == scope_hash('relation', generic, {})


@pytest.mark.parametrize('change', [
    {'source_role': 'source', 'target_role': 'target'}, {'source_grain': ['different_event_grain']},
    {'target_grain': ['different_entity_grain']}, {'cardinality': '1:1'},
    {'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'closed'},
        'right': {'type': 'boolean', 'value': False}}},
    {'temporal': {'at': {'side': 'source', 'column': 'event_date'},
        'start': {'side': 'target', 'column': 'valid_from'},
        'end': {'side': 'target', 'column': 'valid_to'}}},
])
def test_exact_identity_keeps_roles_grains_conditions_temporal_and_cardinality(service, change):
    original = propose(service, relation())
    candidate = relation(**change)
    assert IDENTITY_VERSION == 1
    assert identity_hash('relation', original['content'], original['scope']) != identity_hash('relation', candidate, {})
    value = compare(service, candidate)
    assert not value['exact'] and [item['id'] for item in value['similar']] == [original['id']]


def test_explicit_reason_and_exact_compared_version_can_create_a_distinct_proposal(service):
    first = propose(service, relation())
    different = relation(source_role='source', target_role='target', cardinality='unknown')
    prepare = propose(service, different, 'prepare')
    for refs in [[], [{'id': first['id'], 'version_id': 'stale'}]]:
        blocked = propose(service, different, 'wrong-'+str(len(refs)), novelty_reason='Distinct event responsibility.',
            compared_versions=refs)
        assert blocked['outcome'] == 'comparison_required'
    item = propose(service, different, 'explicit', novelty_reason='This is a distinct role hypothesis, not a certified replacement.',
        compared_versions=prepare['compared_versions'])
    assert item['id'] != first['id'] and item['status'] == 'proposed'
    assert item['content']['source_role'] == 'source'
    unchanged = service.get(first['id'], context=actor(caller='model'))
    assert unchanged['content'] == first['content'] and unchanged['state_revision'] == 1
    assert unchanged['acceptance_status'] == 'proposed' and unchanged['certification_status'] == 'none'


@pytest.mark.parametrize('change', [
    {'source': 'data://other/main/events'}, {'source': 'data://business/other/events'},
    {'target': 'data://business/main/other_entities'},
    {'source': 'data://business/main/entities', 'target': 'data://business/main/events',
     'keys': [{'source': 'different_id', 'target': 'different_id'}]},
    {'source_role': 'source', 'target_role': 'target',
     'keys': [{'source': 'other_id', 'target': 'other_id'}]},
    {'source_role': 'source', 'target_role': 'target',
     'keys': [{'source': 'entity_id', 'target': 'other_id'}]},
])
def test_different_coordinates_or_physical_keys_do_not_imply_a_neighbour(service, change):
    propose(service, relation())
    ctx = actor(caller='model', sources={'business', 'other'})
    value = compare(service, relation(**change), ctx)
    assert not value['exact'] and not value['similar']


def test_same_role_different_keys_preserves_the_previous_comparison_contract(service):
    first = propose(service, relation())
    other = relation(keys=[{'source': 'alternate_id', 'target': 'alternate_id'}])
    assert [item['id'] for item in compare(service, other)['similar']] == [first['id']]


@pytest.mark.parametrize('change', ['actor', 'tenant', 'workspace', 'sources', 'permission', 'human'])
def test_comparison_never_exposes_private_neighbours_outside_current_authority(service, change):
    first = propose(service, relation())
    old_index(service, first)
    original = actor(caller='model')
    ctx = {'actor': replace(original, actor_id='bob'), 'tenant': replace(original, tenant_id='other'),
        'workspace': replace(original, workspace_id='other'), 'sources': replace(original, sources=frozenset()),
        'permission': replace(original, permissions=frozenset()), 'human': replace(original, caller='human')}[change]
    before = ledger(service)
    if change in {'sources', 'permission', 'human'}:
        with pytest.raises(KnowledgeError):compare(service, relation(source_role='source', target_role='target'), ctx)
    else:
        result = compare(service, relation(source_role='source', target_role='target'), ctx)
        assert not result['exact'] and not result['similar']
    assert ledger(service) == before


def test_shared_discovery_and_published_foreign_legacy_index_keep_current_consultation_scope(service):
    first = propose(service, relation())
    accepted = service.decide(first['id'], decision='accept', expected_revision=1,
        version_id=first['version_id'], idempotency_key='accept', context=actor())
    published = service.certify(first['id'], expected_revision=accepted['state_revision'],
        version_id=first['version_id'], idempotency_key='certify', context=actor('steward', STEWARD))
    old_index(service, published)
    generic = relation(source_role='source', target_role='target')
    bob = actor('bob', caller='model', shared=True)
    value = compare(service, generic, bob)
    assert [item['id'] for item in value['similar']] == [first['id']]
    assert 'definition' not in value['similar'][0] and 'title' not in value['similar'][0]
    assert value['similar'][0]['exploitable'] is False
    denied = replace(bob, sources=frozenset())
    with pytest.raises(KnowledgeError):compare(service, generic, denied)


def test_unrelated_legacy_heads_are_not_hydrated_and_unindexed_matching_heads_remain_visible(service, monkeypatch):
    first = propose(service, relation())
    old_index(service, first)
    for number in range(25):
        propose(service, relation(target='data://business/main/elsewhere_'+str(number)), 'unrelated-'+str(number))
    seen = []
    original = service._dto
    def observe(db, row, version, ctx, **kwargs):
        seen.append(row['id'])
        return original(db, row, version, ctx, **kwargs)
    monkeypatch.setattr(service, '_dto', observe)
    value = compare(service, relation(source_role='source', target_role='target'))
    assert [item['id'] for item in value['similar']] == [first['id']]
    with service.connect_factory() as db:
        indexed = db.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_identity_index'").fetchone()
        if indexed:
            assert seen == [first['id']]
            db.execute('DELETE FROM knowledge_identity_index WHERE object_id=?', (first['id'],))
    if indexed:
        assert [item['id'] for item in compare(service, relation(source_role='source', target_role='target'))['similar']] == [first['id']]


def test_exact_duplicate_keeps_original_definition_and_creates_no_new_ledger_record(service):
    first = propose(service, relation())
    old_index(service, first)
    before = ledger(service)
    same = relation(name='Another presentation', provenance={'method': 'declared', 'ref': 'other'},
        description='A new presentation of the same semantic definition.')
    again = propose(service, same, 'exact')
    assert again['outcome'] == 'already_exists' and again['id'] == first['id']
    assert again['version_id'] == first['version_id'] and ledger(service) == before
    assert same['name'] == 'Another presentation'  # Inputs are never normalized in place.


def test_composite_keys_are_a_set_of_exact_simultaneous_pairs_not_a_column_overlap(service):
    keys = [{'source': 'entity_id', 'target': 'entity_id'}, {'source': 'org', 'target': 'org_id'}]
    first = propose(service, relation(keys=keys))
    old_index(service, first)
    generic = relation(source_role='source', target_role='target', keys=list(reversed(keys)))
    assert [item['id'] for item in compare(service, generic)['similar']] == [first['id']]
    missing = {**generic, 'keys': keys[:1]}
    crosswired = {**generic, 'keys': [{'source': 'entity_id', 'target': 'org_id'},
        {'source': 'org', 'target': 'entity_id'}]}
    assert compare(service, missing)['similar'] == []
    assert compare(service, crosswired)['similar'] == []


def test_personal_and_published_heads_remain_discoverable_after_a_new_private_revision(service):
    first = propose(service, relation())
    accepted = service.decide(first['id'], decision='accept', expected_revision=1,
        version_id=first['version_id'], idempotency_key='accept', context=actor())
    published = service.certify(first['id'], expected_revision=accepted['state_revision'],
        version_id=first['version_id'], idempotency_key='certify', context=actor('steward', STEWARD))
    old_index(service, published)
    newer = service.revise(first['id'], content=relation(source_role='new_event', target_role='new_entity',
        keys=[{'source': 'new_entity_id', 'target': 'new_entity_id'}]),
        expected_revision=published['state_revision'], version_id=published['version_id'],
        idempotency_key='revise', context=actor(caller='model'))
    old_index(service, newer)
    own = compare(service, relation())
    assert [item['version_id'] for item in own['exact']] == [first['version_id']]
    generic = relation(source_role='source', target_role='target')
    bob = compare(service, generic, actor('bob', caller='model'))
    assert [item['version_id'] for item in bob['similar']] == [first['version_id']]
    assert newer['version_id'] not in json.dumps(bob)


def test_changed_current_authority_rolls_back_lazy_reindex_and_preparation(service):
    first = propose(service, relation())
    indexed = old_index(service, first)
    before = ledger(service)
    checks = []
    def revoke(ctx):
        checks.append(ctx)
        return ctx if len(checks) == 1 else replace(ctx, sources=frozenset(), authz_revision=1)
    service.revalidate = revoke
    with pytest.raises(KnowledgeError) as failure:
        propose(service, relation(source_role='source', target_role='target'), 'revoked')
    assert failure.value.code == 'knowledge_authority_changed'
    assert ledger(service) == before
    if indexed:
        with service.connect_factory() as db:
            assert db.execute('SELECT identity_version FROM knowledge_identity_index WHERE object_id=?',
                (first['id'],)).fetchone()[0] == 1


def test_exact_older_candidate_is_not_lost_behind_the_eight_near_candidate_limit(service):
    first = propose(service, relation())
    for index in range(10):
        definition = relation(conditions={'op': 'eq', 'left': {'side': 'target', 'column': 'flag_'+str(index)},
            'right': {'type': 'boolean', 'value': False}})
        preview = compare(service, definition)
        propose(service, definition, 'different-'+str(index), novelty_reason='Distinct explicitly filtered hypothesis.',
            compared_versions=[{'id':item['id'],'version_id':item['version_id']} for item in preview['similar']])
    generic = compare(service, relation(source_role='source', target_role='target'))
    assert len(generic['similar']) == 8
    exact = compare(service, relation())
    assert [item['id'] for item in exact['exact']] == [first['id']]


def test_inverse_physical_keys_require_comparison_but_keep_directional_identity(service):
    forward = relation(keys=[{'source': 'parent_id', 'target': 'entity_id'},
        {'source': 'org', 'target': 'org_id'}])
    first = propose(service, forward)
    old_index(service, first)
    inverse = relation(source=forward['target'], target=forward['source'],
        source_role='source', target_role='target', source_grain=['entity_id'], target_grain=['event_id'],
        cardinality='unknown', keys=[{'source': 'org_id', 'target': 'org'},
            {'source': 'entity_id', 'target': 'parent_id'}])
    assert identity_hash('relation', first['content'], first['scope']) != identity_hash('relation', inverse, {})
    found = compare(service, inverse)
    assert not found['exact'] and [item['id'] for item in found['similar']] == [first['id']]
    result = propose(service, inverse, 'inverse')
    assert result['outcome'] == 'comparison_required' and result['created'] is False


def test_physical_key_neighbour_ranks_before_role_only_matches_at_the_result_limit(service):
    first = propose(service, relation())
    old_index(service, first)
    for index in range(10):
        candidate = relation(source_role='source', target_role='target',
            keys=[{'source': 'alternate_'+str(index), 'target': 'id_'+str(index)}])
        near = compare(service, candidate)['similar']
        propose(service, candidate, 'role-only-'+str(index), novelty_reason='A different physical predicate.',
            compared_versions=[{'id':item['id'],'version_id':item['version_id']} for item in near])
    found = compare(service, relation(source_role='source', target_role='target'))
    assert len(found['similar']) == 8 and found['similar'][0]['id'] == first['id']
