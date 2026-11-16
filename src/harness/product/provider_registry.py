"""Revisioned operator connection configuration and private account metadata."""
import json
import hashlib
from uuid import uuid4


def encode(value):
    from .store import encode as serialize
    return serialize(value)


class ProviderRegistryMixin:
    def _provider_registry_init(self,db):
        db.executescript('''CREATE TABLE IF NOT EXISTS provider_registry(kind TEXT PRIMARY KEY,content TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS provider_accounts(user_id TEXT NOT NULL,workspace_id TEXT NOT NULL,
                provider TEXT NOT NULL,account_id TEXT NOT NULL,content TEXT NOT NULL,
                PRIMARY KEY(user_id,workspace_id,provider,account_id));
            CREATE TABLE IF NOT EXISTS provider_connections(connection_id TEXT PRIMARY KEY,content TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS provider_registry_revisions(kind TEXT PRIMARY KEY,revision INTEGER NOT NULL,updated_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS provider_registry_audit(id TEXT PRIMARY KEY,kind TEXT NOT NULL,revision INTEGER NOT NULL,
                actor_user_id TEXT NOT NULL,before_sha256 TEXT NOT NULL,after_sha256 TEXT NOT NULL,created_at REAL NOT NULL);''')
        old=db.execute("SELECT content FROM provider_registry WHERE kind='connections'").fetchone()
        revision=db.execute("SELECT 1 FROM provider_registry_revisions WHERE kind='connections'").fetchone()
        if old and not revision:
            from harness.persistence.connection import _MIGRATING,MigrationRequired
            if self.is_postgres and not _MIGRATING.get():
                raise MigrationRequired('Provider registry metadata requires an explicit migration')
            values=self._validate_provider_connections(json.loads(old['content']))
            for value in values:db.execute('INSERT INTO provider_connections VALUES(?,?)',(value['id'],encode(value)))
            db.execute("INSERT INTO provider_registry_revisions VALUES('connections',1,?)",(self.clock(),))

    def _load_provider_registry(self,kind):
        with self.read_db() as db:
            row=db.execute('SELECT content FROM provider_registry WHERE kind=?',(kind,)).fetchone()
            return json.loads(row['content']) if row else None

    def _save_provider_registry(self,kind,values):
        if not isinstance(values,list) or any(not isinstance(value,dict) for value in values):
            raise ValueError('Provider registry must contain structured entries')
        from harness.core.store import redact
        if redact(values) != values:
            raise ValueError('Provider registry cannot contain secret material')
        with self.db() as db:
            db.execute('INSERT INTO provider_registry VALUES(?,?) ON CONFLICT(kind) DO UPDATE SET content=excluded.content',(kind,encode(values)))

    def load_provider_accounts(self):
        with self.read_db() as db:
            initialized=db.execute("SELECT 1 FROM provider_registry WHERE kind='accounts'").fetchone()
            if not initialized:return None
            return [json.loads(row['content']) for row in db.execute('SELECT content FROM provider_accounts ORDER BY user_id,workspace_id,provider,account_id')]

    def _upsert_provider_account(self,db,value):
        from .providers import ProviderAccount
        from dataclasses import asdict
        account=asdict(ProviderAccount(**value))
        db.execute('INSERT INTO provider_accounts(user_id,workspace_id,provider,account_id,content) VALUES(?,?,?,?,?) ON CONFLICT(user_id,workspace_id,provider,account_id) DO UPDATE SET content=excluded.content',
                   (*[account[key] for key in ('user_id','workspace_id','provider','account_id')],encode(account)))

    def upsert_provider_account(self,value):
        with self.db() as db:
            self._upsert_provider_account(db,value)
            db.execute("INSERT OR IGNORE INTO provider_registry VALUES('accounts','true')")

    def bootstrap_provider_accounts(self,values):
        with self.db() as db:
            if db.execute("SELECT 1 FROM provider_registry WHERE kind='accounts'").fetchone():return False
            for value in values:self._upsert_provider_account(db,value)
            db.execute("INSERT INTO provider_registry VALUES('accounts','true')")
            return True

    def save_provider_accounts(self,values):
        # Backward-compatible caller: merge identities atomically; deletion is
        # an explicit account disconnect, never omission from a stale snapshot.
        with self.db() as db:
            for value in values:self._upsert_provider_account(db,value)
            db.execute("INSERT OR IGNORE INTO provider_registry VALUES('accounts','true')")

    def load_provider_connections(self):
        with self.read_db() as db:
            marker=db.execute("SELECT 1 FROM provider_registry WHERE kind='connections'").fetchone()
            if not marker:return None
            return [json.loads(row['content']) for row in db.execute('SELECT content FROM provider_connections ORDER BY connection_id')]

    @staticmethod
    def _validate_provider_connections(values):
        from .api_connections import APIConnection
        from dataclasses import asdict
        from harness.core.store import redact
        if not isinstance(values,list) or any(not isinstance(value,dict) for value in values) or redact(values)!=values:
            raise ValueError('Provider connections must contain only validated configuration and secret references')
        parsed=[asdict(APIConnection(**value)) for value in values]
        if len({value['id'] for value in parsed})!=len(parsed):raise ValueError('Duplicate provider connection identity')
        return sorted(parsed,key=lambda value:value['id'])

    def provider_connections_revision(self):
        with self.read_db() as db:
            row=db.execute("SELECT revision FROM provider_registry_revisions WHERE kind='connections'").fetchone()
            return row['revision'] if row else 0

    load_provider_connections_revision=provider_connections_revision

    def _replace_provider_connections(self,db,values,revision,actor):
        before=[json.loads(row['content']) for row in db.execute('SELECT content FROM provider_connections ORDER BY connection_id')]
        db.execute('DELETE FROM provider_connections')
        for value in values:db.execute('INSERT INTO provider_connections VALUES(?,?)',(value['id'],encode(value)))
        db.execute("INSERT INTO provider_registry VALUES('connections',?) ON CONFLICT(kind) DO UPDATE SET content=excluded.content",(encode(values),))
        db.execute("INSERT INTO provider_registry_revisions VALUES('connections',?,?) ON CONFLICT(kind) DO UPDATE SET revision=excluded.revision,updated_at=excluded.updated_at",(revision,self.clock()))
        db.execute('INSERT INTO provider_registry_audit VALUES(?,?,?,?,?,?,?)',
            (uuid4().hex,'connections',revision,actor,hashlib.sha256(encode(before).encode()).hexdigest(),hashlib.sha256(encode(values).encode()).hexdigest(),self.clock()))

    def bootstrap_provider_connections(self,values):
        values=self._validate_provider_connections(values)
        with self.db() as db:
            if db.execute("SELECT 1 FROM provider_registry WHERE kind='connections'").fetchone():return False
            self._replace_provider_connections(db,values,1,'operator-bootstrap')
            return True

    def replace_provider_connections(self,values,expected_revision,*,actor_user_id='local-operator'):
        from .store import ProductError
        values=self._validate_provider_connections(values)
        if type(expected_revision) is not int or expected_revision<0 or not isinstance(actor_user_id,str) or not actor_user_id:
            raise ValueError('Explicit operator revision and actor are required')
        with self.db() as db:
            row=db.execute("SELECT revision FROM provider_registry_revisions WHERE kind='connections'").fetchone()
            current=row['revision'] if row else 0
            if current!=expected_revision:raise ProductError('provider_registry_revision_conflict','Cette configuration a changé ; relisez sa révision avant de la remplacer.',409)
            before=[json.loads(row['content']) for row in db.execute('SELECT content FROM provider_connections ORDER BY connection_id')]
            if current and encode(before)==encode(values):return {'revision':current,'replayed':True,'connections':len(values)}
            self._replace_provider_connections(db,values,current+1,actor_user_id)
            return {'revision':current+1,'replayed':False,'connections':len(values)}

    def save_provider_connections(self,values):
        # Compatibility callers bootstrap once; ordinary replica startup never
        # overwrites a configuration approved by a newer operator transaction.
        return self.bootstrap_provider_connections(values)
