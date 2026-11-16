"""Source citations resolve real local observations and recheck current grants."""
import sqlite3
from types import SimpleNamespace

import pytest

from harness.app import create_app
from harness.config import Config
from harness.persistence.connection import migration_context
from harness.product.object_references import ObjectReferenceRepository, install_schema
from harness.product.store import ProductError, ProductStore


@pytest.fixture
def references(tmp_path):
    source = tmp_path / 'source.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE orders(id INTEGER, amount REAL)')
        db.executemany('INSERT INTO orders VALUES(?,?)', [(1, 20), (2, 40)])
    runtime = create_app(Config(tmp_path, tmp_path / 'runtime', sources={
        'business': {'driver': 'sqlite', 'location': str(source)}}, grants=('read', 'data.write')))
    runtime.data_service.refresh('business')
    store = ProductStore(tmp_path / 'product')
    workspace = SimpleNamespace(id='main', profile='business', policy_version='1', sources=('business',), managed=True)
    store.ensure_workspace('main', 'tenant', 'alice', sources=('business',))
    store.set_member('main', 'alice', 'bob', 'viewer', sources=('business',))
    session = store.create_session('alice', workspace, 'codex', 'personal', 'Sources')
    with migration_context(), store.db() as db:
        install_schema(db)
    denied = set()

    def authorize(user, workspace_id, permission, *, session_id=''):
        if (user.user_id, permission) in denied:
            raise ProductError('source_permission_denied', 'Accès refusé.', 403)
        return {'sources':['business']}

    annotations = [{'id': 'allowed', 'category': 'warning', 'text': 'Authorised note'}]
    config = SimpleNamespace(workspace=lambda value: workspace if value == 'main' else None)
    repository = ObjectReferenceRepository(config, store, lambda *_: runtime, authorize_action=authorize,
                                           knowledge_reader=lambda **_: annotations)
    alice = SimpleNamespace(user_id='alice', expires_at=store.clock() + 600)
    bob = SimpleNamespace(user_id='bob', expires_at=store.clock() + 600)
    yield repository, store, session, alice, bob, source, runtime, denied, annotations
    runtime.store.close()
    store.close()


def test_observed_object_reference_is_stable_and_sample_uses_real_core_query(references):
    repository, _, session, alice, _, _, _, _, _ = references
    resource = 'data://business/main/orders'
    first = repository.inspect(session['id'], alice, resource)
    assert first['id'] == repository.inspect(session['id'], alice, resource)['id']
    assert first['name'] == 'orders' and first['source'] == 'business'
    assert first['annotation_counts'] == {'warning': 1}
    assert first['url'] == '/api/v1/object-references/' + first['id']
    sample = repository.sample(first['id'], alice, limit=1)
    assert sample['rows'] == [[1, 20.0]] and sample['columns'] == ['id', 'amount']
    with pytest.raises(ProductError):
        repository.sample(first['id'], alice, limit=1000)


def test_hallucinated_resources_and_known_urls_cannot_bypass_access(references):
    repository, _, session, alice, bob, _, _, denied, _ = references
    with pytest.raises(ProductError) as error:
        repository.inspect(session['id'], alice, 'data://business/main/invented_by_model')
    assert error.value.code == 'object_not_found'
    first = repository.inspect(session['id'], alice, 'data://business/main/orders')
    with pytest.raises(ProductError):
        repository.get(first['id'], bob)
    denied.add(('alice', 'source.inspect'))
    with pytest.raises(ProductError):
        repository.get(first['id'], alice)


def test_viewer_can_inspect_explicitly_shared_source_without_own_model_binding(references):
    repository, store, session, alice, bob, _, _, _, _ = references
    store.share_session(session['id'], alice.user_id, bob.user_id, 'reader', expected_revision=0)
    first = repository.inspect(session['id'], bob, 'data://business/main/orders')
    assert first['name'] == 'orders'
    assert repository.sample(first['id'], bob, limit=1)['rows'] == [[1, 20.0]]


def test_source_revocation_after_reference_or_during_sample_denies_result(references, monkeypatch):
    repository, store, session, alice, _, _, runtime, _, _ = references
    first = repository.inspect(session['id'], alice, 'data://business/main/orders')
    original = runtime.call

    def revoke(name, arguments, **options):
        result = original(name, arguments, **options)
        if name == 'data.query':
            member = next(item for item in store.members('main', 'alice') if item['user_id'] == 'alice')
            store.set_member('main', 'alice', 'alice', 'owner', sources=(), expected_revision=member['revision'])
        return result

    monkeypatch.setattr(runtime, 'call', revoke)
    with pytest.raises((ProductError, PermissionError)):
        repository.sample(first['id'], alice, limit=1)


def test_missing_object_keeps_historical_identity_without_fake_live_sample(references):
    repository, _, session, alice, _, source, runtime, _, _ = references
    first = repository.inspect(session['id'], alice, 'data://business/main/orders')
    with sqlite3.connect(source) as db:
        db.execute('DROP TABLE orders')
    runtime.data_service.refresh('business')
    old = repository.get(first['id'], alice)
    assert old['name'] == 'orders' and old['status'] == 'active'
    assert old['current_status'] == 'missing' and not old['sample_available']
    with pytest.raises(ProductError, match='échantillon'):
        repository.sample(first['id'], alice)


def test_annotations_recompute_without_storing_private_km_in_reference(references):
    repository, store, session, alice, _, _, _, _, annotations = references
    first = repository.inspect(session['id'], alice, 'data://business/main/orders')
    annotations.clear()
    assert repository.get(first['id'], alice)['annotations'] == []
    with store.read_db() as db:
        snapshot = db.execute('SELECT observation_json FROM object_references WHERE id=?', (first['id'],)).fetchone()[0]
    assert 'Authorised note' not in snapshot and 'allowed' not in snapshot


def test_unmanaged_canonical_config_never_widens_current_iam_source_scope(references):
    repository,_,session,alice,_,_,_,_,_=references
    workspace=repository.config.workspace('main')
    repository.config=SimpleNamespace(workspace=lambda value:SimpleNamespace(**(workspace.__dict__|{'managed':False})))
    repository.authorize_action=lambda *_args,**_options:{'sources':[]}
    with pytest.raises(ProductError) as error:
        repository.inspect(session['id'],alice,'data://business/main/orders')
    assert error.value.code=='source_scope_denied'
