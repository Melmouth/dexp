"""Pure NiFi-to-common-signal translation; no source access or application routing."""
from __future__ import annotations

from collections import defaultdict, deque
import hashlib
import json
import math
import re
from urllib.parse import quote, urlsplit

from harness.data.sources import resource_id
from harness.graph import Edge, GraphSnapshot, Node, Provenance
from harness.graph.models import timestamp
from harness.graph.signals import SIGNAL_KEY

from .nifi_transport import NiFiReadError


_SQL_NAMES = frozenset(x.casefold() for x in (
    'SQL select query', 'SQL Query', 'SQL Statement', 'sql-select-query', 'sql',
    'sql-post-query', 'sql-pre-query', 'Custom Query', 'putsql-sql-statement'))
_TABLE_NAMES = ('Table Name', 'put-db-record-table-name', 'table-name')
_SCHEMA_NAMES = ('Schema Name', 'put-db-record-schema-name', 'schema-name')
_SERVICE_NAMES = ('Database Connection Pooling Service', 'Database Connection Pooling Service Lookup',
                  'JDBC Connection Pool', 'dbcp-service', 'database-connection-pooling-service')
_PUBLIC_PROPERTIES = frozenset((*_TABLE_NAMES, *_SCHEMA_NAMES, *_SERVICE_NAMES,
    'Statement Type', 'put-db-record-statement-type', 'Record Reader', 'Record Writer',
    'record-reader', 'record-writer', 'Maximum-value Columns', 'Columns to Return',
    'Fetch Size', 'Max Rows Per Flow File', 'Batch Size', 'Translate Field Names',
    'Field Name Translation Strategy', 'Scheduling Strategy', 'Scheduling Period',
    'Database Driver Class Name', 'Database Type', 'Schema Access Strategy'))
_SECRET_NAME = re.compile(r'pass(?:word|phrase|wd)?|secret|token|credential|api[-_ ]?key|private[-_ ]?key|connection[-_ ]?url|username|database[-_ ]?user', re.I)
_SECRET_QUERY = re.compile(r'(?i)[?&](?:access[_-]?token|refresh[_-]?token|token|api[_-]?key|secret|password|credential|client[_-]?secret)=')
_READERS = frozenset({'ExecuteSQL', 'ExecuteSQLRecord', 'QueryDatabaseTable', 'QueryDatabaseTableRecord'})
_PASSTHROUGH = frozenset({'UpdateAttribute', 'RouteOnAttribute', 'RouteOnContent', 'LogAttribute',
                        'MonitorActivity', 'DetectDuplicate', 'ControlRate', 'Wait', 'Notify',
                        'DistributeLoad', 'Funnel', 'InputPort', 'OutputPort', 'RemoteInputPort',
                        'RemoteOutputPort', 'PutDatabaseRecord', 'PutSQL'})
_TRANSFORMS = frozenset({'QueryRecord', 'ConvertRecord', 'MergeRecord', 'SplitRecord', 'PartitionRecord'})
_METRICS = {'flowFilesQueued': ('queued_records', 'count'), 'bytesQueued': ('queued_bytes', 'bytes'),
            'flowFilesIn': ('input_records', 'count'), 'flowFilesOut': ('output_records', 'count'),
            'bytesIn': ('input_bytes', 'bytes'), 'bytesOut': ('output_bytes', 'bytes'),
            'bytesRead': ('read_bytes', 'bytes'), 'bytesWritten': ('written_bytes', 'bytes'),
            'taskCount': ('tasks', 'count'), 'tasksDurationNanos': ('task_duration', 'nanoseconds'),
            'activeThreadCount': ('active_threads', 'count'),
            'runningCount': ('running_count', 'count'), 'stoppedCount': ('stopped_count', 'count'),
            'disabledCount': ('disabled_count', 'count'), 'invalidCount': ('invalid_count', 'count')}


def _dict(value, field):
    if not isinstance(value, dict):
        raise NiFiReadError(f'NiFi {field} must be an object')
    return value


def _list(value, field):
    if not isinstance(value, list):
        raise NiFiReadError(f'NiFi {field} must be an array')
    return value


def _component(value):
    value = _dict(value, 'component entity')
    permissions = value.get('permissions', {})
    if isinstance(permissions, dict) and permissions.get('canRead') is False:
        raise NiFiReadError('NiFi component read permission was denied')
    return _dict(value.get('component', value), 'component')


def _id(value):
    from .nifi import identifier
    return identifier(value.get('id') or value.get('identifier'))


def _first(properties, names):
    for name in names:
        value = properties.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ''


