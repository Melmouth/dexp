"""Non-inference work uses the product's existing fenced dispatch journal."""
from __future__ import annotations

from contextlib import contextmanager
import json
from uuid import uuid4

from .store import ProductError,encode,fingerprint
from .transactions import operation

SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS product_task_context(task_id TEXT PRIMARY KEY REFERENCES tasks(id),
 kind TEXT NOT NULL,content TEXT NOT NULL,actor_id TEXT NOT NULL,session_id TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS knowledge_verifications(id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,
 object_id TEXT NOT NULL,version_id TEXT NOT NULL,actor_id TEXT NOT NULL,key TEXT NOT NULL,
 input_hash TEXT NOT NULL,session_id TEXT NOT NULL,task_id TEXT NOT NULL,
 status TEXT NOT NULL,created_at REAL NOT NULL,UNIQUE(actor_id,key));
CREATE TABLE IF NOT EXISTS knowledge_verification_keys(actor_id TEXT NOT NULL,key TEXT NOT NULL,
 input_hash TEXT NOT NULL,verification_id TEXT NOT NULL REFERENCES knowledge_verifications(id),
 PRIMARY KEY(actor_id,key));
CREATE TABLE IF NOT EXISTS knowledge_dependencies(session_id TEXT NOT NULL,task_id TEXT NOT NULL,
 workspace_id TEXT NOT NULL,object_id TEXT NOT NULL,version_id TEXT NOT NULL,actor_id TEXT NOT NULL,
 catalog_schema TEXT NOT NULL DEFAULT '',tenant_id TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(task_id,object_id,version_id));
CREATE TABLE IF NOT EXISTS product_event_audiences(sequence INTEGER PRIMARY KEY REFERENCES events(sequence),
 actor_id TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS knowledge_dependencies_session ON knowledge_dependencies(session_id,workspace_id);
CREATE INDEX IF NOT EXISTS knowledge_verifications_object ON knowledge_verifications(actor_id,workspace_id,object_id,version_id,created_at);
'''
PRODUCT_TABLES = {'product_task_context':'session_id','knowledge_verifications':'session_id',
                  'knowledge_dependencies':'session_id','product_event_audiences':None,
                  'knowledge_verification_keys':None}


class ProductJobs:
    def __init__(self,store,config):
        self.store,self.config=store,config

    @contextmanager
    def _transaction(self,db=None):
        if db is not None:
            yield db
        else:
            with self.store.db() as connection:yield connection

    @operation(actor='actor_user_id')
    def create(self,*,session_id,actor_user_id,job_kind,payload,idempotency_key,db=None):
        if job_kind!='document.extract' or not isinstance(payload,dict):
            raise ProductError('invalid_background_job','Traitement non pris en charge.',400)
        if not isinstance(idempotency_key,str) or not 1<=len(idempotency_key)<=256:
            raise ProductError('invalid_job_key','Clé de traitement invalide.',400)
        request=fingerprint({'kind':job_kind,'payload':payload,'actor':actor_user_id})
        key='background:'+fingerprint({'kind':job_kind,'key':idempotency_key})
        with self._transaction(db) as connection:
            row=self.store._visible_session_row(connection,session_id,actor_user_id)
            if row is None:
                raise ProductError('not_found','Conversation introuvable.',404)
            self.store._session_access(connection,row,actor_user_id,write=True)
            old=connection.execute('SELECT * FROM tasks WHERE session_id=? AND key=?',(session_id,key)).fetchone()
            if old:
                if old['input_hash']!=request:raise ProductError('idempotency_conflict','Le traitement porte un autre contenu.',409)
                return {'task_id':old['id'],'status':old['status'],'replayed':True}
            tid=uuid4().hex;now=self.store.clock()
            connection.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (tid,session_id,actor_user_id,row['binding_id'],key,request,'','queued',None,now,now))
            connection.execute('INSERT INTO product_task_context VALUES(?,?,?,?,?,?)',
                               (tid,job_kind,encode(payload),actor_user_id,session_id,now))
            context={'job_kind':job_kind,'payload':payload,'session_id':session_id,
                'workspace_id':row['workspace_id'],'actor_user_id':actor_user_id,
                'connection_mode':'background','principal':{'user_id':actor_user_id,
                    'issued_at':now,'expires_at':now+self.config.max_task_seconds},
                'binding':json.loads(connection.execute('SELECT content FROM bindings WHERE id=?',
                    (row['binding_id'],)).fetchone()['content'])}
            from .dispatch_repository import enqueue
            enqueue(connection,tid,session_id,encode(context),None,None,now)
        return {'task_id':tid,'status':'queued','replayed':False}

    def context(self,task_id):
        with self.store.read_db() as db:
            row=db.execute('SELECT * FROM product_task_context WHERE task_id=?',(task_id,)).fetchone()
        return json.loads(row['content']) if row else {}

    def bind_message(self,task_id,actor_id,session_id,documents):
        with self.store.db() as db:
            db.execute('INSERT OR IGNORE INTO product_task_context VALUES(?,?,?,?,?,?)',
                (task_id,'model',encode({'documents':documents}),actor_id,session_id,self.store.clock()))
            row=db.execute('SELECT content,actor_id,session_id FROM product_task_context WHERE task_id=?',(task_id,)).fetchone()
            if row['actor_id']!=actor_id or row['session_id']!=session_id or json.loads(row['content'])!={'documents':documents}:
                raise ProductError('attachment_conflict','Les documents liés à cette demande ont changé.',409)

    def finish(self,task_id,status,error_code=None):
        with self.store.db() as db:
            row=db.execute('SELECT session_id FROM tasks WHERE id=?',(task_id,)).fetchone()
            if not row:return
            db.execute('UPDATE tasks SET status=?,error_code=?,updated_at=? WHERE id=?',
                       (status,error_code,self.store.clock(),task_id))
            self.store._event(db,row['session_id'],'document.processing.updated',
                             {'task_id':task_id,'status':status,'counts_as_operation':False},task_id)
