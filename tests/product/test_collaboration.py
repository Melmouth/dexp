"""Adversarial offline contracts for durable sharing and actor permissions."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from harness.core import Capability
from harness.product.config import Workspace
from harness.product.store import ProductError, ProductStore


@pytest.fixture
def store(tmp_path):
    clock = [1000.0]
    value = ProductStore(tmp_path, clock=lambda: clock[0])
    value.test_clock = clock
    value.ensure_workspace('main', 'client-a', 'alice', sources=('public', 'protected'), connections=('api',))
    yield value
    value.close()


def add(store, user='bob', *, role='analyst', sources=('public', 'protected'), revision=0, active=True):
    return store.set_member('main', 'alice', user, role, sources=sources, connections=('api',),
                            expected_revision=revision, active=active)


def conversation(store, *, sources=('public', 'protected')):
    return store.create_session('alice', Workspace('main', managed=True, sources=sources),
                                'codex', 'personal', 'Achats')


def test_bootstrap_is_trusted_idempotent_and_tenant_bound(store):
    assert store.ensure_workspace('main', 'client-a', 'mallory')['created'] is False
    with pytest.raises(ProductError, match='workspace_permission_denied'):
        store.authorize_workspace('main', 'mallory')
    with pytest.raises(ProductError, match='workspace_tenant_conflict'):
        store.ensure_workspace('main', 'client-b', 'alice')
    assert store.authorize_workspace('main', 'alice')['role'] == 'owner'


def test_two_concurrent_bootstraps_do_not_replace_owner(store):
    barrier = threading.Barrier(2)
    def bootstrap(user):
        barrier.wait()
        return store.ensure_workspace('other', 'client-a', user, sources=('public',))['created']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(bootstrap, ('carol', 'dave')))
    assert sorted(results) == [False, True]
    with store.db() as db:
        assert db.execute("SELECT count(*) FROM collab_memberships WHERE workspace_id='other'").fetchone()[0] == 1


def test_membership_revision_last_owner_and_scope_bounds(store):
    with pytest.raises(ProductError, match='last_workspace_owner'):
        add(store, 'alice', role='analyst', revision=1)
    with pytest.raises(ProductError, match='membership_scope_denied'):
        add(store, sources=('another-client',))
    add(store)
    with pytest.raises(ProductError, match='membership_revision_conflict'):
        add(store, sources=('public',))
    assert store.source_scope('main', 'bob') == ('protected', 'public')
    add(store, sources=('public',), revision=1)
    assert store.source_scope('main', 'bob') == ('public',)


def test_concurrent_owners_cannot_remove_both_owners(store):
    add(store, role='owner')
    barrier = threading.Barrier(2)
    def demote(user):
        barrier.wait()
        try:
            store.set_member('main', user, user, 'analyst', sources=('public', 'protected'),
                             connections=('api',), expected_revision=1)
            return 'changed'
        except ProductError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(demote, ('alice', 'bob'))) == ['changed', 'last_workspace_owner']


def test_private_reader_contributor_and_frozen_source_scope(store):
    add(store)
    session = conversation(store)
    with pytest.raises(ProductError, match='not_found'):
        store.session(session['id'], 'bob')
    share = store.share_session(session['id'], 'alice', 'bob', 'reader')
    assert share['revision'] == 1
    assert store.session(session['id'], 'bob')['id'] == session['id']
    assert store.authorize_session(session['id'], 'bob')['requires_own_binding'] is True
    with pytest.raises(ProductError, match='not_found'):
        store.authorize_session(session['id'], 'bob', write=True)
    store.share_session(session['id'], 'alice', 'bob', 'contributor', expected_revision=1)
    with pytest.raises(ProductError, match='actor_binding_required'):
        store.create_task(store.session(session['id'], 'bob'), 'Question', 'message',
                          actor_user_id='bob', per_user=2, total=2)
    revised = store.revise(store.session(session['id'], 'bob'), Workspace('main'),
                           'bobs-account', actor_user_id='bob')
    assert revised['user_id'] == 'alice'
    assert store.binding(revised['binding_id'])['user_id'] == 'bob'
    task, _ = store.create_task(revised, 'Question', 'message', actor_user_id='bob', per_user=2, total=2)
    assert task['user_id'] == 'bob'
    with pytest.raises(ProductError, match='actor_binding_required'):
        store.create_task(store.session(session['id'], 'alice'), 'Question', 'owner-message', per_user=2, total=2)


def test_partial_source_grant_never_exposes_old_conversation_prose(store):
    add(store, sources=('public',))
    session = conversation(store)
    with pytest.raises(ProductError, match='share_source_scope_denied'):
        store.share_session(session['id'], 'alice', 'bob', 'reader')
    add(store, revision=1)
    store.share_session(session['id'], 'alice', 'bob', 'reader')
    add(store, sources=('public',), revision=2)
    with pytest.raises(ProductError, match='session_source_scope_denied'):
        store.session(session['id'], 'bob')
    assert store.sessions('bob', ['main']) == []
    assert store.leave_session(session['id'], 'bob', expected_revision=1)['status'] == 'revoked'
    assert store.session(session['id'], 'alice')['status'] == 'active'


def test_revoked_members_are_not_reinstated_by_bootstrap_and_share_can_be_cleaned(store):
    add(store)
    session = conversation(store)
    store.share_session(session['id'], 'alice', 'bob', 'reader')
    add(store, revision=1, active=False)
    assert store.ensure_workspace('main', 'client-a', 'bob')['created'] is False
    with pytest.raises(ProductError, match='workspace_permission_denied'):
        store.session(session['id'], 'bob')
    assert store.share_session(session['id'], 'alice', 'bob', 'reader', expected_revision=1, active=False)['status'] == 'revoked'


def test_share_cas_and_self_leave_do_not_delete_owner_history(store):
    add(store)
    session = conversation(store)
    store.share_session(session['id'], 'alice', 'bob', 'reader')
    with pytest.raises(ProductError, match='share_revision_conflict'):
        store.share_session(session['id'], 'alice', 'bob', 'contributor', expected_revision=0)
    result = store.leave_session(session['id'], 'bob', expected_revision=1)
    assert result['revision'] == 2
    assert store.leave_session(session['id'], 'bob', expected_revision=2) == result
    assert store.session(session['id'], 'alice')['status'] == 'active'
    with pytest.raises(ProductError, match='not_found'):
        store.session(session['id'], 'bob')


def test_source_activation_is_actor_ttl_and_membership_revision_bound(store):
    add(store)
    grant = store.activate_source('main', 'alice', 'protected', ttl_seconds=10)
    assert grant['expires_at'] == 1010
    assert store.source_activation('main', 'bob', 'protected')['active'] is False
    with pytest.raises(ProductError, match='source_activation_revision_conflict'):
        store.activate_source('main', 'alice', 'protected', expected_revision=0)
    store.test_clock[0] = 1010
    assert store.source_activation('main', 'alice', 'protected')['active'] is False
    store.activate_source('main', 'bob', 'protected', ttl_seconds=10)
    add(store, revision=1)
    assert store.source_activation('main', 'bob', 'protected')['active'] is False


def test_roles_cannot_publish_knowledge_using_broad_legacy_write(store):
    add(store)
    session = conversation(store)
    store.share_session(session['id'], 'alice', 'bob', 'contributor')
    assert store.authorize_session(session['id'], 'bob')['can_publish_knowledge'] is False
    read = Capability('legacy.km_list', 'read', lambda a, c: None)
    knowledge = replace(read, name='legacy.annotate', read_only=False, mutation_class='knowledge', permission='legacy.write')
    assert store.authorize_capability('main', 'bob', read)
    with pytest.raises(ProductError, match='capability_role_denied'):
        store.authorize_capability('main', 'bob', knowledge)
    add(store, role='curator', revision=1)
    assert store.authorize_session(session['id'], 'bob')['can_publish_knowledge'] is True
    assert store.authorize_capability('main', 'bob', knowledge)
    add(store, role='viewer', revision=2)
    with pytest.raises(ProductError, match='workspace_permission_denied'):
        store.authorize_capability('main', 'bob', read)


@pytest.mark.parametrize('name', ['legacy.doc_lookup', 'legacy.km_list', 'legacy.km_find_path',
                                  'legacy.etl_get_sql', 'legacy.data_lineage', 'catalog.search',
                                  'graph.export', 'evidence.get', 'legacy.annotate_search'])
def test_partial_scope_denies_all_unproven_metadata_and_annotation_read_views(store, name):
    add(store, sources=('public',))
    tool = Capability(name, 'metadata', lambda a, c: None)
    with pytest.raises(ProductError, match='capability_source_scope_denied'):
        store.authorize_capability('main', 'bob', tool, {'db': 'public', 'source': 'public'})


def test_partial_scope_only_allows_proven_explicit_query_and_never_default_alias(store):
    add(store, sources=('public',))
    query = Capability('legacy.execute_sql', 'SQL', lambda a, c: None)
    assert store.authorize_capability('main', 'bob', query, {'db': 'public', 'sql': 'select 1'})
    for arguments in ({}, {'db': 'dwh'}, {'db': 'protected'}):
        with pytest.raises(ProductError, match='capability_source_scope_denied'):
            store.authorize_capability('main', 'bob', query, arguments)
    # Later growth of a membership cannot grow the frozen scope of an old task.
    with pytest.raises(ProductError, match='capability_source_scope_denied'):
        store.authorize_capability('main', 'alice', Capability('legacy.doc_lookup', '', lambda a, c: None),
                                    {'db': 'public'}, source_scope=('public',))


def test_entire_historical_tool_inventory_defaults_closed_without_proven_source_view(store):
    manifest = Path(__file__).parents[2] / 'src/harness/compat/tool-manifest.json'
    inventory = json.loads(manifest.read_text())
    safe = {'execute_sql', 'preprod_status', 'preprod_activate', 'preprod_deactivate'}
    for descriptor in inventory:
        if descriptor['name'] in safe:
            continue
        capability = Capability('legacy.' + descriptor['name'], '', lambda a, c: None)
        with pytest.raises(ProductError, match='capability_source_scope_denied'):
            store.authorize_capability('main', 'alice', capability,
                                        {'db': 'public', 'source': 'public'}, source_scope=('public',))


def test_connections_have_an_explicit_persistent_scope_and_directory_hides_other_grants(store):
    add(store, sources=('public',))
    add(store, 'carol')
    assert store.can_use_connection('bob', 'main', 'api')
    with pytest.raises(ProductError, match='connection_scope_denied'):
        store.can_use_connection('bob', 'main', 'another-client')
    directory = store.members('main', 'bob')
    assert all(item['connections'] == [] and item['sources'] == ['public'] for item in directory)
    with pytest.raises(ProductError, match='workspace_permission_denied'):
        store.set_member('main', 'bob', 'mallory', 'owner', sources=('public',))


def test_operator_config_change_revokes_removed_sources_without_growing_old_memberships(store):
    add(store)
    old = conversation(store)
    store.share_session(old['id'], 'alice', 'bob', 'reader')
    with pytest.raises(ProductError, match='workspace_configuration_conflict'):
        store.ensure_workspace('main', 'client-a', 'alice', sources=('public', 'another'), connections=())
    revision = store.authorize_workspace('main', 'alice')['workspace_revision']
    with pytest.raises(ProductError, match='workspace_policy_version_immutable'):
        store.reconcile_workspace_configuration('main', 'client-a', 'alice', sources=('public', 'another'),
            connections=(), policy_version='1', expected_revision=revision)
    store.reconcile_workspace_configuration('main', 'client-a', 'alice', sources=('public', 'another'),
        connections=(), policy_version='2', expected_revision=revision)
    assert store.source_scope('main', 'bob') == ('public',)
    with pytest.raises(ProductError, match='session_source_scope_denied'):
        store.session(old['id'], 'bob')
    with pytest.raises(ProductError, match='connection_scope_denied'):
        store.can_use_connection('bob', 'main', 'api')
    # Repeating an identity-only bootstrap does not accidentally clear config.
    store.ensure_workspace('main', 'client-a', 'alice', policy_version='2')
    assert store.source_scope('main', 'alice') == ('public',)
    with pytest.raises(ProductError, match='capability_source_scope_denied'):
        store.authorize_capability('main', 'alice', Capability('legacy.doc_lookup', '', lambda a, c: None),
                                    {}, configured_sources=('public', 'protected'))
    with pytest.raises(ProductError, match='workspace_configuration_conflict'):
        store.effective_workspace(Workspace('main', managed=True, sources=('public', 'protected')), 'alice')
    with pytest.raises(ProductError, match='workspace_configuration_conflict'):
        store.authorize_capability('main', 'alice', Capability('data.query', '', lambda a, c: None),
                                    {'source': 'public'}, configured_policy_version='1')
    with pytest.raises(ProductError, match='workspace_configuration_conflict'):
        store.ensure_workspace('main', 'client-a', 'alice', sources=('public', 'protected'))
    with pytest.raises(ProductError, match='workspace_policy_version_immutable'):
        store.reconcile_workspace_configuration('main', 'client-a', 'alice', sources=('public',), connections=(),
            policy_version='1', expected_revision=revision + 1)


def test_identity_names_are_observed_by_server_and_never_grant_membership(store):
    store.observe_identity(SimpleNamespace(user_id='bob', display_name='Camille'))
    with pytest.raises(ProductError, match='workspace_permission_denied'):
        store.authorize_workspace('main', 'bob')
    add(store)
    assert next(item for item in store.members('main', 'alice') if item['user_id'] == 'bob')['display_name'] == 'Camille'
    store.observe_identity(SimpleNamespace(user_id='bob', display_name='Camille Martin'))
    session = conversation(store)
    store.share_session(session['id'], 'alice', 'bob', 'reader')
    assert store.session_shares(session['id'], 'alice')[0]['display_name'] == 'Camille Martin'
    assert store.session(session['id'], 'bob')['access']['participant_revision'] == 1


def test_shared_contributor_approves_only_own_task_and_loses_approval_on_reader_downgrade(store):
    add(store)
    session = conversation(store)
    store.share_session(session['id'], 'alice', 'bob', 'contributor')
    revised = store.revise(store.session(session['id'], 'bob'), Workspace('main'), 'bobs-account', actor_user_id='bob')
    task, _ = store.create_task(revised, 'Publier', 'message', actor_user_id='bob', per_user=2, total=2)
    decision = store.request_decision(revised, task['id'], 'publish', {'message': 'Contenu exact'}, 60)
    assert store.decision(decision['id'])['user_id'] == 'bob'
    with pytest.raises(ProductError, match='not_found'):
        store.decide(decision['id'], 'alice', revised['binding_id'], 'accept', decision['fingerprint'])
    store.share_session(session['id'], 'alice', 'bob', 'reader', expected_revision=1)
    assert store.session(session['id'], 'bob')['id'] == session['id']
    with pytest.raises(ProductError, match='not_found'):
        store.decide(decision['id'], 'bob', revised['binding_id'], 'accept', decision['fingerprint'])
    assert store.decision(decision['id'])['status'] == 'pending'


def test_contributor_delegates_under_own_identity_without_growing_frozen_scope(store):
    # Alice initially sees only public. Adding rights later cannot widen the
    # old conversation nor its delegated work.
    store.set_member('main', 'alice', 'alice', 'owner', sources=('public',), connections=('api',), expected_revision=1)
    add(store, sources=('public',))
    session = conversation(store, sources=('public',))
    store.share_session(session['id'], 'alice', 'bob', 'contributor')
    add(store, revision=1)
    revised = store.revise(store.session(session['id'], 'bob'), Workspace('main'), 'bobs-account', actor_user_id='bob')
    parent, _ = store.create_task(revised, 'Lire', 'message', actor_user_id='bob', per_user=4, total=4)
    child, fresh = store.delegate(parent, Workspace('main'), 'Lecture', 'child', per_user=4, total=4)
    assert fresh and child['user_id'] == 'bob'
    assert store.authorize_session(child['session_id'], 'bob')['effective_sources'] == ['public']
    assert store.binding(child['binding_id'])['user_id'] == 'bob'
    assert store.file_session_scope(child['session_id'], 'bob') == session['id']
    store.share_session(session['id'], 'alice', 'bob', 'reader', expected_revision=1)
    with pytest.raises(ProductError, match='not_found'):
        store.authorize_session(child['session_id'], 'bob')
    with pytest.raises(ProductError, match='not_found'):
        store.file_session_scope(child['session_id'], 'bob')


def test_answer_admission_and_new_delegation_are_mutually_exclusive(store):
    session = conversation(store)
    parent, _ = store.create_task(session, 'Lire', 'message', per_user=4, total=4)
    barrier = threading.Barrier(2)
    def publish():
        barrier.wait()
        return store.seal_childless(parent['id'])
    def delegate():
        barrier.wait()
        try:
            store.delegate(parent, Workspace('main'), 'Lecture', 'child', per_user=4, total=4)
            return True
        except ProductError as error:
            assert error.code == 'delegation_closed'
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        answer, child = pool.submit(publish), pool.submit(delegate)
        assert answer.result() is not child.result()


def test_existing_completed_child_still_requires_the_report_barrier(store):
    session = conversation(store)
    parent, _ = store.create_task(session, 'Lire', 'message', per_user=4, total=4)
    child, _ = store.delegate(parent, Workspace('main'), 'Lecture', 'child', per_user=4, total=4)
    store.task_state(child['id'], 'completed')
    assert store.seal_childless(parent['id']) is False
    reports = store.seal_children(parent['id'])
    assert reports[0]['id'] == child['id']
    assert reports[0]['status'] == 'completed'