def _safe_value(value):
    if not isinstance(value, (str, int, float, bool)) and value is not None:
        return False
    if isinstance(value, str):
        return (len(value) <= 4096 and not _SECRET_QUERY.search(value) and not re.search(r'\bBearer\s+\S+', value, re.I)
                and not re.search(r'[A-Za-z][A-Za-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@', value))
    return not isinstance(value, float) or math.isfinite(value)


def _credential_text(value):
    return bool(_SECRET_QUERY.search(value) or re.search(r'\bBearer\s+\S+', value, re.I)
                or re.search(r'[A-Za-z][A-Za-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@', value))


def _state(component):
    value = component.get('state') or component.get('runStatus') or component.get('scheduledState')
    return {'RUNNING': 'running', 'STOPPED': 'stopped', 'DISABLED': 'disabled',
            'INVALID': 'invalid', 'STARTING': 'starting', 'STOPPING': 'stopping',
            'ENABLED': 'unknown', 'ENABLING': 'starting', 'DISABLING': 'stopping'}.get(value, 'unknown')


def _metrics(entity, *, group=False):
    result, seen = [], set()
    status = entity.get('status', {})
    status = status if isinstance(status, dict) else {}
    aggregate = status.get('aggregateSnapshot', {})
    aggregate = aggregate if isinstance(aggregate, dict) else {}
    # Group DTO counters and aggregate status metrics are intentionally scoped
    # separately. They must not be summed across a hierarchy as disjoint totals.
    component = _component(entity)
    direct = {**status, **component, **entity}
    for values, scope in ((direct, 'descendants' if group else 'self'), (aggregate, 'descendants' if group else 'self')):
        for field, (name, unit) in _METRICS.items():
            if field not in values or (name, scope) in seen:
                continue
            value = values[field]
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                value = None
            result.append({'name': name, 'value': value, 'unit': unit, 'scope': scope})
            seen.add((name, scope))
    return result


def _kind(implementation):
    if implementation in _READERS:
        return 'sql_read'
    if implementation == 'PutDatabaseRecord':
        return 'record_write'
    if implementation == 'PutSQL':
        return 'sql_write'
    if implementation in ('InputPort', 'RemoteInputPort'):
        return 'input'
    if implementation in ('OutputPort', 'RemoteOutputPort'):
        return 'output'
    if implementation in ('RouteOnAttribute', 'RouteOnContent'):
        return 'routing'
    if implementation in _PASSTHROUGH or implementation in _TRANSFORMS:
        return 'transform'
    return 'opaque'


def _groups(payload, maximum, depth_limit):
    """Normalize a collected REST hierarchy or a full versioned-flow export."""
    if isinstance(payload, list):
        return payload, True
    payload = _dict(payload, 'export')
    root = payload.get('flowContents', payload.get('processGroupFlow', payload))
    queue, seen, groups, complete = deque([(root, 0, None)]), set(), [], True
    while queue:
        raw, depth, parent = queue.popleft()
        if depth > depth_limit or len(groups) >= maximum:
            raise NiFiReadError('NiFi export hierarchy exceeds configured bounds')
        raw = _dict(raw, 'process group')
        component = _component(raw)
        group_id = _id(component)
        if group_id in seen:
            raise NiFiReadError('NiFi export repeats a process-group identity or contains a hierarchy cycle')
        seen.add(group_id)
        flow = raw.get('flow', component.get('flow', component))
        flow = _dict(flow, 'flow')
        group = {**raw, 'id': group_id, 'name': component.get('name', group_id), 'flow': flow}
        if parent:
            group['parentGroupId'] = parent
        groups.append(group)
        for child in _list(flow.get('processGroups', []), 'processGroups'):
            child_component = _component(child)
            if 'component' in child and 'flow' not in child and 'flow' not in child_component:
                # A captured single REST page lists child references, not their
                # contents. An export must not pretend that this is complete.
                complete = False
            queue.append((child, depth + 1, group_id))
    return groups, complete


