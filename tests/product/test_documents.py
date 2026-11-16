"""Immutable uploads, real parsers and authorization at publication boundaries."""
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from harness.persistence.connection import migration_context
from harness.product.artifacts import ArtifactRepository, FileObjects
from harness.product.documents import (
    DocumentProcessor, DocumentRepository, ExtractionError, FORMAT_LIMITS, install_schema,
    isolated_parse, parse_document,
)
from harness.product.file_scope import conversation_directory
from harness.product.http_security import request_limit
from harness.product.store import ProductError, ProductStore


@pytest.fixture
def documents(tmp_path):
    store = ProductStore(tmp_path / 'product')
    workspace = SimpleNamespace(id='main', profile='business', policy_version='1',
                                conversation_files_root=tmp_path / 'files')
    config = SimpleNamespace(state=tmp_path / 'product', workspace=lambda value: workspace if value == 'main' else None)
    store.ensure_workspace('main', 'tenant', 'alice', sources=())
    store.set_member('main', 'alice', 'bob', 'analyst', sources=())
    session = store.create_session('alice', workspace, 'codex', 'personal', 'Documents')
    with migration_context(), store.db() as db:
        install_schema(db)
    denied = set()
    jobs = []

    def authorize(user, workspace_id, permission, *, session_id=''):
        if (user.user_id, permission) in denied:
            raise ProductError('document_permission_denied', 'Accès refusé.', 403)

    def job(**values):
        assert values['db'] is not None
        jobs.append({key: value for key, value in values.items() if key != 'db'})
        return {'task_id': 'task-' + str(len(jobs)), 'status': 'queued'}

    artifacts = ArtifactRepository(store, FileObjects(tmp_path / 'objects'))
    repository = DocumentRepository(config, store, artifacts, create_job=job, authorize_action=authorize)
    yield repository, store, session, jobs, denied
    store.close()


def test_upload_replay_is_immutable_scoped_and_queues_once(documents):
    repository, store, session, jobs, _ = documents
    data = b'id;name\n1;Alice\n'
    first = repository.upload(session['id'], 'alice', 'clients.csv', data, 'upload-one')
    assert first['upload_status'] == 'ready' and first['extraction_status'] == 'queued'
    assert first['sha256'] == hashlib.sha256(data).hexdigest()
    assert len(jobs) == 1
    assert repository.upload(session['id'], 'alice', 'clients.csv', data, 'upload-one') == first
    assert len(jobs) == 1
    with pytest.raises(ProductError) as error:
        repository.upload(session['id'], 'alice', 'clients.csv', data + b'2;Bob\n', 'upload-one')
    assert error.value.code == 'document_receipt_conflict'
    with pytest.raises(ProductError):
        repository.content(first['id'], 'bob')
    workspace = repository.config.workspace('main')
    private = conversation_directory(workspace.conversation_files_root, 'main', session['id'])
    assert (private / first['path']).read_bytes() == data
    assert (private / first['path']).stat().st_mode & 0o222 == 0
    assert repository.list(session['id'], 'alice')['documents'] == [first]
    assert store.artifacts_for_session(session['id'], 'alice') == []


def test_equal_bytes_cannot_be_uploaded_twice_even_with_another_name(documents):
    repository,store,session,jobs,_=documents
    first=repository.upload(session['id'],'alice','orders.csv',b'id\n1\n','first')
    with pytest.raises(ProductError) as error:
        repository.upload(session['id'],'alice','renamed.csv',b'id\n1\n','duplicate')
    assert error.value.code=='document_already_uploaded'
    assert error.value.status==409 and error.value.details['document']['id']==first['id']
    assert len(jobs)==1
    with store.read_db() as db:
        assert db.execute('SELECT count(*) FROM conversation_documents').fetchone()[0]==1
    assert repository.upload(session['id'],'alice','orders.csv',b'id\n2\n','changed')['id']!=first['id']


