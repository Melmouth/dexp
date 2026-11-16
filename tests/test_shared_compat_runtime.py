import json
from pathlib import Path
import sqlite3

import pytest

from harness.app import create_app
from harness.config import Config
from harness.data.orchestration import initialize_catalog


def application(tmp_path):
    source = tmp_path / 'business.db'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE supplier(supplier_id INTEGER, supplier_name TEXT)')
    app = create_app(Config(tmp_path, tmp_path / 'state',
        # Local parity fixture: file boundaries and historical behavior remain independently testable.
        authorization={'mode': 'trusted'},
        grants=('read', 'data.write', 'legacy', 'legacy.write'),
        sources={'business': {'driver': 'sqlite', 'location': str(source)}}, compatibility=True))
    initialize_catalog(app)
    return app


def test_original_french_search_uses_shared_index_and_expands_application_neutral_vocabulary(tmp_path):
    app = application(tmp_path)
    result = app.call('legacy.search_columns', {'query': 'fournisseurs'})
    assert result.ok, result.to_dict()
    assert 'supplier_name' in result.data['text']
    batch = app.call('legacy.search_columns_batch', {'queries': ['fournisseur', 'vendor']})
    assert batch.ok and 'supplier_name' in batch.data['text']


def test_real_worker_knowledge_is_shared_without_sql_connection_and_confirmation_is_distinct(tmp_path):
    app = application(tmp_path)
    created = app.call('legacy.doc_add', {'scope': 'table', 'db': 'business', 'schema_name': 'main',
        'table_name': 'supplier', 'category': 'warning', 'content': 'Shared review warning'},
        idempotency_key='note-1')
    assert created.ok, created.to_dict()
    resource = 'data://business/main/supplier'
    observed = app.call('data.investigate', {'resource': resource, 'measure': 'never'})
    assert observed.ok and len(observed.data['annotations']) == 1
    note = observed.data['annotations'][0]
    assert note['status'] == 'proposed' and note['text'] == 'Shared review warning'
    assert app.call('data.confirm', {'annotation_id': note['id']}, idempotency_key='denied').error.code == 'permission_denied'
    app.grants |= {'data.approve'}
    assert app.call('data.confirm', {'annotation_id': note['id']}, idempotency_key='approved').ok
    with sqlite3.connect(tmp_path / 'state/data/catalog.sqlite3') as db:
        legacy_id, actor = db.execute('SELECT id,confirmed_by FROM data_annotations').fetchone()
        assert actor
    assert app.call('legacy.doc_delete', {'annotation_id': legacy_id}, idempotency_key='delete-note').ok
    observed = app.call('data.investigate', {'resource': resource, 'measure': 'never'})
    assert observed.ok and not observed.data['annotations']


