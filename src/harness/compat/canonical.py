"""Original ETL tool contracts backed by the shared, application-neutral graph.

This adapter reads observations only. It never connects to a source, parses SQL
as proof of column lineage, guesses live execution state, or chooses between
ambiguous table names. The runtime attaches run/call/evidence identifiers.
"""
from __future__ import annotations

from collections import Counter, deque
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import heapq
import html
import json
from pathlib import Path
from harness.persistence import connect

from harness.core import Failure, Result
from harness.core.registry import ValidationError, validate
from harness.graph.models import LINEAGE_KINDS, SCHEMA_VERSION
from harness.graph.signals import SIGNAL_KEY, validate_signal, validate_expressions, validate_public_text
from .contracts import input_schema

TOOLS = frozenset({'etl_lineage', 'etl_impact', 'etl_search', 'etl_inspect_flow',
                   'etl_flow_status', 'etl_get_sql', 'etl_inspect_processor',
                   'etl_search_sql', 'etl_trace_column', 'etl_trace_data', 'etl_snapshot_info'})
MAX_SCAN = 5000
MAX_NODES = 100
MAX_EDGES = 300
MAX_MATCHES = 50
MAX_SQL_CHARACTERS = 32768
MAX_SQL_TOTAL_CHARACTERS = 131072
MAX_SCOPED_SQL_BYTES = 524288
MAX_PROPERTIES_BYTES = 8192


def _data_transfer(edge):
    properties = edge.get('properties', {})
    declared = SIGNAL_KEY in properties
    if declared:
        validate_signal(properties[SIGNAL_KEY])
    if edge['kind'] == 'lineage':
        return not (declared and properties.get('data_transfer') is False)
    return edge['kind'] == 'control' and declared and properties.get('data_transfer') is True


