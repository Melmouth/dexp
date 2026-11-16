"""Relationship application service; connectors supply observations, core owns meaning."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import hashlib
import json

from harness.relations import (RelationError, RelationStore, assess_validation, compile_plan,
                              compile_relation, compile_validation, validate_definition)
from .sources import parse_resource, resource_id


def install(connection):
    RelationStore(connection).install()
    connection.execute('''CREATE TABLE IF NOT EXISTS relation_observations(
        connector TEXT NOT NULL, edge_id TEXT NOT NULL, relation_id TEXT NOT NULL,
        revision TEXT NOT NULL, snapshot_id TEXT NOT NULL, active INTEGER NOT NULL,
        PRIMARY KEY(connector,edge_id))''')
    connection.execute('''CREATE TABLE IF NOT EXISTS relation_legacy_versions(
        legacy_id INTEGER PRIMARY KEY, relation_id TEXT NOT NULL, revision TEXT NOT NULL)''')


def ingest_observations(connection, snapshot):
    """Run in the graph transaction; absent observations never delete KM rules."""
    store = RelationStore(connection)
    if snapshot.complete:
        connection.execute('UPDATE relation_observations SET active=0 WHERE connector=?', (snapshot.connector,))
    for edge in snapshot.edges:
        if edge.properties.get('relation_definition') is None:
            continue
        # Graph observations are frozen mappings/tuples; the domain validates
        # portable JSON objects/arrays. Thaw at this boundary without relaxing
        # the external relation contract or mutating the immutable snapshot.
        definition = edge.to_dict()['properties']['relation_definition']
        definition = validate_definition(definition)
        if (definition['source'], definition['target']) != (edge.source, edge.target):
            raise RelationError('observation_mismatch', 'Relation definition differs from its graph endpoints')
        identifier = 'observation:' + hashlib.sha256(json.dumps([snapshot.connector, edge.id]).encode()).hexdigest()
        previous = connection.execute('SELECT current_revision FROM relation_definitions WHERE id=?', (identifier,)).fetchone()
        record = store.put(definition, relation_id=identifier,
                           expected_revision=previous[0] if previous else None, status='observed')
        connection.execute('''INSERT INTO relation_observations VALUES(?,?,?,?,?,1)
            ON CONFLICT(connector,edge_id) DO UPDATE SET relation_id=excluded.relation_id,
            revision=excluded.revision,snapshot_id=excluded.snapshot_id,active=1''',
            (snapshot.connector, edge.id, record['id'], record['revision'], snapshot.snapshot_id))


class RelationshipService:
    def __init__(self, data):
        self.data = data

    def _execution_connector(self, source):
        try:
            return self.data.connector_registry.get(source)
        except (KeyError, ValueError):
            raise RelationError('measurement_unavailable',
                                'No execution connector is configured for this catalogued dataset source') from None

    def sync_legacy(self):
        """Version only losslessly represented pairs; retain original IDs and rows.

        No grain, validity interval or business approval is inferred from a flag,
        confidence score or free-text note. Historical SCD2 flags remain pending
        explicit completion instead of becoming executable temporal definitions.
        """
        from .relation_compatibility import is_simple_pair
        with self.data._connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='shared_join_map'").fetchone():
                return
            db.execute('BEGIN IMMEDIATE')
            store = RelationStore(db)
            seen = set()
            for row in db.execute('''SELECT r.*,m.legacy_id FROM relations r
                JOIN shared_join_map m ON m.native_id=r.id ORDER BY m.legacy_id''').fetchall():
                details = json.loads(row['details_json'])
                if not is_simple_pair(details) or details.get('is_scd2'):
                    continue
                pair = details.get('columns', [details.get('source_column'), details.get('target_column')])
                if not all(isinstance(x, str) and x for x in pair):
                    continue
                endpoints = []
                for endpoint in (row['source'], row['target']):
                    scope = db.execute('SELECT dataset_id FROM shared_resource_scope WHERE id=?', (endpoint,)).fetchone()
                    endpoints.append(scope[0] if scope else None)
                if not all(endpoints):
                    continue
                seen.add(row['legacy_id'])
                identifier = 'legacy-join:' + row['id']
                definition = {'schema_version': 1, 'name': 'Imported join ' + str(row['legacy_id']),
                    'source': endpoints[0], 'target': endpoints[1], 'keys': [{'source': pair[0], 'target': pair[1]}],
                    'cardinality': details.get('cardinality', 'unknown'),
                    'description': 'Imported column pair. Grain and any additional business conditions require explicit review.',
                    'provenance': {'ref': 'legacy.join:' + str(row['legacy_id']), 'method': 'declared'}}
                previous = db.execute('SELECT current_revision FROM relation_definitions WHERE id=?', (identifier,)).fetchone()
                record = store.put(definition, relation_id=identifier, expected_revision=previous[0] if previous else None)
                db.execute('INSERT INTO relation_legacy_versions VALUES(?,?,?) ON CONFLICT(legacy_id) DO UPDATE '
                           'SET relation_id=excluded.relation_id,revision=excluded.revision',
                           (row['legacy_id'], record['id'], record['revision']))
            for item in db.execute('SELECT * FROM relation_legacy_versions').fetchall():
                if item['legacy_id'] not in seen:
                    current = store.get(item['relation_id'])
                    if current['status'] != 'retired':
                        store.set_status(current['id'], current['revision'], 'retired')

    def _schema(self, resource, db, *, session=None, anchor=None):
        _, namespace, name, row = self.data._resource(resource, db)
        connector = self._execution_connector(row['source'])
        if row['kind'] != 'dataset' or row['status'] != 'active':
            raise RelationError('resource_unavailable', 'Relation execution requires active catalogued datasets')
        info = self.data._schema_info(row)
        columns = json.loads(row['columns_json'])
        result = {'source': row['source'], 'namespace': namespace, 'name': name,
                  'columns': columns, **info}
        if 'relation_session' in connector.capabilities:
            result['execution_domain'] = connector.execution_domain
            result['temporal_timezone'] = getattr(connector,'temporal_timezone',None)
        if session is not None:
            if ('relation_session' not in connector.capabilities or connector.execution_domain != anchor.execution_domain
                    or connector.relation_dialect != anchor.relation_dialect):
                raise RelationError('cross_source_relation', 'No execution connector can join these datasets in one read snapshot')
            policy_timeout = getattr(getattr(connector, 'source', None), 'relation_timeout_seconds', None)
            if policy_timeout is not None and callable(getattr(session, 'restrict_timeout', None)):
                session.restrict_timeout(policy_timeout)
            # Re-resolve identifiers and types in the very snapshot being queried.
            result['columns'] = session.columns(namespace, name)
            result['schema_status'] = 'current'
        return result

    def _record(self, db, relation_id, revision=None, *, executable=False):
        from harness.knowledge import peek_context, KnowledgeError
        actor = peek_context()
        if actor is not None:
            try:
                record = self.data.knowledge.relation_in_db(db, relation_id, revision,
                                                           executable=executable, context=actor)
                for key in ('source', 'target'):
                    self.data._resource(record['definition'][key], db)
                return record
            except KnowledgeError as error:
                # Connector observations are source facts rather than private
                # business KM. Historical business rows never bypass governance.
                if error.code != 'knowledge_not_found' or not relation_id.startswith('observation:'):
                    raise RelationError(error.code, error.message) from None
        record = RelationStore(db).get(relation_id, revision)
        for key in ('source', 'target'):
            self.data._resource(record['definition'][key], db)
        if record['id'].startswith('observation:'):
            observed = db.execute('SELECT active,snapshot_id FROM relation_observations '
                                  'WHERE relation_id=? AND revision=?', (record['id'], record['revision'])).fetchone()
            record['observation_active'] = bool(observed and observed[0])
            if executable and not record['observation_active']:
                raise RelationError('observation_unavailable', 'The connector no longer supplies this relation revision')
        if executable and (record['status'] == 'retired' or not record['is_current']):
            raise RelationError('relation_not_current', 'Review the current relation revision before execution')
        return record

    def save(self, definition, *, relation_id=None, expected_revision=None):
        self.data._reject_governed_write()
        definition = validate_definition(definition)
        if relation_id and relation_id.startswith(('observation:', 'legacy-join:')):
            raise RelationError('observation_immutable', 'Copy the imported definition to a business relation before editing it')
        with self.data._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for key in ('source', 'target'):
                _, _, _, row = self.data._resource(definition[key], db)
                if row['kind'] != 'dataset':
                    raise RelationError('invalid_relation', 'Relation endpoints must be datasets')
                self.data.access_policy.require(row['source'], mutation=True)
            # Preserve metadata-only relations too. Compilation and measurement
            # are separate operations and never falsely implied by registration.
            result = RelationStore(db).put(definition, relation_id=relation_id,
                                            expected_revision=expected_revision, status='proposed')
        return {**result, 'measured': False, 'business_approval': False}

    def status(self, relation_id, revision, status):
        self.data._reject_governed_write()
        with self.data._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            record = self._record(db, relation_id, revision)
            if relation_id.startswith('observation:'):
                raise RelationError('observation_immutable', 'Connector observations are not business approvals')
            if relation_id.startswith('legacy-join:'):
                raise RelationError('legacy_relation_immutable',
                    'Use the original join_id to retire an imported pair, or copy its complete definition to a business relation before approval')
            for key in ('source', 'target'):
                self.data.access_policy.require(parse_resource(record['definition'][key])[0], mutation=True)
            return RelationStore(db).set_status(relation_id, revision, status)

    def get(self, relation_id, revision=None):
        with self.data._connect() as db:
            db.execute('BEGIN')
            record = self._record(db, relation_id, revision)
            if 'knowledge' in record:
                validations = [dict(row)
                    for row in db.execute('''SELECT * FROM knowledge_validations WHERE object_id=? AND version_id=?
                        ORDER BY created_at DESC,id DESC LIMIT 21''', (record['id'], record['knowledge']['version_id']))]
                for validation in validations:
                    for key in ('report', 'scope', 'source_state'):
                        validation[key] = json.loads(validation.pop(key + '_json'))
                    validation['freshness'] = 'not_assumed'
                record['validation_history'] = {'validations': validations[:20], 'truncated': len(validations) > 20}
            else:
                record['validation_history'] = RelationStore(db).validations(record['id'], record['revision'])
            return record

    def list(self, **filters):
        from harness.knowledge import peek_context
        actor = peek_context()
        if actor is not None:
            with self.data._connect() as db:
                db.execute('BEGIN')
                purpose = 'exploit' if actor.caller == 'model' else 'consult'
                items = self.data.knowledge.visible_in_db(db, kind='relation', purpose=purpose, context=actor)
                records = [self.data.knowledge.relation_in_db(db, item['id'], item['revision'], context=actor) for item in items]
                for key in ('source', 'target'):
                    if filters.get(key):
                        records = [r for r in records if r['definition'][key] == filters[key]]
                if filters.get('status'):
                    records = [r for r in records if r['status'] == filters['status']]
                limit, offset = filters.get('limit', 100), filters.get('offset', 0)
                if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or offset < 0:
                    raise RelationError('invalid_relation', 'Invalid relation pagination')
                return {'relations': records[offset:offset+limit], 'total': len(records), 'limit': limit,
                        'offset': offset, 'truncated': offset + limit < len(records)}
        with self.data._connect() as db:
            db.execute('BEGIN')
            page = RelationStore(db).list(**filters)
            # Protected source rules apply to knowledge just as to source reads.
            page['relations'] = [self._record(db, row['id'], row['revision']) for row in page['relations']]
            return page

    def paths(self, source, target, *, max_depth=4, limit=20):
        from harness.knowledge import peek_context
        if peek_context() is not None:
            # Paths must be computed on the authorized edge set: filtering a
            # global path afterwards leaks branch existence and corrupts limits.
            if type(max_depth) is not int or not 1 <= max_depth <= 8 or type(limit) is not int or not 1 <= limit <= 100:
                raise RelationError('invalid_relation', 'Invalid relation path bounds')
            self.data._resource(source)
            self.data._resource(target)
            with self.data._connect() as db:
                actor = peek_context()
                items = self.data.knowledge.visible_in_db(db, kind='relation',
                    purpose='exploit' if actor.caller == 'model' else 'consult', context=actor)
                records = [self.data.knowledge.relation_in_db(db, item['id'], item['revision']) for item in items]
            from collections import deque
            found, queue = [], deque([(source, [], {source})])
            explored, frontier = 0, False
            while queue and len(found) <= limit and explored < 5000:
                current, path, seen = queue.popleft()
                explored += 1
                if len(path) >= max_depth:
                    frontier = True
                    continue
                for record in records:
                    definition = record['definition']
                    if definition['source'] != current:
                        continue
                    extended = [*path, record]
                    if definition['target'] == target:
                        found.append(extended)
                    elif definition['target'] not in seen:
                        queue.append((definition['target'], extended, seen | {definition['target']}))
            return {'paths': found[:limit], 'truncated': len(found) > limit or bool(queue) or frontier,
                    'direction': 'source_to_target', 'max_depth': max_depth,
                    'limits': ['Paths contain only relations visible to the current actor; reverse conditions are not inferred.']}
        with self.data._connect() as db:
            db.execute('BEGIN')
            self.data._resource(source, db)
            self.data._resource(target, db)
            result = RelationStore(db).paths(source, target, max_depth=max_depth, limit=limit)
            inactive = False
            for path in result['paths']:
                for index, item in enumerate(path):
                    record = self._record(db, item['id'], item['revision'])
                    path[index] = record
                    inactive = inactive or record.get('observation_active') is False
            if inactive:
                result['limits'].append('Some paths contain historical connector observations marked inactive; they cannot be executed.')
            return result

    @contextmanager
    def _execution(self, resource, db):
        _, _, _, row = self.data._resource(resource, db)
        connector = self._execution_connector(row['source'])
        if 'relation_session' not in connector.capabilities:
            raise RelationError('measurement_unavailable', 'This connector supplies no repeatable read relation execution session')
        with self.data.access_policy.operation((row['source'],)), connector.relation_session() as session:
            # A custom connector may co-execute another logical alias. Keep
            # every resolved protected-source gate open for the whole snapshot,
            # including aliases discovered only while compiling later hops.
            with ExitStack() as guards:
                cache = {}
                def resolve(uri):
                    if uri not in cache:
                        _, _, _, scope = self.data._resource(uri, db)
                        guards.enter_context(self.data.access_policy.operation((scope['source'],)))
                        cache[uri] = self._schema(uri, db, session=session, anchor=connector)
                    return cache[uri]
                yield connector, session, resolve

    @staticmethod
    def _measure(definition, resolve, source, session, *, source_state=None):
        checks = compile_validation(definition, resolve, dialect=source.relation_dialect)
        results = {name: session.query(query.sql, query.parameters, limit=2)
                   for name, query in checks.queries.items()}
        report = assess_validation(checks, results)
        report['source_state'] = {'read_snapshot': session.snapshot_id,
                                  'isolation': 'repeatable_read', 'scope': 'visible_rows',
                                  'execution_domain': source.execution_domain,
                                  **(source_state or {}),
                                  'temporal_normalization':{uri:resolve(uri).get('temporal_timezone')
                                      for uri in (checks.definition['source'],checks.definition['target'])}}
        from harness.relations.methodology import validation_assistance
        report.update(definition=checks.definition, **validation_assistance(checks.definition, report,
            schemas={uri: resolve(uri) for uri in (checks.definition['source'], checks.definition['target'])}))
        return report

    def validate(self, *, relation_id=None, revision=None, definition=None):
        with self.data._connect() as db:
            db.execute('BEGIN')
            record = self._record(db, relation_id, revision, executable=True) if relation_id else None
            definition = record['definition'] if record else validate_definition(definition)
            from harness.knowledge.assistance import catalog_fingerprint
            fingerprint = catalog_fingerprint(db, definition)
            with self._execution(definition['source'], db) as (source, session, resolve):
                report = self._measure(definition, resolve, source, session,
                    source_state={'catalog_fingerprint': fingerprint})
                receipts = list(session.receipts)
        if record:
            with self.data._connect() as db:
                from harness.knowledge import peek_context
                writer = self.data.knowledge if peek_context() is not None and not record['id'].startswith('observation:') else None
                report['receipt'] = (writer.record_validation(db, record['id'], record['revision'], report,
                    scope={'resources': [definition['source'], definition['target']]}, source_state=report['source_state'])
                    if writer else RelationStore(db).record_validation(
                    record['id'], record['revision'], report,
                    scope={'resources': [definition['source'], definition['target']]},
                    source_state=report['source_state']))
        return {**report, '_execution_receipts': receipts,
                **({'knowledge_dependencies': [record['dependency']]} if record and 'dependency' in record else {})}

    def execute(self, plan):
        reports, records = [], {}
        with self.data._connect() as db:
            db.execute('BEGIN')
            if not isinstance(plan, dict) or not isinstance(plan.get('base'), dict):
                raise RelationError('invalid_relation_plan', 'A plan requires a base dataset')
            with self._execution(plan['base'].get('resource'), db) as (source, session, resolve):
                def relation(identifier, revision):
                    record = self._record(db, identifier, revision, executable=True)
                    records[(identifier, revision)] = record
                    return record
                compiled = compile_plan(plan, relation, resolve, dialect=source.relation_dialect)
                # Resolve all live schemas before query authorizers are installed.
                for record in records.values():
                    reports.append(self._measure(record['definition'], resolve, source, session))
                unsafe = [report for report in reports if report['status'] != 'valid'
                          or report['measurements'].get('source_matches', {}).get('multi_match_rows', 0)]
                report_by_revision = {key: report for key, report in zip(records, reports)}
                repeated = {plan['base']['alias']: False}
                for join in plan.get('joins', []):
                    report = report_by_revision[(join['relation_id'], join['revision'])]
                    repeated[join['target_alias']] = (repeated[join['source_alias']] or
                        bool(report['measurements'].get('target_matches', {}).get('multi_match_rows', 0)))
                ambiguous = [measure['as'] for measure in plan.get('measures', [])
                    if repeated.get(measure.get('column', {}).get('alias'), False)
                    and (measure['function'] in ('sum', 'avg') or
                         measure['function'] == 'count' and not measure.get('distinct', False))]
                if ambiguous:
                    result = {'executed': False, 'status': 'measure_grain_ambiguous', 'validations': reports,
                            'ambiguous_measures': ambiguous, 'resources': list(compiled.resources),
                            'limits': ['A target measure would be repeated for several base rows. '
                                       'Choose the dataset at the intended measure grain as the base; DISTINCT values do not repair grain.']}
                elif plan.get('measures') and unsafe:
                    result = {'executed': False, 'status': 'unsafe_aggregation', 'validations': reports,
                            'limits': ['Aggregation requires complete relation checks, unique declared grains and no row multiplication.'],
                            'resources': list(compiled.resources)}
                else:
                    result = session.query(compiled.sql, compiled.parameters, limit=compiled.limit)
                    result.update(executed=True, status='complete' if not unsafe else 'with_relation_limits',
                                  resources=list(compiled.resources), validations=reports,
                                  warnings=list(compiled.warnings), limits=list(compiled.limits))
                result.update(relations=list(compiled.revisions), schema_fingerprint=compiled.schema_fingerprint,
                              read_snapshot=session.snapshot_id)
                result['_execution_receipts'] = session.receipts[:]
        for record, report in zip(records.values(), reports):
            with self.data._connect() as db:
                from harness.knowledge import peek_context
                if peek_context() is not None and not record['id'].startswith('observation:'):
                    report['receipt'] = self.data.knowledge.record_validation(db, record['id'], record['revision'], report,
                        scope={'resources': list(compiled.resources)}, source_state=report['source_state'])
                else:
                    report['receipt'] = RelationStore(db).record_validation(record['id'], record['revision'], report,
                        scope={'resources': list(compiled.resources)}, source_state=report['source_state'])
        if any('dependency' in record for record in records.values()):
            result['knowledge_dependencies'] = [record['dependency'] for record in records.values() if 'dependency' in record]
        return result