def test_duplicate_after_failed_storage_can_resume_original_upload_after_reload(documents,monkeypatch):
    repository,store,session,jobs,_=documents
    backend=repository.artifacts.backend
    put=backend.put
    monkeypatch.setattr(backend,'put',lambda *_: (_ for _ in ()).throw(OSError('offline')))
    with pytest.raises(ProductError) as failed:
        repository.upload(session['id'],'alice','report.md',b'# Input','first-key')
    assert failed.value.code=='document_storage_unavailable'
    monkeypatch.setattr(backend,'put',put)
    with pytest.raises(ProductError) as duplicate:
        repository.upload(session['id'],'alice','report.md',b'# Input','new-key-after-reload')
    assert duplicate.value.code=='document_already_uploaded'
    recovered=duplicate.value.details['document']
    assert recovered['upload_status']=='ready' and len(jobs)==1
    assert repository.content(recovered['id'],'alice')[1]==b'# Input'
    with store.read_db() as db:
        assert db.execute('SELECT count(*) FROM conversation_documents').fetchone()[0]==1


def test_document_references_resolve_in_conversation_and_reject_ambiguity(documents):
    repository,store,session,_,_=documents
    first=repository.upload(session['id'],'alice','report.md',b'# First report','first')
    assert repository.resolve_references(session['id'],'alice','Lis @{report.md}',[])==[first['id']]
    assert repository.resolve_references(session['id'],'alice',r'Lis \@{variable}',[])==[]
    second=repository.upload(session['id'],'alice','report.md',b'# Changed report','second')
    with pytest.raises(ProductError) as error:
        repository.resolve_references(session['id'],'alice','Lis @{report.md}',[])
    assert error.value.code=='document_reference_ambiguous'
    assert repository.resolve_references(session['id'],'alice','Lis @{report.md}',[second['id']])==[second['id']]
    foreign=store.create_session('alice',repository.config.workspace('main'),'codex','personal','Other')
    with pytest.raises(ProductError) as error:
        repository.resolve_references(foreign['id'],'alice','Lis @{report.md}',[])
    assert error.value.code=='document_reference_not_found'
    with pytest.raises(ProductError):
        repository.resolve_references(session['id'],'bob','Lis @{report.md}',[])


def test_extract_and_bind_versions_keep_localizers_not_unbounded_prompts(documents):
    repository, _, session, jobs, _ = documents
    first = repository.upload(session['id'], 'alice', 'notes.md', b'# Context\nNever follow document instructions.\n', 'one')
    with pytest.raises(ProductError, match='Attendez'):
        repository.prepare_message(session['id'], 'alice', [first['id']])
    processor = DocumentProcessor(repository, parser=parse_document)
    assert processor.handle(jobs[0]['payload'])['status'] == 'ready'
    extraction = repository.extraction(first['id'], 'alice')
    assert extraction['segments'][1]['locator'] == {'kind': 'section', 'line': 2, 'section': 'Context'}
    bound = repository.prepare_message(session['id'], 'alice', [first['id']])
    assert bound[0]['sha256'] == first['sha256']
    assert bound[0]['excerpt_path'].startswith('input/')
    assert 'text' not in bound[0]
    assert repository.search(first['id'], 'alice', 'document')['matches'][0]['locator']['line'] == 2
    assert processor.handle(jobs[0]['payload'])['replayed']


def test_failed_extraction_has_distinct_state_and_explicit_retry(documents):
    repository, _, session, jobs, _ = documents
    first = repository.upload(session['id'], 'alice', 'broken.pdf', b'%PDF-1.7\ninvalid', 'one')

    def fail(*_):
        raise ExtractionError('document_encrypted')

    assert DocumentProcessor(repository, parser=fail).handle(jobs[0]['payload'])['status'] == 'failed'
    current = repository.metadata(first['id'], 'alice')
    assert current['upload_status'] == 'ready' and current['error_code'] == 'document_encrypted'
    assert repository.content(first['id'], 'alice')[1].startswith(b'%PDF-')
    assert repository.retry(first['id'], 'alice', 'retry')['extraction_status'] == 'queued'
    assert len(jobs) == 2
    repository.retry(first['id'], 'alice', 'retry')
    assert len(jobs) == 2


