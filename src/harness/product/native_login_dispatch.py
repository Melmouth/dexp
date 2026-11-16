"""Host-bound native authentication work, fenced against concurrent model use."""
import json
from contextvars import ContextVar
from contextlib import contextmanager,nullcontext

_NATIVE_LOGIN_LEASE=ContextVar('harness_native_login_lease',default=None)


@contextmanager
def native_login_lease(store,job_id,owner,generation):
    token=_NATIVE_LOGIN_LEASE.set((store,job_id,owner,generation))
    try:yield
    finally:_NATIVE_LOGIN_LEASE.reset(token)


def check_native_login_in_tx(db,store):
    lease=_NATIVE_LOGIN_LEASE.get()
    if lease is not None and lease[0] is store:
        store._assert_native_login(db,*lease[1:],allow_cancel=True)


class NativeLoginDispatchMixin:
    def _native_login_dispatch_init(self,db):
        db.executescript('''CREATE TABLE IF NOT EXISTS native_login_dispatch(
            id TEXT PRIMARY KEY,user_id TEXT NOT NULL,workspace_id TEXT NOT NULL,
            provider TEXT NOT NULL,account_id TEXT NOT NULL,host_id TEXT NOT NULL,
            account_scope TEXT NOT NULL,context TEXT NOT NULL,status TEXT NOT NULL,
            owner TEXT,generation INTEGER NOT NULL DEFAULT 0,expires_at REAL NOT NULL DEFAULT 0,
            deadline_at REAL NOT NULL,cancel_requested INTEGER NOT NULL DEFAULT 0,
            error_code TEXT,created_at REAL NOT NULL,updated_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS native_login_claim ON native_login_dispatch(host_id,status,created_at);''')
        db.execute('''CREATE TABLE IF NOT EXISTS native_account_quarantine(
            scope TEXT PRIMARY KEY,host_id TEXT NOT NULL,job_id TEXT NOT NULL,
            reason TEXT NOT NULL,generation INTEGER NOT NULL,created_at REAL NOT NULL,
            cleared_at REAL,cleared_by TEXT)''')

    @staticmethod
    def _native_login_error(code,message='Cette connexion ne peut plus être poursuivie.'):
        from .store import ProductError
        return ProductError(code,message,409)

    def enqueue_native_login(self,job_id,context,*,_db=None):
        from .store import encode
        keys={'user_id','workspace_id','provider','account_id','native_host_id','account_scope','operation','payload_ref','deadline_at'}
        required=keys-{'payload_ref','deadline_at'}
        if (not isinstance(context,dict) or set(context)-keys or required-set(context)
                or any(not isinstance(context[key],str) or not context[key] or len(context[key])>512
                       or any(ord(c)<32 for c in context[key]) for key in required)
                or context['provider'] not in {'codex','claude'}
                or context['operation'] not in {'start','poll','disconnect'}
                or not isinstance(job_id,str) or not 1<=len(job_id)<=128):
            raise self._native_login_error('native_login_context_invalid')
        if context.get('payload_ref') is not None and (not isinstance(context['payload_ref'],str)
                or len(context['payload_ref'])>512):raise self._native_login_error('native_login_context_invalid')
        now=self.clock();deadline=context.get('deadline_at',now+600)
        if type(deadline) not in (int,float) or not now<deadline<=now+3600:
            raise self._native_login_error('native_login_deadline_invalid')
        serialized=encode(context)
        with (self.db() if _db is None else nullcontext(_db)) as db:
            self._expire_native_logins(db)
            active=db.execute('''SELECT * FROM native_login_dispatch WHERE user_id=? AND workspace_id=?
                AND provider=? AND account_id=? AND host_id=? AND status IN ('queued','running')
                ORDER BY created_at LIMIT 1''',(context['user_id'],context['workspace_id'],context['provider'],
                context['account_id'],context['native_host_id'])).fetchone()
            if active and json.loads(active['context'])['operation']==context['operation']:
                return dict(active)|{'context':json.loads(active['context']),'replayed':True}
            previous=db.execute('SELECT * FROM native_login_dispatch WHERE id=?',(job_id,)).fetchone()
            if previous:
                if previous['context']!=serialized:raise self._native_login_error('native_login_idempotency_conflict')
                return dict(previous)|{'context':json.loads(previous['context']),'replayed':True}
            db.execute('''INSERT INTO native_login_dispatch
                (id,user_id,workspace_id,provider,account_id,host_id,account_scope,context,status,deadline_at,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,'queued',?,?,?)''',
                (job_id,context['user_id'],context['workspace_id'],context['provider'],context['account_id'],
                 context['native_host_id'],context['account_scope'],serialized,deadline,now,now))
            return dict(db.execute('SELECT * FROM native_login_dispatch WHERE id=?',(job_id,)).fetchone())|{'context':dict(context),'replayed':False}

    def create_native_auth_flow(self,job_id,binding,public_state,context):
        from .store import encode
        if (not isinstance(binding,dict) or not isinstance(public_state,dict)
                or any(binding.get(key)!=context.get(key) for key in ('user_id','workspace_id','provider','account_id','native_host_id'))
                or public_state.get('login_id')!=job_id):
            raise self._native_login_error('native_login_context_invalid')
        expiry=public_state.get('expires_at')
        if type(expiry) not in (int,float) or not self.clock()<expiry<=self.clock()+3600:
            raise self._native_login_error('native_login_deadline_invalid')
        with self.db() as db:
            job=self.enqueue_native_login(job_id,context,_db=db)
            if job['replayed']:
                previous=db.execute('SELECT 1 FROM provider_logins WHERE id=? AND user_id=? AND provider=?',
                    (job['id'],context['user_id'],context['provider'])).fetchone()
                if not previous:raise self._native_login_error('native_login_flow_incomplete')
                return job
            db.execute('INSERT INTO provider_logins VALUES(?,?,?,?,?,?)',
                (job_id,context['user_id'],context['provider'],encode(binding),encode(public_state),expiry))
            return job

    def _expire_native_logins(self,db):
        now=self.clock()
        rows=db.execute("SELECT * FROM native_login_dispatch WHERE status='running' AND (expires_at<=? OR deadline_at<=?)",(now,now)).fetchall()
        for row in rows:
            self._quarantine_native_login(db,row,'native_login_owner_lost')
            db.execute("UPDATE native_login_dispatch SET status='interrupted',owner=NULL,error_code='native_login_owner_lost',updated_at=? WHERE id=? AND generation=? AND status='running'",(now,row['id'],row['generation']))
            db.execute('DELETE FROM native_account_leases WHERE task_id=? AND generation=?',('login:'+row['id'],row['generation']))
        db.execute("UPDATE native_login_dispatch SET status='expired',error_code='native_login_expired',updated_at=? WHERE status='queued' AND deadline_at<=?",(now,now))

    def _quarantine_native_login(self,db,row,reason):
        db.execute('''INSERT INTO native_account_quarantine(scope,host_id,job_id,reason,generation,created_at)
            VALUES(?,?,?,?,?,?) ON CONFLICT(scope) DO UPDATE SET host_id=excluded.host_id,job_id=excluded.job_id,
            reason=excluded.reason,generation=excluded.generation,created_at=excluded.created_at,cleared_at=NULL,cleared_by=NULL''',
            (row['account_scope'],row['host_id'],row['id'],reason,row['generation'],self.clock()))
        account=db.execute('SELECT content FROM provider_accounts WHERE user_id=? AND workspace_id=? AND provider=? AND account_id=?',
            (row['user_id'],row['workspace_id'],row['provider'],row['account_id'])).fetchone()
        if account:
            value=json.loads(account['content']);value['connection_status']='needs_reauthentication'
            self._upsert_provider_account(db,value)

    def clear_native_account_quarantine(self,scope,operator_user_id,*,confirm_host_cleanup=False):
        if not operator_user_id or confirm_host_cleanup is not True:
            raise self._native_login_error('native_account_cleanup_confirmation_required')
        with self.db() as db:
            row=db.execute('SELECT * FROM native_account_quarantine WHERE scope=? AND cleared_at IS NULL',(scope,)).fetchone()
            if not row:return {'scope':scope,'cleared':False}
            db.execute('UPDATE native_account_quarantine SET cleared_at=?,cleared_by=? WHERE scope=?',
                (self.clock(),operator_user_id,scope))
            db.execute('DELETE FROM native_account_leases WHERE scope=? AND expires_at<=?',(scope,self.clock()))
            return {'scope':scope,'cleared':True,'requires_reauthentication':True}

    def claim_native_login(self,owner,host_id,*,ttl=30):
        if not owner or not host_id or not 5<=ttl<=300:raise ValueError('Invalid native login ownership')
        now=self.clock()
        with self.db() as db:
            self._expire_native_logins(db)
            lock=' FOR UPDATE SKIP LOCKED' if self.is_postgres else ''
            rows=db.execute("SELECT * FROM native_login_dispatch WHERE host_id=? AND status='queued' AND cancel_requested=0 ORDER BY created_at LIMIT 32"+lock,(host_id,)).fetchall()
            for row in rows:
                if db.execute('SELECT 1 FROM native_account_quarantine WHERE scope=? AND cleared_at IS NULL',(row['account_scope'],)).fetchone():continue
                generation=row['generation']+1
                changed=db.execute('''INSERT INTO native_account_leases(scope,task_id,owner,generation,expires_at)
                    VALUES(?,?,?,?,?) ON CONFLICT(scope) DO UPDATE SET task_id=excluded.task_id,owner=excluded.owner,
                    generation=excluded.generation,expires_at=excluded.expires_at WHERE native_account_leases.expires_at<=?''',
                    (row['account_scope'],'login:'+row['id'],owner,generation,now+ttl,now))
                if not changed.rowcount:continue
                db.execute("UPDATE native_login_dispatch SET status='running',owner=?,generation=?,expires_at=?,updated_at=? WHERE id=?",(owner,generation,now+ttl,now,row['id']))
                return dict(db.execute('SELECT * FROM native_login_dispatch WHERE id=?',(row['id'],)).fetchone())|{'context':json.loads(row['context'])}
        return None

    def _assert_native_login(self,db,job_id,owner,generation,*,allow_cancel=False):
        row=db.execute('SELECT * FROM native_login_dispatch WHERE id=?',(job_id,)).fetchone()
        if (not row or row['status']!='running' or row['owner']!=owner or row['generation']!=generation
                or row['expires_at']<=self.clock() or row['deadline_at']<=self.clock()
                or row['cancel_requested'] and not allow_cancel):
            raise self._native_login_error('native_login_ownership_lost')
        return row

    def assert_native_login(self,job_id,owner,generation):
        with self.read_db() as db:return dict(self._assert_native_login(db,job_id,owner,generation))

    def renew_native_login(self,job_id,owner,generation,*,ttl=30):
        if not 5<=ttl<=300:raise ValueError('Invalid native login lease duration')
        with self.db() as db:
            row=self._assert_native_login(db,job_id,owner,generation)
            expires=min(self.clock()+ttl,row['deadline_at'])
            db.execute('UPDATE native_login_dispatch SET expires_at=?,updated_at=? WHERE id=?',(expires,self.clock(),job_id))
            changed=db.execute('UPDATE native_account_leases SET expires_at=? WHERE scope=? AND task_id=? AND owner=? AND generation=?',
                              (expires,row['account_scope'],'login:'+job_id,owner,generation))
            if changed.rowcount!=1:raise self._native_login_error('native_login_ownership_lost')
            return expires

    def finish_native_login(self,job_id,owner,generation,status,error_code=None):
        if status not in {'completed','failed','cancelled','interrupted'}:raise ValueError('Invalid native login terminal state')
        with self.db() as db:
            row=db.execute('SELECT * FROM native_login_dispatch WHERE id=?',(job_id,)).fetchone()
            if not row or row['owner']!=owner or row['generation']!=generation or row['status']!='running':return False
            if row['expires_at']<=self.clock() or row['deadline_at']<=self.clock():
                status='interrupted';error_code='native_login_owner_lost'
                self._quarantine_native_login(db,row,error_code)
            elif status=='interrupted':
                self._quarantine_native_login(db,row,error_code or 'native_login_cleanup_unconfirmed')
            if row['cancel_requested']:status='cancelled'
            db.execute('UPDATE native_login_dispatch SET status=?,error_code=?,expires_at=0,owner=NULL,updated_at=? WHERE id=?',
                       (status,error_code,self.clock(),job_id))
            db.execute('DELETE FROM native_account_leases WHERE scope=? AND task_id=? AND owner=? AND generation=?',
                       (row['account_scope'],'login:'+job_id,owner,generation))
            return True

    def native_login_dispatch(self,job_id,user_id):
        # Public polling must not acquire coordinator authority or clean up
        # another account. Coordinators expire/quarantine before claiming any
        # login or model job; the user sees the same expired state immediately.
        with self.read_db() as db:
            row=db.execute('SELECT * FROM native_login_dispatch WHERE id=? AND user_id=?',(job_id,user_id)).fetchone()
            if not row:raise self._native_login_error('native_login_not_found')
            value=dict(row)|{'context':json.loads(row['context'])}
            now=self.clock()
            if value['status']=='running' and (value['expires_at']<=now or value['deadline_at']<=now):
                value.update(status='interrupted',owner=None,error_code='native_login_owner_lost')
            elif value['status']=='queued' and value['deadline_at']<=now:
                value.update(status='expired',error_code='native_login_expired')
            return value

    def cancel_native_login(self,job_id,user_id):
        with self.db() as db:
            row=db.execute('SELECT * FROM native_login_dispatch WHERE id=? AND user_id=?',(job_id,user_id)).fetchone()
            if not row:raise self._native_login_error('native_login_not_found')
            # The owner must terminate its native child before releasing the
            # account lease; requesting cancellation cannot free a live process.
            # Compute from the locked UPDATE tuple: a coordinator may have
            # claimed a queued job since the initial authorization read.
            db.execute("""UPDATE native_login_dispatch SET cancel_requested=1,
                status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END,
                updated_at=? WHERE id=?""",(self.clock(),job_id))
            status=db.execute('SELECT status FROM native_login_dispatch WHERE id=? AND user_id=?',
                              (job_id,user_id)).fetchone()['status']
            return {'id':job_id,'status':status,'cancel_requested':True}
