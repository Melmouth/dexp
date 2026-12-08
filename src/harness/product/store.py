"""Durable product sessions with an explicit local or PostgreSQL authority."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from .frontend_state import FrontendStateMixin
from .collaboration import CollaborationMixin
from .artifacts import ArtifactMixin
from .native_login_dispatch import NativeLoginDispatchMixin,check_native_login_in_tx
from .provider_registry import ProviderRegistryMixin
from .task_leases import DurableTaskMixin, check_lease_in_tx
from harness.persistence import PersistenceSettings, connect, register_tree
from .transactions import bind_store_operations, resolve_store_resources, store_scope


@dataclass
class ProductError(Exception):
    code: str
    message: str
    status: int = 400
    details: dict | None = None


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def model_context_compatible(provider, before, after):
    """Codex can resume the same thread with an explicitly selected model.

    Account, policy and profile checks remain owned by revise; another backend
    instance or an unknown historical model never inherits this permission.
    """
    old_instance, new_instance = before.get('provider_instance_id'), after.get('provider_instance_id')
    if before.get('native_host_id')!=after.get('native_host_id'):
        return False
    if old_instance and new_instance and old_instance != new_instance:
        return False
    if (before.get('connection_mode')==after.get('connection_mode')=='enterprise_api'
            and before.get('connection_id') and before.get('connection_id')==after.get('connection_id')
            and old_instance and old_instance==new_instance):
        return True
    return before.get('model_id') == after.get('model_id') or (
        provider == 'codex' and bool(before.get('model_id')) and bool(after.get('model_id'))
        and bool(old_instance) and old_instance == new_instance)


@bind_store_operations
class ProductStore(CollaborationMixin, DurableTaskMixin, NativeLoginDispatchMixin, ProviderRegistryMixin, ArtifactMixin, FrontendStateMixin):
    def __init__(self, state: Path, *, clock=time.time, persistence=None):
        self.state = Path(state)
        restore_marker=self.state/'.harness-restore-in-progress'
        if restore_marker.exists() or restore_marker.is_symlink():
            raise ProductError('restore_incomplete','Une restauration est incomplète. Faites vérifier cet état par l’opérateur avant de redémarrer.',503)
        self.persistence = PersistenceSettings.parse(persistence)
        self.is_postgres = self.persistence.mode == 'postgres'
        register_tree(self.state, self.persistence)
        self.clock = clock
        self._notification_lock = threading.RLock()
        self._listeners = set()
        self._pending_notifications = {}
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.state / 'product.sqlite3'
        if self.path.is_symlink():
            raise ValueError('Product database must not be a symlink')
        if self.path.exists() and not self.is_postgres:
            # Inspect an existing state without WAL/DDL or accidental migration.
            probe = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)
            try:
                version = probe.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if version is None or version[0] != '1':
                    raise ValueError('Product state schema is incompatible')
            except sqlite3.DatabaseError:
                raise ValueError('Product state schema is unknown or incompatible') from None
            finally:
                probe.close()
        self._lock = None
        if not self.is_postgres:
            self._lock = (self.state / '.owner.lock').open('a+')
            try:
                import fcntl
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, ImportError):
                self._lock.close()
                raise ValueError('A single Linux process must own product state') from None
        try:
            self._initialize_state()
        except BaseException:
            # Failed admission must release the process lock even when the
            # exception traceback keeps this partially initialized store alive.
            self.close()
            raise

    def _initialize_state(self):
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,workspace_id TEXT NOT NULL,
                provider TEXT NOT NULL,account_id TEXT NOT NULL,title TEXT NOT NULL,binding_id TEXT NOT NULL,
                status TEXT NOT NULL,created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS bindings(id TEXT PRIMARY KEY,session_id TEXT NOT NULL,revision INTEGER NOT NULL,
                content TEXT NOT NULL,created_at REAL NOT NULL,UNIQUE(session_id,revision));
            CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,session_id TEXT NOT NULL,user_id TEXT NOT NULL,
                binding_id TEXT NOT NULL,key TEXT NOT NULL,input_hash TEXT NOT NULL,text TEXT NOT NULL,
                status TEXT NOT NULL,error_code TEXT,created_at REAL NOT NULL,updated_at REAL NOT NULL,
                UNIQUE(session_id,key));
            CREATE TABLE IF NOT EXISTS events(sequence INTEGER PRIMARY KEY AUTOINCREMENT,session_id TEXT NOT NULL,
                task_id TEXT,type TEXT NOT NULL,payload TEXT NOT NULL,created_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS events_session_cursor ON events(session_id,sequence);
            CREATE TABLE IF NOT EXISTS decisions(id TEXT PRIMARY KEY,session_id TEXT NOT NULL,task_id TEXT NOT NULL,
                binding_id TEXT NOT NULL,user_id TEXT NOT NULL,request_key TEXT NOT NULL,content TEXT NOT NULL,
                fingerprint TEXT NOT NULL,status TEXT NOT NULL,expires_at REAL NOT NULL,created_at REAL NOT NULL,
                decided_at REAL,UNIQUE(task_id,request_key));
            CREATE TABLE IF NOT EXISTS delegations(parent_task_id TEXT NOT NULL,child_task_id TEXT NOT NULL,
                key TEXT NOT NULL,input_hash TEXT NOT NULL,PRIMARY KEY(parent_task_id,key));
            CREATE INDEX IF NOT EXISTS delegations_child_task ON delegations(child_task_id);
            CREATE TABLE IF NOT EXISTS runtime_scopes(state_path TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,
                scope_hash TEXT NOT NULL,created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS provider_logins(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,provider TEXT NOT NULL,
                binding TEXT NOT NULL,public_state TEXT NOT NULL,expires_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS native_session_state(binding_id TEXT PRIMARY KEY,native_session_id TEXT NOT NULL,
                generation INTEGER NOT NULL,updated_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS revoked_users(user_id TEXT PRIMARY KEY,before_time REAL NOT NULL);
            ''')
            version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if version and version['value'] != '1':
                raise ValueError('Product state schema is incompatible')
            db.execute("INSERT OR IGNORE INTO meta VALUES('schema_version','1')")
            self._frontend_init(db)
            self._collaboration_init(db)
            self._durable_init(db)
            self._native_login_dispatch_init(db)
            self._artifacts_init(db)
            from .projection_delivery import SCHEMA as projection_schema
            db.execute(projection_schema)
            self._provider_registry_init(db)
        if not self.is_postgres:
            os.chmod(self.path, 0o600)

    def close(self):
        with self._notification_lock:
            self._listeners.clear()
        if self._lock is not None and not self._lock.closed:
            self._lock.close()

    def subscribe(self, callback):
        """Notify committed journal events; callbacks may run on a writer thread."""
        with self._notification_lock:
            self._listeners.add(callback)
        def unsubscribe():
            with self._notification_lock:
                self._listeners.discard(callback)
        return unsubscribe

    @contextmanager
    def db(self, *, shared_resources=()):
        with store_scope():
            resources = resolve_store_resources(self) if self.is_postgres else ()
            transaction = (self._transaction(resources, shared_resources=shared_resources)
                if shared_resources else self._transaction(resources))
            with transaction as db:
                yield db

    @contextmanager
    def _transaction(self, resources=(), *, shared_resources=()):
        db = connect(self.path, timeout=15, isolation_level=None)
        committed = []
        failure = None
        with self._notification_lock:
            self._pending_notifications[id(db)] = []
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA busy_timeout=15000')
            if self.is_postgres:
                db.begin_product()
                if shared_resources:
                    db.lock_resources(shared_resources, shared=True)
                db.lock_resources(resources)
            else:
                db.execute('BEGIN IMMEDIATE')
            check_lease_in_tx(db, self)
            check_native_login_in_tx(db, self)
            yield db
            db.commit()
            with self._notification_lock:
                committed = self._pending_notifications[id(db)]
        except BaseException as error:
            failure = error
            try:
                db.rollback()
            except Exception as cleanup_error:
                error.add_note('State rollback failed: '+type(cleanup_error).__name__)
            raise
        finally:
            with self._notification_lock:
                self._pending_notifications.pop(id(db), None)
            try:
                db.close()
            except Exception as cleanup_error:
                if failure is None:
                    raise
                failure.add_note('State close failed: '+type(cleanup_error).__name__)
        # Notification never precedes COMMIT and never holds a database lock.
        for event in committed:
            with self._notification_lock:
                listeners = tuple(self._listeners)
            for callback in listeners:
                try:
                    callback(json.loads(encode(event)))
                except Exception:
                    # Reconnection always reads the durable cursor; a stale view
                    # cannot roll back a committed action or fail its caller.
                    pass

    def _event(self, db, session_id, event_type, payload, task_id=None, *, audience=None):
        if self.is_postgres:
            # Sequence allocation and COMMIT must remain ordered for this
            # conversation, while unrelated conversations progress in parallel.
            db.lock_resources([('conversation', session_id)])
        if len(encode(payload).encode()) > 1000000:
            raise ProductError('event_too_large', 'Résultat trop volumineux.', 413)
        timestamp = self.clock()
        serialized = encode(payload)
        from .projection_delivery import next_receipt,existing,record
        projection_receipt=next_receipt(session_id,task_id,event_type,payload,audience)
        if projection_receipt is not None:
            previous=existing(db,projection_receipt)
            if previous is not None:return previous
        from .event_repository import append_event
        sequence = append_event(db, session_id, task_id, event_type, serialized, timestamp)
        if audience is not None:
            db.execute('INSERT INTO product_event_audiences(sequence,actor_id) VALUES(?,?)',(sequence,audience))
        if projection_receipt is not None:record(db,projection_receipt,sequence,timestamp)
        from .frontend_usage import record_usage_event
        record_usage_event(db, session_id, task_id, event_type, payload, timestamp)
        with self._notification_lock:
            pending = self._pending_notifications.get(id(db))
            if pending is not None:
                pending.append({'sequence': sequence, 'session_id': session_id, 'task_id': task_id,
                                'type': event_type, 'payload': json.loads(serialized), 'created_at': timestamp})
        return sequence

    def event(self, session_id, event_type, payload, task_id=None, *, audience=None,
              precondition: Callable[[Any], None] | None = None):
        """Append only after a trusted backend precondition holds in this writer.

        Preconditions are server code, never provider events or tool arguments.
        Their shared authority locks precede conversation locks on PostgreSQL.
        A refusal precedes event, usage and notification writes.
        """
        if precondition is not None and not callable(precondition):
            raise TypeError('An event precondition must be trusted callable server code')
        shared_resources = getattr(precondition, 'shared_resources', ())
        transaction = self.db(shared_resources=shared_resources) if shared_resources else self.db()
        with transaction as db:
            if precondition is not None:
                precondition(db)
            return self._event(db, session_id, event_type, payload, task_id,audience=audience)

    def session(self, session_id, user_id, *, include_deleted=False):
        with self.read_db() as db:
            row = self._visible_session_row(db, session_id, user_id, include_deleted=include_deleted)
            return self._session_view(db, row) | {'access': self._session_access(db,row,user_id).to_dict()}

    def sessions(self, user_id, workspace_ids):
        with self.db() as db:
            # Delegated reads are internal parts of the parent conversation,
            # not additional user conversations. Preserve their state for join.
            rows = self._visible_sessions_rows(db, user_id, workspace_ids)
            return [self._session_view(db,r) | {'access':self._session_access(db,r,user_id).to_dict()} for r in rows if r['workspace_id'] in workspace_ids]

    def delete_session(self, session_id, user_id):
        """Logically remove an owned conversation, without erasing other resources.

        Audit records, business knowledge and native account credentials remain
        separate. One transaction serializes deletion with enqueue/revise/rename.
        """
        with self.db() as db:
            current = db.execute('SELECT * FROM sessions WHERE id=? AND user_id=?',
                                 (session_id, user_id)).fetchone()
            if current is None or current['status'] not in ('active', 'deleted'):
                raise ProductError('not_found', 'Conversation introuvable.', 404)
            if current['status'] == 'deleted':
                return {'id': session_id, 'status': 'deleted', 'replayed': True}
            active = "('queued','running','waiting','finalizing')"
            running = db.execute(f'SELECT 1 FROM tasks WHERE session_id=? AND status IN {active}',
                                 (session_id,)).fetchone()
            linked = db.execute(f'''SELECT 1 FROM delegations d
                JOIN tasks p ON p.id=d.parent_task_id JOIN tasks c ON c.id=d.child_task_id
                WHERE (p.session_id=? OR c.session_id=?) AND
                    (p.status IN {active} OR c.status IN {active})''',
                                (session_id, session_id)).fetchone()
            if running or linked:
                raise ProductError('session_busy',
                    'Attendez la fin de l’analyse avant de supprimer cette conversation.', 409)
            db.execute("UPDATE sessions SET status='deleted' WHERE id=?", (session_id,))
            pending = db.execute("SELECT id,task_id FROM decisions WHERE session_id=? AND status='pending'",
                                 (session_id,)).fetchall()
            db.execute("UPDATE decisions SET status='superseded',decided_at=? WHERE session_id=? AND status='pending'",
                       (self.clock(), session_id))
            for decision in pending:
                self._event(db, session_id, 'consent.resolved',
                            {'id': decision['id'], 'status': 'superseded'}, decision['task_id'])
            self._event(db, session_id, 'session.deleted', {'status': 'deleted'})
        return {'id': session_id, 'status': 'deleted', 'replayed': False}

    def create_session(self, user_id, workspace, provider, account_id, title, admission_fingerprint=None, *, selection=None, tenant_id=None, db=None):
        from .conversation_titles import clean_title
        title = clean_title(title)
        sid, bid = uuid4().hex, uuid4().hex
        now = self.clock()
        content = {'binding_id': bid, 'session_id': sid, 'user_id': user_id, 'workspace_id': workspace.id,
                   'provider': provider, 'account_id': account_id, 'execution_path': 'remote',
                   'policy_version': workspace.policy_version, 'profile': workspace.profile,
                   'native_session_id': None, 'revision': 1,'admission_fingerprint':admission_fingerprint, 'tenant_id':tenant_id}
        if selection is not None:
            content['selection'] = selection
            if selection.get('connection_mode')=='enterprise_api':
                content['connection_id']=selection.get('connection_id')
        from contextlib import nullcontext
        nested = db is not None
        with (self.db() if db is None else nullcontext(db)) as db:
            db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)',
                       (sid, user_id, workspace.id, provider, account_id, title, bid, 'active', now))
            self._record_session_scope(db, sid, workspace.id, user_id)
            db.execute('INSERT INTO bindings VALUES(?,?,?,?,?)', (bid, sid, 1, encode(content), now))
            self._new_title(db, sid, title)
            self._event(db, sid, 'session.created', {'title': title, 'provider': provider})
            if nested:
                row=self._visible_session_row(db,sid,user_id)
                return self._session_view(db,row) | {'access':self._session_access(db,row,user_id).to_dict()}
        return self.session(sid, user_id)

    def binding(self, binding_id):
        with self.read_db() as db:
            row = db.execute('SELECT content FROM bindings WHERE id=?', (binding_id,)).fetchone()
            if not row:
                raise ProductError('binding_missing', 'Liaison de session indisponible.', 409)
            return json.loads(row['content'])

    def revise(self, session, workspace, account_id, admission_fingerprint=None, *, selection=None, actor_user_id=None):
        actor = actor_user_id or session['user_id']
        with self.db() as db:
            current=self._visible_session_row(db, session['id'], actor)
            self._session_access(db, current, actor, write=True)
            if current is None or current['status']!='active':
                raise ProductError('not_found','Conversation introuvable.',404)
            if current['binding_id']!=session['binding_id']:
                raise ProductError('session_revision_conflict','Cette conversation a changé ; actualisez son contexte.',409)
            running = db.execute("SELECT 1 FROM tasks WHERE session_id=? AND status IN ('queued','running','waiting','finalizing')",
                                 (session['id'],)).fetchone()
            if running:
                raise ProductError('session_busy', 'Attendez la fin du travail avant de changer de liaison.', 409)
            previous = db.execute('SELECT revision,content FROM bindings WHERE id=?', (session['binding_id'],)).fetchone()
            content = json.loads(previous['content'])
            old_content = dict(content)
            if selection is not None:
                prior = content.get('selection')
                has_work = db.execute('SELECT 1 FROM tasks WHERE session_id=? LIMIT 1',(session['id'],)).fetchone()
                if has_work and content.get('user_id') == actor and (not prior or any((
                        not model_context_compatible(content['provider'], prior, selection),
                        content['provider'] != selection.get('driver_kind'),
                        content['account_id'] != account_id))):
                    raise ProductError('selection_requires_new_conversation',
                        'Ouvrez une nouvelle conversation pour ce changement de moteur ou de compte.',409)
            bid = uuid4().hex
            content.update(binding_id=bid, user_id=actor, revision=previous['revision'] + 1, account_id=account_id,
                           policy_version=workspace.policy_version,profile=workspace.profile, native_session_id=None,admission_fingerprint=admission_fingerprint)
            if selection is not None:
                content.update(selection=selection, provider=selection['driver_kind'])
                if selection.get('connection_mode')=='enterprise_api':
                    content['connection_id']=selection.get('connection_id')
                else:
                    content.pop('connection_id',None)
            before = old_content.get('selection') or {}
            after = content.get('selection') or {}
            can_resume=(old_content.get('user_id') == actor and old_content['account_id'] == account_id and old_content['provider'] == content['provider']
                    and old_content['profile'] == workspace.profile and old_content['policy_version'] == workspace.policy_version
                    and model_context_compatible(content['provider'], before, after))
            legacy_unverified=(not before and old_content.get('admission_fingerprint') is not None
                               and old_content.get('admission_fingerprint')!=admission_fingerprint)
            can_resume=can_resume and not legacy_unverified
            native=db.execute('SELECT * FROM native_session_state WHERE binding_id=?', (session['binding_id'],)).fetchone()
            if old_content.get('user_id')!=actor:
                content['context_continuity']={'status':'visible_history_replayed','requires_new_conversation':False,
                    'reason':'actor_connection_changed'}
            elif native:
                content['context_continuity']=({'status':'preserved','requires_new_conversation':False}
                    if can_resume else {'status':'not_resumed','requires_new_conversation':True,
                                        'reason':'legacy_native_profile_unverified' if legacy_unverified else 'policy_or_profile_changed'})
            db.execute('INSERT INTO bindings VALUES(?,?,?,?,?)',
                       (bid, session['id'], content['revision'], encode(content), self.clock()))
            db.execute('UPDATE sessions SET binding_id=?,account_id=?,provider=? WHERE id=?', (bid, account_id, content['provider'], session['id']))
            if native and can_resume:
                db.execute('INSERT INTO native_session_state VALUES(?,?,?,?)',
                           (bid, native['native_session_id'], native['generation'], self.clock()))
            db.execute("UPDATE decisions SET status='superseded' WHERE session_id=? AND status='pending'", (session['id'],))
            self._event(db, session['id'], 'session.revised', {'revision': content['revision'],
                        'context_continuity':content.get('context_continuity')})
        return self.session(session['id'], actor)

    def create_task(self, session, text, key, *, per_user, total, actor_user_id=None, dispatch_context=None,
                    message_context=None, display_text=None, db=None):
        actor = actor_user_id or session['user_id']
        now, tid = self.clock(), uuid4().hex
        value = {'text': text, 'binding_id': session['binding_id']}
        if message_context:
            value['message_context'] = message_context
        ih = fingerprint(value)
        from contextlib import nullcontext
        with (self.db() if db is None else nullcontext(db)) as db:
            current=self._visible_session_row(db, session['id'], actor)
            self.require_actor_binding(session['id'], actor, db=db)
            if current is None or current['status']!='active':
                raise ProductError('not_found','Conversation introuvable.',404)
            old = db.execute('SELECT * FROM tasks WHERE session_id=? AND key=?', (session['id'], key)).fetchone()
            if old:
                if old['input_hash'] != ih:
                    raise ProductError('idempotency_conflict', 'Cette clé correspond à un autre contenu.', 409)
                return dict(old), False
            if current['binding_id']!=session['binding_id']:
                raise ProductError('session_revision_conflict','Cette conversation a changé ; actualisez son contexte.',409)
            context=db.execute('SELECT content FROM bindings WHERE id=?',(current['binding_id'],)).fetchone()
            if context and json.loads(context['content']).get('context_continuity',{}).get('requires_new_conversation'):
                raise ProductError('native_context_not_resumed',
                    'Le contexte précédent n’est pas repris. Ouvrez une nouvelle conversation.',409)
            active = "status IN ('queued','running','waiting','finalizing') AND NOT EXISTS (SELECT 1 FROM product_task_context j WHERE j.task_id=tasks.id AND j.kind<>'model')"
            global_count = (db.execute('SELECT harness_active_tasks(NULL)').fetchone()[0] if self.is_postgres
                            else db.execute(f'SELECT count(*) FROM tasks WHERE {active}').fetchone()[0])
            if global_count >= total:
                raise ProductError('capacity_reached', 'Le serveur est occupé. Réessayez plus tard.', 429)
            actor_count = (db.execute('SELECT harness_active_tasks(?)', (actor,)).fetchone()[0] if self.is_postgres
                           else db.execute(f'SELECT count(*) FROM tasks WHERE user_id=? AND {active}', (actor,)).fetchone()[0])
            if actor_count >= per_user:
                raise ProductError('user_capacity_reached', 'Vos travaux en cours atteignent la limite de concurrence.', 429)
            if db.execute(f'SELECT 1 FROM tasks WHERE session_id=? AND {active}', (session['id'],)).fetchone():
                raise ProductError('session_busy', 'Une réponse est déjà en cours dans cette conversation.', 409)
            db.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       (tid, session['id'], actor, session['binding_id'], key, ih, text,
                        'queued', None, now, now))
            if message_context:
                db.execute('INSERT INTO product_task_context VALUES(?,?,?,?,?,?)',
                    (tid,'model',encode(message_context),actor,session['id'],now))
            message_sequence = self._event(db, session['id'], 'user.message', {'text': display_text if display_text is not None else text, 'message_id':'user:'+tid, 'channel':'user',
                **({'documents':message_context['documents']} if message_context and message_context.get('documents') else {})}, tid)
            self._auto_title(db, session['id'], text, 'user:'+tid)
            self._event(db, session['id'], 'task.queued', {}, tid)
            if dispatch_context is not None:
                self._enqueue_dispatch(db, tid, session['id'], dispatch_context)
            return dict(db.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()), True

    def task(self, task_id, user_id):
        with self.db() as db:
            row = db.execute('''SELECT t.* FROM tasks t JOIN sessions s ON s.id=t.session_id
                WHERE t.id=? AND t.user_id=? AND s.status='active' ''', (task_id, user_id)).fetchone()
            if not row:
                raise ProductError('not_found', 'Travail introuvable.', 404)
            self._visible_session_row(db, row['session_id'], user_id)
            return dict(row)

    def task_state(self, task_id, state, error_code=None):
        with self.db() as db:
            row = db.execute('SELECT session_id,status FROM tasks WHERE id=?', (task_id,)).fetchone()
            if row and row['status'] in ('queued', 'running', 'waiting', 'finalizing'):
                db.execute('UPDATE tasks SET status=?,error_code=?,updated_at=? WHERE id=?',
                           (state, error_code, self.clock(), task_id))
                self._event(db, row['session_id'], 'task.' + state,
                            {'error_code': error_code} if error_code else {}, task_id)
                if state not in ('queued','running','waiting','finalizing'):
                    pending=db.execute("SELECT id FROM decisions WHERE task_id=? AND status='pending'",(task_id,)).fetchall()
                    db.execute("UPDATE decisions SET status='unavailable' WHERE task_id=? AND status='pending'",(task_id,))
                    for decision in pending:
                        self._event(db,row['session_id'],'consent.resolved',{'id':decision['id'],'status':'unavailable'},task_id)

    def recover(self):
        if self.is_postgres:
            # Another replica can own these tasks; only fenced dispatch leases
            # determine whether a PostgreSQL execution has been lost.
            return
        with self.db() as db:
            rows = db.execute("SELECT id,session_id FROM tasks WHERE status IN ('queued','running','waiting','finalizing') AND NOT EXISTS (SELECT 1 FROM product_task_context j WHERE j.task_id=tasks.id AND j.kind='document.extract')").fetchall()
            for row in rows:
                db.execute("UPDATE tasks SET status='interrupted',error_code='server_restarted',updated_at=? WHERE id=?",
                           (self.clock(), row['id']))
                self._event(db, row['session_id'], 'task.interrupted',
                            {'code': 'server_restarted', 'message': 'Le serveur a redémarré. Vérifiez les effets avant toute nouvelle tentative.'}, row['id'])
            pending=db.execute("SELECT id,session_id,task_id FROM decisions WHERE status='pending'").fetchall()
            db.execute("UPDATE decisions SET status='unavailable' WHERE status='pending'")
            for decision in pending:
                self._event(db,decision['session_id'],'consent.resolved',
                            {'id':decision['id'],'status':'unavailable'},decision['task_id'])

    def events(self, session_id, after=0, limit=500):
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 2000:
            raise ProductError('invalid_cursor', 'Le curseur de lecture est invalide.')
        with self.read_db() as db:
            rows = db.execute('SELECT * FROM events WHERE session_id=? AND sequence>? ORDER BY sequence LIMIT ?',
                              (session_id, after, limit)).fetchall()
            return [{**dict(r), 'payload': json.loads(r['payload'])} for r in rows]

    page_events = events

    @contextmanager
    def read_db(self):
        with store_scope():
            from .read_evaluation import borrow
            shared=borrow(self)
            if shared is not None:
                yield shared
            else:
                with self._read_transaction() as db:
                    yield db

    @contextmanager
    def _read_transaction(self):
        db = connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            if self.is_postgres:
                db.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
            # Read-only authorization is still performed by a running worker.
            # Fencing must apply before it can reuse context after a lease loss.
            check_lease_in_tx(db, self)
            check_native_login_in_tx(db, self)
            yield db
        finally:
            if self.is_postgres:
                db.rollback()
            db.close()

    def request_decision(self, session, task_id, request_key, content, ttl):
        now, did = self.clock(), uuid4().hex
        fp = fingerprint({'binding_id': session['binding_id'], 'task_id': task_id, 'content': content})
        with self.db() as db:
            task = db.execute('SELECT * FROM tasks WHERE id=? AND session_id=?', (task_id, session['id'])).fetchone()
            if task is None:
                raise ProductError('not_found','Conversation introuvable.',404)
            actor = task['user_id']
            current = self._visible_session_row(db, session['id'], actor)
            self.require_actor_binding(session['id'], actor, db=db)
            if current['binding_id'] != session['binding_id']:
                raise ProductError('session_revision_conflict','Cette conversation a changé.',409)
            if task['binding_id'] != session['binding_id']:
                raise ProductError('decision_scope_mismatch', 'Le travail ne correspond pas à cette liaison.', 409)
            old = db.execute('SELECT * FROM decisions WHERE task_id=? AND request_key=?', (task_id, request_key)).fetchone()
            if old:
                if old['fingerprint'] != fp:
                    raise ProductError('decision_conflict', 'Le contenu de la confirmation a changé.', 409)
                return self._decision(old)
            db.execute('INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                       (did, session['id'], task_id, session['binding_id'], actor, request_key,
                        encode(content), fp, 'pending', now + ttl, now, None))
            result = {'id': did, 'fingerprint': fp, 'content': content, 'expires_at': now + ttl,
                      'status': 'pending', 'actor_user_id': actor}
            self._event(db, session['id'], 'consent.requested', result, task_id)
            return result

    @staticmethod
    def _decision(row):
        result = dict(row)
        result['content'] = json.loads(result['content'])
        return result

    def decision(self, decision_id):
        with self.db() as db:
            row = db.execute('''SELECT d.* FROM decisions d JOIN sessions s ON s.id=d.session_id
                WHERE d.id=? AND s.status='active' ''', (decision_id,)).fetchone()
            if not row:
                raise ProductError('not_found', 'Demande introuvable.', 404)
            return self._decision(row)

    def decide(self, decision_id, user_id, binding_id, decision, expected_fingerprint):
        if decision not in ('accept', 'decline', 'cancel'):
            raise ProductError('invalid_decision', 'Décision invalide.', 400)
        now = self.clock()
        expired = False
        with self.db() as db:
            initial = db.execute('SELECT s.workspace_id FROM decisions d JOIN sessions s ON s.id=d.session_id '
                                 'WHERE d.id=? AND d.user_id=?', (decision_id, user_id)).fetchone()
            if initial is not None and self._workspace_row(db, initial['workspace_id']) is not None:
                self._lock_workspace(db, initial['workspace_id'])
            # Serialize concurrent accept/decline in PostgreSQL as well as SQLite.
            # The predicate is repeated on the effect below: only pending wins.
            db.execute('UPDATE decisions SET status=status WHERE id=? AND user_id=?', (decision_id, user_id))
            row = db.execute('SELECT * FROM decisions WHERE id=? AND user_id=?', (decision_id, user_id)).fetchone()
            if not row:
                raise ProductError('not_found', 'Demande introuvable.', 404)
            session = self._visible_session_row(db, row['session_id'], user_id)
            self._session_access(db, session, user_id, write=True)
            if (session['binding_id'] != binding_id or row['binding_id'] != binding_id
                    or row['fingerprint'] != expected_fingerprint):
                raise ProductError('decision_scope_mismatch', 'Cette confirmation ne correspond plus à l’action.', 409)
            if row['status'] != 'pending':
                if row['status'] == decision:
                    return self._decision(row)
                raise ProductError('decision_resolved', 'Une décision a déjà été prise.', 409)
            if row['expires_at'] <= now:
                db.execute("UPDATE decisions SET status='expired',decided_at=? WHERE id=?", (now, decision_id))
                self._event(db, row['session_id'], 'consent.expired', {'id': decision_id}, row['task_id'])
                expired = True
            else:
                cursor = db.execute("UPDATE decisions SET status=?,decided_at=? WHERE id=? AND status='pending'",
                                    (decision, now, decision_id))
                if cursor.rowcount != 1:
                    raise ProductError('decision_resolved', 'Une décision a déjà été prise.', 409)
                self._event(db, row['session_id'], 'consent.resolved', {'id': decision_id, 'status': decision}, row['task_id'])
            result = self._decision(db.execute('SELECT * FROM decisions WHERE id=?', (decision_id,)).fetchone())
        if expired:
            raise ProductError('decision_expired', 'Cette demande a expiré.', 409)
        return result

    def revoked(self, principal):
        from .auth import revocation_epoch
        from .read_evaluation import fresh
        with fresh(), self.read_db() as db:
            row = db.execute('SELECT before_time FROM revoked_users WHERE user_id=?', (principal.user_id,)).fetchone()
            return bool(row and revocation_epoch(principal) <= row['before_time'])

    def revoke(self, user_id):
        with self.db() as db:
            if self.is_postgres:
                db.lock_resources([('identity',user_id)])
            db.execute('INSERT INTO revoked_users VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET before_time=excluded.before_time',
                       (user_id, self.clock()))
            db.execute("UPDATE decisions SET status='revoked' WHERE user_id=? AND status='pending'", (user_id,))

    def delegate(self, parent, workspace, text, key, *, per_user, total, dispatch_context=None):
        now, tid, sid, bid = self.clock(), uuid4().hex, uuid4().hex, uuid4().hex
        ih=fingerprint({'text':text,'parent':parent['id']})
        with self.db() as db:
            # The same parent row serializes admission with answer publication
            # and graph closure on PostgreSQL; SQLite holds the writer lock.
            db.execute('UPDATE tasks SET updated_at=updated_at WHERE id=?', (parent['id'],))
            parent_session = self._visible_session_row(db, parent['session_id'], parent['user_id'])
            self.require_actor_binding(parent['session_id'], parent['user_id'], db=db)
            actual = db.execute('SELECT * FROM tasks WHERE id=? AND session_id=? AND user_id=?',
                                (parent['id'], parent['session_id'], parent['user_id'])).fetchone()
            if (actual is None or actual['binding_id'] != parent['binding_id']
                    or actual['binding_id'] != parent_session['binding_id'] or workspace.id != parent_session['workspace_id']):
                raise ProductError('delegation_scope_mismatch', 'Le travail ne correspond plus à cette conversation.', 409)
            previous=db.execute('SELECT * FROM delegations WHERE parent_task_id=? AND key=?',(parent['id'],key)).fetchone()
            if previous:
                if previous['input_hash']!=ih:
                    raise ProductError('idempotency_conflict','Cette délégation porte déjà un autre contenu.',409)
                task=db.execute('''SELECT t.* FROM tasks t JOIN sessions s ON s.id=t.session_id
                    WHERE t.id=? AND s.status='active' ''',(previous['child_task_id'],)).fetchone()
                if task is None:
                    raise ProductError('not_found','Travail introuvable.',404)
                return dict(task),False
            latest=db.execute('SELECT status FROM tasks WHERE id=?',(parent['id'],)).fetchone()
            if not latest or latest['status'] not in ('queued','running','waiting'):
                raise ProductError('delegation_closed','Le graphe de travail parent est déjà fermé.',409)
            if db.execute('SELECT count(*) FROM delegations WHERE parent_task_id=?',(parent['id'],)).fetchone()[0]>=4:
                raise ProductError('delegation_capacity','Le nombre de lectures déléguées est atteint.',429)
            active="status IN ('queued','running','waiting','finalizing')"
            global_count = (db.execute('SELECT harness_active_tasks(NULL)').fetchone()[0] if self.is_postgres
                            else db.execute(f'SELECT count(*) FROM tasks WHERE {active}').fetchone()[0])
            if global_count >= total:
                raise ProductError('capacity_reached','Le serveur est occupé.',429)
            actor_count = (db.execute('SELECT harness_active_tasks(?)', (parent['user_id'],)).fetchone()[0] if self.is_postgres
                           else db.execute(f'SELECT count(*) FROM tasks WHERE user_id=? AND {active}', (parent['user_id'],)).fetchone()[0])
            if actor_count >= per_user:
                raise ProductError('user_capacity_reached','Vos travaux atteignent la limite de concurrence.',429)
            original=json.loads(db.execute('SELECT content FROM bindings WHERE id=?',(parent['binding_id'],)).fetchone()[0])
            if original.get('role','main')!='main':
                raise ProductError('delegation_denied','Un agent délégué ne peut pas créer une nouvelle délégation.',403)
            content={**original,'binding_id':bid,'session_id':sid,'role':'subagent','parent_task_id':parent['id'],
                     'revision':1,'native_session_id':None}
            db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)',(sid,parent['user_id'],workspace.id,
                original['provider'],original['account_id'],parent_session['title']+' · lecture',''+bid,'active',now))
            self._record_session_scope(db, sid, workspace.id, parent['user_id'])
            # A delegation inherits the parent's frozen source scope. Growing a
            # membership later must never grow an already-admitted work graph.
            scope = db.execute('SELECT sources_json FROM collab_session_scopes WHERE session_id=?',
                               (parent['session_id'],)).fetchone()
            if scope is not None:
                db.execute('UPDATE collab_session_scopes SET sources_json=? WHERE session_id=?',
                           (scope['sources_json'], sid))
            db.execute('INSERT INTO bindings VALUES(?,?,?,?,?)',(bid,sid,1,encode(content),now))
            from .conversation_titles import automatic_title
            self._new_title(db,sid,automatic_title(parent_session['title']+' · lecture'),delegated=True)
            db.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)',(tid,sid,parent['user_id'],bid,key,ih,text,'queued',None,now,now))
            db.execute('INSERT INTO delegations VALUES(?,?,?,?)',(parent['id'],tid,key,ih))
            self._event(db,parent['session_id'],'delegation.created',{'child_task_id':tid,'role':'subagent'},parent['id'])
            self._event(db,sid,'user.message',{'text':text,'message_id':'user:'+tid,'channel':'user','origin':'explicit_user_delegation'},tid)
            self._event(db,sid,'task.queued',{},tid)
            if dispatch_context is not None:
                self._enqueue_dispatch(db, tid, sid, dispatch_context)
            return dict(db.execute('SELECT * FROM tasks WHERE id=?',(tid,)).fetchone()),True

    def seal_children(self, task_id):
        with self.db() as db:
            db.execute("UPDATE tasks SET status='finalizing',updated_at=? WHERE id=? AND status IN ('queued','running','waiting')",
                       (self.clock(),task_id))
            return [dict(r) for r in db.execute('SELECT t.* FROM tasks t JOIN delegations d ON t.id=d.child_task_id WHERE d.parent_task_id=?',(task_id,))]

    def seal_childless(self, task_id):
        """Admit answer streaming only before any delegation, atomically.

        An existing child must pass the normal report barrier, even if finished.
        A new child cannot race a visible final composition.
        """
        with self.db() as db:
            db.execute('UPDATE tasks SET updated_at=updated_at WHERE id=?', (task_id,))
            if db.execute('SELECT 1 FROM delegations WHERE parent_task_id=?', (task_id,)).fetchone():
                return False
            changed = db.execute("UPDATE tasks SET status='finalizing',updated_at=? WHERE id=? AND status IN ('queued','running','waiting','finalizing')",
                (self.clock(),task_id)).rowcount
            return changed == 1

    def pending_children(self, task_id):
        with self.db() as db:
            return bool(db.execute("SELECT 1 FROM tasks t JOIN delegations d ON t.id=d.child_task_id WHERE d.parent_task_id=? AND t.status IN ('queued','running','waiting','finalizing')",(task_id,)).fetchone())

    def claim_runtime_scope(self, workspace_id, state_path, scope_hash, *, state_is_empty):
        with self.db() as db:
            row=db.execute('SELECT * FROM runtime_scopes WHERE state_path=?',(str(state_path),)).fetchone()
            if row:
                if row['workspace_id']!=workspace_id or row['scope_hash']!=scope_hash:
                    raise ProductError('workspace_state_scope_changed',
                        'Le périmètre de cet état a changé. Une migration vérifiée est nécessaire avant réutilisation.',503)
                return
            if not state_is_empty:
                raise ProductError('workspace_state_scope_unverified',
                    'Cet état historique doit être qualifié avant son adoption dans cet espace.',503)
            db.execute('INSERT INTO runtime_scopes VALUES(?,?,?,?)',
                       (str(state_path),workspace_id,scope_hash,self.clock()))

    def save_provider_login(self,login_id,user_id,provider,binding,public_state):
        with self.db() as db:
            old=db.execute('SELECT user_id,provider,binding,expires_at FROM provider_logins WHERE id=?',(login_id,)).fetchone()
            if old and (old['user_id']!=user_id or old['provider']!=provider or old['binding']!=encode(binding)):
                raise ProductError('provider_login_scope_mismatch','Cette connexion appartient à un autre périmètre.',409)
            expires=public_state.get('expires_at',old['expires_at'] if old else self.clock()+600)
            db.execute('INSERT INTO provider_logins VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET public_state=excluded.public_state,expires_at=excluded.expires_at',
                       (login_id,user_id,provider,encode(binding),encode(public_state),expires))

    def provider_login(self,login_id,user_id,provider):
        with self.db() as db:
            row=db.execute('SELECT * FROM provider_logins WHERE id=? AND user_id=? AND provider=?',(login_id,user_id,provider)).fetchone()
            if not row:
                raise ProductError('not_found','Connexion fournisseur introuvable.',404)
            return {**dict(row),'binding':json.loads(row['binding']),'public_state':json.loads(row['public_state'])}

    def native_session(self,binding_id):
        with self.db() as db:
            row=db.execute('SELECT native_session_id,generation FROM native_session_state WHERE binding_id=?',(binding_id,)).fetchone()
            return dict(row) if row else {'native_session_id':None,'generation':0}

    def update_native_session(self,binding_id,task_id,native_session_id,expected_generation):
        if (not isinstance(native_session_id,str) or not native_session_id or len(native_session_id)>512
                or any(ord(c)<32 for c in native_session_id)):
            raise ProductError('invalid_native_session','Identité de session native invalide.',502)
        with self.db() as db:
            task=db.execute('SELECT binding_id,status FROM tasks WHERE id=?',(task_id,)).fetchone()
            if (not task or task['binding_id']!=binding_id
                    or task['status'] not in ('queued','running','waiting','finalizing')):
                raise ProductError('native_session_stale','Le travail ne peut plus modifier cette reprise de session.',409)
            current=db.execute('SELECT generation FROM native_session_state WHERE binding_id=?',(binding_id,)).fetchone()
            generation=current['generation'] if current else 0
            if generation!=expected_generation:
                raise ProductError('native_session_conflict','Une autre reprise a déjà modifié cette session.',409)
            db.execute('INSERT INTO native_session_state VALUES(?,?,?,?) ON CONFLICT(binding_id) DO UPDATE SET native_session_id=excluded.native_session_id,generation=excluded.generation,updated_at=excluded.updated_at',
                       (binding_id,native_session_id,generation+1,self.clock()))

