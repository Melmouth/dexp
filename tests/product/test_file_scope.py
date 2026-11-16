"""Private file views retain the existing tools without shared mutable roots."""
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from harness.app import create_app
from harness.config import Config
from harness.core import Registry, Runtime
from harness.product.file_scope import conversation_file_scope
from harness.persistence import PersistenceSettings


@pytest.fixture
def product_files(tmp_path, request):
    old = tmp_path / 'old-public'
    (old / 'output').mkdir(parents=True)
    (old / 'output' / 'old-secret.txt').write_text('ancienne analyse privée')
    documents = tmp_path / 'client-documents'
    documents.mkdir()
    (documents / 'readme.txt').write_text('Document commun client')
    (documents / 'left.csv').write_text('id,left\n1,a\n')
    (documents / 'right.csv').write_text('id,right\n1,b\n')
    config = Config(tmp_path, tmp_path / 'state', compatibility=True,
                    grants=('read', 'legacy', 'legacy.write'), authorization={'mode': 'trusted'},
                    persistence=PersistenceSettings(namespace=getattr(request, 'param', 'default')))
    base = create_app(config, public_workspace=old)
    def scoped(session, *, shared=True, workspace='main'):
        scope = conversation_file_scope(base, files_root=tmp_path / 'private-files', workspace_id=workspace,
                                         session_id=session, documents_root=documents if shared else None)
        registry = Registry()
        for descriptor in base.registry.describe():
            name = descriptor['name']
            registry.register(scope.capabilities.get(name, base.registry.get(name)))
        runtime = Runtime(registry, base.store, grants=base.grants, authorization=base.authorization)
        return scope, runtime
    yield base, documents, scoped
    base.store.close()


def test_private_publications_and_repository_reads_are_conversation_scoped(product_files):
    base, _, scoped = product_files
    first, alice = scoped('one')
    second, bob = scoped('two')
    result = alice.call('legacy.file_write', {'path': 'rapport.md', 'content': 'Analyse privée Alice'},
                         idempotency_key='alice-publication')
    assert result.ok, result.to_dict()
    assert (first.private_root / 'output' / 'rapport.md').read_text() == 'Analyse privée Alice'
    assert not (second.private_root / 'output' / 'rapport.md').exists()
    assert 'Analyse privée Alice' in alice.call('repository.read', {'path': 'output/rapport.md'}).data['text']
    assert not bob.call('repository.read', {'path': 'output/rapport.md'}).ok
    assert bob.call('repository.search', {'query': 'Alice'}).data['hits'] == []
    assert bob.call('repository.search', {'query': 'ancienne analyse'}).data['hits'] == []
    assert not bob.call('repository.read', {'path': str(first.private_root / 'output' / 'rapport.md')}).ok
    # The shared base bridge and its canonical text publisher are untouched.
    assert base.legacy_bridge.workspace.name == 'old-public'
    assert base.legacy_bridge.relationships.workspace == base.legacy_bridge.workspace


def test_common_documents_are_explicit_and_read_only(product_files):
    _, documents, scoped = product_files
    _, runtime = scoped('one')
    result = runtime.call('repository.read', {'path': 'documents/readme.txt'})
    assert result.ok and result.data['text'] == 'Document commun client'
    assert result.data['resource'] == 'repo:documents/readme.txt'
    listed = runtime.call('repository.list', {}).data['files']
    assert any(item['path'] == 'documents/readme.txt' for item in listed)
    changed = runtime.call('legacy.file_write', {'path': 'documents/readme.txt', 'content': 'Altéré'},
                            idempotency_key='shared-write')
    assert not changed.ok
    assert (documents / 'readme.txt').read_text() == 'Document commun client'
    _, no_shared = scoped('two', shared=False)
    assert no_shared.call('repository.search', {'query': 'commun'}).data['hits'] == []
    assert not no_shared.call('repository.read', {'path': 'documents/readme.txt'}).ok


def test_file_reader_reuses_original_csv_tool_in_common_document_scope(product_files, monkeypatch):
    base, documents, scoped = product_files
    original = (documents / 'left.csv').read_bytes()
    # An inherited historical pack cannot seed the canonical product catalogue.
    monkeypatch.setenv('HARNESS_CONTEXT_PACK', 'hlk')
    _, runtime = scoped('one')
    # This connection represents an already-open writer from before cutover.
    with sqlite3.connect(base.data_service.path) as obsolete:
        result = runtime.call('legacy.file_read', {'path': 'documents/left.csv'})
        assert result.ok, result.to_dict()
        assert '"left"' in result.data['text'] or 'left' in result.data['text']
        assert obsolete.execute('SELECT COUNT(*) FROM join_catalog').fetchone()[0] == 0
        assert obsolete.execute('SELECT COUNT(*) FROM data_annotations').fetchone()[0] == 0
        with pytest.raises(sqlite3.OperationalError, match='harness_writer_revision'):
            obsolete.execute("INSERT INTO join_catalog(source_schema,source_table,source_column,"
                             "target_schema,target_table,target_column) VALUES('main','a','id','main','b','id')")
    assert (documents / 'left.csv').read_bytes() == original


