"""UI verification admission through real local measurement and governed MCP deposit."""
from copy import deepcopy
import sqlite3

import pytest

from harness.knowledge import knowledge_scope
from harness.knowledge.assistance import prepare
from harness.persistence import migration_context
from harness.persistence.alembic.maintenance_0004 import install_catalog_schema

from test_knowledge_authority import system  # noqa: F401
from test_reassessment_revisions import open_review, relation


@pytest.mark.parametrize('published', [False, True])
def test_completion_keeps_existing_heads_and_attaches_exact_measured_proposal(system, published):
    authority, _, data, origin = system
    with migration_context(), data._connect() as db:
        install_catalog_schema(db)
    service = authority.service('space')
    human = authority.context('alice', 'space')
    definition = relation()
    definition.update(cardinality='unknown', source_grain=['id'], target_grain=['id'])
    with sqlite3.connect(data.sources['business'].location) as db:
        db.executemany('INSERT INTO orders VALUES(?)', [(1,), (2,)])
    initial = authority.intercept(origin, 'legacy.km_add', {'definition': definition}, 'unknown')[1]
    accepted = service.decide(initial['id'], decision='accept', expected_revision=initial['state_revision'],
        version_id=initial['version_id'], idempotency_key='accept-unknown', context=human)
    if published:
        accepted = service.certify(initial['id'], expected_revision=accepted['state_revision'],
            version_id=accepted['version_id'], idempotency_key='publish-unknown',
            context=authority.context('steward', 'space'))
    accepted = service.get(initial['id'], context=human)
    assert accepted['relation_cardinality']['expected'] == 'unknown'
    assert accepted['relation_cardinality']['can_complete']
    job, binding = open_review(system, accepted)
    active = authority.decorate(service.get(initial['id'], context=human), human)
    assert not active['capabilities']['can_verify']
    assert not active['relation_cardinality']['can_complete']
    assert service.get(initial['id'], context=human)['relation_cardinality']['can_complete']

    model = authority.context('alice', 'space', job['session_id'], job['task']['id'], 'model')
    completed = deepcopy(definition)
    completed['cardinality'] = 'N:1'
    with knowledge_scope(model):
        report = data.relationships.validate(definition=completed)
    assert report['status'] == 'valid' and report['observed_cardinality'] == '1:1'
    offer = prepare(service, report, call_id='completion-measured', context=model)
    revised = authority.intercept(binding, 'legacy.km_add',
        {'assistance_id': offer['assistance_id']}, 'complete')[1]
    assert revised['id'] == initial['id'] and revised['version_id'] != initial['version_id']
    assert revised['acceptance_status'] == 'proposed' and revised['certification_status'] == 'none'
    projection = revised['relation_cardinality']
    assert projection['expected'] == 'N:1' and projection['status'] == 'observed'
    assert projection['observation']['cardinality'] == '1:1'
    assert projection['observation']['current_version']
    assert projection['observation']['scope']['source_rows'] == 2
    assert projection['observation']['freshness'] == 'not_assumed'
    replay = authority.intercept(binding, 'legacy.km_add',
        {'assistance_id': offer['assistance_id']}, 'complete-again')[1]
    assert replay['replayed'] and replay['version_id'] == revised['version_id']

    # A completed proposal is still private; neither the personal rule nor the
    # published rule changes until the existing human decisions occur.
    original = service.get(initial['id'], purpose='exploit', context=human)
    assert original['version_id'] == initial['version_id']
    assert original['content']['cardinality'] == 'unknown'
    if published:
        reader = service.get(initial['id'], purpose='exploit', context=authority.context('bob', 'space'))
        assert reader['version_id'] == initial['version_id']
        assert reader['relation_cardinality']['observation'] is None
    decided = service.decide(initial['id'], decision='accept', expected_revision=revised['state_revision'],
        version_id=revised['version_id'], idempotency_key='accept-completed', context=human)
    assert decided['content']['cardinality'] == 'N:1'
    if published:
        assert service.get(initial['id'], purpose='exploit', context=authority.context('bob', 'space'))[
            'version_id'] == initial['version_id']
        service.certify(initial['id'], expected_revision=decided['state_revision'],
            version_id=decided['version_id'], idempotency_key='publish-completed',
            context=authority.context('steward', 'space'))
        assert service.get(initial['id'], purpose='exploit', context=authority.context('bob', 'space'))[
            'content']['cardinality'] == 'N:1'
