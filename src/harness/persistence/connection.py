"""Relational PostgreSQL state adapter with explicit schema admission.

The compatibility dialect is confined to storage. It stores ordinary PostgreSQL
tables, keys, views and triggers; no SQLite database or serialized database blob
is used as an authority in PostgreSQL mode.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import os
from pathlib import Path
import re
import sqlite3
from functools import lru_cache

from .settings import DatabaseTarget, target_for, state_target_for


_MIGRATING = ContextVar('harness_state_migration', default=False)
_BORROWED = ContextVar('harness_borrowed_state_connections', default={})
_REMOTE = None
_SQLITE_CONNECT = sqlite3.connect


class MigrationRequired(RuntimeError):
    pass


@contextmanager
def migration_context():
    token = _MIGRATING.set(True)
    try:
        yield
    finally:
        _MIGRATING.reset(token)


def is_postgres(value):
    return (isinstance(value, PGConnection) or target_for(value) is not None
            or _REMOTE is not None and _path_key(value) in _REMOTE['paths'])


def _path_key(value):
    text = str(value)
    if text.startswith('file:'):
        from urllib.parse import unquote, urlsplit
        text = unquote(urlsplit(text).path)
    return str(Path(text).resolve())


@contextmanager
def borrowed_connection(path, connection):
    entries = dict(_BORROWED.get())
    entries[_path_key(path)] = connection
    token = _BORROWED.set(entries)
    try:
        yield
    finally:
        _BORROWED.reset(token)


def connect(database, *args, persistence=None, **kwargs):
    if _REMOTE is not None and _path_key(database) in _REMOTE['paths']:
        from .broker import RemoteConnection
        return RemoteConnection(_REMOTE,_path_key(database))
    if not isinstance(database, DatabaseTarget):
        borrowed = _BORROWED.get().get(_path_key(database)) if str(database) != ':memory:' else None
        if borrowed is not None:
            return BorrowedConnection(borrowed)
    target = state_target_for(database, persistence)
    if target is None:
        return sqlite3.connect(database, *args, **kwargs)
    if target.settings.mode == 'sqlite':
        from .sqlite_core import SQLiteCoreConnection
        from .sqlite_revisions import admit
        if isinstance(database, DatabaseTarget):
            raise ValueError('A local SQLite authority requires its physical state path')
        existed = Path(_path_key(database)).is_file()
        connection = SQLiteCoreConnection(database, target.logical_name, target.settings, *args, **kwargs)
        try:
            return admit(connection, target.logical_name, target.settings, existed_before=existed,
                         read_only='mode=ro' in str(database))
        except BaseException:
            connection.close()
            raise
    return PGConnection(target, read_only=('mode=ro' in str(database)))


def connect_local_state(database, *args, logical_name, **kwargs):
    """Open an explicitly local authority, independently of remote state roots.

    Client journals must retain the same identity before and after a workspace
    starts, and must never inherit its PostgreSQL credentials or namespace.
    Historical files still require the explicit operator migration context.
    """
    from .settings import PersistenceSettings
    from .sqlite_core import SQLiteCoreConnection
    from .sqlite_revisions import admit
    settings = PersistenceSettings()
    settings.database(logical_name)  # Validate the trusted logical identifier.
    existed = Path(_path_key(database)).is_file()
    connection = SQLiteCoreConnection(database, logical_name, settings, *args, **kwargs)
    try:
        return admit(connection, logical_name, settings, existed_before=existed,
                     read_only='mode=ro' in str(database))
    except BaseException:
        connection.close()
        raise


def split_script(script):
    statement = ''
    for character in script:
        statement += character
        if character == ';' and sqlite3.complete_statement(statement):
            if statement.strip():
                yield statement.strip()
            statement = ''
    if statement.strip():
        yield statement.strip()


class Row(dict):
    """SQLite-row shaped result, with both positional and named access."""
    def __getitem__(self, key):
        return tuple(self.values())[key] if isinstance(key, (int, slice)) else super().__getitem__(key)

    def __iter__(self):
        return iter(self.values())


class PGCursor:
    def __init__(self, connection):
        self.connection = connection
        self.row_factory = connection.row_factory
        self._result = None
        self._description = None
        self._rowcount = -1
        self._hidden_result = False
        self._hide_rowid = False
        self.lastrowid = None

    @property
    def description(self):
        value=self._description
        return tuple(column for column in value if not self._hide_rowid or column[0]!='rowid') if value is not None else None

    @property
    def rowcount(self):
        return self._rowcount

    def execute(self, statement, parameters=()):
        self._hidden_result = False
        projection=re.search(r'\bSELECT\b(.*?)\bFROM\b',str(statement),re.I|re.S)
        self._hide_rowid=bool(projection and re.search(r'(?:^|,)\s*(?:\w+\.)?\*',projection[1])
                              and not re.search(r'\browid\b',projection[1],re.I))
        self.lastrowid = None
        if re.match(r'\s*(INSERT|UPDATE|DELETE|REPLACE)\b',str(statement),re.I):
            self.connection._write_lock()
        # Native repositories may pass SQLAlchemy Core statements directly.
        # The legacy SQL dialect is confined to retained string callers.
        native = not isinstance(statement, str)
        if native:
            command, hidden = statement, False
            if any(getattr(statement, flag, False) for flag in ('is_insert','is_update','is_delete')):
                self.connection._write_lock()
        else:
            command, parameters, hidden = self.connection.prepare(statement, parameters)
        if command is None:
            self._result = self.connection.core.exec_driver_sql('SELECT NULL WHERE FALSE')
            self._description = self._result.cursor.description
            self._rowcount = self._result.rowcount
            self._hidden_result = True
            return self
        try:
            if re.match(r'\s*(INSERT|UPDATE|DELETE|REPLACE)\b',str(command),re.I):
                # Every canonical writer, including retained registries, takes
                # the same transaction lock. Operator backup can freeze the
                # complete logical authority while exporting one snapshot.
                self.connection._write_lock()
            if native:
                self._result = self.connection.core.execute(command, parameters or {})
            else:
                self._result = self.connection.core.exec_driver_sql(command, parameters or None,
                    execution_options={'no_parameters': not bool(parameters)})
            self._description = self._result.cursor.description if self._result.cursor is not None else None
            self._rowcount = self._result.rowcount
            if not native and re.match(r'\s*BEGIN\b',command,re.I):
                from .security import apply_state_scope
                apply_state_scope(self.connection)
            if hidden:
                value = self._result.fetchone()
                self.lastrowid = value[0] if value else None
                self._hidden_result = True
            if not native:
                self.connection._after_statement(statement)
            return self
        except Exception as exc:
            # The native diagnostic is available to the operator as the cause;
            # public tool errors never contain DSNs or source/state row values.
            state = getattr(getattr(exc,'orig',exc), 'pgcode', None)
            if state:
                kind = sqlite3.IntegrityError if state.startswith('23') else sqlite3.OperationalError
                primary=getattr(getattr(getattr(exc,'orig',exc),'diag',None),'message_primary','')
                # This migration-owned fence text is a public recovery contract,
                # unlike arbitrary driver diagnostics and statement values.
                error = kind('An obsolete state writer must stop before cutover' if state=='23514'
                    and primary=='An obsolete state writer must stop before cutover'
                    else 'PostgreSQL state statement failed (SQLSTATE ' + state + ')')
                error.sqlstate = state
                raise error from exc
            raise

    def executemany(self, statement, parameters):
        for values in parameters:
            self.execute(statement, values)
        return self

    def _row(self, value):
        if value is None:
            return None
        columns=self._description
        selected=[(column[0],item) for column,item in zip(columns,value) if not self._hide_rowid or column[0]!='rowid']
        if self.row_factory is None:return tuple(item for _name,item in selected)
        return Row(selected)

    def fetchone(self):
        return None if self._hidden_result or self._description is None else self._row(self._result.fetchone())

    def fetchall(self):
        return [] if self._hidden_result or self._description is None else [self._row(value) for value in self._result.fetchall()]

    def fetchmany(self, size=1):
        return [] if self._hidden_result or self._description is None else [self._row(value) for value in self._result.fetchmany(size)]

    def __iter__(self):
        while (row := self.fetchone()) is not None:
            yield row

    def close(self):
        if self._result is not None:
            self._result.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


from .alembic.functions_0001 import _FUNCTIONS



def _binds(sql, parameters):
    """Translate qmarks without touching literals, comments or JSON paths."""
    out, quote, index = [], None, 0
    while index < len(sql):
        char = sql[index]
        if quote:
            out.append('%%' if char == '%' and parameters else char)
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    out.append(quote);index += 1
                else:
                    quote = None
        elif char in "'\"":
            quote = char;out.append(char)
        elif char == '?':
            out.append('%s')
        elif char == '%' and parameters:
            out.append('%%')
        else:
            out.append(char)
        index += 1
    return ''.join(out)


def _types(sql):
    parts=re.split(r"('(?:[^']|'')*')",sql)
    for index in range(0,len(parts),2):
        for before,after in (('REAL','DOUBLE PRECISION'),('INTEGER','BIGINT'),('BLOB','BYTEA')):
            parts[index]=re.sub(r'\b'+before+r'\b',after,parts[index],flags=re.I)
    return ''.join(parts)


@lru_cache(maxsize=512)
def _declared_columns(statement,table):
    """Use the retained dialect parser only; this database contains no state."""
    with _SQLITE_CONNECT(':memory:') as schema:
        schema.execute(statement)
        columns=[(row[1],row[2],row[3],row[5]) for row in schema.execute('PRAGMA table_xinfo("'+table+'")')]
        uniques=[]
        for index in schema.execute('PRAGMA index_list("'+table+'")'):
            if index[2]:uniques.append(tuple(row[2] for row in schema.execute('PRAGMA index_info("'+index[1]+'")')))
        return columns,uniques


class PGConnection:
    dialect = 'postgres'
    is_postgres = True

    def __init__(self, target, *, read_only=False):
        import psycopg2
        from psycopg2 import sql
        self.target = target
        self.row_factory = None
        self._schema = target.schema
        self._migrate = bool(_MIGRATING.get() or target.settings.auto_migrate)
        self._primary = {}
        self._generated = {}
        self._fts = {}
        self._closed = False
        self._read_only = read_only
        self._write_scope = 'legacy'
        self._revision_running = False
        from .revisions import baseline_for
        self._operator_extension = baseline_for(target.logical_name)[1] is None
        reference=target.settings.migration_dsn_env if self._migrate and target.settings.migration_dsn_env else target.settings.dsn_env
        value = os.environ.get(reference or '')
        if not value:
            raise ValueError('PostgreSQL state connection reference is unavailable')
        try:
            from .engines import engine_for
            self.core = engine_for(value).connect()
            self._raw = self.core.connection.dbapi_connection
        except Exception:
            raise ConnectionError('PostgreSQL state authority is unavailable') from None
        try:
            self._raw.autocommit = True
            with self._raw.cursor() as cursor:
                cursor.execute('SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user')
                role,superuser,bypass=cursor.fetchone()
                cursor.execute('SELECT EXISTS(SELECT 1 FROM pg_roles WHERE (rolsuper OR rolbypassrls) AND pg_has_role(current_user,oid,\'MEMBER\'))')
                elevated_membership=cursor.fetchone()[0]
                if not self._migrate and (superuser or bypass or elevated_membership or target.settings.application_role is not None and role!=target.settings.application_role):
                    raise ValueError('PostgreSQL application role must be non-superuser, non-BYPASSRLS and match its configured identity')
                cursor.execute('SELECT 1 FROM pg_namespace WHERE nspname=%s', (self._schema,))
                present = cursor.fetchone()
                if not present and not self._migrate:
                    raise MigrationRequired('PostgreSQL state schema requires explicit migration: ' + self._schema)
                if not present:
                    cursor.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(self._schema)))
                if not self._migrate:
                    cursor.execute('SELECT 1 FROM pg_namespace WHERE nspname=%s AND pg_has_role(current_user,nspowner,\'MEMBER\')',(self._schema,))
                    if cursor.fetchone():
                        raise ValueError('PostgreSQL application role must not own its state schema')
                    cursor.execute("SELECT 1 FROM pg_class WHERE relnamespace=%s::regnamespace AND relkind='r' AND pg_has_role(current_user,relowner,'MEMBER') LIMIT 1",(self._schema,))
                    if cursor.fetchone():
                        raise ValueError('PostgreSQL application role must not own or assume ownership of authoritative tables')
                cursor.execute(sql.SQL('SET search_path TO {}, pg_catalog').format(sql.Identifier(self._schema)))
                cursor.execute("SELECT set_config('harness.namespace',%s,false)", (self._schema,))
            from .revisions import migrate, verify
            if self._migrate:
                if not self.in_transaction:
                    self.core.exec_driver_sql('BEGIN')
                migrate(self)
            else:
                verify(self)
        except BaseException:
            self.close()
            raise

    @property
    def in_transaction(self):
        from psycopg2.extensions import TRANSACTION_STATUS_IDLE
        return self._raw.get_transaction_status() != TRANSACTION_STATUS_IDLE

    @property
    def total_changes(self):
        return 0

    def cursor(self):
        return PGCursor(self)

    def execute(self, statement, parameters=()):
        return self.cursor().execute(statement, parameters)

    def executemany(self, statement, parameters):
        return self.cursor().executemany(statement, parameters)

    def executescript(self, script):
        for statement in split_script(script):
            self.execute(statement)
        return self.cursor()

    def commit(self):
        if self.in_transaction:
            with self._raw.cursor() as cursor:
                cursor.execute('COMMIT')
        self.core.commit()

    def rollback(self):
        if self.in_transaction:
            with self._raw.cursor() as cursor:
                cursor.execute('ROLLBACK')
        self.core.rollback()

    def close(self):
        if not self._closed:
            try:
                self.rollback()
            except BaseException:
                # A disconnected backend cannot be returned as a healthy pool
                # entry, even when rollback itself is the failing operation.
                self.core.invalidate()
                raise
            finally:
                try:
                    self.core.close()
                finally:
                    self._closed = True

    def __enter__(self):
        if not self.in_transaction:
            self.execute('BEGIN')
        return self

    def __exit__(self, kind, *_):
        self.rollback() if kind else self.commit()

    def _relation(self, name):
        with self._raw.cursor() as cursor:
            cursor.execute('SELECT relkind FROM pg_class WHERE relnamespace=%s::regnamespace AND relname=%s',
                           (self._schema, name))
            return cursor.fetchone()

    def _write_lock(self):
        if self._read_only:
            raise sqlite3.OperationalError('PostgreSQL state connection is read-only')
        key=int.from_bytes(hashlib.sha256(self._schema.encode()).digest()[:8],'big',signed=True)
        with self._raw.cursor() as cursor:
            if not self.in_transaction:
                self.core.exec_driver_sql('BEGIN')
                from .security import apply_state_scope
                apply_state_scope(self)
            command = ('SELECT pg_advisory_xact_lock_shared(%s)' if self._write_scope == 'product'
                       else 'SELECT pg_advisory_xact_lock(%s)')
            cursor.execute(command,(key,))

    def begin_product(self):
        """Product writers share the maintenance barrier, then lock resources.

        Retained SQLite-style read/modify/write callers remain serialized until
        their repository has an explicit narrower concurrency contract.
        """
        if self.in_transaction:
            raise sqlite3.OperationalError('A product unit of work must start before its first statement')
        self._write_scope = 'product'
        self._write_lock()
        return self

    def lock_resources(self, keys, *, shared=False):
        """Lock stable resource identities in deterministic order, not a schema."""
        import json
        if type(shared) is not bool:
            raise ValueError('The resource lock mode must be explicit')
        if not isinstance(keys,(list,tuple,set,frozenset)) or len(keys)>1024:
            raise ValueError('Resource locks require a bounded set of identities')
        encoded=[]
        for item in keys:
            if isinstance(item,(tuple,list)):
                if not item or any(not isinstance(part,str) or not part or len(part)>1024 for part in item):
                    raise ValueError('Invalid resource identity')
                item=json.dumps(item,separators=(',',':'))
            if not isinstance(item,str) or not item or len(item)>8192 or '\x00' in item:
                raise ValueError('Invalid resource identity')
            encoded.append(item)
        if self._read_only:
            if not shared:
                raise sqlite3.OperationalError('An exclusive state resource lock requires a writable unit of work')
            if not self.in_transaction:
                self.execute('BEGIN READ ONLY')
        else:
            self._write_lock()
        with self._raw.cursor() as cursor:
            for item in sorted(set(encoded)):
                key=int.from_bytes(hashlib.sha256((self._schema+'\0resource\0'+item).encode()).digest()[:8],'big',signed=True)
                command=('SELECT pg_advisory_xact_lock_shared(%s)' if shared else
                         'SELECT pg_advisory_xact_lock(%s)')
                cursor.execute(command,(key,))

    @contextmanager
    def transaction(self, *, mode='write', scope='legacy'):
        if mode not in ('read','write') or scope not in ('legacy','product'):
            raise ValueError('Unknown state transaction mode')
        if self.in_transaction:
            raise sqlite3.OperationalError('Nested state units of work are not implicit')
        if mode=='write':
            self.begin_product() if scope=='product' else self.execute('BEGIN IMMEDIATE')
        else:
            self.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
        try:
            yield self
            self.commit()
        except BaseException:
            self.rollback()
            raise

    def _columns(self, table):
        with self._raw.cursor() as cursor:
            cursor.execute('''SELECT a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
                pg_get_expr(d.adbin,d.adrelid),a.attgenerated,a.attidentity,
                EXISTS(SELECT 1 FROM pg_constraint c WHERE c.conrelid=a.attrelid AND c.contype='p' AND a.attnum=ANY(c.conkey))
                FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
                WHERE a.attrelid=to_regclass(%s) AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum''', (table,))
            return cursor.fetchall()

    def _schema_statement(self, statement):
        """Normal operation verifies schema objects; only migrations create them."""
        match = re.match(r'\s*CREATE\s+(?:VIRTUAL\s+)?(TABLE|VIEW|INDEX|TRIGGER)\s+(?:IF NOT EXISTS\s+)?["\[]?([\w]+)', statement, re.I)
        if not match:
            if re.match(r'\s*(ALTER|DROP)\s', statement, re.I) and not self._ddl_allowed:
                raise MigrationRequired('Schema changes require an explicit state migration')
            return False
        kind, name = match.groups()
        if not self._ddl_allowed:
            if kind.upper() == 'TRIGGER':
                with self._raw.cursor() as cursor:
                    cursor.execute('SELECT 1 FROM pg_trigger WHERE tgname=%s AND tgrelid IN (SELECT oid FROM pg_class WHERE relnamespace=%s::regnamespace)',(name,self._schema))
                    present=cursor.fetchone()
            else:
                present=self._relation(name)
            if not present:
                raise MigrationRequired('PostgreSQL state object requires explicit migration: ' + name)
            if kind.upper()=='TABLE' and 'VIRTUAL TABLE' not in statement.upper():
                expected,uniques=_declared_columns(statement,name)
                actual={column[0]:column for column in self._columns(name)}
                for column,_type,notnull,primary in expected:
                    if column not in actual or notnull and not actual[column][2] or primary and not actual[column][6]:
                        raise MigrationRequired('PostgreSQL state column contract requires explicit migration: '+name+'.'+column)
                    wanted={'INTEGER':'bigint','REAL':'double precision','TEXT':'text','BLOB':'bytea'}.get(_type.upper())
                    if wanted and actual[column][1]!=wanted:
                        raise MigrationRequired('PostgreSQL state type differs from its declared contract: '+name+'.'+column)
                with self._raw.cursor() as cursor:
                    cursor.execute('''SELECT array_agg(a.attname ORDER BY k.ordinality) FROM pg_index i
                        CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY k(number,ordinality)
                        JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=k.number
                        WHERE i.indrelid=to_regclass(%s) AND i.indisunique GROUP BY i.indexrelid''',(name,))
                    actual_uniques={tuple(row[0]) for row in cursor.fetchall()}
                if any(unique not in actual_uniques for unique in uniques):
                    raise MigrationRequired('PostgreSQL state uniqueness contract requires explicit migration: '+name)
            return True
        return False

    @property
    def _ddl_allowed(self):
        return self._migrate and (self._revision_running or self._operator_extension)

    def _after_statement(self, statement):
        if re.match(r'\s*(CREATE|ALTER|DROP)\s',statement,re.I):
            self._primary.clear();self._generated.clear()
        table=re.match(r'\s*CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF NOT EXISTS\s+)?["\[]?(\w+)',statement,re.I)
        if table and self._migrate:
            from psycopg2 import sql
            name=table[1]
            with self._raw.cursor() as cursor:
                cursor.execute(sql.SQL('ALTER TABLE {} ENABLE ROW LEVEL SECURITY').format(sql.Identifier(name)))
                cursor.execute(sql.SQL('ALTER TABLE {} FORCE ROW LEVEL SECURITY').format(sql.Identifier(name)))
                cursor.execute(sql.SQL('DROP POLICY IF EXISTS harness_namespace ON {}').format(sql.Identifier(name)))
                cursor.execute(sql.SQL("CREATE POLICY harness_namespace ON {} USING(current_setting('harness.namespace',true)={}) WITH CHECK(current_setting('harness.namespace',true)={})").format(sql.Identifier(name),sql.Literal(self._schema),sql.Literal(self._schema)))
                if self.target.settings.application_role:
                    role=sql.Identifier(self.target.settings.application_role)
                    cursor.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON {} TO {}').format(sql.Identifier(name),role))
                    cursor.execute(sql.SQL('GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}').format(sql.Identifier(self._schema),role))
        view=re.match(r'\s*CREATE\s+VIEW\s+(?:IF NOT EXISTS\s+)?(\w+)',statement,re.I)
        if view and self._migrate and self.target.settings.application_role:
            from psycopg2 import sql
            with self._raw.cursor() as cursor:
                # Views must respect the invoker's namespace policy as well.
                cursor.execute(sql.SQL('ALTER VIEW {} SET(security_invoker=true)').format(sql.Identifier(view[1])))
                cursor.execute(sql.SQL('GRANT SELECT ON {} TO {}').format(sql.Identifier(view[1]),sql.Identifier(self.target.settings.application_role)))

    def prepare(self, statement, parameters):
        text = str(statement).strip().rstrip(';')
        params = tuple(parameters) if parameters is not None else ()
        upper = text.upper()
        if upper.startswith('PRAGMA'):
            table = re.match(r'PRAGMA\s+table_(?:xinfo|info)\s*\(\s*["\']?([\w]+)', text, re.I)
            if table:
                # PRAGMA metadata is exposed with its stable seven columns.
                values=self._columns(table[1])
                rows=[(i,n,t,int(nn),default,int(pk),2 if generated else 0)
                      for i,(n,t,nn,default,generated,_identity,pk) in enumerate(values)]
                if not rows:
                    return 'SELECT NULL AS cid,NULL AS name,NULL AS type,NULL AS "notnull",NULL AS dflt_value,NULL AS pk,NULL AS hidden WHERE FALSE',(),False
                literals=[]
                for row in rows:
                    literals.append('SELECT '+','.join('%s' for _ in row))
                names=['cid','name','type','notnull','dflt_value','pk','hidden']
                first='SELECT '+','.join('%s AS "'+name+'"' for name in names)
                sql=' UNION ALL '.join([first,*literals[1:]])
                return sql,tuple(value for row in rows for value in row),False
            if 'INTEGRITY_CHECK' in upper:
                return "SELECT 'ok' AS integrity_check",(),False
            return None,(),False
        if upper.startswith('BEGIN IMMEDIATE'):
            self._write_lock()
            return None,(),False
        if upper in {'BEGIN','BEGIN TRANSACTION'}:
            if self.in_transaction:
                return None,(),False
            return ('BEGIN READ ONLY' if self._read_only else 'BEGIN'),(),False
        if not self._ddl_allowed and re.match(r'DROP VIEW IF EXISTS \w+$',text,re.I):
            return None,(),False
        dropped_trigger=re.match(r'DROP TRIGGER IF EXISTS (\w+)$',text,re.I)
        if dropped_trigger:
            if not self._ddl_allowed:
                return None,(),False
            with self._raw.cursor() as cursor:
                cursor.execute('SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid WHERE t.tgname=%s AND c.relnamespace=%s::regnamespace',(dropped_trigger[1],self._schema))
                table=cursor.fetchone()
            return ('DROP TRIGGER IF EXISTS "'+dropped_trigger[1]+'" ON "'+table[0]+'"',(),False) if table else (None,(),False)
        if self._schema_statement(text):
            return None,(),False
        if re.match(r'CREATE\s+TRIGGER',text,re.I):
            return self._trigger(text),(),False
        if re.match(r'CREATE\s+VIEW\s+IF NOT EXISTS',text,re.I):
            name=re.match(r'CREATE\s+VIEW\s+IF NOT EXISTS\s+(\w+)',text,re.I)[1]
            if self._relation(name):
                return None,(),False
            text=re.sub(r'CREATE\s+VIEW\s+IF NOT EXISTS','CREATE VIEW',text,flags=re.I)
        virtual=re.match(r'CREATE\s+VIRTUAL\s+TABLE\s+(?:IF NOT EXISTS\s+)?(\w+)\s+USING\s+fts5\((.*)\)',text,re.I|re.S)
        if virtual:
            names=[p.strip().split()[0].strip('"') for p in virtual[2].split(',') if '=' not in p]
            self._fts[virtual[1]]=names
            definitions=', '.join('"'+name+'" TEXT' for name in names)
            return 'CREATE TABLE IF NOT EXISTS "'+virtual[1]+'"(rowid BIGINT PRIMARY KEY, '+definitions+')',(),False
        if re.match(r'INSERT\s+INTO\s+\w+_fts\s*\(\s*\w+_fts\s*\)',text,re.I):
            # FTS compatibility tables are ordinary transactional projections;
            # a rebuild re-materializes their canonical source, never a blob.
            table=re.match(r'INSERT\s+INTO\s+(\w+)_fts',text,re.I)[1]
            columns=[r[0] for r in self._columns(table+'_fts') if r[0]!='rowid']
            self._raw.cursor().execute('DELETE FROM "'+table+'_fts"')
            return 'INSERT INTO "'+table+'_fts" SELECT '+('id' if any(r[0]=='id' for r in self._columns(table)) else 'rowid')+','+','.join('"'+c+'"' for c in columns)+' FROM "'+table+'"',(),False
        # SQLite's FTS delete command is a projection deletion in PostgreSQL.
        fts_delete=re.match(r"INSERT\s+INTO\s+(\w+_fts)\s*\(([^)]*)\)\s*VALUES\s*\(\s*'delete'\s*,(.*)\)$",text,re.I|re.S)
        if fts_delete:
            rest=fts_delete[3].split(',',1)[0]
            return _binds('DELETE FROM '+fts_delete[1]+' WHERE rowid='+rest,params),params,False
        from .dialect import compile_statement
        return compile_statement(text, parameters, columns=self._columns)

    def _trigger(self,text):
        match=re.match(r'CREATE\s+TRIGGER\s+(?:IF NOT EXISTS\s+)?(\w+)\s+(BEFORE|AFTER|INSTEAD OF)\s+(INSERT|DELETE|UPDATE(?:\s+OF\s+[\w, ]+)?)[ \n]+ON\s+(\w+)\s*(?:WHEN\s+(.*?))?\s*BEGIN\s*(.*)\s*END$',text,re.I|re.S)
        if not match:
            raise ValueError('Unsupported state trigger; explicit migration adapter required')
        name,timing,event,table,condition,body=match.groups()
        statements=[]
        for statement in split_script(body):
            statement=statement.rstrip(';').strip()
            abort=re.match(r"SELECT\s+RAISE\(ABORT,\s*('(?:[^']|'')*')\s*\)",statement,re.I|re.S)
            case_abort=re.match(r"SELECT\s+CASE\s+WHEN\s+(.*?)\s+THEN\s+RAISE\(ABORT,\s*('(?:[^']|'')*')\s*\)\s+END",statement,re.I|re.S)
            if abort:
                statements.append('RAISE EXCEPTION '+abort[1]+" USING ERRCODE='23514'")
            elif case_abort:
                statements.append('IF '+case_abort[1]+' THEN RAISE EXCEPTION '+case_abort[2]+" USING ERRCODE='23514'; END IF")
            else:
                command,params,hidden=self.prepare(statement,())
                if params:
                    raise ValueError('Trigger migration cannot contain bound values')
                if command:
                    if hidden:command=re.sub(r'\s+RETURNING\s+.*$','',command,flags=re.I|re.S)
                    statements.append(command)
        returning='OLD' if event.upper()=='DELETE' else 'NEW'
        if condition:
            condition=self.prepare('SELECT '+condition,())[0].removeprefix('SELECT ')
            condition=re.sub(r'\(\s*1\s*\)','(TRUE)',condition)
            condition=re.sub(r'\(\s*0\s*\)','(FALSE)',condition)
        guard=('IF ('+condition+') IS NOT TRUE THEN RETURN '+returning+'; END IF;') if condition else ''
        function='h_trigger_'+name
        return ('CREATE OR REPLACE FUNCTION "'+function+'"() RETURNS trigger LANGUAGE plpgsql AS $h$ BEGIN '+guard+
            '; '.join(statements)+'; RETURN '+returning+'; END $h$; '+
            'DROP TRIGGER IF EXISTS "'+name+'" ON "'+table+'"; CREATE TRIGGER "'+name+'" '+timing+' '+event+
            ' ON "'+table+'" FOR EACH ROW EXECUTE FUNCTION "'+function+'"()')


class BorrowedConnection:
    """A short-lived catalog reader cannot close its caller-owned snapshot."""
    def __init__(self, connection):
        object.__setattr__(self,'_owner',connection)

    def __getattr__(self,name):
        return getattr(self._owner,name)

    def __setattr__(self,name,value):
        setattr(self._owner,name,value)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self,kind,*_):
        if kind:self._owner.rollback()


def migrate_target(target, initializer=None):
    if not isinstance(target,DatabaseTarget) or target.settings.mode!='postgres':
        raise ValueError('An explicit PostgreSQL target is required')
    with migration_context():
        connection=connect(target)
        try:
            with connection:
                if initializer is not None:initializer(connection)
            return {'schema_version':1,'schema':target.schema,'logical_name':target.logical_name,
                    'status':'migrated','secrets_exported':False}
        finally:
            connection.close()