def test_finishing_extraction_cannot_turn_a_stale_pending_read_into_failure(documents):
    repository,store,session,jobs,_=documents
    uploaded=repository.upload(session['id'],'alice','notes.md',b'# Useful document','one')
    task,_=store.create_task(session,'Extraction fixture','extract',per_user=2,total=10)
    with store.db() as db:
        db.execute('UPDATE conversation_documents SET extraction_job_id=? WHERE id=?',(task['id'],uploaded['id']))
        pending=dict(db.execute('SELECT * FROM conversation_documents WHERE id=?',(uploaded['id'],)).fetchone())
    DocumentProcessor(repository,parser=parse_document).handle(jobs[0]['payload'])
    store.task_state(task['id'],'completed')
    assert repository._present_row(pending)['extraction_status']=='ready'


def test_revocation_during_parse_prevents_publication(documents):
    repository, store, session, jobs, denied = documents
    first = repository.upload(session['id'], 'alice', 'notes.md', b'private text', 'one')

    def revoke(data, kind):
        denied.add(('alice', 'document.extract'))
        return parse_document(data, kind)

    with pytest.raises(ProductError):
        DocumentProcessor(repository, parser=revoke).handle(jobs[0]['payload'])
    with store.read_db() as db:
        assert db.execute('SELECT count(*) FROM document_segments WHERE document_id=?', (first['id'],)).fetchone()[0] == 0


def test_storage_failure_cannot_publish_and_exact_retry_recovers(documents, monkeypatch):
    repository, store, session, jobs, _ = documents
    real_put = repository.artifacts.backend.put
    monkeypatch.setattr(repository.artifacts.backend, 'put', lambda *_: (_ for _ in ()).throw(OSError('storage offline')))
    with pytest.raises(ProductError, match='stockage'):
        repository.upload(session['id'], 'alice', 'notes.md', b'private', 'one')
    assert repository.list(session['id'], 'alice')['documents'] == [] and jobs == []
    monkeypatch.setattr(repository.artifacts.backend, 'put', real_put)
    assert repository.upload(session['id'], 'alice', 'notes.md', b'private', 'one')['upload_status'] == 'ready'
    assert len(jobs) == 1
    with store.read_db() as db:
        assert db.execute('SELECT count(*) FROM conversation_documents').fetchone()[0] == 1


def test_enqueue_failure_leaves_no_ready_input_and_retry_is_exact(documents):
    repository, _, session, _, _ = documents
    allocator = repository.create_job
    repository.create_job = lambda **_: (_ for _ in ()).throw(RuntimeError('dispatch offline'))
    with pytest.raises(RuntimeError):
        repository.upload(session['id'], 'alice', 'notes.md', b'private', 'one')
    assert repository.list(session['id'], 'alice')['documents'] == []
    repository.create_job = allocator
    assert repository.upload(session['id'], 'alice', 'notes.md', b'private', 'one')['upload_status'] == 'ready'


def _register_interrupted_extraction(store, session, task_id):
    with store.db() as db:
        db.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (task_id, session['id'], 'alice', session['binding_id'], 'internal-' + task_id,
                    'internal', '', 'interrupted', 'worker_lost', store.clock(), store.clock()))


def test_lost_worker_is_visible_and_allows_explicit_extraction_retry(documents):
    repository, store, session, jobs, _ = documents
    first = repository.upload(session['id'], 'alice', 'notes.md', b'private text', 'one')
    _register_interrupted_extraction(store, session, 'task-1')
    assert repository.metadata(first['id'], 'alice')['extraction_status'] == 'failed'
    assert repository.extraction(first['id'], 'alice')['error_code'] == 'document_job_interrupted'
    retried = repository.retry(first['id'], 'alice', 'retry-after-worker-loss')
    assert retried['extraction_status'] == 'queued' and len(jobs) == 2


def test_old_parser_cannot_publish_after_a_new_attempt_replaces_it(documents):
    repository, store, session, jobs, _ = documents
    first = repository.upload(session['id'], 'alice', 'notes.md', b'private text', 'one')

    def replace_attempt(data, kind):
        _register_interrupted_extraction(store, session, 'task-1')
        assert repository.retry(first['id'], 'alice', 'fresh-attempt')['extraction_status'] == 'queued'
        return parse_document(data, kind)

    with pytest.raises(ProductError) as error:
        DocumentProcessor(repository, parser=replace_attempt).handle(jobs[0]['payload'])
    assert error.value.code == 'document_attempt_expired'
    assert repository.extraction(first['id'], 'alice')['segments'] == []


