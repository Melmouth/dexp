"""Versioned relationships behind the original public KM and query tool names."""
from __future__ import annotations

from copy import deepcopy
import sqlite3

from harness.core import Failure, Result
from harness.relations import RelationError
from harness.core import StoreError


def _object(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


def extended_schema(name, legacy):
    from harness.relations import DEFINITION_SCHEMA, PLAN_SCHEMA
    text = {'type': 'string', 'minLength': 1, 'maxLength': 4096}
    identifier = {'type': 'string', 'minLength': 1, 'maxLength': 128}
    revision = {'type': 'string', 'minLength': 64, 'maxLength': 64}
    reference = {'relation_id': identifier, 'revision': revision}
    if name in ('file_write', 'file_join', 'export_query_to_file'):
        legacy = deepcopy(legacy)
        legacy['properties']['expected_files'] = {
            'type': 'array', 'minItems': 1, 'maxItems': 3,
            'items': _object({'path': {'type': 'string', 'minLength': 1, 'maxLength': 1024},
                              'sha256': {'oneOf': [revision, {'type': 'null'}]}}, ('path', 'sha256')),
            'description': 'Server-prepared source and destination versions bound to approval; changed files are refused before publication.'}
        if name == 'file_write':
            legacy['properties']['expected_sha256'] = dict(revision,
                description='Exact SHA-256 source version returned by file_inspect; an intervening change is refused before any edit.')
    alternatives = []
    if name == 'km_add':
        alternatives = [
            _object({'definition': DEFINITION_SCHEMA, 'relation_id': identifier,
                     'expected_revision': revision}, ('definition',)),
            _object({**reference, 'action': {'type': 'string', 'enum': ['approve'],
                'description': 'Approve this exact revision; requires legacy.write and legacy.approve plus applicable user authorization.'}},
                    ('relation_id', 'revision', 'action'))]
    elif name == 'km_delete':
        alternatives = [_object(reference, ('relation_id', 'revision'))]
    elif name in ('validate_join', 'km_healthcheck'):
        alternatives = [_object(reference, ('relation_id', 'revision')),
                        _object({'definition': DEFINITION_SCHEMA}, ('definition',))]
    elif name in ('km_lookup', 'km_health_report'):
        alternatives = [_object(reference, ('relation_id',))]
    elif name == 'km_list':
        alternatives = [_object({'format': {'type': 'string', 'enum': ['versioned']},
            'source': text, 'target': text, 'status': {'type': 'string', 'enum': ['observed', 'proposed', 'approved', 'retired']},
            'source_schema': text, 'target_schema': text, 'source_table': text, 'target_table': text, 'schema': text,
            'include_retired': {'type': 'boolean'}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 1000},
            'offset': {'type': 'integer', 'minimum': 0, 'maximum': 1_000_000}}, ('format',))]
    elif name == 'km_find_path':
        alternatives = [_object({'source': text, 'target': text,
            'max_depth': {'type': 'integer', 'minimum': 1, 'maximum': 8},
            'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}, ('source', 'target'))]
    elif name == 'execute_sql':
        alternatives = [_object({'plan': PLAN_SCHEMA}, ('plan',))]
    elif name == 'file_write':
        alternatives = [_object({'path': {'type': 'string', 'minLength': 1, 'maxLength': 1024},
            'content': {'type': 'string', 'maxLength': 1_048_576}, 'expected_sha256': revision}, ('path', 'content'))]
    if not alternatives:
        return legacy
    # Top-level object/properties are retained for clients which inspect them.
    # Each complete branch rejects fields from other modes, preventing a plan
    # plus raw SQL or a partial old column pair plus a complete new definition.
    branches = [deepcopy(legacy), *alternatives]
    properties = {key: deepcopy(spec) for branch in branches for key, spec in branch['properties'].items()}
    return {'type': 'object', 'properties': properties, 'additionalProperties': False, 'oneOf': branches}


class CanonicalRelationships:
    def __init__(self, service, workspace, state_path):
        self.service, self.workspace, self.state_path = service, workspace, state_path
        self.relations = service.relationships

    @staticmethod
    def handles(name, arguments):
        keys = set(arguments)
        return name == 'validate_join' or ((name.startswith('km_'))
                and bool(keys & {'definition', 'relation_id', 'format', 'source', 'target'})) or (
            name == 'execute_sql' and 'plan' in keys) or (name == 'file_write' and 'content' in keys)

    def call(self, name, arguments):
        args = dict(arguments)
        try:
            if name == 'km_add':
                if args.pop('action', '') == 'approve':
                    data = self.relations.status(args['relation_id'], args['revision'], 'approved')
                else:
                    data = self.relations.save(**args)
            elif name == 'km_delete':
                data = self.relations.status(args['relation_id'], args['revision'], 'retired')
            elif name in ('km_lookup', 'km_health_report'):
                data = self.relations.get(**args)
            elif name == 'km_list':
                args.pop('format', None)
                data = self._list_scoped(args)
            elif name == 'km_find_path':
                data = self.relations.paths(**args)
            elif name in ('validate_join', 'km_healthcheck'):
                legacy_pair = name == 'validate_join' and not (set(args) & {'definition', 'relation_id'})
                if legacy_pair:
                    from harness.data.sources import resource_id
                    source = args.get('db', 'dwh')
                    args = {'definition': {'schema_version': 1, 'name': 'Declared column relation',
                        'source': resource_id(source, args['source_schema'], args['source_table']),
                        'target': resource_id(source, args['target_schema'], args['target_table']),
                        'keys': [{'source': args['source_column'], 'target': args['target_column']}],
                        'cardinality': 'unknown', 'provenance': {'ref': 'legacy.validate_join:column_pair',
                            'method': 'declared'}}}
                data = self.relations.validate(**args)
                if legacy_pair:
                    source_matches = data['measurements'].get('source_matches', {})
                    count = lambda key: source_matches[key] if key in source_matches else 'inconnu'
                    aggregation = ('risque de multiplication des lignes source ; sommes non validées.'
                        if data['aggregation_safety']['source_rows_multiplied'] else
                        'non validés par cette mesure seule ; vérifier grain, filtres et montants.')
                    data['text'] = (f"Validation : {data['status']} ; structure : {data['structural_validity']['status']}.\n"
                        f"Cardinalité observée : {data['observed_cardinality']}.\n"
                        f"Couverture source : {data['coverage']['status']} ; {count('unmatched_rows')} lignes sans "
                        f"correspondance sur {count('rows')} ; {count('multi_match_rows')} lignes multipliées.\n"
                        f"Agrégats : {aggregation}\nAucune acceptation ou certification métier n'est impliquée.")
            elif name == 'execute_sql':
                data = self.relations.execute(args['plan'])
                if not data['executed']:
                    return Result(ok=False, data=data, error=Failure(data['status'],
                        'The requested measures cannot be computed safely with these relations. Review the reported limits.'))
            elif name == 'file_write':
                from .artifacts import publish_text
                data = publish_text(self.workspace, self.state_path, **args)
            else:
                raise ValueError('Unsupported relationship operation')
            data = {'format': 'versioned_relation', **data}
            return Result(data=data)
        except StoreError as error:
            return Result(ok=False, error=Failure(error.code, str(error)))
        except RelationError as error:
            return Result(ok=False, error=Failure(error.code, str(error), details=error.details))
        except (ValueError, KeyError, TypeError):
            return Result(ok=False, error=Failure('invalid_relation_request', 'The relation or artifact request is invalid. Use the published contract.'))
        except (OSError, RuntimeError):
            return Result(ok=False, error=Failure('relation_execution_failed', 'The relation operation could not complete; no successful measurement is implied.'))
        except sqlite3.Error:
            return Result(ok=False, error=Failure('relation_execution_failed', 'The source or catalog query failed; no successful measurement is implied.'))
        except Exception as error:
            # PostgreSQL is optional; do not import its driver for metadata-only
            # clients. Never expose a driver exception containing credentials.
            if type(error).__module__.startswith('psycopg2'):
                return Result(ok=False, error=Failure('relation_execution_failed', 'The source query failed; no successful measurement is implied.'))
            raise

    def _list_scoped(self, arguments):
        """Filter the catalog before counting/paging; never scan a partial first page.

        Identifiers stay bound values. The only interpolated SQL fragments below
        are fixed column names and parameter marks owned by this adapter.
        """
        limit, offset = arguments.get('limit', 100), arguments.get('offset', 0)
        if (type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int
                or not 0 <= offset <= 1_000_000):
            raise RelationError('invalid_relation', 'Invalid relation pagination')
        include_retired = arguments.get('include_retired', False)
        if type(include_retired) is not bool:
            raise RelationError('invalid_relation', 'include_retired must be a boolean')
        status = arguments.get('status', '')
        if status not in ('', 'observed', 'proposed', 'approved', 'retired'):
            raise RelationError('invalid_relation', 'Unknown relation status')
        from harness.knowledge import peek_context
        actor = peek_context()
        if actor is not None:
            from harness.data.sources import parse_resource
            with self.service._connect() as db:
                purpose = 'exploit' if actor.caller == 'model' else 'consult'
                items = self.service.knowledge.visible_in_db(db, kind='relation', purpose=purpose, context=actor)
                records = []
                for item in items:
                    definition = item['content']
                    endpoints = {key: parse_resource(definition[key]) for key in ('source', 'target')}
                    matches = True
                    for side in ('source', 'target'):
                        if arguments.get(side) and definition[side] != arguments[side]:
                            matches = False
                        if arguments.get(side + '_schema') and endpoints[side][1] != arguments[side + '_schema']:
                            matches = False
                        table = arguments.get(side + '_table')
                        if table:
                            names = {definition[side], endpoints[side][2], '.'.join(endpoints[side][1:]), '.'.join(endpoints[side])}
                            matches = matches and table in names
                    if arguments.get('schema') and all(endpoint[1] != arguments['schema'] for endpoint in endpoints.values()):
                        matches = False
                    record = self.service.knowledge.relation_in_db(db, item['id'], item['revision'], context=actor)
                    if matches and (not status or record['status'] == status):
                        records.append(record)
                records.sort(key=lambda record: record['id'])
                total = len(records)
                selected = records[offset:offset + limit]
                filters = {key: arguments[key] for key in ('source', 'target', 'source_table', 'target_table',
                    'source_schema', 'target_schema', 'schema') if arguments.get(key)}
                return {'relations': selected, 'total': total, 'limit': limit, 'offset': offset,
                    'truncated': offset + len(selected) < total, 'filters': filters, 'filter_mode': 'exact_dataset_coordinates',
                    'not_applied_filters': [], 'next_page': ({'format': 'versioned', **filters, 'limit': limit,
                        'offset': offset + len(selected)} if offset + len(selected) < total else None),
                    'limits': ['Only governed knowledge authorized for this actor and usage is returned.']}
        clauses, parameters, filters = [], [], {}

        def exact(column, value):
            clauses.append(column + '=?')
            parameters.append(value)

        scope_keys = ('source', 'target', 'source_table', 'target_table', 'source_schema', 'target_schema', 'schema')
        for key in scope_keys:
            value = arguments.get(key, '')
            if not isinstance(value, str) or len(value) > 4096:
                raise RelationError('invalid_relation', 'Relation scope filters must be bounded text')
            if value:
                filters[key] = value
        for side, owner in (('source', 's'), ('target', 't')):
            if side in filters:
                exact(owner + '.id', filters[side])
            if side + '_schema' in filters:
                exact(owner + '.namespace', filters[side + '_schema'])
            table = filters.get(side + '_table')
            if table:
                if table.startswith('data://'):
                    exact(owner + '.id', table)
                else:
                    parts = table.split('.')
                    if not 1 <= len(parts) <= 3 or any(not part for part in parts):
                        raise RelationError('invalid_relation', 'Use a canonical dataset URI for names containing dots or ambiguous qualification')
                    for column, part in zip(('name', 'namespace', 'source'), reversed(parts)):
                        exact(owner + '.' + column, part)
        if 'schema' in filters:
            clauses.append('(s.namespace=? OR t.namespace=?)')
            parameters.extend([filters['schema'], filters['schema']])
        if status:
            exact('d.status', status)
        elif not include_retired:
            clauses.append("d.status<>'retired'")
        blocked = sorted(alias for alias in self.service.access_policy.protected_sources
                         if not self.service.access_policy.allowed(alias))
        if blocked:
            marks = ','.join('?' for _ in blocked)
            clauses.extend([f's.source NOT IN ({marks})', f't.source NOT IN ({marks})'])
            parameters.extend([*blocked, *blocked])
        join = ''' FROM relation_definitions d
            JOIN relation_revisions r ON r.relation_id=d.id AND r.revision=d.current_revision
            JOIN resources s ON s.id=json_extract(r.definition_json,'$.source')
            JOIN resources t ON t.id=json_extract(r.definition_json,'$.target')'''
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.service._connect() as db:
            db.execute('BEGIN')
            total = db.execute('SELECT count(*)' + join + where, parameters).fetchone()[0]
            page = db.execute('SELECT d.id,r.revision' + join + where + ' ORDER BY d.id LIMIT ? OFFSET ?',
                              (*parameters, limit, offset)).fetchall()
            records = [self.relations._record(db, row[0], row[1]) for row in page]
        truncated = offset + len(records) < total
        not_applied = [key for key in ('context', 'min_confidence', 'only_unhealthy', 'max_depth')
                       if key in arguments and arguments[key] not in ('', None, False)]
        limits = ['Versioned scopes match exact dataset coordinates; they do not apply historical partial-name matching.',
                  'Historical pairs have no inferred grain or temporal conditions; validations are snapshot-specific.']
        if not_applied:
            limits.append('These historical filters do not apply to the versioned complement: ' + ', '.join(not_applied) + '.')
        next_page = {'format': 'versioned', **filters, 'include_retired': include_retired,
                     'limit': limit, 'offset': offset + len(records)} if truncated else None
        if next_page is not None and status:
            next_page['status'] = status
        return {'relations': records, 'total': total, 'limit': limit, 'offset': offset, 'truncated': truncated,
                'filters': filters, 'filter_mode': 'exact_dataset_coordinates', 'not_applied_filters': not_applied,
                'next_page': next_page,
                'limits': limits}

    def enrich(self, name, arguments, result):
        """Ordinary historical lookups retain their text and an exactly scoped complement."""
        if not result.ok or name not in ('km_lookup', 'km_list', 'km_stats', 'km_find_path', 'km_health_report'):
            return result
        from harness.knowledge import peek_context
        if peek_context() is None:
            self.relations.sync_legacy()
        scopes = dict(arguments)
        if name == 'km_find_path':
            scopes.setdefault('max_depth', 4)
        result.data['versioned_relations'] = self._list_scoped(scopes)
        return result
