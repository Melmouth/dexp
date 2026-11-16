"""SQLite journal and atomic reservations, shared by all runtime instances."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
from pathlib import Path
import sqlite3
from harness.persistence import connect
import threading
import time
from typing import Any, Iterator
from uuid import uuid4


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: '[REDACTED]' if str(key).lower() in {
            'password', 'passwd', 'api_key', 'apikey', 'authorization', 'access_token',
            'refresh_token', 'secret', 'client_secret', 'dsn',
        } else redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


class StoreError(RuntimeError):
    def __init__(self, code: str, message: str, *, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


_SCHEMA = '''
CREATE TABLE IF NOT EXISTS runs (
 id TEXT PRIMARY KEY, goal TEXT NOT NULL, status TEXT NOT NULL,
 max_calls INTEGER NOT NULL, calls INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL, deadline_at REAL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), capability TEXT NOT NULL,
 arguments TEXT NOT NULL, status TEXT NOT NULL, started_at REAL NOT NULL,
 finished_at REAL, result TEXT
);
CREATE INDEX IF NOT EXISTS calls_by_run ON calls(run_id, started_at);
CREATE TABLE IF NOT EXISTS evidence (
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), call_id TEXT,
 source TEXT NOT NULL, resources TEXT NOT NULL, data TEXT NOT NULL,
 sha256 TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_by_run ON evidence(run_id, created_at);
CREATE TABLE IF NOT EXISTS events (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL, run_id TEXT,
 call_id TEXT, payload TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency (
 capability TEXT NOT NULL, key TEXT NOT NULL, request_hash TEXT NOT NULL,
 call_id TEXT NOT NULL REFERENCES calls(id), status TEXT NOT NULL, result TEXT,
 PRIMARY KEY(capability, key)
);
CREATE TABLE IF NOT EXISTS action_deliveries (
 capability TEXT NOT NULL, key TEXT NOT NULL, raw_request_hash TEXT NOT NULL,
 required_permissions TEXT NOT NULL,
 PRIMARY KEY(capability,key),
 FOREIGN KEY(capability,key) REFERENCES idempotency(capability,key)
);
CREATE TABLE IF NOT EXISTS action_authorizations (
 id TEXT PRIMARY KEY, scope_hash TEXT NOT NULL, capability TEXT NOT NULL,
 request_hash TEXT NOT NULL, actor_hash TEXT NOT NULL, request_scope_hash TEXT NOT NULL,
 idempotency_hash TEXT NOT NULL, mutation_class TEXT NOT NULL, approved_by_hash TEXT NOT NULL,
 created_at REAL NOT NULL, expires_at REAL NOT NULL, revoked_at REAL,
 claimed_call_id TEXT UNIQUE REFERENCES calls(id), claimed_at REAL,
 CHECK(expires_at > created_at),
 CHECK((claimed_call_id IS NULL) = (claimed_at IS NULL))
);
CREATE INDEX IF NOT EXISTS authorizations_by_scope ON action_authorizations(scope_hash, created_at);
CREATE TABLE IF NOT EXISTS cache (
 key TEXT PRIMARY KEY, result TEXT NOT NULL, expires_at REAL NOT NULL,
 tag_versions TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tag_versions (tag TEXT PRIMARY KEY, version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS agent_checkpoints (
 run_id TEXT PRIMARY KEY REFERENCES runs(id), state TEXT NOT NULL, updated_at REAL NOT NULL
);
'''

_CALL_ROLES_SCHEMA = '''CREATE TABLE {table} (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT,
 call_id TEXT NOT NULL UNIQUE REFERENCES calls(id),
 execution_role TEXT NOT NULL CHECK(execution_role IN ('operation','assessment'))
)'''
_CALL_ROLE_TRIGGER = '''CREATE TRIGGER IF NOT EXISTS calls_persist_order AFTER INSERT ON calls
BEGIN
 INSERT INTO call_roles(call_id,execution_role) VALUES (NEW.id,
  CASE WHEN NEW.capability IN ('evidence.assess','legacy.demonstrability_score')
       THEN 'assessment' ELSE 'operation' END);
END'''


class Store:
    def __init__(self, path: str | Path = ':memory:', *, persistence=None) -> None:
        from harness.persistence import PersistenceSettings, register_tree, is_postgres
        self.persistence = PersistenceSettings.parse(persistence)
        if persistence is not None and str(path) != ':memory:':
            register_tree(Path(path).parent, self.persistence)
        self.path = str(path)
        self.is_postgres = is_postgres(path)
        if self.path != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = connect(self.path, timeout=15, check_same_thread=False, isolation_level=None)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute('PRAGMA foreign_keys=ON')
        self._connection.execute('PRAGMA busy_timeout=15000')
        self._connection.execute('PRAGMA journal_mode=WAL')
        self._connection.executescript(_SCHEMA)
        self._migrate_call_order()
        self._migrate_evidence_order()
        if self.path != ':memory:' and not self.is_postgres:
            Path(path).chmod(0o600)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._connection.execute('BEGIN IMMEDIATE')
            try:
                yield self._connection
                self._connection.execute('COMMIT')
            except BaseException:
                self._connection.execute('ROLLBACK')
                raise

    def _migrate_call_order(self) -> None:
        """Add a VACUUM-stable order without rewriting historical call records.

        Initial backfill retains the old rowids, including gaps, so already
        recorded watermarks remain comparable. Legacy writers keep their
        eight-column INSERT: the trigger assigns their order in that transaction.
        A reopening also repairs missing role rows using fresh sequence numbers;
        an ordinary snapshot never writes or invents an earlier frontier.
        """
        historical_role = "CASE WHEN c.capability IN ('evidence.assess','legacy.demonstrability_score') THEN 'assessment' ELSE 'operation' END"
        with self._transaction() as db:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(call_roles)')}
            if not columns:
                db.execute(_CALL_ROLES_SCHEMA.format(table='call_roles'))
                db.execute(f'''INSERT INTO call_roles(sequence,call_id,execution_role)
                    SELECT c.rowid,c.id,{historical_role} FROM calls c ORDER BY c.rowid''')
            elif 'sequence' not in columns:
                db.execute('DROP TRIGGER IF EXISTS calls_persist_order')
                db.execute(_CALL_ROLES_SCHEMA.format(table='call_roles_ordered'))
                db.execute(f'''INSERT INTO call_roles_ordered(sequence,call_id,execution_role)
                    SELECT c.rowid,c.id,COALESCE(r.execution_role,{historical_role}) FROM calls c
                    LEFT JOIN call_roles r ON r.call_id=c.id ORDER BY c.rowid''')
                db.execute('DROP TABLE call_roles')
                db.execute('ALTER TABLE call_roles_ordered RENAME TO call_roles')
            else:
                db.execute(f'''INSERT INTO call_roles(call_id,execution_role)
                    SELECT c.id,{historical_role} FROM calls c
                    LEFT JOIN call_roles r ON r.call_id=c.id WHERE r.call_id IS NULL ORDER BY c.rowid''')
            db.execute(_CALL_ROLE_TRIGGER)

    def _migrate_evidence_order(self) -> None:
        """Keep evidence append order across clock changes, reopen and VACUUM.

        The additive index leaves historical records and eight-column legacy
        INSERTs unchanged. Missing metadata is repaired only when reopening.
        """
        with self._transaction() as db:
            present = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evidence_order'").fetchone()
            if not present:
                db.execute('''CREATE TABLE evidence_order (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    evidence_id TEXT NOT NULL UNIQUE REFERENCES evidence(id) ON DELETE CASCADE)''')
                db.execute('''INSERT INTO evidence_order(sequence,evidence_id)
                    SELECT rowid,id FROM evidence ORDER BY rowid''')
            else:
                db.execute('''INSERT INTO evidence_order(evidence_id)
                    SELECT e.id FROM evidence e LEFT JOIN evidence_order o ON o.evidence_id=e.id
                    WHERE o.evidence_id IS NULL ORDER BY e.rowid''')
            db.execute('''CREATE TRIGGER IF NOT EXISTS evidence_persist_order AFTER INSERT ON evidence
                BEGIN INSERT INTO evidence_order(evidence_id) VALUES (NEW.id); END''')

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def create_run(self, goal: str = '', max_calls: int = 0, deadline_at: float | None = None) -> str:
        """Create a run without a call limit unless a positive limit is explicit."""
        if type(max_calls) is not int or max_calls < 0:
            raise ValueError('max_calls must be a nonnegative integer (0 means unlimited)')
        run_id, now = uuid4().hex, time.time()
        with self._transaction() as db:
            db.execute('INSERT INTO runs VALUES (?, ?, ?, ?, 0, ?, ?, ?)',
                       (run_id, goal, 'running', max_calls, now, deadline_at, now))
        self.event('run.created', {'goal': goal, 'max_calls': max_calls}, run_id)
        return run_id

    def get_run(self, run_id: str) -> dict:
        with self._lock:
            row = self._connection.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
        if row is None:
            raise StoreError('unknown_run', 'Run does not exist')
        return dict(row)

    def list_runs(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._connection.execute('SELECT * FROM runs ORDER BY created_at DESC LIMIT ?',
                                            (max(0, min(limit, 1000)),)).fetchall()
        return [dict(row) for row in rows]

    def set_run_call_limit(self, run_id: str, max_calls: int) -> None:
        """Operator-only adjustment; preserve the run and atomically audit changes.

        Zero removes the call limit. Counters, deadlines, statuses, recorded calls
        and evidence are retained. Reapplying the current limit is a no-op.
        This trusted storage API is not exposed as a model capability.
        """
        if type(max_calls) is not int or max_calls < 0:
            raise ValueError('max_calls must be a nonnegative integer (0 means unlimited)')
        with self._transaction() as db:
            run = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            if run is None:
                raise StoreError('unknown_run', 'Run does not exist')
            if run['status'] != 'running':
                raise StoreError('run_closed', 'A terminal run cannot change its call limit')
            if run['max_calls'] == max_calls:
                return
            now = time.time()
            db.execute('UPDATE runs SET max_calls=?, updated_at=? WHERE id=?', (max_calls, now, run_id))
            db.execute('INSERT INTO events(topic,run_id,call_id,payload,created_at) VALUES (?,?,NULL,?,?)',
                       ('run.call_limit_changed', run_id,
                        encode({'old_max_calls': run['max_calls'], 'max_calls': max_calls,
                                'calls': run['calls']}), now))

    def set_run_status(self, run_id: str, status: str) -> None:
        if status not in ('completed', 'cancelled', 'failed'):
            raise ValueError('Invalid terminal run status')
        with self._transaction() as db:
            run = db.execute('SELECT status FROM runs WHERE id=?', (run_id,)).fetchone()
            if run is None:
                raise StoreError('unknown_run', 'Run does not exist')
            if run['status'] != 'running' and run['status'] != status:
                raise StoreError('run_closed', 'A terminal run cannot change status')
            db.execute('UPDATE runs SET status=?, updated_at=? WHERE id=?', (status, time.time(), run_id))
        self.event('run.' + status, {}, run_id)

    def check_active(self, run_id: str) -> None:
        run = self.get_run(run_id)
        if run['status'] != 'running':
            raise StoreError('run_closed', 'Run is no longer running')
        if run['deadline_at'] is not None and time.time() >= run['deadline_at']:
            raise StoreError('deadline_exceeded', 'Run deadline exceeded')

    def action_receipt(self, capability, key, input_hash, delivery_hash, *, context, requires_authorization, grants):
        """Read an exact delivery's receipt without preparing or performing its effect.

        Raw and frozen hashes are delivery identities, never permission or consent.
        The original claimed authorization still gates receipt access.
        """
        from .authorization import action_scope_hash
        with self._lock:
            db = self._connection
            existing = db.execute('''SELECT i.*,d.raw_request_hash,d.required_permissions FROM idempotency i
                                  LEFT JOIN action_deliveries d USING(capability,key)
                                  WHERE i.capability=? AND i.key=?''',
                                  (capability.name, key)).fetchone()
            if existing is None:
                return None
            required = json.loads(existing['required_permissions']) if existing['required_permissions'] else []
            if '*' not in grants and set(required) - set(grants):
                raise StoreError('permission_denied', 'The original action requires permissions no longer granted')
            raw_hash = existing['raw_request_hash'] or existing['request_hash']
            if input_hash not in (raw_hash, existing['request_hash']) or (
                    delivery_hash is not None and delivery_hash not in (raw_hash, existing['request_hash'])):
                raise StoreError('idempotency_conflict', 'Key already belongs to different arguments')
            authorization_id, scope_hash = None, None
            if requires_authorization:
                scope_hash = action_scope_hash(capability.name, existing['request_hash'], context,
                                               capability.mutation_class, key)
                consent = db.execute('SELECT id FROM action_authorizations WHERE claimed_call_id=? AND scope_hash=?',
                                     (existing['call_id'], scope_hash)).fetchone()
                if consent is None:
                    raise StoreError('authorization_scope_mismatch',
                                     'The previous action belongs to another authorization scope')
                authorization_id = consent['id']
            if existing['status'] != 'completed':
                raise StoreError('outcome_unknown', 'Previous write is running or uncertain; reconcile before retrying')
            return {'result': json.loads(existing['result']), 'authorization_id': authorization_id,
                    'scope_hash': scope_hash}

    def claim_call(self, run_id: str, call_id: str, capability: str, arguments: dict,
                   idempotency_key: str | None, request_hash: str, *,
                   action_authorization=None, raw_request_hash: str | None = None,
                   required_permissions: tuple[str, ...] = (), execution_role: str = 'operation') -> dict | None:
        """Claim consent, count calls and reserve mutation keys in one transaction."""
        if execution_role not in ('operation', 'assessment'):
            raise ValueError('Invalid execution role')
        if action_authorization is not None:
            from .authorization import ActionRequest, check_claim, consume_claim
            if (not isinstance(action_authorization, ActionRequest)
                    or action_authorization.capability != capability
                    or action_authorization.request_hash != request_hash
                    or action_authorization.idempotency_key != idempotency_key
                    or digest({'capability': capability, 'arguments': arguments}) != request_hash):
                raise StoreError('authorization_invalid', 'Authorization does not describe this action')
        with self._transaction() as db:
            now = time.time()
            run = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            if run is None:
                raise StoreError('unknown_run', 'Run does not exist')
            if run['status'] != 'running':
                raise StoreError('run_closed', 'Run is no longer running')
            if run['deadline_at'] is not None and now >= run['deadline_at']:
                raise StoreError('deadline_exceeded', 'Run deadline exceeded')
            existing = None
            if idempotency_key is not None:
                existing = db.execute('SELECT * FROM idempotency WHERE capability=? AND key=?',
                                      (capability, idempotency_key)).fetchone()
                if existing:
                    if existing['request_hash'] != request_hash:
                        raise StoreError('idempotency_conflict', 'Key already belongs to different arguments')
            authorization_id = None
            if action_authorization is not None:
                authorization_id = check_claim(db, action_authorization, existing, now)
            if existing:
                if existing['status'] == 'completed':
                    return json.loads(existing['result'])
                raise StoreError('outcome_unknown', 'Previous write is running or uncertain; reconcile before retrying')
            if run['max_calls'] > 0 and run['calls'] >= run['max_calls']:
                raise StoreError('budget_exceeded', 'Run call budget exhausted')
            db.execute('UPDATE runs SET calls=calls+1, updated_at=? WHERE id=?', (now, run_id))
            db.execute('INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)',
                       (call_id, run_id, capability, encode(redact(arguments)), 'running', now))
            # The trigger reserves a sequence even for an old binary's INSERT.
            # The current registry supplies the authoritative execution role.
            db.execute('UPDATE call_roles SET execution_role=? WHERE call_id=?', (execution_role, call_id))
            if idempotency_key is not None:
                db.execute('INSERT INTO idempotency VALUES (?, ?, ?, ?, ?, NULL)',
                           (capability, idempotency_key, request_hash, call_id, 'running'))
                db.execute('INSERT INTO action_deliveries VALUES (?,?,?,?)',
                           (capability, idempotency_key, raw_request_hash or request_hash,
                            encode(list(required_permissions))))
            if authorization_id is not None:
                consume_claim(db, authorization_id, action_authorization, run_id, call_id, now)
        return None

    def finish_call(self, call_id: str, result: dict, *, uncertain: bool = False) -> None:
        serialized = encode(result)
        with self._transaction() as db:
            db.execute('UPDATE calls SET status=?, finished_at=?, result=? WHERE id=?',
                       ('completed' if result['ok'] else 'failed', time.time(), serialized, call_id))
            db.execute('UPDATE idempotency SET status=?, result=? WHERE call_id=?',
                       ('uncertain' if uncertain else 'completed', serialized, call_id))

    def list_calls(self, run_id: str) -> list[dict]:
        with self._lock:
            rows = self._connection.execute('''SELECT c.*,r.sequence AS journal_sequence FROM calls c
                LEFT JOIN call_roles r ON r.call_id=c.id WHERE c.run_id=? ORDER BY r.sequence''', (run_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            sequence = item.pop('journal_sequence')
            if type(sequence) is not int or sequence < 1:
                raise StoreError('call_order_unavailable', 'Journal call order is missing; reopen the runtime to migrate legacy records')
            item['arguments'] = json.loads(item['arguments'])
            item['result'] = json.loads(item['result']) if item['result'] else None
            result.append(item)
        return result

    def get_call(self, call_id: str) -> dict:
        """Read an immutable execution receipt; authorization belongs to its caller."""
        with self._lock:
            row = self._connection.execute('SELECT * FROM calls WHERE id=?', (call_id,)).fetchone()
        if row is None:
            raise StoreError('result_unavailable', 'The referenced result is unavailable')
        item = dict(row)
        item['arguments'] = json.loads(item['arguments'])
        item['result'] = json.loads(item['result']) if item['result'] else None
        return item

    def get_rejection(self, call_id: str) -> dict:
        """Read a closed admission refusal; it has no executed call row.

        Only runtime event metadata is returned. Arguments, arbitrary payload
        fields and earlier source/provider messages never cross this port.
        The caller must still authorize the event's run under current identity.
        """
        if not isinstance(call_id,str) or not re.fullmatch('[a-f0-9]{32}',call_id):
            raise StoreError('result_unavailable','The referenced refusal is unavailable')
        with self._lock:
            rows=self._connection.execute('''SELECT run_id,call_id,payload FROM events
                WHERE call_id=? AND topic='call.rejected' ORDER BY sequence DESC LIMIT 2''',(call_id,)).fetchall()
        if len(rows)!=1:
            raise StoreError('result_unavailable','The referenced refusal is unavailable or ambiguous')
        row=dict(rows[0])
        try:payload=json.loads(row.pop('payload'))
        except (ValueError,TypeError):
            raise StoreError('result_unavailable','The referenced refusal is unavailable') from None
        if (not isinstance(payload,dict) or not isinstance(payload.get('code'),str)
                or not re.fullmatch('[a-z][a-z0-9_]{0,127}',payload['code'])
                or not isinstance(payload.get('capability'),str) or not 1<=len(payload['capability'])<=128
                or not isinstance(row.get('run_id'),str) or not re.fullmatch('[a-f0-9]{32}',row['run_id'])):
            raise StoreError('result_unavailable','The referenced refusal cannot be verified')
        return {**row,'capability':payload['capability'],'code':payload['code']}

    def record_evidence(self, run_id: str, call_id: str | None, data: Any,
                        source: str = '', resources: tuple[str, ...] = ()) -> str:
        evidence_id = uuid4().hex
        serialized = encode(data)
        with self._transaction() as db:
            db.execute('INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (evidence_id, run_id, call_id, source, encode(resources), serialized,
                        hashlib.sha256(serialized.encode()).hexdigest(), time.time()))
        return evidence_id

    def get_evidence(self, evidence_id: str) -> dict:
        with self._lock:
            row = self._connection.execute('SELECT * FROM evidence WHERE id=?', (evidence_id,)).fetchone()
        if row is None:
            raise StoreError('unknown_evidence', 'Evidence does not exist')
        item = dict(row)
        item['data'] = json.loads(item['data'])
        item['resources'] = json.loads(item['resources'])
        return item

    def list_evidence(self, run_id: str) -> list[dict]:
        with self._lock:
            ids = self._connection.execute('''SELECT e.id,o.sequence FROM evidence e
                LEFT JOIN evidence_order o ON o.evidence_id=e.id WHERE e.run_id=? ORDER BY o.sequence''', (run_id,)).fetchall()
            if any(type(row['sequence']) is not int or row['sequence'] < 1 for row in ids):
                raise StoreError('evidence_order_unavailable', 'Journal evidence order is missing; reopen the runtime to migrate legacy records')
        return [self.get_evidence(row['id']) for row in ids]

    def evidence_snapshot(self, run_id: str, *, max_calls: int = 1000,
                          max_evidence: int = 5000, max_events: int = 10000,
                          max_bytes: int = 8_000_000) -> dict:
        """Read a bounded, coherent journal view without changing application state.

        Raw JSON is retained for exact stored-byte hash checks. Related calls and
        evidence support legitimate cache references and idempotent replays across
        runs. A caller must treat any truncation as incomplete coverage.
        """
        for bound in (max_calls, max_evidence, max_events, max_bytes):
            if type(bound) is not int or bound < 1:
                raise ValueError('Snapshot limits must be positive integers')
        with self._lock:
            db = self._connection
            db.execute('BEGIN')
            try:
                run = db.execute('SELECT id,status,calls,updated_at FROM runs WHERE id=?', (run_id,)).fetchone()
                if run is None:
                    raise StoreError('unknown_run', 'Run does not exist')
                used, truncated = 0, False

                def collect(query, params, limit, *, ordered_calls=False, ordered_evidence=False):
                    nonlocal used, truncated
                    values = []
                    for row in db.execute(query, params):
                        if ordered_calls and (type(row['sequence']) is not int or row['sequence'] < 1):
                            raise StoreError('call_order_unavailable',
                                             'Journal call order is missing; reopen the runtime to migrate legacy records')
                        if ordered_evidence and (type(row['evidence_sequence']) is not int or row['evidence_sequence'] < 1):
                            raise StoreError('evidence_order_unavailable',
                                             'Journal evidence order is missing; reopen the runtime to migrate legacy records')
                        size = sum(len(item.encode()) for item in row if isinstance(item, str))
                        if len(values) >= limit or used + size > max_bytes:
                            truncated = True
                            break
                        used += size
                        item = dict(row)
                        if ordered_evidence:
                            item.pop('evidence_sequence')
                        values.append(item)
                    return values

                call_sql = '''SELECT r.sequence,c.id,c.run_id,c.capability,c.arguments,c.status,c.started_at,
                    c.finished_at,c.result,i.status AS mutation_outcome,COALESCE(r.execution_role,'operation') AS execution_role FROM calls c
                    LEFT JOIN idempotency i ON i.call_id=c.id LEFT JOIN call_roles r ON r.call_id=c.id'''
                calls = collect(call_sql + " WHERE c.run_id=? AND COALESCE(r.execution_role,'operation')<>'assessment' ORDER BY r.sequence",
                                (run_id,), max_calls, ordered_calls=True)
                # JSON is journal data: malformed events must still reach integrity checks.
                events = collect('''SELECT sequence,topic,run_id,call_id,payload FROM events
                    WHERE run_id=? AND topic IN ('call.rejected','call.replayed')
                    AND CASE WHEN json_valid(payload) THEN
                      COALESCE(json_extract(payload,'$.execution_role'),'operation') <> 'assessment'
                      AND COALESCE(json_extract(payload,'$.capability'),'') NOT IN
                          ('evidence.assess','legacy.demonstrability_score') ELSE TRUE END
                    ORDER BY sequence''', (run_id,), max_events)
                evidence = collect('''SELECT e.*,o.sequence AS evidence_sequence FROM evidence e
                    LEFT JOIN evidence_order o ON o.evidence_id=e.id LEFT JOIN calls c ON c.id=e.call_id
                    LEFT JOIN call_roles r ON r.call_id=c.id
                    WHERE e.run_id=? AND COALESCE(r.execution_role,'operation')<>'assessment'
                    ORDER BY o.sequence''', (run_id,), max_evidence, ordered_evidence=True)
                call_map = {item['id']: item for item in calls}
                evidence_map = {item['id']: item for item in evidence}
                wanted_calls, wanted_evidence = set(), set()
                for item in events:
                    try:
                        payload = json.loads(item['payload'])
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(payload, dict) and item['topic'] == 'call.replayed':
                        original = payload.get('original_call_id')
                        if isinstance(original, str):
                            wanted_calls.add(original)
                inspected_calls, inspected_evidence = set(), set()
                # Resolve the bounded reference closure, including a replay whose
                # original call itself borrowed cached evidence from another run.
                while not truncated:
                    for item in list(call_map.values()):
                        if item['id'] in inspected_calls:
                            continue
                        inspected_calls.add(item['id'])
                        try:
                            result = json.loads(item['result']) if item['result'] else None
                        except (ValueError, RecursionError):
                            continue
                        refs = result.get('evidence_ids', []) if isinstance(result, dict) else []
                        if isinstance(refs, list):
                            wanted_evidence.update(ref for ref in refs if isinstance(ref, str))
                    for item in list(evidence_map.values()):
                        if item['call_id']:
                            wanted_calls.add(item['call_id'])
                    missing_calls = wanted_calls - set(call_map) - inspected_calls
                    missing_evidence = wanted_evidence - set(evidence_map) - inspected_evidence
                    if not missing_calls and not missing_evidence:
                        break
                    for identifier in sorted(missing_calls):
                        if len(call_map) >= max_calls:
                            truncated = True
                            break
                        inspected_calls.add(identifier)
                        found = collect(call_sql + ' WHERE c.id=?', (identifier,), 1, ordered_calls=True)
                        if found:
                            call_map[identifier] = found[0]
                            inspected_calls.discard(identifier)
                    for identifier in sorted(missing_evidence):
                        if len(evidence_map) >= max_evidence:
                            truncated = True
                            break
                        inspected_evidence.add(identifier)
                        found = collect('SELECT * FROM evidence WHERE id=?', (identifier,), 1)
                        if found:
                            evidence_map[identifier] = found[0]
                # Keep audit diagnostics bounded independently. Successful reports can
                # contain prior report references; never recursively copy their payloads.
                audit_calls = [dict(row) for row in db.execute("""SELECT c.id,substr(c.capability,1,128) AS capability,c.status,
                    c.finished_at,length(c.result)>8192 AS diagnostics_truncated,CASE WHEN c.status='failed' THEN substr(c.result,1,8192) END AS result
                    FROM calls c JOIN call_roles r ON r.call_id=c.id
                    WHERE r.execution_role='assessment' AND (c.run_id=? OR
                    CASE WHEN json_valid(c.arguments) THEN
                        (c.capability='evidence.assess' AND json_extract(c.arguments,'$.run_id')=?) OR
                        (c.capability='legacy.demonstrability_score' AND json_extract(c.arguments,'$.session_id')=?)
                        ELSE FALSE END) ORDER BY r.sequence DESC LIMIT 201""", (run_id, run_id, run_id))]
                audit_truncated = len(audit_calls) > 200 or any(row['diagnostics_truncated'] for row in audit_calls)
                audit_calls = audit_calls[:200]
                audit_events = [dict(row) for row in db.execute('''SELECT sequence,topic,run_id,call_id,
                    substr(payload,1,8192) AS payload,length(payload)>8192 AS diagnostics_truncated
                    FROM events WHERE run_id=? AND topic IN ('call.rejected','call.replayed')
                    AND CASE WHEN json_valid(payload) THEN
                        json_extract(payload,'$.execution_role')='assessment' OR
                        json_extract(payload,'$.capability') IN ('evidence.assess','legacy.demonstrability_score')
                        ELSE FALSE END ORDER BY sequence DESC LIMIT 201''', (run_id,))]
                audit_truncated = audit_truncated or len(audit_events) > 200 or any(row['diagnostics_truncated'] for row in audit_events)
                audit_events = audit_events[:200]
                snapshot = {'run': dict(run), 'watermark': {
                                'call_sequence': max((item['sequence'] for item in calls), default=0),
                                'event_sequence': max((item['sequence'] for item in events), default=0)},
                            'assessment_calls': audit_calls, 'assessment_events': audit_events,
                            'assessment_diagnostics_truncated': audit_truncated, 'captured_at': time.time(),
                            'calls': calls, 'events': events,
                            'related_calls': [v for k, v in call_map.items() if k not in {c['id'] for c in calls}],
                            'evidence': list(evidence_map.values()), 'truncated': truncated,
                            'bytes_read': used, 'coverage': 'bounded consistent SQLite read transaction'}
                db.execute('COMMIT')
                return snapshot
            except BaseException:
                db.execute('ROLLBACK')
                raise

    def event(self, topic: str, payload: dict, run_id: str | None = None, call_id: str | None = None) -> int:
        with self._transaction() as db:
            cursor = db.execute('INSERT INTO events(topic,run_id,call_id,payload,created_at) VALUES (?,?,?,?,?)',
                                (topic, run_id, call_id, encode(redact(payload)), time.time()))
            return cursor.lastrowid

    def events(self, run_id: str | None = None, after: int = 0, limit: int = 1000) -> list[dict]:
        query, params = 'SELECT * FROM events WHERE sequence>?', [after]
        if run_id is not None:
            query += ' AND run_id=?'
            params.append(run_id)
        query += ' ORDER BY sequence LIMIT ?'
        params.append(max(0, min(limit, 10000)))
        with self._lock:
            rows = self._connection.execute(query, params).fetchall()
        return [{**dict(row), 'payload': json.loads(row['payload'])} for row in rows]

    def latest_event(self, topic: str, run_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                'SELECT * FROM events WHERE topic=? AND run_id=? ORDER BY sequence DESC LIMIT 1',
                (topic, run_id)).fetchone()
        return {**dict(row), 'payload': json.loads(row['payload'])} if row else None

    def save_checkpoint(self, run_id: str, state: dict) -> None:
        """Private recovery state preserves exact arguments; public events only carry metadata.

        The journal contains workload data and must be treated as sensitive. Never
        put provider credentials in messages or tool arguments: use connector config.
        """
        with self._transaction() as db:
            db.execute('INSERT OR REPLACE INTO agent_checkpoints VALUES (?,?,?)',
                       (run_id, encode(state), time.time()))
        self.event('agent.checkpoint', {'steps': state.get('steps', 0),
                                       'pending_count': len(state.get('pending', [])),
                                       'finished': state.get('answer') is not None}, run_id)

    def get_checkpoint(self, run_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute('SELECT state FROM agent_checkpoints WHERE run_id=?', (run_id,)).fetchone()
        return json.loads(row['state']) if row else None

    def tag_versions(self, tags: tuple[str, ...]) -> dict[str, int]:
        with self._lock:
            return {tag: (row['version'] if (row := self._connection.execute(
                'SELECT version FROM tag_versions WHERE tag=?', (tag,)).fetchone()) else 0) for tag in tags}

    def invalidate(self, tags: tuple[str, ...]) -> None:
        with self._transaction() as db:
            for tag in tags:
                db.execute('INSERT INTO tag_versions VALUES (?,1) ON CONFLICT(tag) DO UPDATE SET version=tag_versions.version+1', (tag,))

    def cache_get(self, key: str) -> dict | None:
        with self._lock:
            row = self._connection.execute('SELECT * FROM cache WHERE key=?', (key,)).fetchone()
            if row is None or row['expires_at'] <= time.time():
                return None
            versions = json.loads(row['tag_versions'])
            if versions != self.tag_versions(tuple(versions)):
                return None
            return json.loads(row['result'])

    def cache_put(self, key: str, result: dict, ttl: float, versions: dict[str, int]) -> None:
        with self._transaction() as db:
            db.execute('INSERT OR REPLACE INTO cache VALUES (?,?,?,?)',
                       (key, encode(result), time.time() + ttl, encode(versions)))