def test_worker_import_ignores_workspace_and_pythonpath_shadowing(tmp_path, monkeypatch):
    app = application(tmp_path)
    (tmp_path / 'harness.py').write_text("raise RuntimeError('workspace package shadowed installed worker')\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('PYTHONPATH', str(tmp_path))
    result = app.call('legacy.km_stats', {})
    assert result.ok, result.to_dict()


@pytest.mark.parametrize('kind', ['outside', 'symlink', 'hidden'])
def test_connected_file_tools_cannot_read_operator_or_private_runtime_files(tmp_path, monkeypatch, kind):
    app = application(tmp_path)
    if kind == 'outside':
        path = tmp_path.parent / 'operator.csv'
    elif kind == 'hidden':
        path = tmp_path / '.harness/private.csv'
    else:
        path = tmp_path / 'aliased.csv'
        path.symlink_to(tmp_path.parent / 'operator.csv')
    from harness.files import service
    monkeypatch.setattr(service, 'call', lambda *args, **kwargs: pytest.fail('Forbidden path reached worker'))
    result = app.call('legacy.file_read', {'path': str(path)})
    assert not result.ok and result.error.code == 'file_scope_denied'
    assert 'operator.csv' not in json.dumps(result.to_dict())


@pytest.mark.parametrize(('name', 'arguments', 'fallback'), [
    ('file_read', {'path': 'fixture.csv'}, 'input'),
    ('file_inspect', {'path': 'fixture.csv'}, 'input'),
    ('file_search', {'path': 'fixture.csv', 'query': 'marker'}, 'input'),
    ('file_write', {'path': 'fixture.csv', 'overwrite': True}, 'input'),
    ('file_write', {'path': 'new.csv', 'create': True}, 'output'),
    ('file_write', {'path': 'local.csv', 'output': 'copy.csv'}, 'output'),
    ('file_join', {'path': 'local.csv', 'right': 'fixture.csv', 'output': 'joined.csv',
                   'left_key': 'id', 'right_key': 'id'}, 'input'),
    ('file_join', {'path': 'local.csv', 'right': 'local.csv', 'output': 'joined.csv',
                   'left_key': 'id', 'right_key': 'id'}, 'output'),
    ('export_query_to_file', {'sql': 'SELECT 1', 'path': 'export.csv'}, 'output'),
])
def test_file_fallback_symlinks_are_denied_before_any_worker_or_query(tmp_path, monkeypatch,
                                                                    name, arguments, fallback):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    app = application(workspace)
    outside = tmp_path / 'operator'
    outside.mkdir()
    (outside / 'fixture.csv').write_text('id\nOUTSIDE_WORKSPACE_MARKER\n')
    (workspace / 'local.csv').write_text('id\n1\n')
    (workspace / fallback).symlink_to(outside, target_is_directory=True)
    from harness.files import service
    monkeypatch.setattr(service, 'call', lambda *args, **kwargs: pytest.fail('Forbidden path reached worker'))
    result = app.call('legacy.' + name, arguments, idempotency_key='denied-file-operation')
    assert not result.ok and result.error.code == 'file_scope_denied'
    assert 'OUTSIDE_WORKSPACE_MARKER' not in json.dumps(result.to_dict())
    assert sorted(path.name for path in outside.iterdir()) == ['fixture.csv']


@pytest.mark.parametrize('directory', ['input', 'output'])
def test_fallback_into_hidden_directory_is_denied(tmp_path, directory):
    app = application(tmp_path)
    private = tmp_path / '.private'
    private.mkdir()
    (private / 'fixture.csv').write_text('id\nprivate\n')
    (tmp_path / directory).symlink_to(private, target_is_directory=True)
    name, arguments = ('file_read', {'path': 'fixture.csv'}) if directory == 'input' else (
        'file_write', {'path': 'new.csv', 'create': True})
    result = app.call('legacy.' + name, arguments, idempotency_key='hidden-fallback')
    assert not result.ok and result.error.code == 'file_scope_denied'


def test_file_reads_use_original_workspace_precedence_independently_of_cwd(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    app = application(workspace)
    (workspace / 'input').mkdir()
    (workspace / 'input/fixture.csv').write_text('id,name\n1,input supplier\n')
    (workspace / 'input/nested').mkdir()
    (workspace / 'input/nested/explicit.csv').write_text('id,name\n2,explicit supplier\n')
    (tmp_path / 'fixture.csv').write_text('id,name\n3,cwd marker\n')
    monkeypatch.chdir(tmp_path)
    inspected = app.call('legacy.file_inspect', {'path': 'fixture.csv'})
    assert inspected.ok and 'name' in inspected.data['text']
    read = app.call('legacy.file_read', {'path': 'fixture.csv'})
    assert read.ok and 'input supplier' in read.data['text'] and 'cwd marker' not in read.data['text']
    searched = app.call('legacy.file_search', {'path': 'input/nested/explicit.csv', 'query': 'explicit'})
    assert searched.ok and 'explicit supplier' in searched.data['text']
    (workspace / 'fixture.csv').write_text('id,name\n4,root supplier\n')
    preferred = app.call('legacy.file_read', {'path': 'fixture.csv'})
    assert preferred.ok and 'root supplier' in preferred.data['text']


def test_file_write_create_edit_and_join_preserve_original_output_conventions(tmp_path):
    app = application(tmp_path)
    (tmp_path / 'input').mkdir()
    (tmp_path / 'input/source.csv').write_text('id,name\n1,supplier\n')
    created = app.call('legacy.file_write', {'path': 'new.csv', 'create': True,
        'ops_json': json.dumps([{'op': 'add_column', 'name': 'id'}, {'op': 'add_row', 'values': {'id': 1}}])},
        idempotency_key='create-file')
    assert created.ok, created.to_dict()
    assert (tmp_path / 'output/new.csv').is_file()
    assert not (tmp_path / 'new.csv').exists()
    edited = app.call('legacy.file_write', {'path': 'source.csv', 'overwrite': True,
        'ops_json': json.dumps([{'op': 'set_cell', 'row': 0, 'column': 'name', 'value': 'reviewed supplier'}])},
        idempotency_key='edit-file')
    assert edited.ok and 'reviewed supplier' in (tmp_path / 'input/source.csv').read_text()
    copied = app.call('legacy.file_write', {'path': 'source.csv', 'output': 'copy.csv'}, idempotency_key='copy-file')
    assert copied.ok and (tmp_path / 'output/copy.csv').is_file()
    joined = app.call('legacy.file_join', {'path': 'source.csv', 'right': 'output/new.csv',
        'output': 'joined.csv', 'left_key': 'id', 'right_key': 'id'}, idempotency_key='join-file')
    assert joined.ok, joined.to_dict()
    assert 'reviewed supplier' in (tmp_path / 'output/joined.csv').read_text()


@pytest.mark.parametrize('extension', ['csv', 'xlsx'])
@pytest.mark.parametrize('operations', [{}, {'ops_json': ''}])
def test_original_empty_creation_without_operations_is_preserved_and_replayable(tmp_path, extension, operations):
    app = application(tmp_path)
    try:
        arguments = {'path': 'empty.' + extension, 'create': True, **operations}
        created = app.call('legacy.file_write', arguments, idempotency_key='empty-original-file')
        assert created.ok, created.to_dict()
        destination = tmp_path / 'output' / ('empty.' + extension)
        assert destination.is_file()
        initial = destination.read_bytes()
        replay = app.call('legacy.file_write', arguments, idempotency_key='empty-original-file')
        assert replay.ok and replay.replayed, replay.to_dict()
        assert destination.read_bytes() == initial
    finally:
        app.store.close()


@pytest.mark.parametrize(('operation', 'code'), [
    ({'op': 'select_columns', 'columns': ['missing_column']}, 'unknown_column'),
    ({'op': 'format_cells', 'sheet': 'Absent', 'range': 'A1', 'font': {'bold': True}}, 'sheet_not_found'),
])
def test_real_file_worker_returns_actionable_error_without_modifying_source(tmp_path, operation, code):
    import openpyxl

    app = application(tmp_path)
    try:
        (tmp_path / 'input').mkdir()
        source = tmp_path / 'input/source.xlsx'
        book = openpyxl.Workbook()
        book.active.title = 'Data'
        book.active.append(['id'])
        book.active.append(['001'])
        book.save(source)
        book.close()
        original = source.read_bytes()
        result = app.call('legacy.file_write', {'path': 'input/source.xlsx', 'output': 'output/result.xlsx',
            'ops_json': json.dumps([operation])}, idempotency_key='rejected-file-plan')
        assert not result.ok, result.to_dict()
        assert result.error.code == code, result.to_dict()
        assert result.error.message and 'Legacy operation reported failure' not in result.error.message
        assert source.read_bytes() == original
        assert not (tmp_path / 'output/result.xlsx').exists()
    finally:
        app.store.close()


def test_relative_ops_file_is_anchored_to_workspace_and_never_reads_cwd(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    app = application(workspace)
    (workspace / 'fixture.csv').write_text('value\noriginal\n')
    def operations(value):
        return json.dumps([{'op': 'set_cell', 'row': 0, 'column': 'value', 'value': value}])
    (workspace / 'ops.json').write_text(operations('workspace operation'))
    (tmp_path / 'ops.json').write_text(operations('outside cwd operation'))
    monkeypatch.chdir(tmp_path)
    edited = app.call('legacy.file_write', {'path': 'fixture.csv', 'ops_file': 'ops.json', 'overwrite': True},
        idempotency_key='workspace-ops')
    assert edited.ok, edited.to_dict()
    assert (workspace / 'fixture.csv').read_text().strip() == 'value\nworkspace operation'
    (workspace / 'ops.json').unlink()
    missing = app.call('legacy.file_write', {'path': 'fixture.csv', 'ops_file': 'ops.json', 'overwrite': True},
        idempotency_key='missing-workspace-ops')
    assert not missing.ok
    assert 'outside cwd operation' not in (workspace / 'fixture.csv').read_text()


def test_ops_file_symlink_is_denied_before_worker(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    app = application(workspace)
    (workspace / 'fixture.csv').write_text('value\noriginal\n')
    (tmp_path / 'ops.json').write_text('[]')
    (workspace / 'ops.json').symlink_to(tmp_path / 'ops.json')
    from harness.files import service
    monkeypatch.setattr(service, 'call', lambda *args, **kwargs: pytest.fail('Forbidden ops reached worker'))
    result = app.call('legacy.file_write', {'path': 'fixture.csv', 'ops_file': 'ops.json', 'overwrite': True},
        idempotency_key='denied-ops')
    assert not result.ok and result.error.code == 'file_scope_denied'


def test_export_executes_in_private_workspace_before_atomic_publication(tmp_path, monkeypatch):
    app = application(tmp_path)
    requests = []
    from harness.files import service
    original = service.call
    def observe(name, arguments, workspace, query_executor=None):
        destination = Path(arguments['path'])
        requests.append((destination, Path(workspace)))
        assert destination.is_relative_to(workspace)
        assert not (tmp_path / 'output/export.csv').exists()
        result = original(name, arguments, workspace, query_executor)
        assert result.ok and destination.read_text() == 'value\n1\n'
        assert not (tmp_path / 'output/export.csv').exists()
        return result
    monkeypatch.setattr(service, 'call', observe)
    result = app.call('legacy.export_query_to_file', {
        'sql': 'SELECT 1 AS value', 'db': 'business', 'path': 'export.csv'},
        idempotency_key='export-path')
    assert result.ok, result.to_dict()
    assert requests[0][0] != tmp_path / 'output/export.csv'
    assert (tmp_path / 'output/export.csv').read_text() == 'value\n1\n'
    assert result.data['publication']['path'] == 'output/export.csv'
    assert result.data['meta']['source'] == 'business'
    assert result.evidence_ids
