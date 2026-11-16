"""Immutable relation revisions inside the caller's catalog transaction."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

from .models import (RelationError, canonical, definition_revision, relation_id as check_id,
                     revision as check_revision, semantic_identity, validate_definition)

STATUSES = ('observed', 'proposed', 'approved', 'retired')
_TABLES = (
    '''CREATE TABLE IF NOT EXISTS relation_definitions(
        id TEXT PRIMARY KEY, current_revision TEXT NOT NULL, status TEXT NOT NULL
        CHECK(status IN ('observed','proposed','approved','retired')),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS relation_revisions(
        relation_id TEXT NOT NULL REFERENCES relation_definitions(id), revision TEXT NOT NULL,
        definition_json TEXT NOT NULL, parent_revision TEXT, created_at TEXT NOT NULL,
        PRIMARY KEY(relation_id,revision))''',
    '''CREATE TABLE IF NOT EXISTS relation_validations(
        id TEXT PRIMARY KEY, relation_id TEXT NOT NULL, revision TEXT NOT NULL,
        report_json TEXT NOT NULL, scope_json TEXT NOT NULL, source_state_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY(relation_id,revision) REFERENCES relation_revisions(relation_id,revision))''',
    '''CREATE INDEX IF NOT EXISTS relation_validation_revision
       ON relation_validations(relation_id,revision,created_at)''',
)


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _atomic(connection):
    name = 'relation_' + uuid4().hex
    connection.execute('SAVEPOINT ' + name)
    try:
        yield
        connection.execute('RELEASE ' + name)
    except BaseException:
        connection.execute('ROLLBACK TO ' + name)
        connection.execute('RELEASE ' + name)
        raise


def _row(cursor):
    value = cursor.fetchone()
    return dict(zip((item[0] for item in cursor.description), value)) if value is not None else None


class RelationStore:
    """Persistence only; caller owns authorization, permissions and its transaction.

    ``install`` and mutations never commit an already open transaction. A revision
    is immutable and an update of an existing logical relation requires its exact
    previous revision, so a concurrent editor cannot silently replace a rule.
    ``parent_revision`` describes a definition's first creation. Restoring an
    existing definition preserves that immutable record; head transitions and
    approvals are traced by the calling runtime journal, not inferred here.
    """

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def install(self):
        for statement in _TABLES:
            self.connection.execute(statement)
        # Protect immutable history even against another local SQL code path.
        self.connection.execute('''CREATE TRIGGER IF NOT EXISTS relation_revision_no_update
            BEFORE UPDATE ON relation_revisions
            BEGIN SELECT RAISE(ABORT,'Relation revisions are immutable'); END''')
        self.connection.execute('''CREATE TRIGGER IF NOT EXISTS relation_revision_no_delete
            BEFORE DELETE ON relation_revisions
            BEGIN SELECT RAISE(ABORT,'Relation revisions are immutable'); END''')

    def put(self, definition, *, relation_id=None, expected_revision=None, status='proposed', provenance=None):
        if provenance is not None:
            definition = dict(definition, provenance=provenance)
        definition = validate_definition(definition)
        if status not in STATUSES or status == 'retired':
            raise RelationError('invalid_relation', 'New relation status must be observed, proposed or approved')
        identifier = check_id(relation_id) if relation_id is not None else semantic_identity(definition)
        wanted = definition_revision(definition)
        if expected_revision is not None:
            check_revision(expected_revision)
        restored = False
        with _atomic(self.connection):
            existing = _row(self.connection.execute('SELECT * FROM relation_definitions WHERE id=?', (identifier,)))
            if existing is None:
                if expected_revision is not None:
                    raise RelationError('relation_conflict', 'Cannot update a relation that does not exist')
                created = now()
                self.connection.execute('INSERT INTO relation_definitions VALUES(?,?,?,?,?)',
                                        (identifier, wanted, status, created, created))
                self.connection.execute('INSERT INTO relation_revisions VALUES(?,?,?,?,?)',
                                        (identifier, wanted, canonical(definition), None, created))
            else:
                current = existing['current_revision']
                if expected_revision is not None and expected_revision != current:
                    raise RelationError('relation_conflict', 'The relation changed since it was reviewed')
                if current == wanted:
                    # A repeated declaration neither approves nor revives a rule.
                    return dict(self.get(identifier), created=False, changed=False, restored=False)
                if expected_revision is None:
                    raise RelationError('relation_conflict', 'Updating a relation requires its expected_revision')
                previous = self.get(identifier)['definition']
                if (definition['source'], definition['target']) != (previous['source'], previous['target']):
                    raise RelationError('relation_conflict', 'Changing endpoints requires a distinct logical relation')
                restored = bool(self.connection.execute('SELECT 1 FROM relation_revisions WHERE relation_id=? AND revision=?',
                                                        (identifier, wanted)).fetchone())
                if restored:
                    self.get(identifier, wanted)  # Check immutable stored integrity before reactivation.
                else:
                    self.connection.execute('INSERT INTO relation_revisions VALUES(?,?,?,?,?)',
                                            (identifier, wanted, canonical(definition), current, now()))
                # Approval is revision-specific. Every changed rule must be reviewed again.
                next_status = 'observed' if status == 'observed' else 'proposed'
                self.connection.execute('UPDATE relation_definitions SET current_revision=?,status=?,updated_at=? WHERE id=?',
                                        (wanted, next_status, now(), identifier))
            return dict(self.get(identifier), created=existing is None, changed=True, restored=restored)

    def get(self, relation_id, revision=None):
        identifier = check_id(relation_id)
        if revision is not None:
            check_revision(revision)
        record = _row(self.connection.execute('''SELECT d.*, r.revision, r.definition_json,
                r.parent_revision, r.created_at AS revision_created_at
            FROM relation_definitions d JOIN relation_revisions r ON r.relation_id=d.id
            AND r.revision=COALESCE(?,d.current_revision) WHERE d.id=?''', (revision, identifier)))
        if record is None:
            raise RelationError('relation_not_found', 'Requested relation revision is not recorded')
        record['definition'] = json.loads(record.pop('definition_json'))
        if definition_revision(record['definition']) != record['revision']:
            raise RelationError('relation_integrity', 'Stored definition does not match its immutable revision')
        record['is_current'] = record['revision'] == record['current_revision']
        if not record['is_current']:
            # The logical relation's current approval must never approve old history.
            record['status'] = 'historical'
        return record

    def list(self, *, source='', target='', status='', include_retired=False, limit=100, offset=0):
        if (type(limit) is not int or not 1 <= limit <= 1000
                or type(offset) is not int or not 0 <= offset <= 1_000_000):
            raise RelationError('invalid_relation', 'Invalid relation pagination')
        if status and status not in STATUSES:
            raise RelationError('invalid_relation', 'Unknown relation status')
        clauses, arguments = [], []
        for key, value in (('source', source), ('target', target)):
            if value:
                # Exact qualified dataset IDs, not interpreted SQL fragments.
                clauses.append(f"json_extract(r.definition_json,'$.{key}')=?")
                arguments.append(value)
        if status:
            clauses.append('d.status=?')
            arguments.append(status)
        elif not include_retired:
            clauses.append("d.status<>'retired'")
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        join = ' FROM relation_definitions d JOIN relation_revisions r ON r.relation_id=d.id AND r.revision=d.current_revision'
        total = self.connection.execute('SELECT count(*)' + join + where, arguments).fetchone()[0]
        ids = self.connection.execute('SELECT d.id' + join + where + ' ORDER BY d.id LIMIT ? OFFSET ?',
                                      (*arguments, limit, offset)).fetchall()
        return {'relations': [self.get(item[0]) for item in ids], 'total': total, 'limit': limit,
                'offset': offset, 'truncated': offset + len(ids) < total}

    def set_status(self, relation_id, revision, status):
        identifier, expected = check_id(relation_id), check_revision(revision)
        if status not in STATUSES:
            raise RelationError('invalid_relation', 'Unknown relation status')
        with _atomic(self.connection):
            current = self.get(identifier)
            if expected != current['current_revision']:
                raise RelationError('relation_conflict', 'Status applies only to the reviewed current revision')
            self.connection.execute('UPDATE relation_definitions SET status=?,updated_at=? WHERE id=?',
                                    (status, now(), identifier))
        return self.get(identifier)

    def record_validation(self, relation_id, revision, report, *, scope=None, source_state=None):
        identifier, expected = check_id(relation_id), check_revision(revision)
        self.get(identifier, expected)
        if not isinstance(report, dict) or report.get('relation_revision') != expected:
            raise RelationError('invalid_relation', 'A validation must identify the exact assessed revision')
        if report.get('status') not in ('valid', 'invalid', 'incomplete') or type(report.get('ok')) is not bool:
            raise RelationError('invalid_relation', 'Invalid validation result status')
        if report['ok'] != (report['status'] == 'valid'):
            raise RelationError('invalid_relation', 'Validation status and success must agree')
        scope = {} if scope is None else scope
        source_state = {} if source_state is None else source_state
        if not isinstance(scope, dict) or not isinstance(source_state, dict):
            raise RelationError('invalid_relation', 'Validation scope and source state must be objects')
        payloads = [canonical(value) for value in (report, scope, source_state)]
        if any(len(value.encode()) > 262144 for value in payloads):
            raise RelationError('invalid_relation', 'Validation result exceeds the storage limit')
        identifier_report = uuid4().hex
        self.connection.execute('INSERT INTO relation_validations VALUES(?,?,?,?,?,?,?)',
            (identifier_report, identifier, expected, *payloads, now()))
        return {'id': identifier_report, 'relation_id': identifier, 'revision': expected,
                'status': report['status'], 'freshness': 'not_assumed'}

    def validations(self, relation_id, revision, *, limit=20):
        identifier, expected = check_id(relation_id), check_revision(revision)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise RelationError('invalid_relation', 'Validation history limit must be between 1 and 100')
        cursor = self.connection.execute('''SELECT * FROM relation_validations
            WHERE relation_id=? AND revision=? ORDER BY created_at DESC,id DESC LIMIT ?''',
            (identifier, expected, limit + 1))
        names = [item[0] for item in cursor.description]
        values = [dict(zip(names, item)) for item in cursor.fetchall()]
        for value in values:
            for name in ('report', 'scope', 'source_state'):
                value[name] = json.loads(value.pop(name + '_json'))
            value['freshness'] = 'not_assumed'
        return {'validations': values[:limit], 'truncated': len(values) > limit}

    def paths(self, source, target, *, max_depth=4, limit=20, max_candidates=5000):
        """Find directed paths; never reverse temporal or conditional semantics."""
        from collections import deque
        from .models import resource
        source, target = resource(source), resource(target)
        if type(max_depth) is not int or not 1 <= max_depth <= 8 or type(limit) is not int or not 1 <= limit <= 100:
            raise RelationError('invalid_relation', 'Invalid path search bounds')
        if type(max_candidates) is not int or not 1 <= max_candidates <= 10000:
            raise RelationError('invalid_relation', 'Invalid candidate bound')
        records = []
        for offset in range(0, max_candidates, 1000):
            page = self.list(limit=min(1000, max_candidates-offset), offset=offset)
            records.extend(page['relations'])
            if not page['truncated']:
                break
        edges = {}
        for record in records:
            edges.setdefault(record['definition']['source'], []).append(record)
        queue = deque([(source, [], frozenset({source}))])
        found, explored, frontier = [], 0, False
        while queue and len(found) < limit and explored < max_candidates:
            endpoint, path, visited = queue.popleft()
            explored += 1
            for record in edges.get(endpoint, []):
                destination = record['definition']['target']
                next_path = [*path, record]
                if destination == target:
                    found.append(next_path)
                    if len(found) >= limit:
                        frontier = True
                        break
                elif len(next_path) >= max_depth:
                    frontier = True
                elif destination not in visited:
                    queue.append((destination, next_path, visited | {destination}))
        truncated = bool(queue or frontier or page['truncated'])
        return {'paths': found, 'direction': 'source_to_target', 'max_depth': max_depth,
                'truncated': truncated, 'limits': ['Reverse paths are not inferred; relation conditions remain directional.']
                + (['Search reached a depth, candidate or result boundary.'] if truncated else [])}