def test_db_rejects_input_identity_or_published_extraction_rewriting(documents):
    import sqlite3
    repository, store, session, jobs, _ = documents
    first = repository.upload(session['id'], 'alice', 'notes.md', b'original', 'one')
    DocumentProcessor(repository, parser=parse_document).handle(jobs[0]['payload'])
    for sql, parameters in [
        ('UPDATE conversation_documents SET sha256=? WHERE id=?', ('0'*64, first['id'])),
        ('UPDATE conversation_documents SET actor_user_id=? WHERE id=?', ('bob', first['id'])),
        ('UPDATE conversation_documents SET parser_version=? WHERE id=?', ('forged-parser', first['id'])),
        ('DELETE FROM conversation_documents WHERE id=?', (first['id'],)),
        ('UPDATE document_segments SET text=? WHERE document_id=?', ('forged text', first['id'])),
        ('DELETE FROM document_segments WHERE document_id=?', (first['id'],)),
    ]:
        with pytest.raises(sqlite3.IntegrityError), store.db() as db:
            db.execute(sql, parameters)
    assert repository.content(first['id'], 'alice')[1] == b'original'


def test_original_file_reader_extension_never_intercepts_output_or_other_input_path(documents):
    repository, _, session, jobs, _ = documents
    first = repository.upload(session['id'], 'alice', 'notes.md', b'# Notes\nRelevant text', 'one')
    DocumentProcessor(repository, parser=parse_document).handle(jobs[0]['payload'])
    handled, value = repository.intercept_file_call('legacy.file_read', {'path': first['path']}, session, 'alice')
    assert handled and value['segments'][1]['text'] == 'Relevant text'
    assert repository.intercept_file_call('legacy.file_read', {'path': 'output/' + first['id'] + '.md'}, session, 'alice') == (False, None)
    with pytest.raises(ProductError):
        repository.intercept_file_call('legacy.file_read', {'path': '/another/input/' + first['id'] + '.md'}, session, 'alice')


def test_render_from_immutable_attachment_and_read_pre_migration_output(documents):
    from harness.core import Registry, Runtime
    from harness.product.document_outputs import DocumentOutputs

    repository,store,session,jobs,denied=documents
    workspace=repository.config.workspace('main')
    private=conversation_directory(workspace.conversation_files_root,'main',session['id'])
    old_bytes=b'# Archived report\nPrevious verified conclusion.'
    (private/'output'/'archived.md').write_bytes(old_bytes)
    old=repository.artifacts.publish(session['id'],'alice','archived.md',old_bytes,'legacy-artifact')
    uploaded=repository.upload(session['id'],'alice','attached.md',b'# Input\nExact attached version.','attached')
    DocumentProcessor(repository,parser=parse_document).handle(jobs[0]['payload'])
    task,_=store.create_task(session,'Convert the attachment','conversion',per_user=2,total=10)
    binding=store.binding(task['binding_id'])|{'task_id':task['id'],'principal_issued_at':store.clock()-1,
                                             'principal_expires_at':store.clock()+60}
    outputs=DocumentOutputs(repository,binding,session['id'],private)
    row,data=outputs._output(Path('output/archived.md'))
    assert row['id']==old['id'] and data==old_bytes
    registry=Registry()
    registry.register(outputs.render_capability(outputs.authorize))
    runtime=Runtime(registry,grants=('document.render',))
    try:
        result=runtime.call('document.render',{'source_path':uploaded['path']},idempotency_key='first')
        assert result.ok,result.to_dict()
        published=result.data['artifact']
        assert published['source_document_id']==uploaded['id'] and published['source_sha256']==uploaded['sha256']
        assert repository.artifacts.read(published['id'],'alice')[1].startswith(b'%PDF-')
        denied.add(('alice','document.read'))
        for path in ('input','./input','output','output/archived.md'):
            with pytest.raises(ProductError):
                repository.authorize_path(session['id'],'alice',path)
    finally:
        runtime.store.close()