class _Translation:
    def __init__(self, name, settings, observed_at, origin):
        self.name, self.settings, self.observed_at, self.origin = name, settings, timestamp(observed_at), origin
        self.nodes, self.edges, self.components, self.operations = {}, {}, {}, {}
        self.raw_properties, self.projections = {}, defaultdict(list)
        self.attribute_cache = {}
        self.incoming, self.sql_sources = defaultdict(list), defaultdict(set)
        self.mappings = {(m['database'], m['schema']): m['source'] for m in settings.get('mappings', [])}
        self.services, self.service_database = {}, dict(settings.get('controller_service_mappings', {}))
        self.diagnostics = defaultdict(set)

    def uri(self, category, identity):
        return f'etl://{self.name}/{category}/' + quote(identity, safe='')

    def add(self, node):
        old = self.nodes.get(node.id)
        if old and old.to_dict() != node.to_dict():
            # A shared dataset's provenance can come from several operations;
            # its identity is stable and each dependency edge carries its own.
            if old.kind != node.kind or old.name != node.name or old.namespace != node.namespace:
                raise NiFiReadError('NiFi objects collide after canonical identity mapping')
            return old.id
        self.nodes[node.id] = node
        if len(self.nodes) > self.settings.get('max_nodes', 10000):
            raise NiFiReadError('NiFi translation exceeds the canonical node limit')
        return node.id

    def edge(self, source, target, kind, provenance, properties=None, discriminator=''):
        if source == target and kind == 'contains':
            raise NiFiReadError('NiFi containment references itself')
        identity = hashlib.sha256(json.dumps([source, target, kind, discriminator], ensure_ascii=False).encode()).hexdigest()
        edge = Edge(f'urn:nifi-edge:{self.name}:{identity}', source, target, kind, properties or {}, provenance)
        previous = self.edges.get(edge.id)
        if previous and previous.to_dict() != edge.to_dict():
            raise NiFiReadError('NiFi edge identity has conflicting observations')
        self.edges[edge.id] = edge
        if len(self.edges) > self.settings.get('max_edges', 50000):
            raise NiFiReadError('NiFi translation exceeds the canonical edge limit')

    def resolve(self, table, operation, *, database='', schema=''):
        name, namespace, catalog = table.name, table.db or schema, table.catalog or database
        if not name or any(marker in '.'.join((name, namespace, catalog)) for marker in ('${', '#{')):
            self.diagnostics[operation].add('dynamic_table_identity_unresolved')
            return None
        candidates = [(db, ns, source) for (db, ns), source in self.mappings.items()
                      if (not catalog or db == catalog) and (not namespace or ns == namespace)]
        if len(candidates) != 1:
            self.diagnostics[operation].add('table_mapping_missing_or_ambiguous')
            return None
        _, namespace, source = candidates[0]
        identity = resource_id(source, namespace, name)
        ref = Provenance(operation, method='inferred')
        self.add(Node(identity, 'dataset', name, namespace, provenance=ref))
        return identity

    def column(self, dataset, name, provenance):
        if not name or name == '*':
            return None
        identity = 'urn:column:' + hashlib.sha256(json.dumps([dataset, name]).encode()).hexdigest()
        self.add(Node(identity, 'column', name, self.nodes[dataset].namespace, provenance=provenance))
        self.edge(dataset, identity, 'contains', Provenance(dataset, method='inferred'))
        return identity

    def component(self, raw, parent, implementation=None, *, service=False, contain=True):
        c = _component(raw)
        identity = _id(c)
        if identity in self.operations:
            raise NiFiReadError('NiFi operation identity appears more than once')
        native_type = c.get('type', implementation or 'Unknown')
        if not isinstance(native_type, str) or len(native_type) > 512:
            raise NiFiReadError('NiFi implementation type is invalid')
        short = native_type.rsplit('.', 1)[-1]
        uri = self.uri('operations', identity)
        config = c.get('config', {})
        config = config if isinstance(config, dict) else {}
        properties = _dict(config.get('properties', c.get('properties', {})), 'processor properties')
        descriptors = config.get('descriptors', c.get('propertyDescriptors', {}))
        descriptors = descriptors if isinstance(descriptors, dict) else {}
        classified, omitted = [], []
        for key, value in sorted(properties.items()):
            if not isinstance(key, str) or not key or len(key) > 256:
                raise NiFiReadError('NiFi property name is invalid')
            if len(classified) >= 256:
                omitted.append('configuration_entry_limit')
                break
            descriptor = descriptors.get(key, {})
            sensitive = (_SECRET_NAME.search(key) or isinstance(descriptor, dict) and descriptor.get('sensitive') is True
                         or isinstance(value, str) and _credential_text(value))
            sql = key.casefold() in _SQL_NAMES
            public = key in _PUBLIC_PROPERTIES or key in self.settings.get('public_properties', [])
            kind = 'reference' if key in _SERVICE_NAMES or 'Record Reader' in key or 'Record Writer' in key else (
                'expression' if sql or isinstance(value, str) and ('${' in value or '#{' in value) else 'literal')
            if sql and self.settings.get('include_sql') and not sensitive and len(str(value).encode()) <= 256 * 1024:
                safe, output, kind = True, uri + '#' + quote(key, safe=''), 'reference'
            else:
                safe = not sensitive and public and _safe_value(value)
                output = value if safe else None
            classified.append({'name': key, 'value': output, 'kind': kind,
                               'status': ('unresolved' if safe and isinstance(value, str) and
                                          ('${' in value or '#{' in value) else 'observed') if safe else 'redacted'})
        state = _state(c)
        validation = c.get('validationStatus', config.get('validationStatus', 'UNKNOWN'))
        validation = {'VALID': 'valid', 'INVALID': 'invalid', 'VALIDATING': 'validating',
                      'DISABLED': 'disabled'}.get(validation, 'unknown')
        messages = []
        errors = c.get('validationErrors', config.get('validationErrors', []))
        if not isinstance(errors, list):
            omitted.append('validation_errors_not_an_array')
            errors = []
        for message in errors[:256]:
            if (not isinstance(message, str) or len(message) > 4096 or
                    _SECRET_NAME.search(message) or not _safe_value(message)):
                messages.append('Sensitive or oversized validation detail was redacted')
                omitted.append('validation_detail_redacted')
            else:
                messages.append(message)
        if len(errors) > 256:
            omitted.append('validation_message_limit')
        signal = {'version': 1, 'operation': {'kind': 'controller_service' if service else _kind(short), 'implementation': native_type,
                  'validation': {'status': validation, 'messages': messages}},
                  'configuration': classified,
                  'execution': {'state': state, 'observed_at': self.observed_at, 'origin': self.origin,
                                'metrics': _metrics(raw)},
                  'coverage': {'complete': service or short in _READERS | _PASSTHROUGH | _TRANSFORMS,
                               'omitted': sorted(set(omitted)),
                               'unsupported': [] if service or short in _READERS | _PASSTHROUGH | _TRANSFORMS
                               else ['opaque_operation_semantics']}}
        if state != 'unknown':
            signal['operation']['enabled'] = state != 'disabled'
        node = Node(uri, 'operation', c.get('name') or identity, parent.get('name', ''),
                    {'resource_type': short, 'external_id': identity, SIGNAL_KEY: signal}, Provenance(uri))
        self.add(node)
        if contain:
            self.edge(parent['uri'], uri, 'contains', Provenance(parent['uri']))
        self.operations[identity] = {'id': uri, 'type': short, 'raw': raw, 'signal': signal, 'parent': parent}
        self.raw_properties[identity] = properties
        self.components[identity] = uri

    def database(self, properties):
        service = _first(properties, _SERVICE_NAMES)
        return self.service_database.get(service, '')

    def attribute_values(self, identity, name, seen=None):
        """Literal UpdateAttribute assignments only; every branch must agree.

        Expression Language functions and parameter contexts are never executed.
        A missing branch or a cycle prevents static identity resolution.
        """
        seen = set() if seen is None else set(seen)
        key = (identity, name)
        if key in seen or len(seen) >= 64 or _SECRET_NAME.search(name):
            return set(), True
        # A reconverging DAG can contain exponentially many paths but only a
        # bounded number of (component, attribute, remaining-depth) states.
        # Include remaining depth so a long branch cannot poison the result of
        # a shorter path. Cycles remain unknown; cached sets are immutable.
        cache_key = (identity, name, 64 - len(seen))
        if cache_key in self.attribute_cache:
            values, unknown = self.attribute_cache[cache_key]
            return set(values), unknown
        seen.add(key)
        info = self.operations[identity]
        if info['type'] == 'UpdateAttribute' and name in self.raw_properties[identity]:
            value = self.raw_properties[identity][name]
            if not isinstance(value, str) or not _safe_value(value) or '${' in value or '#{' in value:
                values, unknown = set(), True
            else:
                values, unknown = {value}, False
        else:
            parents = self.incoming[identity]
            values, unknown = set(), not bool(parents)
            for parent in parents:
                branch, missing = self.attribute_values(parent, name, seen)
                values.update(branch);unknown |= missing
        self.attribute_cache[cache_key] = (frozenset(values), unknown)
        return values, unknown

    def substitute(self, identity, value):
        if '${' not in value and '#{' not in value:
            return value
        if '#{' in value:
            return None
        def replace(match):
            values, missing = self.attribute_values(identity, match[1])
            return next(iter(values)) if not missing and len(values) == 1 else match[0]
        result = re.sub(r'\$\{([A-Za-z_][A-Za-z0-9_.-]*)\}', replace, value)
        return result if '${' not in result else None

    def sql(self, identity):
        from sqlglot import exp, parse
        from sqlglot.errors import ParseError, TokenError
        from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
        info = self.operations[identity]
        operation, properties = info['id'], self.raw_properties[identity]
        database, schema = self.database(properties), _first(properties, _SCHEMA_NAMES)
        expressions = []
        for key, value in sorted(properties.items()):
            if key.casefold() not in _SQL_NAMES or not isinstance(value, str) or not value.strip():
                continue
            c = _component(info['raw']);config=c.get('config', {})
            descriptors = config.get('descriptors', c.get('propertyDescriptors', {})) if isinstance(config, dict) else {}
            if _SECRET_NAME.search(key) or isinstance(descriptors.get(key), dict) and descriptors[key].get('sensitive'):
                self.diagnostics[operation].add('sensitive_sql_not_collected')
                continue
            if _credential_text(value):
                self.diagnostics[operation].add('sensitive_sql_not_collected')
                continue
            digest = hashlib.sha256(value.encode()).hexdigest()
            ref = operation + '#' + quote(key, safe='')
            role = ('precondition' if 'pre-query' in key.casefold() else 'postcondition'
                    if 'post-query' in key.casefold() else 'result' if info['type'] in _READERS
                    else 'command' if info['type'] == 'PutSQL' else 'unknown')
            if len(value.encode()) > 256 * 1024:
                self.diagnostics[operation].add('sql_expression_size_limit')
                continue
            if self.settings.get('include_sql'):
                expressions.append({'name': key, 'language': 'sql', 'expression': value,
                                    'expression_sha256': digest, 'source_ref': ref, 'role': role})
            if info['type'] == 'QueryRecord':
                self.diagnostics[operation].add('record_query_virtual_schema_unresolved')
                continue
            parsed_value = self.substitute(identity, value)
            if parsed_value is None:
                self.diagnostics[operation].add('dynamic_sql_expression_unresolved')
                continue
            try:
                statements = parse(parsed_value, read=self.settings.get('sql_dialect', 'postgres'))
            except (ParseError, TokenError, ValueError, RecursionError):
                self.diagnostics[operation].add('sql_parser_unsupported')
                continue
            if len(statements) > 64:
                self.diagnostics[operation].add('sql_statement_limit')
                continue
            for statement in statements:
                if statement is None:
                    continue
                if sum(1 for _ in statement.walk()) > 10000:
                    self.diagnostics[operation].add('sql_ast_limit')
                    continue
                statement = normalize_identifiers(statement, dialect=self.settings.get('sql_dialect', 'postgres'))
                target_tables, target_columns = [], []
                if isinstance(statement, (exp.Insert, exp.Create, exp.Update, exp.Delete, exp.Merge)):
                    target = statement.this
                    if isinstance(target, exp.Schema):
                        target_columns = [column.name for column in target.expressions]
                        target = target.this
                    if isinstance(target, exp.Table):
                        target_tables.append(target)
                elif isinstance(statement, exp.Select) and isinstance(statement.args.get('into'), exp.Into):
                    target_tables.append(statement.args['into'].this)
                elif isinstance(statement, exp.TruncateTable):
                    target_tables.extend(x for x in statement.expressions if isinstance(x, exp.Table))
                ctes = {cte.alias_or_name for cte in statement.find_all(exp.CTE)}
                sources = [table for table in statement.find_all(exp.Table)
                           if table not in target_tables and not (not table.db and table.name in ctes)]
                resolved = {}
                provenance = Provenance(ref, method='inferred')
                for table in sources:
                    dataset = self.resolve(table, operation, database=database, schema=schema)
                    if dataset:
                        resolved[table.alias_or_name] = dataset
                        self.sql_sources[identity].add(dataset)
                        self.edge(dataset, operation, 'reads', provenance, discriminator=key)
                targets = []
                for table in target_tables:
                    dataset = self.resolve(table, operation, database=database, schema=schema)
                    if dataset:
                        targets.append(dataset)
                        self.edge(operation, dataset, 'writes', provenance, discriminator=key)
                query = statement if isinstance(statement, exp.Select) else statement.args.get('expression')
                if isinstance(query, exp.Select):
                    projection = self.projection(query, resolved, operation, ref, target_columns)
                    if role == 'result':
                        self.projections[identity].extend(projection)
                    for target in targets:
                        self.column_edges(target, projection, operation, [operation])
        if expressions:
            node = self.nodes[operation]
            values = node.to_dict();values['properties']['expressions'] = expressions
            # Keep the scalar legacy fields only for a single expression. The
            # common consumer prefers the list and never duplicates this text.
            if len(expressions) == 1:
                values['properties'].update(language='sql', expression=expressions[0]['expression'],
                                            expression_sha256=expressions[0]['expression_sha256'])
            self.nodes[operation] = Node.from_dict(values)
        if info['type'] in {'QueryDatabaseTable', 'QueryDatabaseTableRecord', 'GenerateTableFetch'}:
            table = _first(properties, _TABLE_NAMES)
            if table:
                self.implicit_table(identity, table, schema, database, kind='reads')

    def projection(self, query, resolved, operation, ref, target_columns):
        from sqlglot import exp
        if query.find(exp.Subquery, exp.CTE, exp.Union, exp.Intersect, exp.Except):
            self.diagnostics[operation].add('complex_column_projection_unsupported')
            return []
        if target_columns and len(target_columns) != len(query.expressions):
            self.diagnostics[operation].add('target_projection_count_mismatch')
            return []
        result = []
        for index, item in enumerate(query.expressions):
            name = target_columns[index] if target_columns else item.alias_or_name
            expression = item.this if isinstance(item, exp.Alias) else item
            if not name or name == '*' or expression.find(exp.Star):
                self.diagnostics[operation].add('wildcard_or_unnamed_column_projection')
                continue
            dependencies, ambiguous = [], False
            for column in expression.find_all(exp.Column):
                dataset = resolved.get(column.table) if column.table else (
                    next(iter(set(resolved.values()))) if len(set(resolved.values())) == 1 else None)
                if not dataset:
                    ambiguous = True
                    break
                dependencies.append((dataset, column.name))
            if ambiguous:
                self.diagnostics[operation].add('ambiguous_column_projection')
                continue
            result.append({'column': name, 'dependencies': sorted(set(dependencies)),
                           'expression': expression.sql(dialect=self.settings.get('sql_dialect', 'postgres')),
                           'source_ref': ref})
        return result

    def column_edges(self, target, projections, operation, via):
        for item in projections:
            provenance = Provenance(item['source_ref'], method='inferred')
            target_column = self.column(target, item['column'], provenance)
            for dataset, name in item['dependencies']:
                source_column = self.column(dataset, name, provenance)
                if source_column and target_column:
                    properties = {'derivation': 'sql_projection', 'via_operations': via,
                                  'expression_sha256': hashlib.sha256(item['expression'].encode()).hexdigest()}
                    if self.settings.get('include_sql'):
                        properties['expression'] = item['expression']
                    self.edge(source_column, target_column, 'lineage', provenance, properties,
                              discriminator=operation + ':' + item['source_ref'] + ':' + item['expression'])

    def implicit_table(self, identity, table, schema, database, *, kind='writes'):
        from sqlglot import exp, parse_one
        from sqlglot.errors import ParseError, TokenError
        info = self.operations[identity];operation = info['id']
        dynamic = any(marker in table or marker in schema for marker in ('${', '#{'))
        table, schema = self.substitute(identity, table), self.substitute(identity, schema)
        if table is None or schema is None:
            self.diagnostics[operation].add('dynamic_table_identity_unresolved')
            return None
        try:
            expression = parse_one(table, into=exp.Table, read=self.settings.get('sql_dialect', 'postgres'))
            if (not isinstance(expression, exp.Table) or not isinstance(expression.this, exp.Identifier) or any(
                    value for key, value in expression.args.items() if key not in {'this', 'db', 'catalog'})):
                raise ValueError()
        except (ParseError, TokenError, ValueError, RecursionError):
            self.diagnostics[operation].add('table_identity_unsupported')
            return None
        dataset = self.resolve(expression, operation, database=database, schema=schema)
        if dataset:
            provenance = Provenance(operation, method='inferred' if dynamic else 'declared')
            self.edge(dataset, operation, 'reads', provenance) if kind == 'reads' else self.edge(
                operation, dataset, 'writes', provenance, {'statement_type': _first(
                    self.raw_properties[identity], ('Statement Type', 'put-db-record-statement-type')) or 'unspecified',
                    'identity_resolution': 'static_flow_attributes' if dynamic else 'literal_configuration'})
        return dataset

    def implicit_writers(self):
        for identity, info in self.operations.items():
            if info['type'] != 'PutDatabaseRecord':
                continue
            properties = self.raw_properties[identity]
            table = _first(properties, _TABLE_NAMES)
            if not table:
                self.diagnostics[info['id']].add('writer_table_missing')
                continue
            dataset = self.implicit_table(identity, table, _first(properties, _SCHEMA_NAMES), self.database(properties))
            if not dataset:
                continue
            queue, seen, projections = deque([(identity, [info['id']])]), set(), []
            while queue:
                current, via = queue.popleft()
                if current in seen:
                    continue
                seen.add(current)
                if len(via) > 64:
                    self.diagnostics[info['id']].add('column_transfer_depth_limit')
                    continue
                if self.projections.get(current):
                    for projection in self.projections[current]:
                        projections.append((projection, via))
                    continue
                if self.operations[current]['type'] in _TRANSFORMS:
                    self.diagnostics[info['id']].add('record_projection_transformation_unresolved')
                    continue
                for source in self.incoming[current]:
                    queue.append((source, [self.operations[source]['id'], *via]))
            if not projections:
                self.diagnostics[info['id']].add('writer_column_projection_unresolved')
            for projection, via in projections:
                self.column_edges(dataset, [projection], info['id'], via)

    def connections(self, groups):
        for group in groups:
            flow = group['flow']
            for raw in _list(flow.get('connections', []), 'connections'):
                c = _component(raw)
                source = _component(c.get('source', {}));target = _component(c.get('destination', {}))
                src, dst = _id(source), _id(target)
                if src not in self.components or dst not in self.components:
                    self.diagnostics[group['uri']].add('connection_endpoint_outside_collected_scope')
                    continue
                relationships = c.get('selectedRelationships', c.get('relationships', []))
                relationships = _list(relationships, 'connection relationships')
                if any(not isinstance(r, str) or len(r) > 4096 for r in relationships):
                    raise NiFiReadError('NiFi connection relationship is invalid')
                source_info, target_info = self.operations.get(src), self.operations.get(dst)
                target_type = target_info['type'] if target_info else 'Unknown'
                transfer = target_type in _PASSTHROUGH | _TRANSFORMS
                if source_info and source_info['type'] in _READERS and set(relationships) != {'success'}:
                    transfer = False
                    self.diagnostics[source_info['id']].add('sql_result_transfer_relationship_unresolved')
                properties = {'name': c.get('name') or '', 'relationships': relationships, 'data_transfer': transfer,
                              'derivation': 'record_transfer' if transfer else 'control_connection',
                              'external_id': c.get('id') or c.get('identifier', '')}
                metrics = _metrics(raw)
                if metrics:
                    properties[SIGNAL_KEY] = {'version': 1, 'execution': {'state': 'unknown',
                        'observed_at': self.observed_at, 'origin': self.origin, 'metrics': metrics}}
                provenance = Provenance(self.uri('connections', _id(c)))
                self.edge(self.components[src], self.components[dst], 'lineage' if transfer else 'control',
                          provenance, properties, discriminator=_id(c))
                if transfer and source_info and target_info:
                    self.incoming[dst].append(src)

    def finish(self, complete):
        for identity, node in list(self.nodes.items()):
            reasons = sorted(self.diagnostics.get(identity, ()))
            if not reasons:
                continue
            value = node.to_dict();signal=value['properties'].setdefault(SIGNAL_KEY, {'version': 1})
            coverage = signal.setdefault('coverage', {'complete': True, 'omitted': [], 'unsupported': []})
            coverage['complete'] = False
            coverage['unsupported'] = sorted(set(coverage['unsupported']) | set(reasons))[:256]
            self.nodes[identity] = Node.from_dict(value)
        payload = {'nodes': [n.to_dict() for n in self.nodes.values()], 'edges': [e.to_dict() for e in self.edges.values()],
                   'observed_at': self.observed_at}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        return GraphSnapshot(self.name, 'nifi-' + digest, self.observed_at,
                             tuple(self.nodes.values()), tuple(self.edges.values()), complete=complete)


