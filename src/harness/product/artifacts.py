"""Private object storage; access always follows current conversation rights.

Object bytes are published before a ready database reference. A failed upload
or database commit cannot manufacture a downloadable artifact. No public bucket
URLs or source credentials are returned to a model or browser.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

from .transactions import operation

def _error(code, message, status):
    from .store import ProductError
    return ProductError(code, message, status)


@dataclass(frozen=True)
class ObjectStorageConfig:
    driver: str = 'filesystem'
    root: str | None = None
    bucket: str | None = None
    prefix: str = 'harness/'
    endpoint: str | None = None
    region: str | None = None
    max_bytes: int = 64 * 1024 * 1024

    def __post_init__(self):
        if self.driver not in ('filesystem','s3') or type(self.max_bytes) is not int or not 1 <= self.max_bytes <= 256 * 1024 * 1024:
            raise ValueError('Invalid private object storage configuration')
        if self.driver == 's3' and (not self.bucket or not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]',self.bucket)):
            raise ValueError('A private object bucket is required')
        if not isinstance(self.prefix,str) or not re.fullmatch(r'[a-zA-Z0-9/_-]{0,128}',self.prefix) or '..' in self.prefix:
            raise ValueError('Invalid object prefix')
        if self.endpoint:
            url=urlsplit(self.endpoint)
            if url.scheme!='https' or not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in ('','/'):
                raise ValueError('Object storage endpoint requires credential-free HTTPS')


def _key(value):
    if not isinstance(value,str) or not re.fullmatch(r'[a-f0-9]{32}',value):
        raise ValueError('Invalid private object key')
    return value


def filesystem_identity(root):
    """Reject accidental private local fallbacks on another worker host."""
    root=Path(root)
    if root.is_symlink():raise ValueError('Private storage root cannot be a symlink')
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    marker=root/'.harness-storage-id'
    temporary=root/('.storage-'+uuid4().hex)
    try:
        descriptor=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(descriptor,'w') as stream:
            stream.write(uuid4().hex);stream.flush();os.fsync(stream.fileno())
        try:os.link(temporary,marker,follow_symlinks=False)
        except FileExistsError:pass
    finally:temporary.unlink(missing_ok=True)
    descriptor=os.open(marker,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(descriptor,'r') as stream:
        identity=stream.read(33)
    if not re.fullmatch(r'[a-f0-9]{32}',identity):
        raise ValueError('Invalid private storage identity marker')
    return identity


class FileObjects:
    def __init__(self, root):
        root=Path(root)
        if root.is_symlink():
            raise ValueError('Private object root cannot be a symlink')
        root.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.root=root.resolve()

    def put(self,key,data):
        target=self.root/_key(key)
        temporary=self.root/('.'+uuid4().hex)
        try:
            fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,'wb') as stream:
                stream.write(data);stream.flush();os.fsync(stream.fileno())
            # An immutable key cannot overwrite an existing object's bytes.
            os.link(temporary,target,follow_symlinks=False)
            fd=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)

    def get(self,key,maximum):
        target=self.root/_key(key)
        try:
            fd=os.open(target,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,'rb') as stream:
                import stat
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError('Private object is not a regular file')
                data=stream.read(maximum+1)
        except OSError:
            raise _error('artifact_unavailable','Ce document est indisponible.',503) from None
        if len(data)>maximum:
            raise _error('artifact_integrity_failed','Le document ne correspond pas à sa version enregistrée.',503)
        return data

    def delete(self,key):
        (self.root/_key(key)).unlink(missing_ok=True)


class S3Objects:
    def __init__(self,config,*,client=None):
        self.config=config
        if client is None:
            import boto3
            from botocore.config import Config
            client=boto3.client('s3',endpoint_url=config.endpoint,region_name=config.region,
                config=Config(connect_timeout=5,read_timeout=30,retries={'max_attempts':2}))
        self.client=client

    def put(self,key,data):
        try:
            self.client.put_object(Bucket=self.config.bucket,Key=self.config.prefix+_key(key),Body=data,
                ContentType='application/octet-stream',ServerSideEncryption='AES256',IfNoneMatch='*')
        except Exception as error:
            if getattr(error,'response',{}).get('ResponseMetadata',{}).get('HTTPStatusCode')==412:
                raise FileExistsError('Private object already exists') from None
            raise

    def get(self,key,maximum):
        try:
            response=self.client.get_object(Bucket=self.config.bucket,Key=self.config.prefix+_key(key))
            body=response['Body']
            try:
                if response['ContentLength']>maximum:
                    raise ValueError('Object size mismatch')
                return body.read(maximum+1)
            finally:body.close()
        except Exception:
            raise _error('artifact_unavailable','Ce document est indisponible.',503) from None

    def delete(self,key):
        self.client.delete_object(Bucket=self.config.bucket,Key=self.config.prefix+_key(key))


class ArtifactMixin:
    def _artifact_access(self,db,session_id,actor,*,write=False,iam_in_transaction=None):
        row=db.execute('SELECT * FROM sessions WHERE id=?',(session_id,)).fetchone()
        if row is None:
            raise _error('not_found','Conversation introuvable.',404)
        if self._workspace_row(db,row['workspace_id']) is not None:
            self._lock_workspace(db,row['workspace_id'],exclusive=False)
        row=self._visible_session_row(db,session_id,actor,iam_in_transaction=iam_in_transaction)
        return self._session_access(db,row,actor,write=write,iam_in_transaction=iam_in_transaction)

    def _artifacts_init(self,db):
        db.executescript('''CREATE TABLE IF NOT EXISTS private_artifacts(
            id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES sessions(id),
            actor_user_id TEXT NOT NULL,name TEXT NOT NULL,object_key TEXT NOT NULL UNIQUE,
            sha256 TEXT NOT NULL,bytes INTEGER NOT NULL,status TEXT NOT NULL,
            receipt_key TEXT NOT NULL,created_at REAL NOT NULL,UNIQUE(session_id,receipt_key));
            CREATE INDEX IF NOT EXISTS artifact_session ON private_artifacts(session_id,status);''')

    def artifacts_for_session(self,session_id,actor):
        self.authorize_session(session_id,actor)
        with self.read_db() as db:
            rows=db.execute("SELECT * FROM private_artifacts WHERE session_id=? AND status='ready' ORDER BY created_at,id",
                            (session_id,)).fetchall()
            result=[artifact_dto(row) for row in rows]
        self.authorize_session(session_id,actor)
        return result


def artifact_dto(row):
    fields = ('id', 'name', 'sha256', 'bytes', 'status', 'created_at', 'task_id',
              'path', 'path_version', 'media_type', 'source_document_id', 'source_artifact_id', 'source_sha256')
    return {field: row[field] for field in fields if field in row.keys() and row[field] is not None} | {
        'url': '/api/v1/artifacts/' + row['id'] + '/content'}


_NO_PRECONDITION = object()


class ArtifactRepository:
    def __init__(self,store,backend,*,maximum=64*1024*1024):
        self.store,self.backend,self.maximum=store,backend,maximum

    @operation(actor='actor')
    def publish(self,session_id,actor,name,data,receipt_key,*,task_id=None,path=None,media_type=None,
                source_document_id=None,source_artifact_id=None,source_sha256=None,validate=None,
                previous_sha256=_NO_PRECONDITION, legacy_sha256=None, commit_guard=None):
        if (not isinstance(name,str) or not name or len(name)>255 or any(c in name for c in '/\\')
                or any(ord(c)<32 for c in name) or not isinstance(data,bytes) or len(data)>self.maximum
                or not isinstance(receipt_key,str) or not 1<=len(receipt_key)<=256):
            raise _error('invalid_artifact','Document invalide ou trop volumineux.',400)
        if source_document_id and source_artifact_id:
            raise ValueError('An artifact has one immutable source')
        if validate:
            validate()
        self.store.authorize_session(session_id,actor,write=True)
        digest=hashlib.sha256(data).hexdigest()
        provenance = {'task_id': task_id, 'path': path, 'media_type': media_type,
                      'source_document_id': source_document_id, 'source_artifact_id': source_artifact_id,
                      'source_sha256': source_sha256}
        if path is not None:
            return self._publish_version(session_id,actor,name,data,digest,receipt_key,provenance,
                                         validate,previous_sha256,legacy_sha256,commit_guard)
        with self.store.db() as db:
            self.store._artifact_access(db,session_id,actor,write=True)
            old=db.execute('SELECT * FROM private_artifacts WHERE session_id=? AND receipt_key=?',(session_id,receipt_key)).fetchone()
            if old:
                if (old['sha256']!=digest or old['name']!=name or old['actor_user_id']!=actor
                        or any(old[k]!=value for k,value in provenance.items() if old[k] is not None)):
                    raise _error('artifact_conflict','Cette publication correspond à un autre document.',409)
                identity,key=old['id'],old['object_key']
            else:
                identity,key=uuid4().hex,uuid4().hex
                db.execute('''INSERT INTO private_artifacts
                    (id,session_id,actor_user_id,name,object_key,sha256,bytes,status,receipt_key,created_at,
                     task_id,path,media_type,source_document_id,source_artifact_id,source_sha256)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (identity,session_id,actor,name,key,digest,len(data),'staged',receipt_key,self.store.clock(),
                     *provenance.values()))
        try:
            if old is None or old['status'] != 'ready':
                try:
                    self.backend.put(key,data)
                except FileExistsError:
                    pass
            self.store.authorize_session(session_id,actor,write=True)
            if self.backend.get(key,len(data))!=data:
                raise _error('artifact_integrity_failed','La publication du document a échoué.',503)
        except ValueError:
            raise _error('artifact_storage_unavailable','Le stockage du document est indisponible.',503) from None
        if validate:
            validate()
        with self.store.db() as db:
            self.store._artifact_access(db,session_id,actor,write=True)
            db.execute("UPDATE private_artifacts SET status='ready' WHERE id=? AND status='staged'",(identity,))
            row=db.execute('SELECT * FROM private_artifacts WHERE id=?',(identity,)).fetchone()
        return dict(row)|artifact_dto(row)

    def _publish_version(self,session_id,actor,name,data,digest,receipt_key,provenance,validate,previous,legacy,commit_guard):
        """Verify immutable bytes before atomically advancing the conversation path."""
        identity,key=uuid4().hex,uuid4().hex
        path=provenance['path']
        if (not isinstance(path,str) or not path.startswith('output/') or Path(path).name!=name
                or any(part.startswith('.') for part in Path(path).parts)):
            raise _error('invalid_artifact','La destination du document est invalide.',400)
        committed=False
        owned=False
        try:
            from .store import ProductError
            try:
                self.backend.put(key,data)
                owned=True
                verified=self.backend.get(key,len(data))
            except ProductError:
                raise
            except Exception:
                raise _error('artifact_storage_unavailable','Le stockage du document est indisponible.',503) from None
            if verified!=data:
                raise _error('artifact_integrity_failed','La publication du document a échoué.',503)
            if validate:
                validate()
            with self.store.db() as db:
                if commit_guard is not None:
                    commit_guard(db)
                self.store._artifact_access(db,session_id,actor,write=True)
                if hasattr(db,'lock_resources'):
                    db.lock_resources([('artifact_path',session_id,path),
                                       ('artifact_receipt',session_id,receipt_key)])
                if provenance['task_id'] is not None and db.execute(
                        'SELECT 1 FROM tasks WHERE id=? AND session_id=? AND user_id=?',
                        (provenance['task_id'],session_id,actor)).fetchone() is None:
                    raise _error('artifact_scope_denied','La tâche est hors de cette conversation.',403)
                for table, status, identifier in (
                        ('conversation_documents','upload_status',provenance['source_document_id']),
                        ('private_artifacts','status',provenance['source_artifact_id'])):
                    if identifier is not None and db.execute(
                            f"SELECT 1 FROM {table} WHERE id=? AND session_id=? AND sha256=? AND {status}='ready'",
                            (identifier,session_id,provenance['source_sha256'])).fetchone() is None:
                        raise _error('artifact_scope_denied','La provenance est hors de cette conversation.',403)
                row=db.execute('SELECT * FROM private_artifacts WHERE session_id=? AND receipt_key=?',
                               (session_id,receipt_key)).fetchone()
                if row is not None:
                    if (row['status']!='ready' or row['sha256']!=digest or row['actor_user_id']!=actor
                            or row['name']!=name or any(row[k]!=v for k,v in provenance.items())):
                        raise _error('artifact_conflict','Cette publication correspond à un autre document.',409)
                    if self.backend.get(row['object_key'],len(data))!=data:
                        raise _error('artifact_integrity_failed','La publication du document a échoué.',503)
                    return dict(row)|artifact_dto(row)
                head=db.execute("""SELECT sha256,path_version FROM private_artifacts WHERE session_id=? AND path=?
                    AND status='ready' ORDER BY path_version DESC LIMIT 1""",(session_id,path)).fetchone()
                if previous is not _NO_PRECONDITION and (head['sha256'] if head else legacy)!=previous:
                    raise _error('file_version_conflict',
                                 'Ce document a changé. Consultez sa version actuelle avant de le remplacer.',409)
                version=(head['path_version'] if head else 0)+1
                db.execute('''INSERT INTO private_artifacts
                    (id,session_id,actor_user_id,name,object_key,sha256,bytes,status,receipt_key,created_at,
                     task_id,path,media_type,source_document_id,source_artifact_id,source_sha256,path_version)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (identity,session_id,actor,name,key,digest,len(data),'ready',receipt_key,self.store.clock(),
                     *provenance.values(),version))
                row=db.execute('SELECT * FROM private_artifacts WHERE id=?',(identity,)).fetchone()
                if provenance['task_id'] is not None:
                    self.store._event(db,session_id,'artifact.ready',artifact_dto(row),provenance['task_id'])
                # A connection error during COMMIT can have an uncertain outcome.
                # Leave verified bytes in storage if the insert reached this point.
                committed=True
            return dict(row)|artifact_dto(row)
        finally:
            if owned and not committed:
                try:
                    self.backend.delete(key)
                except Exception:
                    # Unreferenced object keys are never exposed or included in backup.
                    pass

    @operation(actor='actor')
    def read(self,identity,actor):
        with self.store.read_db() as db:
            row=db.execute("SELECT * FROM private_artifacts WHERE id=? AND status='ready'",(identity,)).fetchone()
        if row is None:raise _error('not_found','Document introuvable.',404)
        self.store.authorize_session(row['session_id'],actor)
        data=self.backend.get(row['object_key'],min(row['bytes'],self.maximum))
        if len(data)!=row['bytes'] or hashlib.sha256(data).hexdigest()!=row['sha256']:
            raise _error('artifact_integrity_failed','Le document ne correspond pas à sa version enregistrée.',503)
        self.store.authorize_session(row['session_id'],actor)
        return dict(row),data


def mount_artifact_routes(app,store,repository,principal,owned_session,*,authorize_action=None):
    from fastapi import Depends
    from fastapi.responses import Response
    @app.get('/api/v1/sessions/{session_id}/artifacts')
    def list_artifacts(session_id:str,user=Depends(principal)):
        session=owned_session(session_id,user)
        result=store.artifacts_for_session(session_id,user.user_id)
        if authorize_action is not None:
            from .store import ProductError
            try:
                authorize_action(user,session['workspace_id'],'document.read',session_id=session_id)
            except ProductError as error:
                if error.code!='permission_denied':
                    raise
                result=[]
        owned_session(session_id,user)
        return {'artifacts':result}

    @app.get('/api/v1/artifacts/{artifact_id}/content')
    def content(artifact_id:str,user=Depends(principal)):
        metadata,data=repository.read(artifact_id,user.user_id)
        session=owned_session(metadata['session_id'],user)
        if authorize_action is not None:
            authorize_action(user,session['workspace_id'],'document.read',session_id=metadata['session_id'])
        from urllib.parse import quote
        return Response(data,media_type=metadata['media_type'] or 'application/octet-stream',headers={
            'Content-Disposition':"attachment; filename*=utf-8''"+quote(metadata['name'],safe=''),
            'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
