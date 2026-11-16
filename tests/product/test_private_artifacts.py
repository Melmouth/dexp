"""Artifact publication, integrity, sharing and revocation use current ACLs."""
from io import BytesIO
from types import SimpleNamespace

import pytest

from harness.product.artifacts import ArtifactRepository, FileObjects, ObjectStorageConfig, S3Objects,filesystem_identity
from harness.product.store import ProductError, ProductStore


@pytest.fixture
def artifacts(tmp_path):
    store=ProductStore(tmp_path/'state')
    workspace=SimpleNamespace(id='main',policy_version='1',profile='business')
    store.ensure_workspace('main','tenant','alice',sources=('warehouse',))
    store.set_member('main','alice','bob','analyst',sources=('warehouse',))
    session=store.create_session('alice',workspace,'codex','personal','Analyse privée')
    backend=FileObjects(tmp_path/'objects')
    try:
        yield store,session,ArtifactRepository(store,backend),backend
    finally:store.close()


def test_private_publication_replay_share_and_revoke(artifacts):
    store,session,repository,_=artifacts
    item=repository.publish(session['id'],'alice','résultat.csv',b'id,total\n1,42\n','approved-receipt')
    assert repository.publish(session['id'],'alice','résultat.csv',b'id,total\n1,42\n','approved-receipt')['id']==item['id']
    assert repository.read(item['id'],'alice')[1]==b'id,total\n1,42\n'
    with pytest.raises(ProductError):repository.read(item['id'],'bob')
    share=store.share_session(session['id'],'alice','bob','reader')
    assert store.artifacts_for_session(session['id'],'bob')[0]['id']==item['id']
    assert repository.read(item['id'],'bob')[1]
    store.share_session(session['id'],'alice','bob','reader',expected_revision=share['revision'],active=False)
    with pytest.raises(ProductError):repository.read(item['id'],'bob')
    with pytest.raises(ProductError):store.artifacts_for_session(session['id'],'bob')


def test_failed_or_tampered_upload_never_becomes_a_valid_document(artifacts):
    store,session,repository,backend=artifacts
    class Failed:
        def put(self,*args):raise ConnectionError('offline')
    broken=ArtifactRepository(store,Failed())
    with pytest.raises(ConnectionError):broken.publish(session['id'],'alice','result.csv',b'original','first')
    assert store.artifacts_for_session(session['id'],'alice')==[]
    item=repository.publish(session['id'],'alice','result.csv',b'original','first')
    (backend.root/item['object_key']).write_bytes(b'changed!')
    with pytest.raises(ProductError) as failure:repository.read(item['id'],'alice')
    assert failure.value.code=='artifact_integrity_failed'
    with pytest.raises(ProductError):repository.publish(session['id'],'alice','result.csv',b'other','first')


def test_revocation_during_object_download_withholds_bytes(artifacts):
    store,session,repository,backend=artifacts
    item=repository.publish(session['id'],'alice','result.csv',b'restricted','one')
    store.share_session(session['id'],'alice','bob','reader')
    class Revoking:
        def get(self,key,maximum):
            store.set_member('main','alice','bob','analyst',sources=('warehouse',),expected_revision=1,active=False)
            return backend.get(key,maximum)
    with pytest.raises(ProductError):ArtifactRepository(store,Revoking()).read(item['id'],'bob')


def test_revocation_during_upload_cannot_publish_a_ready_reference(artifacts):
    store,session,_,backend=artifacts
    store.share_session(session['id'],'alice','bob','contributor')
    class Revoking:
        def put(self,key,data):
            backend.put(key,data)
            store.set_member('main','alice','bob','analyst',sources=('warehouse',),expected_revision=1,active=False)
    with pytest.raises(ProductError):
        ArtifactRepository(store,Revoking()).publish(session['id'],'bob','result.csv',b'private','upload')
    assert store.artifacts_for_session(session['id'],'alice')==[]
    with store.read_db() as db:
        assert db.execute('SELECT status FROM private_artifacts').fetchone()[0]=='staged'


def test_file_object_keys_and_immutable_bytes(artifacts):
    _,_,_,backend=artifacts
    for key in ('../secret','/tmp/leak','a'*31,'A'*32):
        with pytest.raises(ValueError):backend.put(key,b'data')
    key='a'*32
    backend.put(key,b'first')
    with pytest.raises(FileExistsError):backend.put(key,b'replaced')
    assert backend.get(key,5)==b'first'


def test_s3_adapter_never_returns_bucket_urls_or_secrets():
    class Client:
        def __init__(self):self.objects={};self.calls=[]
        def put_object(self,**kwargs):
            self.calls.append(kwargs)
            self.objects[kwargs['Key']]=kwargs['Body']
        def get_object(self,**kwargs):
            body=self.objects[kwargs['Key']]
            return {'ContentLength':len(body),'Body':BytesIO(body)}
        def delete_object(self,**kwargs):del self.objects[kwargs['Key']]
    client=Client();backend=S3Objects(ObjectStorageConfig(driver='s3',bucket='private-test-bucket'),client=client)
    backend.put('a'*32,b'content')
    assert client.calls[0]['IfNoneMatch']=='*'
    assert client.calls[0]['ServerSideEncryption']=='AES256'
    assert 'ACL' not in client.calls[0]
    assert backend.get('a'*32,7)==b'content'


def test_invalid_storage_endpoints_and_names_are_rejected(artifacts):
    _,session,repository,_=artifacts
    for endpoint in ('http://storage.test','https://user:credential@storage.test','https://storage.test/?key=private'):
        with pytest.raises(ValueError):ObjectStorageConfig(driver='s3',bucket='test-bucket',endpoint=endpoint)
    for name in ('../result.csv','x\\private.txt','header\ninjection'):
        with pytest.raises(ProductError):repository.publish(session['id'],'alice',name,b'data','key')


def test_shared_storage_identity_is_atomic_and_refuses_private_local_fallback(artifacts,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    store,_,_,_=artifacts
    root=tmp_path/'shared'
    with ThreadPoolExecutor(8) as workers:
        identities=list(workers.map(lambda _:filesystem_identity(root),range(32)))
    assert len(set(identities))==1
    store.admit_storage_location('files',identities[0])
    store.admit_storage_location('files',identities[0])
    with pytest.raises(ProductError) as failure:
        store.admit_storage_location('files',filesystem_identity(tmp_path/'unshared'))
    assert failure.value.code=='shared_storage_required'