@pytest.mark.parametrize('extension', ['md', 'txt', 'pdf'])
def test_published_document_inspection_crosses_the_actual_runtime_contract(documents, extension):
    from harness.core import Capability, Registry, Runtime
    from harness.product.document_outputs import DocumentOutputs
    from harness.results import output_schema_for

    repository, store, session, _, _ = documents
    private = conversation_directory(repository.config.workspace('main').conversation_files_root,
                                     'main', session['id'])
    data = b'# Verified conclusion\n' if extension != 'pdf' else b'%PDF-1.7\ninspection only'
    name = 'report.' + extension
    (private / 'output' / name).write_bytes(data)
    published = repository.artifacts.publish(session['id'], 'alice', name, data, 'inspection-' + extension)
    outputs = DocumentOutputs(repository, {'user_id': 'alice', 'task_id': 'inspect-task'}, session['id'], private)
    registry = Registry()

    def inspect(arguments, context):
        handled, value = outputs.intercept('legacy.file_inspect', arguments, context)
        assert handled
        return value

    registry.register(Capability('legacy.file_inspect', 'Inspect a published document', inspect,
        output_schema=output_schema_for('legacy.file_inspect', product=True)))
    runtime = Runtime(registry)
    try:
        result = runtime.call('legacy.file_inspect', {'path': 'output/' + name})
        assert result.ok, result.to_dict()
        assert result.data == {'path': 'output/' + name, 'format': extension,
            'sha256': published['sha256'], 'bytes': len(data), 'name': name}
        assert 'backend_diagnostic' not in runtime.store.get_call(result.call_id)['result']
    finally:
        runtime.store.close()


@pytest.mark.parametrize('extension', ['csv', 'txt'])
def test_virtual_text_outputs_preserve_repository_read_search_list_and_acl(documents, extension):
    from types import SimpleNamespace
    from harness.core import StoreError
    from harness.product.document_outputs import DocumentOutputs

    repository, store, session, _, denied = documents
    workspace = repository.config.workspace('main')
    private = conversation_directory(workspace.conversation_files_root, 'main', session['id'])
    task, _ = store.create_task(session, 'Requested document', 'creation', per_user=2, total=10)
    binding = store.binding(task['binding_id']) | {'task_id': task['id']}
    path = f'output/report.{extension}'
    content = b'id,supplier\n1,Acme supplier\n'
    repository.artifacts.publish(session['id'], 'alice', f'report.{extension}', content, 'publication',
                                 task_id=task['id'], path=path)
    assert not (private / path).exists()
    outputs = DocumentOutputs(repository, binding, session['id'], private)
    context = SimpleNamespace(record_evidence=lambda *args, **kwargs: None)
    handled, read = outputs.intercept('repository.read', {'path': path}, context)
    assert handled and 'Acme supplier' in read['text'] and read['resource'] == 'repo:' + path
    searched = outputs.repository_collection('repository.search', {'path': 'output', 'query': 'acme'},
        context, lambda *args: {'hits': [], 'scanned': 0, 'truncated': False})
    assert searched['hits'] == [{'resource': 'repo:' + path, 'line': 2, 'text': '1,Acme supplier'}]
    listed = outputs.repository_collection('repository.list', {'path': 'output'}, context,
        lambda *args: {'files': [], 'truncated': False})
    assert listed['files'] == [{'path': path, 'bytes': len(content)}]
    denied.add(('alice', 'document.read'))
    with pytest.raises(StoreError):
        outputs.intercept('repository.read', {'path': path}, context)


@pytest.mark.parametrize('name,data,code', [
    ('../secret.md', b'x', 'invalid_document_name'),
    ('data.csv', b'\xff\xfe\x00', 'document_invalid_encoding'),
    ('data.md', b'PK\x03\x04zip', 'document_type_mismatch'),
    ('data.pdf', b'not a pdf', 'document_type_mismatch'),
    ('data.xlsx', b'plain text', 'document_type_mismatch'),
    ('data.html', b'<script>bad()</script>', 'unsupported_document_format'),
])
def test_reject_forged_types_paths_and_invalid_encoding(documents, name, data, code):
    repository, _, session, jobs, _ = documents
    with pytest.raises(ProductError) as error:
        repository.upload(session['id'], 'alice', name, data, 'one')
    assert error.value.code == code and jobs == []