def translate(name, payload, settings, observed_at, *, origin):
    translator = _Translation(name, settings, observed_at, origin)
    source_metadata = payload.get('snapshotMetadata') if isinstance(payload, dict) else None
    groups, complete = _groups(payload, settings.get('max_groups', 1000), settings.get('max_depth', 25))
    known_groups = {}
    for group in groups:
        group_id = _id(group)
        if group_id in known_groups:
            raise NiFiReadError('NiFi process-group identity is repeated')
        component = _component(group)
        label = group.get('name') or component.get('name') or group_id
        parent = {'uri': translator.uri('pipelines', group_id), 'name': label}
        group.update(parent)
        known_groups[group_id] = group
        signal = {'version': 1, 'execution': {'state': 'unknown', 'observed_at': translator.observed_at,
                  'origin': origin, 'metrics': _metrics(group, group=True)},
                  'coverage': {'complete': complete, 'omitted': [], 'unsupported': []}}
        if len(known_groups) == 1 and source_metadata is not None:
            configuration = []
            if not isinstance(source_metadata, dict):
                translator.diagnostics[parent['uri']].add('source_version_metadata_invalid')
            else:
                version = source_metadata.get('version')
                if type(version) is int and version > 0:
                    configuration.append({'name': 'source_version', 'value': version,
                                          'kind': 'literal', 'status': 'observed'})
                elif version is not None:
                    translator.diagnostics[parent['uri']].add('source_version_invalid')
                source_time = source_metadata.get('timestamp')
                if type(source_time) is int:
                    # Preserve the source's raw clock and unit separately. This
                    # is a flow-version timestamp, never proof of live execution.
                    configuration.extend([
                        {'name': 'source_version_timestamp', 'value': source_time,
                         'kind': 'literal', 'status': 'observed'},
                        {'name': 'source_version_timestamp_unit', 'value': 'milliseconds_since_unix_epoch',
                         'kind': 'literal', 'status': 'observed'},
                    ])
                    if not 0 <= source_time <= 253402300799999:
                        translator.diagnostics[parent['uri']].add('source_version_timestamp_invalid')
                elif source_time is not None:
                    translator.diagnostics[parent['uri']].add('source_version_timestamp_invalid')
            if configuration:
                signal['configuration'] = configuration
        translator.add(Node(parent['uri'], 'pipeline', label, properties={'external_id': group_id, SIGNAL_KEY: signal},
                            provenance=Provenance(parent['uri'])))
        for raw in _list(group['flow'].get('controllerServices', []), 'controllerServices'):
            service = _component(raw);sid=_id(service)
            if sid in translator.services:
                previous = translator.services[sid]
                # Ancestor services are normally repeated in child queries.
                # One source identity must nevertheless describe the same
                # definition: never keep the first node while silently using
                # a contradictory later database mapping or configuration.
                stable = ('name', 'type', 'parentGroupId', 'properties', 'state',
                          'validationStatus', 'validationErrors', 'propertyDescriptors')
                if any(previous.get(key) != service.get(key) for key in stable):
                    raise NiFiReadError('NiFi inherited controller-service definitions conflict')
                continue
            translator.services[sid] = service
            if sid not in translator.operations:
                owner = service.get('parentGroupId')
                translator.component(raw, parent, service=True, contain=not owner or owner == group_id)
            # An operator mapping wins; JDBC parsing is only metadata identity,
            # never an access route. URLs and credentials are not exported.
            props = service.get('properties', {})
            if sid not in translator.service_database and isinstance(props, dict):
                jdbc = props.get('Database Connection URL', props.get('database-connection-url', ''))
                if isinstance(jdbc, str) and jdbc.startswith('jdbc:'):
                    try:
                        url = urlsplit(jdbc[5:])
                        database = url.path.strip('/')
                        if database and '/' not in database and '${' not in database and '#{' not in database:
                            translator.service_database[sid] = database
                    except ValueError:
                        pass
        for raw in _list(group['flow'].get('processors', []), 'processors'):
            translator.component(raw, parent)
        for field, implementation in (('inputPorts', 'InputPort'), ('outputPorts', 'OutputPort'), ('funnels', 'Funnel')):
            for raw in _list(group['flow'].get(field, []), field):
                translator.component(raw, parent, implementation)
        for raw in _list(group['flow'].get('remoteProcessGroups', []), 'remoteProcessGroups'):
            remote = _component(raw);rid=_id(remote)
            content = remote.get('contents', {})
            if not isinstance(content, dict):
                content = {}
            for field, implementation in (('inputPorts', 'RemoteInputPort'), ('outputPorts', 'RemoteOutputPort')):
                for port in _list(content.get(field, remote.get(field, [])), field):
                    translator.component(port, parent, implementation)
            translator.diagnostics[parent['uri']].add('remote_system_contents_not_collected')
    for group_id, group in known_groups.items():
        parent = group.get('parentGroupId')
        if parent in known_groups:
            translator.edge(known_groups[parent]['uri'], group['uri'], 'contains', Provenance(known_groups[parent]['uri']))
        for child in group['flow'].get('processGroups', []):
            child_id = _id(_component(child))
            if child_id in known_groups and known_groups[child_id]['uri'] != group['uri']:
                translator.edge(group['uri'], known_groups[child_id]['uri'], 'contains', Provenance(group['uri']))
    translator.connections(groups)
    for identity, info in translator.operations.items():
        for key in _SERVICE_NAMES:
            service = translator.raw_properties[identity].get(key)
            if isinstance(service, str) and service in translator.components:
                translator.edge(info['id'], translator.components[service], 'control', Provenance(info['id']),
                                {'name': key, 'derivation': 'service_reference', 'data_transfer': False}, discriminator=key)
    for identity in translator.operations:
        translator.sql(identity)
    translator.implicit_writers()
    return translator.finish(complete)
