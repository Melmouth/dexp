"""Exercise raw upload HTTP contracts with real repository and private bytes."""
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
import time

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from harness.persistence.connection import migration_context
from harness.product.artifacts import ArtifactRepository, FileObjects
from harness.product.document_routes import mount_document_routes
from harness.product.documents import DocumentProcessor, install_schema, parse_document
from harness.product.http_security import RequestBodyLimit
from harness.product.store import ProductError, ProductStore
from backend_test import env, signing, Providers, headers, session  # noqa: F401


def test_real_document_upload_http_extraction_download_and_format_contract(tmp_path):
    store = ProductStore(tmp_path / 'state')
    workspace = SimpleNamespace(id='main', profile='business', policy_version='1',
                                conversation_files_root=tmp_path / 'files')
    config = SimpleNamespace(state=tmp_path / 'state', workspace=lambda value: workspace if value == 'main' else None)
    store.ensure_workspace('main', 'tenant', 'alice', sources=())
    session = store.create_session('alice', workspace, 'codex', 'personal', 'Files')
    with migration_context(), store.db() as db:
        install_schema(db)
    jobs = []

    def allocate(**values):
        jobs.append(values['payload'])
        return {'task_id': 'job-' + str(len(jobs)), 'status': 'queued'}

    app = FastAPI()
    app.add_middleware(RequestBodyLimit)

    @app.exception_handler(ProductError)
    async def error(_request, exception):
        return JSONResponse({'detail': {'code': exception.code}}, status_code=exception.status)

    principal = lambda: SimpleNamespace(user_id='alice')
    repository = mount_document_routes(app, config, store, ArtifactRepository(store, FileObjects(tmp_path / 'objects')),
        principal, lambda identity, user: store.session(identity, user.user_id),
        create_job=allocate, authorize_action=lambda *_args, **_options: None)
    try:
        with TestClient(app) as client:
            formats = client.get('/api/v1/document-formats').json()
            assert {item['format'] for item in formats['formats']} == {'csv', 'xlsx', 'md', 'pdf'}
            assert next(item for item in formats['formats'] if item['format'] == 'pdf')['ocr'] is False
            path = '/api/v1/sessions/' + session['id'] + '/documents'
            assert client.post(path, params={'filename': 'notes.md'}, content=b'# Notes\nActual text').status_code == 422
            uploaded = client.post(path, params={'filename': 'notes.md'}, headers={'Idempotency-Key': 'one'},
                                   content=b'# Notes\nActual text')
            assert uploaded.status_code == 201
            document = uploaded.json()['document']
            assert document['extraction_status'] == 'queued'
            assert client.get(path).json()['documents'] == [document]
            assert client.get(document['url']).content == b'# Notes\nActual text'
            DocumentProcessor(repository, parser=parse_document).handle(jobs[0])
            assert client.get(document['extraction_url']).json()['segments'][1]['text'] == 'Actual text'
            assert client.get('/api/v1/documents/' + document['id']).json()['document']['extraction_status'] == 'ready'
            assert client.get(document['url']).headers['x-content-type-options'] == 'nosniff'
    finally:
        store.close()


def test_product_upload_concurrency_duplicate_and_named_reference_preserve_governance(env):
    from harness.product.app import create_product_app

    config,auth,token=env
    provider=Providers()
    observed=[]
    original=provider.send
    async def send(binding,message,emit):
        observed.append(message)
        return await original(binding,message,emit)
    provider.send=send
    app=create_product_app(config,authenticator=auth,provider_manager=provider)
    with TestClient(app,base_url='https://testserver',headers=headers(token())) as client:
        sid=session(client,token()).json()['id']
        url=f'/api/v1/sessions/{sid}/documents'
        def upload(key):
            return client.post(url,params={'filename':'analysis.md'},content=b'# Reusable input\nVersion originale.',
                               headers={'Idempotency-Key':key})
        with ThreadPoolExecutor(2) as pool:
            responses=list(pool.map(upload,('one','two')))
        assert sorted(response.status_code for response in responses)==[201,409],[
            response.text for response in responses]
        uploaded=next(response.json()['document'] for response in responses if response.status_code==201)
        duplicate=next(response.json()['detail'] for response in responses if response.status_code==409)
        assert duplicate['code']=='document_already_uploaded'
        assert duplicate['details']['document']['id']==uploaded['id']
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            current=client.get('/api/v1/documents/'+uploaded['id']).json()['document']
            if current['extraction_status'] in ('ready','failed'):
                break
            time.sleep(.02)
        assert current['extraction_status']=='ready',current
        submitted=client.post(f'/api/v1/sessions/{sid}/messages',json={
            'text':'Lis @{analysis.md}','idempotency_key':'read-reference'})
        assert submitted.status_code==202,submitted.text
        with app.state.product_store.read_db() as db:
            import json
            payload=json.loads(db.execute('SELECT content FROM product_task_context WHERE task_id=?',
                                         (submitted.json()['task_id'],)).fetchone()[0])
            assert payload['documents'][0]['id']==uploaded['id']
            assert payload['documents'][0]['sha256']==uploaded['sha256']
        missing=client.post(f'/api/v1/sessions/{sid}/messages',json={
            'text':'Lis @{introuvable.md}','idempotency_key':'missing-reference'})
        assert missing.status_code==400 and missing.json()['detail']['code']=='document_reference_not_found'