def _dataset_identifier(value):
    """Decode a literal SQL identifier only, never a statement or expression.

    The grammar is the common double-quoted identifier form used by PostgreSQL
    artifacts. Quoted case is exact; unquoted parts fold to lowercase. Source
    qualification denotes an existing catalog alias, not a connection target.
    Friendly names without SQL qualification keep their historical lookup.
    """
    if '.' not in value and '"' not in value:
        return None
    try:
        from sqlglot import Dialect, exp
        from sqlglot.errors import SqlglotError
    except ImportError:
        return None
    try:
        dialect = Dialect.get_or_raise('postgres')
        parsed = dialect.parse_into(exp.Table, value)
        if len(parsed) != 1 or not isinstance(parsed[0], exp.Table):
            return None
        table = parsed[0]
        if any(item for key, item in table.args.items() if key not in {'this','db','catalog'}):
            return None
        parts = table.parts
        if (not 1 <= len(parts) <= 3 or any(not isinstance(part, exp.Identifier) for part in parts)
                or table.args.get('db') == '' or table.args.get('catalog') and not table.args.get('db')):
            return None
        tokens = dialect.tokenize(value)
        if len(tokens) != 2 * len(parts) - 1 or any(token.comments for token in tokens):
            return None
        names=[]
        for index, token in enumerate(tokens):
            if index % 2:
                if token.token_type.name != 'DOT':
                    return None
                continue
            part=parts[index//2]
            raw=value[token.start:token.end+1]
            if part.args.get('quoted'):
                if not raw.startswith('"') or not raw.endswith('"'):
                    return None
                names.append(part.this)
            else:
                if (not raw or not (raw[0].isalpha() or raw[0]=='_')
                        or any(not (char.isalnum() or char in '_$') for char in raw)):
                    return None
                names.append(part.this.lower())
        return tuple(names)
    except (SqlglotError, ValueError, TypeError, RecursionError):
        return None


class _Unavailable(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


@lru_cache(maxsize=1)
def _contracts():
    return {item['name']: input_schema(item, canonical=True) for item in json.loads(
        Path(__file__).with_name('tool-manifest.json').read_text()) if item['name'] in TOOLS}


def _bounded_properties(properties, *, summary=False):
    # Adapter configuration and arbitrary provider properties are not exposed.
    names = ('columns', 'primary_key', 'description', 'comment', 'materialized',
             'language', 'resource_type', 'expression_sha256', 'external_id',
             'dax_dependencies', 'from_column', 'to_column', 'is_active', 'from_cardinality',
             'to_cardinality', 'cross_filtering_behavior', 'security_filtering_behavior', 'measurement_status',
             'declaration_conflicts')
    public = {name: properties[name] for name in names if name in properties}
    if SIGNAL_KEY in properties:
        signal = validate_signal(properties[SIGNAL_KEY])
        if summary:
            public['signal_summary'] = {key: signal[key] for key in ('version', 'operation', 'coverage') if key in signal}
            if 'configuration' in signal:
                public['configuration_count'] = len(signal['configuration'])
            if 'execution' in signal:
                public['recorded_runtime_state'] = signal['execution']['state']
        else:
            public['signal'] = signal
    if summary:
        # Traversal describes dependencies, not every dataset's schema. Keeping
        # schemas and prose here multiplies them across upstream/downstream,
        # impact and trace reports. Explicit inspection still owns those details.
        omitted = [name for name in ('columns', 'primary_key', 'description', 'comment') if name in public]
        public = {name: value for name, value in public.items() if name not in omitted}
        if omitted:
            public.update(details_omitted=True, omitted_fields=omitted)
    if len(json.dumps(public, ensure_ascii=False).encode()) > MAX_PROPERTIES_BYTES:
        return {'details_omitted': True, 'available_fields': sorted(public)}
    return public


def _node(node, *, summary=True):
    observations = [{'snapshot_id': item['snapshot_id'], 'observed_at': item['observed_at'],
                     'status': item['status'], 'provenance': item['node']['provenance']}
                    for item in node.get('observations', [])[:20]]
    properties = node.get('properties', {})
    public = _bounded_properties(properties, summary=summary)
    if summary and node['kind'] == 'dataset':
        columns = properties.get('columns')
        public['column_count'] = len(columns) if isinstance(columns, list) else None
        public['column_count_status'] = ('conflicting' if 'properties.columns' in node.get('conflicts', {})
                                         else 'recorded' if columns is not None else 'unknown')
    return {key: node[key] for key in ('id', 'kind', 'name', 'namespace', 'status')} | {
        'properties': public,
        'conflicting_fields': sorted(node.get('conflicts', {}))[:50],
        'observations': observations,
        'observations_truncated': len(node.get('observations', [])) > len(observations)}


def _edge(edge):
    result = {key: edge[key] for key in ('id', 'source', 'target', 'kind', 'provenance',
                                       'snapshot_id', 'observed_at') if key in edge}
    properties = edge.get('properties', {})
    public = {key: properties[key] for key in ('relationships', 'data_transfer', 'derivation') if key in properties}
    for key in ('name', 'external_id'):
        # Older snapshots used an empty string for an unnamed connection.
        # The optional display label must not invalidate its observed identity.
        if key == 'name' and properties.get(key) == '':
            continue
        if key in properties:
            public[key] = validate_public_text(properties[key], 'connection.' + key)
    for key in ('resource_type', 'from_column', 'to_column', 'from_cardinality', 'to_cardinality',
                'cross_filtering_behavior', 'security_filtering_behavior', 'measurement_status',
                'referenced_column', 'reference_table'):
        if key in properties:
            public[key] = validate_public_text(properties[key], 'connection.' + key)
    if type(properties.get('is_active')) is bool:
        public['is_active'] = properties['is_active']
    if 'via_operations' in properties:
        operations=properties['via_operations']
        if not isinstance(operations,(list,tuple)) or len(operations)>128:
            raise ValueError('connection.via_operations must be a bounded reference list')
        public['via_operations']=[validate_public_text(value,'connection.via_operations') for value in operations]
    if isinstance(properties.get('expression'), str):
        expression = validate_public_text(properties['expression'], 'lineage.expression', maximum=1_000_000)
        public.update(expression=expression[:MAX_SQL_CHARACTERS],
                      expression_truncated=len(properties['expression']) > MAX_SQL_CHARACTERS)
    if SIGNAL_KEY in properties:
        public['signal'] = validate_signal(properties[SIGNAL_KEY])
    if public:
        result['properties'] = public
    return result


def _observation_refs(value):
    if isinstance(value, dict):
        reference = value.get('observation_ref')
        if isinstance(reference, str):
            yield reference
        for child in value.values():
            yield from _observation_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from _observation_refs(child)


class CanonicalCompatibility:
    def __init__(self, data_service, *, fresh_snapshots=(), result_budget_bytes=1_000_000):
        self.service = data_service
        self.fresh_snapshots = frozenset(fresh_snapshots)
        if type(result_budget_bytes) is not int or result_budget_bytes < 256:
            raise ValueError('Canonical result budget must be a positive storage bound')
        self.result_budget_bytes = result_budget_bytes

    @staticmethod
    def handles(name):
        return isinstance(name, str) and name.removeprefix('legacy.') in TOOLS

    @staticmethod
    def validate_request(name, arguments):
        """Reject invalid requests before an optional connector observation."""
        if not CanonicalCompatibility.handles(name):
            raise ValueError('Unknown canonical ETL tool')
        name = name.removeprefix('legacy.')
        validate(arguments, _contracts()[name])
        optional_empty = {'column', 'filter'} | ({'table'} if name == 'etl_search_sql' else set())
        for field in ('table', 'column', 'query', 'pattern', 'process_group', 'processor_id', 'filter'):
            if field not in arguments:
                continue
            value = arguments[field]
            if not isinstance(value, str) or len(value) > 4096 or (not value.strip() and field not in optional_empty):
                raise ValueError(f'{field} must be bounded text')
        if name == 'etl_trace_column' and not arguments['column'].strip():
            raise ValueError('column must contain a name')
        if 'max_depth' in arguments:
            upper = 5 if name == 'etl_inspect_flow' else 25
            if type(arguments['max_depth']) is not int or not 1 <= arguments['max_depth'] <= upper:
                raise ValueError(f'max_depth must be an integer between 1 and {upper}')
        if name == 'etl_impact' and arguments.get('direction', 'both') not in {'upstream', 'downstream', 'both'}:
            raise ValueError('Unsupported direction')
        if name == 'etl_trace_data' and arguments.get('mode', 'summary') not in {'summary', 'detail'}:
            raise ValueError('Unsupported trace mode')

    def call(self, name, arguments):
        if not self.handles(name):
            return Result(ok=False, error=Failure('unknown_tool', 'Unknown canonical ETL tool'))
        name = name.removeprefix('legacy.')
        try:
            self.validate_request(name, arguments)
            with closing(connect(self.service.path.as_uri() + '?mode=ro', uri=True, timeout=10)) as db, db:
                db.execute('BEGIN')
                from harness.knowledge.context import apply_context
                apply_context(db)
                view = _View(self.service, db, fresh_snapshots=self.fresh_snapshots)
                data = getattr(view, name)(**arguments)
                data.update(format='canonical_graph', tool=name, schema_version=SCHEMA_VERSION,
                            provenance_scope='Stored graph observations; runtime evidence identifies this read.',
                            scan_truncated=view.scan_truncated)
                data.setdefault('limitations', []).extend([
                    'Dependencies reflect recorded observations, not proof of causal or business correctness.',
                    ('Execution status is a connector observation collected for this call; it does not establish future availability.'
                     if self.fresh_snapshots else 'Execution status comes from snapshots, not a live service health check.'),
                ])
                data['summary_details'] = {
                    'scope': 'Graph and search nodes summarize identity and coverage; omitted fields are marked on each node.',
                    'dataset_inspection': {'tool': 'describe_schema',
                                           'schema': 'Use the dataset namespace',
                                           'table': 'Use its exact dataset name',
                                           'db': 'Use its observed catalog source alias; resolve ambiguous objects before inspection.'},
                    'provenance': 'observation_ref resolves to graph_observations, preserving the exact snapshot, date and provenance.',
                }
                references = set(_observation_refs(data))
                if references:
                    data['graph_observations'] = {key: record for key, record in view.graph_observations.items()
                                                  if key in references}
                if view.scan_truncated:
                    data['limitations'].append('Catalog scan reached its bound; omitted objects may match.')
                if name == 'etl_inspect_processor':
                    view.fit_sql_payload(data, self.result_budget_bytes)
                return Result(data=data)
        except _Unavailable as exc:
            return Result(ok=False, error=Failure(exc.code, str(exc), details=exc.details))
        except (ValidationError, ValueError, TypeError) as exc:
            return Result(ok=False, error=Failure('invalid_arguments', str(exc)))


class _View:
    def __init__(self, service, connection, *, fresh_snapshots=()):
        self.service, self.db, self.store = service, connection, service.graph_store
        self.scan_truncated = False
        self.sql_remaining = MAX_SQL_TOTAL_CHARACTERS
        self.sql_detail_remaining = MAX_SCOPED_SQL_BYTES
        self.graph_observations = {}
        self._observation_keys = {}
        self.fresh_snapshots = frozenset(fresh_snapshots)
        self.sql_records_remaining = MAX_MATCHES
        self.sql_records_truncated = False
        self._sql_cache = {}
        self.signal_remaining = MAX_SQL_TOTAL_CHARACTERS
        self._signal_cache = {}

    def observation(self, item):
        record = {key: item[key] for key in ('snapshot_id', 'observed_at', 'provenance') if key in item}
        key = json.dumps(record, sort_keys=True, ensure_ascii=False)
        if key not in self._observation_keys:
            reference = 'o' + str(len(self.graph_observations) + 1)
            self._observation_keys[key] = reference
            self.graph_observations[reference] = record
        return {'observation_ref': self._observation_keys[key],
                'provenance': {key: item['provenance'][key] for key in ('method', 'confidence')
                               if key in item.get('provenance', {})}}

    def summary(self, node):
        record = _node(node)
        record['observations'] = [{'status': item['status'], **self.observation(item)}
                                  for item in record['observations']]
        coverages = []
        for item in node['observations'][:20]:
            if item['status'] != 'active' or SIGNAL_KEY not in item['node']['properties']:
                continue
            coverage = validate_signal(item['node']['properties'][SIGNAL_KEY]).get('coverage')
            if coverage is not None:
                coverages.append({'connector': item['connector'], **coverage})
        if coverages:
            record['signal_coverage'] = {
                'status': 'incomplete' if (len(node['observations']) > 20
                                         or any(not c['complete'] or c.get('unsupported') for c in coverages))
                          else 'reported_complete',
                'observations': coverages,
                'observations_truncated': len(node['observations']) > 20}
        return record

    @staticmethod
    def source_coverage(nodes):
        offered = [node for node in nodes if node.get('signal_coverage')]
        incomplete = [node['id'] for node in offered if node['signal_coverage']['status'] == 'incomplete']
        return {'status': 'incomplete' if incomplete else 'reported_complete' if offered else 'not_reported',
                'scope': 'Connector-declared interpretation of signaled objects, not exhaustive source coverage.',
                'incomplete_resources': incomplete,
                'observations_truncated': any(node['signal_coverage']['observations_truncated'] for node in offered)}

    def summary_edge(self, edge):
        public = _edge(edge)
        return {key: public[key] for key in ('id', 'source', 'target', 'kind', 'properties') if key in public} | self.observation(edge)

    def node(self, identifier):
        try:
            return self.store.get_node(identifier, connection=self.db)
        except ValueError as exc:
            code = 'graph_observation_unavailable' if str(exc) == 'Unknown graph resource' else 'graph_observation_invalid'
            raise _Unavailable(code, 'The graph observation is absent or invalid.', resource=identifier) from exc

    def ids(self, kinds):
        marks = ','.join('?' for _ in kinds)
        rows = self.db.execute(f'SELECT DISTINCT id FROM graph_nodes WHERE status=\'active\' '
                               f'AND kind IN ({marks}) ORDER BY id LIMIT ?',
                               [*kinds, MAX_SCAN + 1]).fetchall()
        self.scan_truncated |= len(rows) > MAX_SCAN
        return [row[0] for row in rows[:MAX_SCAN]]

    def resolve(self, value, kinds):
        if not isinstance(value, str) or not value.strip() or len(value) > 4096:
            raise ValueError('Object name must be a nonempty string of at most 4096 characters')
        marks = ','.join('?' for _ in kinds)
        exact = self.db.execute(f'SELECT DISTINCT id FROM graph_nodes WHERE id=? AND '
                                f'kind IN ({marks}) AND status=\'active\'', [value, *kinds]).fetchone()
        if exact:
            return self.node(exact[0])
        qualified = _dataset_identifier(value) if kinds == ('dataset',) else None
        if qualified is not None:
            fields=('source','namespace','name')[-len(qualified):]
            rows=self.db.execute('SELECT id FROM resources WHERE status=\'active\' AND kind=\'dataset\' AND '
                +' AND '.join(field+'=?' for field in fields)+' ORDER BY id LIMIT ?',
                [*qualified,MAX_MATCHES+1]).fetchall()
        else:
            # The catalog projection indexes both canonical datasets and ETL objects.
            rows = self.db.execute(f'SELECT id FROM resources WHERE status=\'active\' AND kind IN ({marks}) '
                                   'AND (lower(name)=? OR lower(namespace || \'.\' || name)=? '
                                   'OR lower(source || \'.\' || namespace || \'.\' || name)=?) '
                                   'ORDER BY id LIMIT ?',
                                   [*kinds, value.lower(), value.lower(), value.lower(), MAX_MATCHES + 1]).fetchall()
        # External IDs are explicit connector observations, never guessed URI
        # suffixes. Union with names so an alias/name collision stays ambiguous.
        predicates=["(json_type(payload_json, '$.properties.external_id')='text' "
                    "AND json_extract(payload_json, '$.properties.external_id')=?)"]
        arguments=[value]
        if qualified is None:
            predicates.extend(["lower(json_extract(payload_json, '$.name'))=?",
                "lower(json_extract(payload_json, '$.namespace') || '.' || json_extract(payload_json, '$.name'))=?"])
            arguments.extend([value.casefold(),value.casefold()])
        aliases=self.db.execute(f"SELECT DISTINCT id FROM graph_nodes WHERE status='active' AND kind IN ({marks}) "
            +'AND ('+' OR '.join(predicates)+') ORDER BY id LIMIT ?',
            [*kinds,*arguments,MAX_MATCHES+1]).fetchall()
        rows = [(identifier,) for identifier in sorted({row[0] for row in [*rows, *aliases]})]
        if len(rows) == 1:
            return self.node(rows[0][0])
        if rows:
            candidates = [_node(self.node(row[0])) for row in rows[:MAX_MATCHES]]
            raise _Unavailable('ambiguous_resource', 'Several observed objects match; use an exact returned ID.',
                               candidates=candidates, truncated=len(rows) > MAX_MATCHES)
        raise _Unavailable('resource_not_found', 'No matching object is present in the observed catalog.',
                           requested=value, kinds=list(kinds))

    def adjacent(self, identifier, direction='both', kinds=LINEAGE_KINDS, limit=MAX_EDGES + 1):
        return self.store.edges_for(identifier, direction, kinds=kinds, limit=limit, connection=self.db)

    def walk(self, start, direction, depth, *, kinds=LINEAGE_KINDS, column_only=False,
             depth_unit='graph_edges'):
        if direction not in ('upstream', 'downstream') or type(depth) is not int or not 1 <= depth <= 25:
            raise ValueError('Direction must be upstream/downstream and depth an integer between 1 and 25')
        if depth_unit not in ('graph_edges', 'dataset_hops'):
            raise ValueError('Unsupported traversal depth unit')
        end = 'source' if direction == 'upstream' else 'target'
        nodes = {start: self.summary(self.node(start))}
        queue, edges, seen = [(0, start)], [], set()
        distances, reasons, frontier = {start: 0}, set(), {}
        pending_resources, pending_overflow, pending_count = {}, set(), 0
        transfer_controls = not column_only and set(kinds) == set(LINEAGE_KINDS)
        requested_kinds = tuple(sorted(set(kinds) | ({'control'} if transfer_controls else set())))

        def omitted(current, reason, target=None):
            nonlocal pending_count
            reasons.add(reason)
            frontier.setdefault(current, set()).add(reason)
            if target is None:
                pending_overflow.add(current)
            elif target not in pending_resources.setdefault(current, {}):
                if pending_count < MAX_NODES:
                    pending_resources[current][target] = self.node(target)['kind']
                    pending_count += 1
                else:
                    pending_overflow.add(current)

        while queue:
            distance, current = heapq.heappop(queue)
            if distance != distances[current]:
                continue
            records = self.adjacent(current, direction, kinds=requested_kinds, limit=MAX_EDGES + 1)
            if len(records) > MAX_EDGES:
                omitted(current, 'adjacency_limit')
            for edge in records[:MAX_EDGES]:
                if edge['kind'] == 'control' and not _data_transfer(edge):
                    continue
                if edge['kind'] == 'lineage' and not _data_transfer(edge):
                    continue
                identity = (edge.get('connector'), edge['id'])
                if identity in seen:
                    continue
                target = edge[end]
                if column_only and self.node(target)['kind'] != 'column':
                    continue
                # One transformation may have a read and a write edge. The
                # original ETL tools count successive datasets, not these
                # implementation vertices. A zero-cost operation must be
                # visited before a longer dataset route to the same vertex.
                target_kind = self.node(target)['kind']
                next_distance = distance + (1 if depth_unit == 'graph_edges'
                                             or target_kind == 'dataset' else 0)
                if target not in nodes and (next_distance > depth or (
                        depth_unit == 'dataset_hops' and nodes[current]['kind'] == 'dataset'
                        and distance >= depth)):
                    omitted(current, 'depth_limit', target)
                    continue
                if len(edges) >= MAX_EDGES:
                    omitted(current, 'edge_limit', target)
                    continue
                if target not in nodes:
                    if len(nodes) >= MAX_NODES:
                        omitted(current, 'node_limit', target)
                        continue
                    nodes[target] = self.summary(self.node(target))
                    distances[target] = next_distance
                    heapq.heappush(queue, (next_distance, target))
                elif next_distance < distances[target]:
                    distances[target] = next_distance
                    heapq.heappush(queue, (next_distance, target))
                seen.add(identity)
                edges.append(self.summary_edge(edge))
        # Keep physical edge distances separate from the semantic ETL depth.
        adjacent = {}
        for edge in edges:
            begin = edge['target'] if direction == 'upstream' else edge['source']
            adjacent.setdefault(begin, []).append(edge[end])
        graph_distances, pending = {start: 0}, deque([start])
        while pending:
            current = pending.popleft()
            for target in adjacent.get(current, ()):
                if target not in graph_distances:
                    graph_distances[target] = graph_distances[current] + 1
                    pending.append(target)
        return {'resource': start, 'direction': direction, 'depth': depth,
                'depth_unit': depth_unit, 'depth_reached': max(distances.values()),
                'nodes': list(nodes.values()), 'edges': edges, 'truncated': bool(reasons),
                'truncation_reasons': sorted(reasons),
                'frontier': [{'resource': key, 'depth': distances[key], 'reasons': sorted(value),
                              'next_resources': [{'resource': target, 'kind': kind} for target, kind
                                                 in sorted(pending_resources.get(key, {}).items())],
                              'next_resources_truncated': key in pending_overflow}
                             for key, value in sorted(frontier.items())],
                'frontier_truncated': bool(pending_overflow),
                'source_coverage': self.source_coverage(nodes.values()),
                'complete_within_depth': not (reasons - {'depth_limit'}),
                'distances_in_graph_edges': graph_distances,
                **({'distances_in_dataset_hops': distances} if depth_unit == 'dataset_hops' else {}),
                'bounds': {'nodes': MAX_NODES, 'edges': MAX_EDGES}}

    @staticmethod
    def diagram(graphs):
        nodes = {node['id']: node for graph in graphs for node in graph['nodes']}
        names = {identifier: f'n{index}' for index, identifier in enumerate(sorted(nodes))}
        lines = ['flowchart LR']
        for identifier, node in sorted(nodes.items()):
            label = '.'.join(filter(None, [node['namespace'], node['name']]))
            lines.append(f'  {names[identifier]}["{html.escape(label[:128], quote=True)}"]')
        edges = {(edge['source'], edge['target'], edge['kind']) for graph in graphs for edge in graph['edges']}
        for left, right, kind in sorted(edges):
            lines.append(f'  {names[left]} -->|{kind}| {names[right]}')
        return '\n'.join(lines)

    def etl_lineage(self, table, max_depth=5):
        resource = self.resolve(table, ('dataset',))['id']
        graphs = [self.walk(resource, direction, max_depth, depth_unit='dataset_hops')
                  for direction in ('upstream', 'downstream')]
        return {'table': resource, 'upstream': graphs[0], 'downstream': graphs[1],
                'mermaid': self.diagram(graphs), 'truncated': any(g['truncated'] for g in graphs),
                'limitations': ['Only lineage, reads and writes define dependencies; joins are separate relationships.']}

    def etl_impact(self, table, direction='both'):
        if direction not in ('upstream', 'downstream', 'both'):
            raise ValueError('direction must be upstream, downstream or both')
        resource = self.resolve(table, ('dataset',))['id']
        directions = ('upstream', 'downstream') if direction == 'both' else (direction,)
        graphs = [self.walk(resource, item, 10, depth_unit='dataset_hops') for item in directions]
        impacts = [{'direction': graph['direction'], 'resource': node,
                    'distance_in_graph_edges': graph['distances_in_graph_edges'][node['id']],
                    'distance_in_dataset_hops': graph['distances_in_dataset_hops'][node['id']]}
                   for graph in graphs for node in graph['nodes'] if node['kind'] == 'dataset' and node['id'] != resource]
        return {'table': resource, 'direction': direction, 'impacted_tables': impacts,
                'graphs': graphs, 'truncated': any(graph['truncated'] for graph in graphs),
                'criticality': {'status': 'unknown', 'reason': 'No business criticality policy supplied.'}}

    @staticmethod
    def matches(node, query):
        words = query.casefold().split()
        if not words:
            return False
        properties = ('columns', 'description', 'comment', 'materialized',
                      'language', 'resource_type', 'expression', 'external_id')
        candidates = [item['node'] for item in node['observations'] if item['status'] == 'active']
        records = []
        for item in candidates:
            public = {key: item['properties'][key] for key in properties if key in item['properties']}
            if SIGNAL_KEY in item['properties']:
                public['signal'] = validate_signal(item['properties'][SIGNAL_KEY])
            if SIGNAL_KEY in item['properties'] and 'expressions' in item['properties']:
                public['expressions'] = validate_expressions(item['properties']['expressions'])
            records.append({'name': item['name'], 'namespace': item['namespace'], 'properties': public})
        text = json.dumps(records, ensure_ascii=False).casefold()
        return all(word in text for word in words)

    def connections(self, members=None, query=None):
        """Public data-transfer/control facts, distinct from dataset dependencies."""
        rows = self.db.execute("SELECT e.connector,e.id,e.payload_json,e.snapshot_id,e.observed_at FROM graph_edges e "
            "WHERE e.status='active' AND e.kind IN ('control','lineage') "
            "AND EXISTS(SELECT 1 FROM graph_nodes n WHERE n.id=e.source AND n.status='active') "
            "AND EXISTS(SELECT 1 FROM graph_nodes n WHERE n.id=e.target AND n.status='active') "
            "ORDER BY e.connector,e.id LIMIT ?",
            (MAX_SCAN + 1,)).fetchall()
        self.scan_truncated |= len(rows) > MAX_SCAN
        results, more = [], False
        words = query.casefold().split() if query is not None else None
        for connector, identifier, payload, snapshot_id, observed_at in rows[:MAX_SCAN]:
            edge = json.loads(payload)
            if members is not None and not ({edge['source'], edge['target']} & members):
                continue
            # Column derivations are not workflow connections.
            if self.node(edge['source'])['kind'] != 'operation' or self.node(edge['target'])['kind'] != 'operation':
                continue
            edge.update(connector=connector, snapshot_id=snapshot_id, observed_at=observed_at)
            public = _edge(edge)
            if words and not all(word in json.dumps(public, ensure_ascii=False).casefold() for word in words):
                continue
            if len(results) >= (MAX_MATCHES if query is not None else MAX_EDGES):
                more = True
                break
            if members is not None:
                public['crosses_selected_flow'] = not {edge['source'], edge['target']} <= members
            results.append(public)
        return results, more or len(rows) > MAX_SCAN

    def etl_search(self, query):
        if not query.strip() or len(query) > 4096:
            raise ValueError('query must contain text and be at most 4096 characters')
        matches, more = [], False
        for identifier in self.ids(('pipeline', 'operation')):
            node = self.node(identifier)
            if self.matches(node, query):
                if len(matches) == MAX_MATCHES:
                    more = True
                    break
                parents = self.adjacent(identifier, 'upstream', kinds=('contains',), limit=21)
                matches.append({'object': self.summary(node), 'parent_flows': [edge['source'] for edge in parents[:20]],
                                'parents_truncated': len(parents) > 20})
        connections, connections_truncated = self.connections(query=query)
        return {'query': query, 'matches': matches, 'connections': connections,
                'connections_truncated': connections_truncated, 'truncated': more or connections_truncated,
                'search_method': 'Case-insensitive keyword match in observed flow/operation metadata.'}

    def flow(self, process_group, max_depth=1, filter=''):
        if type(max_depth) is not int or not 1 <= max_depth <= 5:
            raise ValueError('max_depth must be an integer between 1 and 5')
        if len(filter) > 4096:
            raise ValueError('filter must be at most 4096 characters')
        root = self.resolve(process_group, ('pipeline',))
        graph = self.walk(root['id'], 'downstream', max_depth, kinds=('contains',))
        operations, subflows = [], []
        for summary in graph['nodes']:
            if summary['id'] == root['id']:
                continue
            node = self.node(summary['id'])
            if filter and not self.matches(node, filter):
                continue
            if node['kind'] == 'operation':
                operations.append({'object': summary, **self.execution(node)})
            elif node['kind'] == 'pipeline':
                subflows.append(summary)
        connections, connection_limit = self.connections({node['id'] for node in graph['nodes']})
        relationships, relationship_limit = {}, False
        for summary in graph['nodes']:
            if summary['kind'] != 'dataset':
                continue
            relations = self.adjacent(summary['id'], kinds=('join',), limit=MAX_EDGES + 1)
            relationship_limit |= len(relations) > MAX_EDGES
            for relation in relations[:MAX_EDGES]:
                identity = (relation['connector'], relation['id'])
                if len(relationships) >= MAX_EDGES and identity not in relationships:
                    relationship_limit = True
                    break
                relationships[identity] = _edge(relation)
        return {'flow': self.summary(root), 'operations': operations, 'subflows': subflows,
                'signal_observations': self.signals(root), 'execution': self.execution(root),
                'source_coverage': graph['source_coverage'],
                'connections': connections, 'connections_truncated': connection_limit,
                'relationships': list(relationships.values()), 'relationships_truncated': relationship_limit,
                'depth': max_depth, 'filter': filter, 'truncated': graph['truncated'] or connection_limit or relationship_limit}

    def etl_inspect_flow(self, process_group, max_depth=1, filter=''):
        return self.flow(process_group, max_depth, filter)

    def signals(self, node):
        if node['id'] in self._signal_cache:
            return [dict(record) for record in self._signal_cache[node['id']]]
        result = []
        for item in node['observations'][:20]:
            if item['status'] != 'active' or SIGNAL_KEY not in item['node']['properties']:
                continue
            signal = validate_signal(item['node']['properties'][SIGNAL_KEY])
            size = len(json.dumps(signal, ensure_ascii=False).encode())
            omitted = size > self.signal_remaining
            if not omitted:
                self.signal_remaining -= size
            result.append({'connector': item['connector'], 'snapshot_id': item['snapshot_id'],
                'observed_at': item['observed_at'], 'provenance': item['node']['provenance'],
                'signal': signal if not omitted else None,
                'signal_truncated': omitted,
                **({'available_fields': sorted(signal), 'signal_bytes': size}
                   if omitted else {})})
        self._signal_cache[node['id']] = result
        return [dict(record) for record in result]

    def execution(self, node):
        observations = []
        for item in node['observations'][:20]:
            if item['status'] != 'active':
                continue
            properties = item['node']['properties']
            run = properties.get('run_result', {})
            run = run if isinstance(run, dict) else {}
            status, state = run.get('status'), properties.get('runtime_state')
            signal = validate_signal(properties[SIGNAL_KEY]) if SIGNAL_KEY in properties else {}
            execution = signal.get('execution', {})
            state = execution.get('state', state)
            status = status if isinstance(status, str) and len(status) <= 128 else None
            state = state if isinstance(state, str) and len(state) <= 128 else None
            duration = run.get('execution_time')
            duration = duration if type(duration) in (int, float) else None
            observations.append({'snapshot_id': item['snapshot_id'], 'observed_at': item['observed_at'],
                                 'connector': item['connector'],
                                 'last_run_status': status, 'execution_time': duration,
                                 'reported_runtime_state': state,
                                 'metrics': execution.get('metrics', []),
                                 **({'history': execution['history']} if 'history' in execution else {}),
                                 'execution_observed_at': execution.get('observed_at'),
                                 'observation_origin': execution.get('origin', 'artifact'),
                                 'is_live': bool(execution and execution.get('origin') == 'live'
                                    and (item['connector'], item['snapshot_id']) in self.fresh_snapshots),
                                 'provenance': item['node']['provenance']})
        statuses = {item['last_run_status'] for item in observations if isinstance(item['last_run_status'], str)}
        states = {item['reported_runtime_state'] for item in observations if isinstance(item['reported_runtime_state'], str)}
        state_observations = [item for item in observations if item['reported_runtime_state'] is not None]
        return {'last_run_status': next(iter(statuses)) if len(statuses) == 1 else 'unknown' if not statuses else 'conflicting',
                'reported_runtime_state': next(iter(states)) if len(states) == 1 else 'unknown' if not states else 'conflicting',
                'is_live': bool(state_observations) and all(item['is_live'] for item in state_observations),
                'execution_observations': observations}

    @staticmethod
    def runtime_counts(node_execution, operations):
        """Prefer explicit recursive counts; never sum a parent and its children."""
        reported = []
        keys = {'running_count': 'running', 'stopped_count': 'stopped', 'disabled_count': 'disabled'}
        for observation in node_execution['execution_observations']:
            candidates = [item for item in observation['metrics']
                          if item['name'] in keys and item['scope'] == 'descendants'
                          and item.get('period_seconds') is None]
            if candidates:
                counts = {state: None for state in keys.values()}
                for metric in candidates:
                    value = metric['value']
                    if (metric['unit'] == 'count' and type(value) in (int, float)
                            and value >= 0 and float(value).is_integer()):
                        counts[keys[metric['name']]] = int(value)
                reported.append({'counts': counts, 'snapshot_id': observation['snapshot_id'],
                                 'connector': observation['connector'], 'is_live': observation['is_live']})
        if reported:
            values = {key: {item['counts'][key] for item in reported if item['counts'][key] is not None}
                      for key in keys.values()}
            conflict = any(len(offered) > 1 for offered in values.values())
            counts = {key: next(iter(offered)) if len(offered) == 1 else None for key, offered in values.items()}
            partial = any(value is None for value in counts.values())
            return {'counts': counts if not conflict else None,
                    'scope': 'reported_descendants',
                    'status': 'conflicting' if conflict else 'partial' if partial else 'recorded',
                    'observations': reported}
        return {'counts': dict(Counter(item['reported_runtime_state'] for item in operations)),
                'scope': 'enumerated_selected_operations', 'status': 'recorded', 'observations': []}

    def etl_flow_status(self):
        flows = []
        identifiers = self.ids(('pipeline',))
        for identifier in identifiers[:MAX_MATCHES]:
            inspected = self.flow(identifier, 5)
            counts = dict(Counter(operation['last_run_status'] for operation in inspected['operations']))
            execution = inspected['execution']
            runtime = self.runtime_counts(execution, inspected['operations'])
            parents = self.adjacent(identifier, 'upstream', kinds=('contains',), limit=21)
            flows.append({'flow': inspected['flow'], 'last_run_status_counts': counts,
                          'runtime_state_counts': runtime,
                          'execution': execution, 'signal_observations': inspected['signal_observations'],
                          'source_coverage': inspected['source_coverage'],
                          'is_root_flow': not parents, 'parent_flows': [edge['source'] for edge in parents[:20]],
                          'operations_in_scope': len(inspected['operations']), 'truncated': inspected['truncated']})
        return {'flows': flows, 'truncated': len(identifiers) > MAX_MATCHES,
                'is_live': bool(flows) and all(item['execution']['is_live'] for item in flows),
                'aggregation_scope': 'Each flow is reported separately; recursive parent/child counts must not be added together.',
                'status_scope': 'Explicit connector observations; no running/stopped status is inferred from graph membership.'}

    @staticmethod
    def _expressions(observation):
        properties = observation['node']['properties']
        return (validate_expressions(properties['expressions'])
                if SIGNAL_KEY in properties and 'expressions' in properties else
                [{'language': properties.get('language'), 'expression': properties.get('expression')}])

    @staticmethod
    def _sql_prefix(expression, maximum):
        """Fit JSON-encoded UTF-8, preserving complete Unicode code points."""
        size = lambda text: len(json.dumps(text, ensure_ascii=False).encode())
        if maximum < 2:
            return '', 0
        if size(expression) <= maximum:
            return expression, size(expression)
        low, high = 0, min(len(expression), maximum)
        while low < high:
            middle = (low + high + 1) // 2
            if size(expression[:middle]) <= maximum:
                low = middle
            else:
                high = middle - 1
        result = expression[:low]
        return result, size(result)

    @staticmethod
    def _sql_continuation(record, offset):
        return {'tool': 'etl_inspect_processor', 'arguments': {
            'processor_id': record['operation_id'], 'sql_selection': {
                'connector': record['connector'], 'snapshot_id': record['snapshot_id'],
                'expression_index': record['expression_index'], 'expected_sha256': record['sha256'],
                'offset': offset, 'limit': 131072}}}

    @classmethod
    def _sql_record(cls, operation, observation, index, entry, sql, *, offset=0):
        expression = entry['expression']
        checksum = hashlib.sha256(expression.encode()).hexdigest()
        next_offset = offset + len(sql)
        truncated = next_offset < len(expression)
        result = {'operation_id': operation['id'], 'name': operation['name'],
            'connector': observation['connector'], 'sql': sql,
            'sql_characters': len(expression), 'sql_truncated': truncated or offset > 0,
            'sha256': checksum, 'source_field': entry.get('name'), 'source_ref': entry.get('source_ref'),
            'expression_role': entry.get('role', 'unknown'), 'expression_index': index,
            'snapshot_id': observation['snapshot_id'], 'observed_at': observation['observed_at'],
            'provenance': observation['node']['provenance'], 'sql_offset': offset,
            'sql_returned_characters': len(sql), 'sql_next_offset': next_offset if truncated else None,
            'sql_offset_unit': 'unicode_codepoints', 'source_sql_executed': False}
        if entry.get('language') != 'sql':
            # Keep legacy SQL fields empty for non-SQL definitions. Code and its
            # language are explicit; the stable tool name never implies execution.
            result.update(code=sql, language=entry['language'], source_code_executed=False,
                code_characters=len(expression), code_truncated=truncated or offset > 0,
                code_offset=offset, code_returned_characters=len(sql),
                code_next_offset=next_offset if truncated else None,
                code_offset_unit='unicode_codepoints', sql='', sql_characters=0,
                sql_returned_characters=0, sql_next_offset=None)
        if truncated:
            result['sql_continuation'] = cls._sql_continuation(result, next_offset)
            if entry.get('language') != 'sql':
                result['code_continuation'] = result['sql_continuation']
        return result

    def fit_sql_payload(self, data, maximum):
        """Keep framing/evidence room using actual JSON bytes, not SQL lengths."""
        ceiling=min(900000,max(0,maximum*9//10-2048))
        serialized=lambda value: len(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode())
        current=serialized(data)
        if current <= ceiling:
            return
        records=data.get('expressions',[])
        for record in sorted(records,key=lambda item:serialized(item.get('code',item.get('sql',''))),reverse=True):
            field = 'code' if 'code' in record else 'sql'
            if not record.get(field):
                continue
            needed=max(0,serialized(record[field])-(current-ceiling)-2048)
            prefix,_=self._sql_prefix(record[field],needed)
            record[field]=prefix
            record['sql_truncated']=True
            record[field+'_returned_characters']=len(prefix)
            record[field+'_truncated']=True
            following=record['sql_offset']+len(prefix)
            record['sql_next_offset']=following
            record['sql_continuation']=self._sql_continuation(record,following)
            if field == 'code':
                record['code_next_offset']=following
                record['code_continuation']=record['sql_continuation']
            data['truncated']=True
            current=serialized(data)
            if current <= ceiling:
                if data.get('expression_page') and not prefix and record.get('code_characters',record['sql_characters'])>record['sql_offset']:
                    raise _Unavailable('sql_payload_budget_exceeded','The configured result budget cannot contain a SQL page.')
                return
        details={}
        if records:
            details['next_action']=self._sql_continuation(records[0],0)
        raise _Unavailable('graph_payload_budget_exceeded',
            'The operation metadata exceeds the configured storage frame; inspect one exact SQL expression.',**details)

    def sql(self, operation, *, detail=False):
        key = (operation['id'], detail)
        if key in self._sql_cache:
            return [dict(record) for record in self._sql_cache[key]]
        records = []
        self.scan_truncated |= len(operation['observations']) > 20
        for item in operation['observations'][:20]:
            if item['status'] != 'active':
                continue
            expressions = self._expressions(item)
            for index, entry in enumerate(expressions):
                expression = entry.get('expression')
                if not isinstance(expression, str) or not expression.strip() or entry.get('language') not in {'sql','dax','m','python'}:
                    continue
                if not self.sql_records_remaining:
                    self.sql_records_truncated = True
                    break
                if detail:
                    text, size = self._sql_prefix(expression, self.sql_detail_remaining)
                    self.sql_detail_remaining -= size
                else:
                    length = min(len(expression), MAX_SQL_CHARACTERS, self.sql_remaining)
                    self.sql_remaining -= length
                    text = expression[:length]
                self.sql_records_remaining -= 1
                records.append(self._sql_record(operation, item, index, entry, text))
        self._sql_cache[key] = records
        return [dict(record) for record in records]

    def _sql_inventory(self, operation):
        result = []
        for item in operation['observations'][:20]:
            if item['status'] != 'active':
                continue
            entries = self._expressions(item)
            indices = [index for index, entry in enumerate(entries)
                if entry.get('language') in {'sql','dax','m','python'} and isinstance(entry.get('expression'), str)
                and entry['expression'].strip()]
            result.append({'connector': item['connector'], 'snapshot_id': item['snapshot_id'],
                'observed_at': item['observed_at'],
                'sql_expression_indices': [index for index in indices if entries[index]['language']=='sql'],
                'code_expression_indices': indices,
                'expression_languages': {str(index): entries[index]['language'] for index in indices},
                'expression_count': len(indices), 'provenance': item['node']['provenance']})
        return {'observations': result, 'complete': len(operation['observations']) <= 20,
            'tool': 'etl_inspect_processor',
            'selection': 'Use sql_selection with connector, snapshot_id and expression_index; subsequent pages require the returned sha256.'}

    def _selected_sql(self, operation, selection):
        offset = selection.get('offset', 0)
        expected = selection.get('expected_sha256')
        if offset and expected is None:
            raise _Unavailable('sql_continuation_hash_required', 'SQL continuation requires its original SHA-256.')
        if expected is not None and (len(expected) != 64 or any(c not in '0123456789abcdef' for c in expected)):
            raise ValueError('expected_sha256 must be a lowercase SHA-256')
        matches = [item for item in operation['observations']
            if item['status'] == 'active' and item['connector'] == selection['connector']
            and item['snapshot_id'] == selection['snapshot_id']]
        if len(matches) != 1:
            raise _Unavailable('sql_observation_pinned_unavailable',
                'The selected SQL observation is unavailable; no replacement observation was used.')
        item = matches[0]
        entries = self._expressions(item)
        index = selection['expression_index']
        if index >= len(entries) or entries[index].get('language') not in {'sql','dax','m','python'}:
            raise _Unavailable('sql_expression_unavailable', 'The selected SQL expression is unavailable.')
        entry = entries[index]
        expression = entry.get('expression')
        if not isinstance(expression, str) or not expression.strip():
            raise _Unavailable('sql_expression_unavailable', 'The selected SQL expression is unavailable.')
        checksum = hashlib.sha256(expression.encode()).hexdigest()
        if expected is not None and checksum != expected:
            raise _Unavailable('sql_observation_pinned_unavailable',
                'The SQL fingerprint changed; no replacement content was returned.')
        if offset > len(expression):
            raise ValueError('SQL offset exceeds the expression length')
        page, _ = self._sql_prefix(expression[offset:offset+selection.get('limit', 131072)], MAX_SCOPED_SQL_BYTES)
        return self._sql_record(operation, item, index, entry, page, offset=offset)

    @staticmethod
    def _casefold_occurrences(expression, folded_pattern, maximum):
        """Map a few casefold matches back to exact source code-point ranges."""
        folded=expression.casefold()
        result=[]
        position=folded.find(folded_pattern)
        source_index=fold_cursor=0
        last_index=0
        while position >= 0 and len(result)<maximum:
            end=position+len(folded_pattern)
            # A fold expansion can contain two occurrences in one source
            # character. Reuse that character, never an index in folded text.
            start_index=last_index if position<fold_cursor else None
            while fold_cursor<end:
                following=fold_cursor+len(expression[source_index].casefold())
                if start_index is None and position<following:
                    start_index=source_index
                last_index=source_index
                source_index+=1
                fold_cursor=following
            match=(start_index,last_index+1)
            if not result or result[-1]!=match:
                result.append(match)
            position=folded.find(folded_pattern,end)
        return result

    def sql_match_contexts(self, operation, pattern):
        contexts=[]
        additional=False
        folded=pattern.casefold()
        for item in operation['observations'][:20]:
            if item['status']!='active':
                continue
            for index,entry in enumerate(self._expressions(item)):
                expression=entry.get('expression')
                if entry.get('language')!='sql' or not isinstance(expression,str):
                    continue
                positions=self._casefold_occurrences(expression,folded,4-len(contexts))
                for start,end in positions:
                    if len(contexts)==3:
                        additional=True
                        break
                    before=max(0,start-384)
                    following=min(len(expression),before+1024)
                    context=self._sql_record(operation,item,index,entry,expression[before:following],offset=before)
                    context.update(match_start=start,match_end=end,match_fully_in_excerpt=end<=following,
                        matching_semantics='casefold_non_overlapping',excerpt_start=before,excerpt_end=following)
                    context['inspect_match']=self._sql_continuation(context,before)
                    context['inspect_match']['arguments']['sql_selection']['limit']=4096
                    contexts.append(context)
                if additional:
                    break
            if additional:
                break
        coverage={'returned':len(contexts),'limit':3,'additional_occurrences':additional,
            'complete':not additional and len(operation['observations'])<=20,
            'scope':'Context excerpts in the reported operation observations; not an exact column derivation.'}
        return contexts,coverage

    def source_operations(self, writer):
        """Follow declared data transfers; a trigger alone never supplies construction SQL."""
        nodes = {writer['id']: writer}
        queue, connections, seen = deque([(writer['id'], 0)]), [], set()
        reasons = set()
        while queue:
            current, depth = queue.popleft()
            edges = self.adjacent(current, 'upstream', kinds=('lineage', 'control'))
            if len(edges) > MAX_EDGES:
                reasons.add('adjacency_limit')
            for edge in edges[:MAX_EDGES]:
                props = edge.get('properties', {})
                if not _data_transfer(edge):
                    continue
                upstream = self.node(edge['source'])
                if upstream['kind'] != 'operation':
                    continue
                identity = (edge.get('connector'), edge['id'])
                if identity in seen:
                    continue
                if depth >= 25:
                    reasons.add('depth_limit')
                    continue
                if len(connections) >= MAX_EDGES:
                    reasons.add('edge_limit')
                    continue
                if upstream['id'] not in nodes:
                    if len(nodes) >= MAX_NODES:
                        reasons.add('node_limit')
                        continue
                    nodes[upstream['id']] = upstream
                    queue.append((upstream['id'], depth + 1))
                seen.add(identity)
                connections.append(edge)
        return {'writer': writer['id'], 'operations': [self.summary(node) for node in nodes.values()],
                'connections': [_edge(edge) for edge in connections], 'truncated': bool(reasons),
                'source_coverage': self.source_coverage(self.summary(node) for node in nodes.values()),
                'truncation_reasons': sorted(reasons)}

    def writer_ids(self, resource):
        edges = self.adjacent(resource, 'upstream', kinds=('writes',))
        return sorted({edge['source'] for edge in edges[:MAX_EDGES]}), len(edges) > MAX_EDGES

    def upstream_inputs(self, flows):
        """Describe immediate dataset boundaries without traversing or reading their SQL."""
        operations=list(dict.fromkeys(operation['id'] for flow in flows for operation in flow['operations']))
        reasons={'operation_limit'} if len(operations)>MAX_NODES else set()
        inputs, scanned, stopped={},0,False
        for identifier in operations[:MAX_NODES]:
            edges=self.adjacent(identifier,'upstream',kinds=('reads',))
            if len(edges)>MAX_EDGES:reasons.add('adjacency_limit')
            for edge in edges[:MAX_EDGES]:
                if scanned>=MAX_EDGES:
                    reasons.add('edge_limit');stopped=True;break
                scanned+=1
                dataset=self.node(edge['source'])
                if dataset['kind']!='dataset':continue
                if dataset['id'] not in inputs:
                    if len(inputs)>=MAX_MATCHES:
                        reasons.add('dataset_limit');continue
                    inputs[dataset['id']]={'dataset':self.summary(dataset),'reader_operation_ids':[],
                        'connections':[],'next_tools':[
                            {'tool':'etl_get_sql','arguments':{'table':dataset['id']}},
                            {'tool':'etl_lineage','arguments':{'table':dataset['id']}}]}
                record=inputs[dataset['id']]
                if identifier not in record['reader_operation_ids']:record['reader_operation_ids'].append(identifier)
                record['connections'].append({key:edge[key] for key in ('connector','id','source','target','kind')}
                    | self.observation(edge))
            if stopped:break
        return {'datasets':[inputs[key] for key in sorted(inputs)],
            'scope':'Immediate dataset reads of the reported writer-flow operations; dataset boundaries are not traversed.',
            'truncated':bool(reasons),'truncation_reasons':sorted(reasons)}

    def etl_get_sql(self, table, column=''):
        target = self.resolve(table, ('dataset',))
        identifiers, truncated = self.writer_ids(target['id'])
        records, unavailable, flows = [], [], []
        for identifier in identifiers[:MAX_MATCHES]:
            operation = self.node(identifier)
            flow = self.source_operations(operation)
            flows.append(flow)
            writer_records = []
            for source in flow['operations']:
                for record in self.sql(self.node(source['id'])):
                    record.update(writer_operation_id=operation['id'])
                    writer_records.append(record)
            if not any(record.get('sql') for record in writer_records):
                unavailable.append(identifier)
            for record in writer_records:
                # A text occurrence narrows discovery; it does not prove a projection.
                record['column_text_match'] = (True if column.casefold() in record.get('code',record['sql']).casefold()
                                               else None if record['sql_truncated'] else False) if column else None
                records.append(record)
        upstream=self.upstream_inputs(flows)
        return {'table': _node(target, summary=False), 'column': column or None, 'expressions': records,
                'operations_without_sql': unavailable,
                'scope_sql':{'scope':'writer_flow_only',
                    'sql_presence':'recorded' if any(record.get('sql') for record in records) else 'not_recorded_in_scope',
                    'upstream_datasets_scanned':False,
                    'absence_meaning':'No SQL recorded in this writer-flow scope does not establish absence upstream.'},
                'upstream_inputs':upstream,
                'scope_code':{'languages':sorted({record.get('language','sql') for record in records}),
                              'source_code_executed':False,'scope':'writer_flow_only'},
                'writer_flows': flows, 'sql_records_truncated': self.sql_records_truncated,
                'truncated': truncated or len(identifiers) > MAX_MATCHES or any(r['sql_truncated'] for r in records)
                or self.sql_records_truncated or any(flow['truncated'] for flow in flows) or upstream['truncated'],
                'column_mapping_status': 'not_inferred_from_sql_text',
                'limitations': ['Source code is supplied by observations; SQL, DAX and other languages are never executed by this tool.',
                                'A column text match is not an exact column mapping; wildcard projections may omit its name.']}

    def etl_inspect_processor(self, processor_id, sql_selection=None):
        operation = self.resolve(processor_id, ('operation',))
        if sql_selection is not None:
            expression = self._selected_sql(operation, sql_selection)
            return {'operation': _node(operation), 'expressions': [expression],
                'truncated': expression['sql_truncated'], 'expression_page': True,
                'observation_scope': {'mode': 'pinned_stored_observation', 'source_refreshed': False},
                'configuration_scope': 'One exact stored SQL observation; source connection configuration is excluded.'}
        edges = self.adjacent(operation['id'], kinds=('reads', 'writes', 'lineage', 'control'))
        parents = self.adjacent(operation['id'], 'upstream', kinds=('contains',), limit=21)
        expressions = self.sql(operation, detail=True)
        return {'operation': _node(operation, summary=False), **self.execution(operation),
                'signal_observations': self.signals(operation),
                'expressions': expressions,
                'expression_inventory': self._sql_inventory(operation),
                'dependencies': [_edge(edge) for edge in edges[:MAX_EDGES]],
                'parent_flows': [edge['source'] for edge in parents[:20]],
                'truncated': len(edges) > MAX_EDGES or len(parents) > 20
                or any(item['sql_truncated'] for item in expressions) or self.sql_records_truncated,
                'configuration_scope': 'Observed transformation properties; source connection configuration is excluded.'}

    def etl_search_sql(self, pattern, table=''):
        if not pattern.strip() or len(pattern) > 4096:
            raise ValueError('pattern must contain text and be at most 4096 characters')
        relevant = None
        relevant_truncated = False
        if table:
            resource = self.resolve(table, ('dataset',))['id']
            edges = self.adjacent(resource)
            relevant = {edge['source'] if edge['target'] == resource else edge['target'] for edge in edges[:MAX_EDGES]}
            self.scan_truncated |= len(edges) > MAX_EDGES
            writers, writer_limit = self.writer_ids(resource)
            relevant_truncated |= writer_limit
            for writer in writers[:MAX_MATCHES]:
                flow = self.source_operations(self.node(writer))
                relevant.update(operation['id'] for operation in flow['operations'])
                relevant_truncated |= flow['truncated']
        matches, more = [], False
        for identifier in self.ids(('operation',)):
            if relevant is not None and identifier not in relevant:
                continue
            operation = self.node(identifier)
            contexts,coverage=self.sql_match_contexts(operation,pattern)
            if contexts:
                if len(matches) == MAX_MATCHES:
                    more = True
                else:
                    matches.append({'operation': _node(operation), 'expressions': self.sql(operation),
                        'match_context':contexts,'match_context_coverage':coverage})
            if more:
                break
        truncated = (more or relevant_truncated or self.sql_records_truncated
                     or any(item['sql_truncated'] for match in matches for item in match['expressions'])
                     or any(not match['match_context_coverage']['complete'] for match in matches))
        return {'pattern': pattern, 'table_filter': table or None, 'matches': matches, 'truncated': truncated,
                'search_scope': 'Only SQL text explicitly included in observations is searchable.'}

    def etl_trace_column(self, table, column):
        target = self.resolve(table, ('dataset',))
        if not column.strip() or len(column) > 4096:
            raise ValueError('column must contain a name of at most 4096 characters')
        children = self.adjacent(target['id'], 'downstream', kinds=('contains',))
        candidates = [self.node(edge['target']) for edge in children[:MAX_EDGES]]
        columns = {item['id']: item for item in candidates
                   if item['kind'] == 'column' and item['name'].casefold() == column.casefold()}
        if len(columns) > 1:
            raise _Unavailable('ambiguous_column', 'Several column identities match; the observation is ambiguous.',
                               candidates=[_node(item) for item in list(columns.values())[:MAX_MATCHES]])
        lineage = None
        if columns:
            identifier = next(iter(columns))
            lineage = self.walk(identifier, 'upstream', 25, kinds=('lineage',), column_only=True)
        column_observations = []
        for item in target['observations'][:20]:
            declared = item['node']['properties'].get('columns', [])
            if item['status'] == 'active' and any(candidate['name'].casefold() == column.casefold()
                                                for candidate in declared):
                column_observations.append({'snapshot_id': item['snapshot_id'], 'observed_at': item['observed_at'],
                                            'provenance': item['node']['provenance']})
        observed = bool(columns or column_observations)
        dependencies = self.walk(target['id'], 'upstream', 10, depth_unit='dataset_hops')
        transformations = self.etl_get_sql(target['id'], column)
        methods = sorted({edge.get('provenance', {}).get('method', 'unknown')
                          for edge in (lineage or {}).get('edges', [])})
        return {'table': _node(target), 'column': column, 'column_observed': observed,
                'column_observations': column_observations,
                'column_lineage_status': 'recorded' if lineage and lineage['edges'] else 'unavailable',
                'column_lineage_methods': methods,
                'column_derivation_scope': ('unavailable' if not methods else 'inferred' if methods == ['inferred']
                                            else 'mixed' if 'inferred' in methods else 'recorded'),
                'column_lineage': lineage, 'table_dependencies': dependencies,
                'transformations': transformations['expressions'],
                'truncated': len(children) > MAX_EDGES or bool(lineage and lineage['truncated'])
                or dependencies['truncated'] or transformations['truncated'],
                'limitations': ['Table dependencies and SQL occurrences do not establish exact column derivation.',
                                'Only explicit column-to-column lineage edges are reported as column lineage.']}

    def etl_trace_data(self, table, column='', mode='summary'):
        if mode not in ('summary', 'detail'):
            raise ValueError('mode must be summary or detail')
        report = self.etl_lineage(table, 10)
        report['mode'] = mode
        if column:
            report['column_trace'] = self.etl_trace_column(table, column)
            report['truncated'] |= report['column_trace']['truncated']
        if mode == 'detail':
            operations = {node['id'] for direction in ('upstream', 'downstream')
                          for node in report[direction]['nodes'] if node['kind'] == 'operation'}
            report['transformations'] = [record for identifier in sorted(operations)[:MAX_MATCHES]
                                         for record in self.sql(self.node(identifier))]
            report['operations'] = [{'object': self.summary(self.node(identifier)),
                                     'signal_observations': self.signals(self.node(identifier)),
                                     **self.execution(self.node(identifier))}
                                    for identifier in sorted(operations)[:MAX_MATCHES]]
            report['truncated'] |= len(operations) > MAX_MATCHES or any(
                item['sql_truncated'] for item in report['transformations']) or self.sql_records_truncated
        return report

    def etl_snapshot_info(self):
        rows = self.db.execute('SELECT snapshot_id,observed_at,applied_at,complete,digest FROM graph_snapshots '
                               'ORDER BY observed_at DESC,snapshot_id LIMIT ?', (MAX_MATCHES + 1,)).fetchall()
        snapshots = [dict(zip(('snapshot_id', 'observed_at', 'applied_at', 'complete', 'sha256'), row))
                     for row in rows[:MAX_MATCHES]]
        for item in snapshots:
            item['complete'] = bool(item['complete'])
        counts = {kind: count for kind, count in self.db.execute(
            "SELECT kind,COUNT(DISTINCT id) FROM graph_nodes WHERE status='active' GROUP BY kind")}
        latest = snapshots[0]['observed_at'] if snapshots else None
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(latest)).total_seconds() if latest else None
        return {'snapshots': snapshots, 'truncated': len(rows) > MAX_MATCHES, 'active_objects': counts,
                'latest_observed_at': latest, 'age_seconds': age, 'timestamp_in_future': age is not None and age < 0,
                'ttl_seconds': None, 'freshness_policy': 'No implicit TTL or live freshness guarantee.',
                'status': 'observed' if snapshots else 'empty'}
