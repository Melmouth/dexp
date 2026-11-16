"""Server-observed source references; model text never manufactures an object.

References retain the exact observed identity and metadata fingerprint. Every
inspection and sample re-enters the current source policy, including when the
caller knows an old URL. Historical observations are not live measurements.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from types import SimpleNamespace

from .transactions import operation


PRODUCT_TABLES = {'object_references': 'session_id'}
SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS object_references(
 id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES sessions(id),actor_user_id TEXT NOT NULL,
 resource TEXT NOT NULL,source_id TEXT NOT NULL,kind TEXT NOT NULL,name TEXT NOT NULL,
 observation_json TEXT NOT NULL,sha256 TEXT NOT NULL,created_at REAL NOT NULL,
 UNIQUE(session_id,resource,sha256));
CREATE INDEX IF NOT EXISTS object_reference_session ON object_references(session_id,created_at,id);
'''


def install_schema(db):
    from harness.persistence.connection import _MIGRATING, MigrationRequired
    if not _MIGRATING.get():
        raise MigrationRequired('Object reference schema installation requires an explicit migration')
    previous = getattr(db, 'schema_guard', None)
    if hasattr(db, 'schema_guard'):
        db.schema_guard = None
    try:
        db.executescript(SCHEMA_SQL)
    finally:
        if hasattr(db, 'schema_guard'):
            db.schema_guard = previous


def _error(code, message, status=400):
    from .store import ProductError
    return ProductError(code, message, status)


@contextmanager
def _source_scope(scope):
    try:
        with scope:
            yield
    except PermissionError:
        raise _error('source_scope_denied', 'Cet objet n’est pas accessible avec vos droits actuels.', 403) from None


class ObjectReferenceRepository:
    def __init__(self, config, store, runtime_factory, *, authorize_action=None, knowledge_reader=None):
        self.config, self.store, self.runtime_factory = config, store, runtime_factory
        self.authorize_action, self.knowledge_reader = authorize_action, knowledge_reader

    def _access(self, session_id, user, permission):
        actor = user.user_id
        access = self.store.authorize_session(session_id, actor)
        workspace_id = access['workspace_id']
        workspace = self.config.workspace(workspace_id)
        if workspace is None or self.runtime_factory is None or self.authorize_action is None:
            raise _error('object_inspection_unavailable', 'L’inspection des sources est indisponible.', 503)
        effective=self.authorize_action(user, workspace_id, permission, session_id=session_id)
        if not isinstance(effective,dict) or not isinstance(effective.get('sources'),(list,tuple,set,frozenset)):
            raise _error('source_policy_unavailable','Le périmètre IAM courant ne peut pas être vérifié.',503)
        sources = set(workspace.sources)&set(effective['sources'])
        if workspace.managed:
            sources &= set(access['effective_sources']) & set(self.store.source_scope(workspace_id, actor))
        return workspace, tuple(sorted(sources))

    def _runtime(self, session_id, user, permission):
        workspace, sources = self._access(session_id, user, permission)
        runtime = self.runtime_factory(workspace, user)
        policy = getattr(runtime, 'source_access_policy', None)
        if policy is None:
            raise _error('source_policy_unavailable', 'Les droits actuels des sources ne peuvent pas être vérifiés.', 503)
        expires = getattr(user, 'expires_at', self.store.clock() + 60)
        scope = policy.actor_scope(store=self.store, workspace_id=workspace.id, user_id=user.user_id,
                                   sources=sources, expires_at=expires, session_id=session_id, read_only=True)
        return workspace, runtime, _source_scope(scope)

    def _observe(self, session_id, user, resource):
        if not isinstance(resource, str) or not 1 <= len(resource) <= 2048 or any(ord(c) < 32 for c in resource):
            raise _error('invalid_object_reference', 'La référence d’objet est invalide.')
        workspace, runtime, scope = self._runtime(session_id, user, 'source.inspect')
        with scope:
            service = getattr(runtime, 'data_service', None)
            if service is None:
                raise _error('object_inspection_unavailable', 'Le catalogue de cet espace est indisponible.', 503)
            try:
                _, namespace, name, catalog_row = service._resource(resource)
            except ValueError:
                raise _error('object_not_found', 'Cet objet observé est introuvable.', 404) from None
            # Targeted metadata does not retrieve neighboring branches or
            # personal KM into a secondary runtime evidence store.
            with runtime.source_access_policy.operation((catalog_row['source'],)):
                metadata = service.describe(resource).get('metadata') or {}
            # Keep source metadata only. Private/personal KM is read separately
            # through the current canonical policy, never copied from a legacy
            # investigation result or stored in an enduring citation snapshot.
            value = {'resource': resource, 'kind': catalog_row['kind'], 'name': name,
                     'source': catalog_row['source'], 'namespace': namespace,
                     'description': metadata.get('description'),
                     'observed_at': catalog_row['observed_at'], 'status': catalog_row['status'],
                     'columns': json.loads(catalog_row['columns_json']),
                     'schema_status': metadata.get('schema_status', 'unknown')}
            connector = service.connector_registry.get(catalog_row['source'])
            value['sample_available'] = catalog_row['kind'] == 'dataset' and 'query' in connector.capabilities
        self._access(session_id, user, 'source.inspect')
        return value

    @operation(actor='user')
    def inspect(self, session_id, user, resource):
        observed = self._observe(session_id, user, resource)
        serialized = json.dumps(observed, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        digest = hashlib.sha256(serialized.encode()).hexdigest()
        identity = hashlib.sha256((session_id + '\0' + resource + '\0' + digest).encode()).hexdigest()[:32]
        with self.store.db() as db:
            self.store._artifact_access(db, session_id, user.user_id)
            db.execute('INSERT INTO object_references VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
                       (identity, session_id, user.user_id, resource, observed['source'], observed['kind'], observed['name'],
                        serialized, digest, self.store.clock()))
        return self._public(identity, session_id, user, observed, digest)

    def _public(self, identity, session_id, user, observed, digest):
        annotations = []
        if self.knowledge_reader is not None:
            annotations = self.knowledge_reader(session_id=session_id, actor_user_id=user.user_id,
                                                resource=observed['resource'])
        counts = {}
        for item in annotations:
            category = item.get('category') or item.get('kind')
            if category in {'warning', 'rule', 'deprecation', 'alias', 'tip', 'correction'}:
                counts[category] = counts.get(category, 0) + 1
        self._access(session_id, user, 'source.inspect')
        return dict(observed, id=identity, session_id=session_id, sha256=digest, annotations=annotations,
                    annotation_counts=counts, url='/api/v1/object-references/' + identity,
                    sample_url='/api/v1/object-references/' + identity + '/sample')

    def _row(self, identity, user):
        with self.store.read_db() as db:
            row = db.execute('SELECT * FROM object_references WHERE id=?', (identity,)).fetchone()
        if row is None:
            raise _error('object_not_found', 'Cette référence est introuvable.', 404)
        self._access(row['session_id'], user, 'source.inspect')
        return dict(row)

    @operation(actor='user')
    def get(self, identity, user):
        row = self._row(identity, user)
        current = self._observe(row['session_id'], user, row['resource'])
        # Never redirect a historical citation to a renamed/replaced object.
        old = json.loads(row['observation_json'])
        if (current['source'], current['kind'], current['name'], current['namespace']) != (
                old['source'], old['kind'], old['name'], old['namespace']):
            raise _error('object_identity_changed', 'L’identité de cet objet a changé depuis la citation.', 409)
        value = self._public(identity, row['session_id'], user, old, row['sha256'])
        value['current_observed_at'] = current['observed_at']
        value['current_status'] = current['status']
        value['sample_available'] = current['sample_available'] and current['status'] == 'active'
        return value

    @operation(actor='user')
    def sample(self, identity, user, *, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise _error('invalid_sample_limit', 'L’échantillon doit contenir entre 1 et 100 lignes.')
        row = self._row(identity, user)
        reference = self.get(identity, user)
        if not reference['sample_available']:
            raise _error('object_sample_unavailable', 'Cette source ne permet pas d’échantillon courant.', 409)
        workspace, runtime, scope = self._runtime(row['session_id'], user, 'source.sample')
        from .sql_scope import validate_sql_source_scope
        from harness.data.sources import identifier
        with scope:
            _, namespace, name, metadata = runtime.data_service._resource(row['resource'])
            if metadata['status'] != 'active':
                raise _error('object_sample_unavailable', 'Cet objet n’est plus disponible.', 409)
            # Identifiers come from the observed catalog, never browser SQL.
            sql = 'SELECT * FROM ' + identifier(namespace) + '.' + identifier(name) + ' LIMIT ' + str(limit)
            arguments = {'source': metadata['source'], 'sql': sql, 'limit': limit}
            access = self.store.authorize_session(row['session_id'], user.user_id)
            sources = access['effective_sources'] if workspace.managed else workspace.sources
            validate_sql_source_scope(runtime.data_service, 'data.query', arguments, sources)
            result = runtime.call('data.query', arguments)
            if not result.ok:
                raise _error('object_sample_failed', 'L’échantillon courant est indisponible.', 503)
        self._access(row['session_id'], user, 'source.sample')
        value = result.data
        return {'reference_id': identity, 'columns': value.get('columns', []), 'rows': value.get('rows', []),
                'truncated': bool(value.get('truncated', False)), 'observed_at': value.get('observed_at')}

    def capability(self, session_id, actor, *, expires_at=None):
        from harness.core import Capability
        user = SimpleNamespace(user_id=actor, expires_at=expires_at or self.store.clock() + 60)

        def inspect(arguments, context):
            context.check_cancelled()
            value = self.inspect(session_id, user, arguments['resource'])
            context.record_evidence(value, source='source.reference', resources=[value['resource']])
            return {'reference': value}

        return Capability('source.reference', 'Resolve a server-observed source object into an authorized citation', inspect,
            input_schema={'type': 'object', 'properties': {'resource': {'type': 'string', 'minLength': 1, 'maxLength': 2048}},
                          'required': ['resource'], 'additionalProperties': False})