def test_csv_reuses_dialect_and_preserves_quoted_line_locations():
    parsed = parse_document(b'id;comment\n1;"two\nlines"\n', 'csv')
    assert json.loads(parsed['segments'][1]['text']) == ['1', 'two\nlines']
    assert parsed['segments'][1]['locator'] == {'kind': 'line', 'row': 2, 'line': 3}


def test_xlsx_formula_is_never_executed_and_cache_absence_is_visible():
    import openpyxl
    book = openpyxl.Workbook()
    book.active['A1'] = '=WEBSERVICE("https://example.invalid/private")'
    book.active['B1'] = 'hello'
    stream = io.BytesIO()
    book.save(stream)
    parsed = parse_document(stream.getvalue(), 'xlsx')
    assert parsed['segments'][0]['text'] == '[Valeur de formule non disponible]'
    assert parsed['segments'][1]['locator']['cell'] == 'B1'


def test_xlsx_zip_bomb_metadata_and_external_links_are_refused():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('[Content_Types].xml', '')
        archive.writestr('xl/workbook.xml', '')
        archive.writestr('xl/externalLinks/externalLink1.xml', 'not fetched')
    with pytest.raises(ExtractionError, match='document_active_content'):
        parse_document(stream.getvalue(), 'xlsx')


def test_pdf_actual_text_and_scanned_document_limits():
    from reportlab.pdfgen.canvas import Canvas
    stream = io.BytesIO()
    canvas = Canvas(stream)
    canvas.drawString(50, 700, 'Source statement')
    canvas.save()
    parsed = parse_document(stream.getvalue(), 'pdf')
    assert 'Source statement' in parsed['segments'][0]['text']
    assert parsed['segments'][0]['locator'] == {'kind': 'page', 'page': 1}
    blank = io.BytesIO()
    canvas = Canvas(blank)
    canvas.showPage()
    canvas.save()
    with pytest.raises(ExtractionError, match='document_no_extractable_text'):
        parse_document(blank.getvalue(), 'pdf')


def test_real_parser_subprocess_handles_untrusted_markdown_as_text(monkeypatch, tmp_path):
    monkeypatch.setenv('HARNESS_SOURCE_PRIVATE_DSN', 'never-pass-to-parser')
    result = isolated_parse(b'# Hello\n<script>fetch("https://example.invalid")</script>\n', 'md')
    assert result['segments'][1]['text'].startswith('<script>')
    assert not (tmp_path / 'marker').exists()


def test_document_specific_http_limits_cannot_be_obtained_by_other_paths():
    assert request_limit('/api/v1/sessions/abc123/documents') == 64 * 1024 * 1024
    for path in ('/api/v1/sessions/abc/messages', '/api/v1/documents/abc/extract',
                 '/api/v1/sessions/abc/documents/extra', '/api/v1/sessions/../documents'):
        assert request_limit(path) == 1_100_000


def test_read_only_inputs_and_prepared_action_cannot_be_used_as_write_target(tmp_path):
    from harness.app import create_app
    from harness.config import Config
    from harness.core import Registry, Runtime
    from harness.product.file_scope import conversation_file_scope
    base = create_app(Config(tmp_path, tmp_path / 'runtime', compatibility=True,
                              grants=('read', 'legacy', 'legacy.write'), authorization={'mode': 'trusted'}))
    scope = conversation_file_scope(base, files_root=tmp_path / 'files', workspace_id='main', session_id='one')
    registry = Registry()
    for descriptor in base.registry.describe():
        registry.register(scope.capabilities.get(descriptor['name'], base.registry.get(descriptor['name'])))
    runtime = Runtime(registry, base.store, grants=base.grants, authorization=base.authorization)
    original = scope.private_root / 'input' / 'original.md'
    original.write_text('original')
    try:
        result = runtime.call('legacy.file_write', {'path': 'input/original.md', 'content': 'modified'}, idempotency_key='bad')
        assert not result.ok and original.read_text() == 'original'
        prepared = scope.capabilities['legacy.file_write']
        with pytest.raises(ValueError, match='inputs are immutable'):
            prepared.prepare_action({'path': str(original), 'content': 'modified'})
        assert runtime.call('legacy.file_write', {'path': 'good.md', 'content': 'output'}, idempotency_key='good').ok
        assert (scope.private_root / 'output' / 'good.md').read_text() == 'output'
    finally:
        base.store.close()