@pytest.mark.parametrize('product_files', ['tenant-specific-v08'], indirect=True)
def test_file_worker_preserves_explicit_canonical_state_namespace(product_files):
    _, _, scoped = product_files
    _, runtime = scoped('namespaced')
    result = runtime.call('legacy.file_read', {'path': 'documents/left.csv'})
    assert result.ok, result.to_dict()
    assert 'left' in result.data['text']


def test_document_tool_never_adopts_an_external_catalogue_as_its_state(product_files, tmp_path):
    base, _, scoped = product_files
    _, runtime = scoped('catalog-admission')
    original_catalogue = base.data_service.path
    external = tmp_path / 'source.sqlite3'
    external.write_bytes(b'not an admitted backend authority')
    result = runtime.call('legacy.file_read', {'path': 'documents/left.csv',
        'workspace': str(tmp_path / 'conversation'),
        'state_path': str(tmp_path / 'backend' / 'legacy'), 'catalog_path': str(external),
        'local_state': {'root': str(tmp_path / 'backend'), 'namespace': 'default'}})
    assert not result.ok and result.error.code == 'invalid_arguments'
    assert external.read_bytes() == b'not an admitted backend authority'
    assert not (tmp_path / 'backend').exists()
    assert base.data_service.path == original_catalogue


def test_common_csv_inputs_are_snapshotted_for_private_join_and_original_stays_unchanged(product_files):
    _, documents, scoped = product_files
    scope, runtime = scoped('one')
    capability = runtime.registry.get('legacy.file_join')
    # Let the original file contract supply optional defaults at execution.
    arguments = {'path': 'documents/left.csv', 'right': 'documents/right.csv',
                 'output': 'joined.csv', 'on': 'id'}
    prepared = capability.prepare_action(arguments)
    assert prepared['path'] == str(scope.private_root / 'documents/left.csv')
    assert prepared['output'] == str(scope.private_root / 'output/joined.csv')
    assert len(prepared['expected_files']) == 3
    assert (scope.private_root / 'documents/left.csv').read_text() == (documents / 'left.csv').read_text()
    assert all(Path(item['path']).parts[0] in {'documents', 'output'} for item in prepared['expected_files'])
    assert capability.prepare_action(prepared) == prepared


def test_root_overlap_and_symlink_cross_conversation_are_rejected(product_files, tmp_path):
    base, _, _ = product_files
    files = tmp_path / 'private-files'
    files.mkdir()
    with pytest.raises(ValueError, match='must be separate'):
        conversation_file_scope(base, files_root=files, workspace_id='main', session_id='one', documents_root=files)
    outside = tmp_path / 'another-client'
    outside.mkdir()
    linked = tmp_path / 'linked'
    linked.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='symlink'):
        conversation_file_scope(base, files_root=linked, workspace_id='main', session_id='one')
    # A hashed workspace directory cannot redirect creation into another root.
    import hashlib
    (files / hashlib.sha256(b'malicious').hexdigest()).symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        conversation_file_scope(base, files_root=files, workspace_id='malicious', session_id='new')
    assert list(outside.iterdir()) == []


def test_non_legacy_runtime_keeps_repository_scope_without_constructing_legacy_bridge(tmp_path):
    scope = conversation_file_scope(SimpleNamespace(legacy_bridge=None), files_root=tmp_path / 'private',
                                     workspace_id='main', session_id='one')
    assert set(scope.capabilities) == {'repository.read', 'repository.list', 'repository.search'}


def test_actual_file_write_receipt_publishes_one_private_download_and_replay_is_stable(product_files, tmp_path):
    from harness.product.artifacts import ArtifactRepository, FileObjects
    from harness.product.projection import RuntimeProjection
    from harness.product.store import ProductError, ProductStore
    _, _, scoped = product_files
    scope, runtime = scoped('private-export')
    product = ProductStore(tmp_path / 'product-state')
    try:
        workspace = SimpleNamespace(id='main', profile='business', policy_version='1')
        product.ensure_workspace('main', 'tenant', 'alice', sources=())
        product.set_member('main', 'alice', 'bob', 'analyst', sources=())
        session = product.create_session('alice', workspace, 'codex', 'personal', 'Analyse')
        task, _ = product.create_task(session, 'Exporter le résultat', 'request', per_user=2, total=2)
        product.artifacts = ArtifactRepository(product, FileObjects(tmp_path / 'objects'))
        runtime.subscribe('*', RuntimeProjection(product, runtime, {
            'session_id': session['id'], 'task_id': task['id'], 'user_id': 'alice', 'workspace_id': 'main',
        }, artifact_root=scope.private_root))
        arguments = {'path': 'analyse.txt', 'content': 'Résultat autorisé.'}
        first = runtime.call('legacy.file_write', arguments, idempotency_key='approved-export')
        assert first.ok, first.to_dict()
        listed = product.artifacts_for_session(session['id'], 'alice')
        assert len(listed) == 1
        assert product.artifacts.read(listed[0]['id'], 'alice')[1] == 'Résultat autorisé.'.encode()
        replay = runtime.call('legacy.file_write', arguments, idempotency_key='approved-export')
        assert replay.ok and replay.replayed
        assert product.artifacts_for_session(session['id'], 'alice') == listed
        with pytest.raises(ProductError):
            product.artifacts.read(listed[0]['id'], 'bob')
    finally:
        product.close()
