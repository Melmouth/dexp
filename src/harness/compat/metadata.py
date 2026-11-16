"""Historical metadata tools over observed, provider-neutral catalog schemas.

Reads use a single SQLite snapshot. No source connection, discovery or profiling
is performed: missing measurements and ambiguous database identities stay explicit.
"""
from __future__ import annotations

from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import sqlite3
from harness.persistence import connect

from harness.core import Failure, Result
from harness.core.registry import ValidationError, validate
from .contracts import input_schema


TOOLS = frozenset({'describe_schema', 'find_columns'})
MAX_DATASETS = 200
MAX_COLUMNS = 1000
MAX_MATCHES = 100
MAX_SCAN = 10000
MAX_COLUMN_SCAN = 50000
MAX_SOURCES = 200
MAX_COMMENT = 2048
MAX_OUTPUT_BYTES = 512 * 1024
MAX_DETAILED_TABLES = 8
MAX_DETAILED_COLUMNS = 120
MAX_TABLE_OUTPUT_BYTES = 48000


class _Unavailable(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


@lru_cache(maxsize=1)
def _contracts():
    return {item['name']: input_schema(item, canonical=True) for item in json.loads(
        Path(__file__).with_name('tool-manifest.json').read_text()) if item['name'] in TOOLS}


def _text(value, *, empty=False, maximum=4096):
    if not isinstance(value, str) or (not empty and not value.strip()) or '\x00' in value or len(value) > maximum:
        raise ValueError('Expected a bounded string without NUL characters')
    return value


def _like_tokens(pattern):
    """PostgreSQL LIKE contract: case-sensitive, % / _, backslash escape."""
    _text(pattern, empty=True, maximum=1024)
    tokens, escaped = [], False
    for character in pattern:
        if escaped:
            tokens.append(('literal', character))
            escaped = False
        elif character == '\\':
            escaped = True
        elif character in ('%', '_'):
            if character != '%' or not tokens or tokens[-1][0] != '%':
                tokens.append((character, character))
        else:
            tokens.append(('literal', character))
    if escaped:
        raise ValueError('LIKE pattern must not end with an unpaired escape character')
    return tokens


def _like(value, tokens):
    # Greedy wildcard matching avoids compiling untrusted patterns into regexes.
    position = token = 0
    star = retry = None
    while position < len(value):
        if token < len(tokens) and (tokens[token][0] == '_' or tokens[token] == ('literal', value[position])):
            position, token = position + 1, token + 1
        elif token < len(tokens) and tokens[token][0] == '%':
            star, retry, token = token, position, token + 1
        elif star is not None:
            retry += 1
            position, token = retry, star + 1
        else:
            return False
    return all(kind == '%' for kind, _ in tokens[token:])


def _comments(value):
    fields = ('comment', 'description', 'column_comment', 'table_comment', 'comment_fr', 'comment_en')
    result = {key: value[key][:MAX_COMMENT] for key in fields if isinstance(value.get(key), str)}
    return result, any(len(value[key]) > MAX_COMMENT for key in result)


class CanonicalMetadata:
    def __init__(self, data_service):
        self.service = data_service

    @staticmethod
    def handles(name):
        return isinstance(name, str) and name.removeprefix('legacy.') in TOOLS

    def call(self, name, arguments):
        if not self.handles(name):
            return Result(ok=False, error=Failure('unknown_tool', 'Unknown canonical metadata tool'))
        name = name.removeprefix('legacy.')
        try:
            validate(arguments, _contracts()[name])
            with closing(connect(self.service.path.as_uri() + '?mode=ro', uri=True, timeout=10)) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute('BEGIN')
                from harness.knowledge.context import apply_context
                apply_context(connection)
                data = getattr(_View(self.service, connection), name)(**arguments)
            data.update(format='canonical_metadata', tool=name, schema_version=1,
                        provenance_scope='Stored metadata observations; runtime evidence identifies this read.',
                        scope={'database_resolution': 'unambiguous',
                               'db_semantics': 'Logical catalog query alias; not a physical database or connection count.'},
                        limitations=[
                            'The catalog describes recorded observations, not current source availability.',
                            'Unknown or conflicting schemas and row counts are not inferred.',
                        ])
            if (data.get('detail_mode') == 'table_detail'
                    and len(json.dumps(data, ensure_ascii=False).encode()) > MAX_TABLE_OUTPUT_BYTES):
                raise _Unavailable('metadata_output_too_large',
                                   'The requested metadata page exceeds its output budget; reduce column_limit.',
                                   maximum_bytes=MAX_TABLE_OUTPUT_BYTES)
            return Result(data=data)
        except _Unavailable as exc:
            return Result(ok=False, error=Failure(exc.code, str(exc), details=exc.details))
        except (ValidationError, ValueError, TypeError) as exc:
            return Result(ok=False, error=Failure('invalid_arguments', str(exc)))


class _View:
    def __init__(self, service, connection):
        self.service, self.db = service, connection

    def scope(self, requested, schema=None):
        _text(requested)
        if schema is not None:
            _text(schema)
        observed = self.db.execute("SELECT DISTINCT source FROM resources WHERE kind='dataset' "
                                   'ORDER BY source LIMIT ?', (MAX_SOURCES + 1,)).fetchall()
        if len(observed) > MAX_SOURCES:
            raise _Unavailable('catalog_scope_exceeded', 'Too many source aliases to resolve the database safely.',
                               limit=MAX_SOURCES)
        if not observed:
            initialized = self.db.execute('SELECT 1 FROM graph_snapshots LIMIT 1').fetchone() is not None
            raise _Unavailable('catalog_empty' if initialized else 'catalog_uninitialized',
                               'No dataset observations are available; this does not establish source emptiness.')
        aliases = {row[0] for row in observed}
        from harness.knowledge import peek_context
        actor = peek_context()
        if actor is not None:
            aliases &= actor.sources
            if not aliases:
                raise _Unavailable('database_not_found', 'No authorized catalog source matches this request.')
        # A source alias may expose only one schema of a database. Group explicit
        # identities without opening a connection or returning their configuration.
        groups, identity = {}, {}
        for alias in aliases:
            source = self.service.sources.get(alias)
            identity[alias] = ('source', alias) if source is None else (source.driver, source.location)
            groups.setdefault(identity[alias], set()).add(alias)
        if requested in aliases:
            selected = groups[identity[requested]]
        elif requested in self.service.sources:
            source = self.service.sources[requested]
            key = (source.driver, source.location)
            if key not in groups:
                raise _Unavailable('database_uninitialized', 'The configured database has no dataset observations.',
                                   requested=requested)
            selected = groups[key]
        elif requested == 'dwh':  # Compatibility default, never a domain inference.
            relevant = aliases
            if schema is not None:
                relevant = {row[0] for row in self.db.execute(
                    "SELECT DISTINCT source FROM resources WHERE kind='dataset' AND namespace=?", (schema,))} & aliases
                if not relevant:
                    self.missing_schema(schema, aliases)
            possible = {identity[alias] for alias in relevant}
            if len(possible) != 1:
                raise _Unavailable('ambiguous_database', 'Several observed databases match; specify a source alias in db.',
                                   candidates=[{'aliases': sorted(groups[key])} for key in sorted(possible)])
            selected = groups[next(iter(possible))]
        else:
            raise _Unavailable('database_not_found', 'The requested database alias is not present in the observed catalog.',
                               requested=requested, candidates=sorted(aliases))
        return sorted(selected)

    def missing_schema(self, schema, aliases):
        marks = ','.join('?' for _ in aliases)
        rows = self.db.execute(f"SELECT DISTINCT namespace FROM resources WHERE kind='dataset' "
                               f'AND source IN ({marks}) ORDER BY namespace LIMIT ?',
                               [*aliases, MAX_MATCHES + 1]).fetchall()
        raise _Unavailable('schema_not_found', 'No active datasets in the requested schema are present in the observed catalog.',
                           requested=schema, available_schemas=[row[0] for row in rows[:MAX_MATCHES]],
                           truncated=len(rows) > MAX_MATCHES)

    @staticmethod
    def predicates(aliases, schema=None):
        clause = "kind='dataset' AND status='active' AND source IN (" + ','.join('?' for _ in aliases) + ')'
        parameters = list(aliases)
        if schema is not None:
            clause += ' AND namespace=?'
            parameters.append(schema)
        return clause, parameters

    def record(self, row, *, columns_limit=0):
        metadata = json.loads(row['metadata_json'])
        properties = metadata.get('properties', {})
        info, columns = self.schema(row)
        comments, comments_truncated = _comments(properties)
        observations = metadata.get('observations', [])
        public_observations = [
            {'snapshot_id': item['snapshot_id'], 'observed_at': item['observed_at'], 'status': item['status'],
             'includes_columns': 'columns' in item['node']['properties'],
             'provenance': item['node']['provenance']}
            for item in observations[:20]]
        conflicts = sorted(metadata.get('conflicts', {}))
        relation_type = properties.get('relation_type')
        if relation_type not in ('table', 'view', 'materialized_view', 'partitioned_table', 'foreign_table'):
            relation_type = 'unknown'
        materialization = properties.get('materialized')
        if not isinstance(materialization, str):
            materialization = None
        else:
            materialization = materialization[:128]
        result = {'resource': row['id'], 'db': row['source'], 'schema': row['namespace'],
                  'table': row['name'], 'relation_type': relation_type or 'unknown',
                  'declared_materialization': materialization, 'status': row['status'], **info,
                  'observed_at': row['observed_at'], 'comments': comments,
                  'comments_truncated': comments_truncated, 'observations': public_observations,
                  'observations_truncated': len(observations) > len(public_observations),
                  'conflicting_fields': [name[:256] for name in conflicts[:32]],
                  'conflicting_fields_truncated': len(conflicts) > 32 or any(len(name) > 256 for name in conflicts[:32]),
                  'column_count': len(columns) if info['schema_status'] not in ('unknown', 'conflicting', 'unsupported') else None,
                  'estimated_rows': None, 'estimated_rows_status': 'unavailable'}
        # A declared/observed estimate is metadata, not a fresh COUNT(*) result.
        estimate = properties.get('estimated_rows')
        if type(estimate) in (int, float) and estimate >= 0:
            result.update(estimated_rows=estimate, estimated_rows_status='recorded')
        if info['schema_status'] == 'historical':
            provenance = metadata.get('historical_schema', {}).get('provenance')
            result['historical_schema_provenance'] = provenance[:4096] if isinstance(provenance, str) else None
        result['columns'] = [self.column(column, position) for position, column in enumerate(columns[:columns_limit], 1)]
        result['columns_truncated'] = len(columns) > columns_limit
        return result

    def schema(self, row):
        info = self.service._schema_info(row)
        columns = json.loads(row['columns_json']) if info['schema_status'] != 'conflicting' else []
        if not isinstance(columns, list) or any(not isinstance(column, dict)
                or not isinstance(column.get('name'), str) or not column['name']
                or len(column['name']) > 4096 for column in columns):
            return {**info, 'schema_status': 'unsupported',
                    'schema_issue': 'Recorded columns do not have a supported named-column structure.'}, []
        return info, columns

    @staticmethod
    def column(column, position):
        comments, truncated = _comments(column)
        datatype = column.get('type', column.get('data_type'))
        ordinal = column.get('ordinal_position')
        return {'name': column['name'], 'data_type': datatype[:4096] if isinstance(datatype, str) else None,
                'nullable': column.get('nullable') if type(column.get('nullable')) is bool else None,
                'primary_key': column.get('primary_key') if type(column.get('primary_key')) is bool else None,
                'ordinal_position': ordinal if type(ordinal) is int and ordinal > 0 else position,
                'comments': comments, 'comments_truncated': truncated}

    def describe_schema(self, schema, db='dwh', table='', column_offset=0, column_limit=100):
        aliases = self.scope(db, schema)
        clause, parameters = self.predicates(aliases, schema)
        if table:
            _text(table)
            return self.table_details(schema, db, table, aliases, column_offset, column_limit)
        if column_offset or column_limit != 100:
            raise ValueError('Column pagination requires an exact table name')
        count = self.db.execute(f'SELECT COUNT(*) FROM resources WHERE {clause}', parameters).fetchone()[0]
        if not count:
            self.missing_schema(schema, aliases)
        rows = self.db.execute(f'SELECT * FROM resources WHERE {clause} ORDER BY name,source,id LIMIT ?',
                               [*parameters, MAX_DATASETS]).fetchall()
        overview = (count > MAX_DETAILED_TABLES or
                    sum(len(self.schema(row)[1]) for row in rows) > MAX_DETAILED_COLUMNS)
        remaining, tables, size = MAX_COLUMNS, [], 0
        for row in rows:
            record = self.record(row, columns_limit=0 if overview else remaining)
            if overview:
                record = {key: record[key] for key in (
                    'resource', 'db', 'schema', 'table', 'relation_type', 'status',
                    'schema_status', 'columns_observed_at', 'column_count', 'comments',
                    'conflicting_fields', 'conflicting_fields_truncated')}
                # A schema overview lists every returned dataset, rather than
                # spending the whole context budget on the first few tables.
                record['details_omitted'] = ['columns', 'observations']
            # Bound the serialized result as well as the item counts. Preserve
            # a table summary when its detailed schema alone exceeds the budget.
            record_size = len(json.dumps(record, ensure_ascii=False).encode())
            if record_size > MAX_OUTPUT_BYTES:
                record['columns'], record['columns_truncated'] = [], True
                record['observations'], record['observations_truncated'] = [], True
                record_size = len(json.dumps(record, ensure_ascii=False).encode())
            if size + record_size > MAX_OUTPUT_BYTES:
                break
            size += record_size
            remaining -= len(record.get('columns', []))
            tables.append(record)
        result = {'schema': schema, 'tables': tables,
                'dataset_count': count, 'returned_datasets': len(tables),
                'returned_columns': MAX_COLUMNS - remaining,
                'detail_mode': 'schema_overview' if overview else 'detailed',
                'truncated': count > len(tables) or any(table.get('columns_truncated', False) for table in tables),
                'bounds': {'datasets': MAX_DATASETS, 'columns': MAX_COLUMNS, 'detail_bytes': MAX_OUTPUT_BYTES},
                'count_scope': 'Active observed datasets, including tables and views.'}
        if overview:
            result['detail_lookup'] = {'tool': 'describe_schema', 'schema': schema,
                'db': 'Use the exact db alias from the selected table.',
                'table': 'Use the exact table name from tables; follow next_column_offset when present.'}
        return result

    def table_details(self, schema, requested_db, table, aliases, offset, limit):
        clause, parameters = self.predicates(aliases, schema)
        rows = self.db.execute(f'SELECT * FROM resources WHERE {clause} AND name=? ORDER BY source,id',
                               [*parameters, table]).fetchall()
        # An explicit alias can disambiguate duplicate catalog representations.
        exact = [row for row in rows if row['source'] == requested_db]
        if exact:
            rows = exact
        if not rows:
            raise _Unavailable('table_not_found', 'The exact table is absent from the recorded schema.',
                               schema=schema, table=table)
        if len(rows) != 1:
            raise _Unavailable('ambiguous_table', 'Several observed tables match; specify their exact db alias.',
                               candidates=[{'db': row['source'], 'resource': row['id']} for row in rows[:MAX_MATCHES]])
        row = rows[0]
        record = self.record(row)
        def record_bytes():
            return len(json.dumps(record, ensure_ascii=False).encode())
        while record['observations'] and record_bytes() > 12000:
            record['observations'].pop()
            record['observations_truncated'] = True
        if record_bytes() > 12000 and record['comments']:
            record['comments'] = {}
            record['comments_truncated'] = True
        if record_bytes() > 12000 and record['conflicting_fields']:
            record['conflicting_fields'] = []
            record['conflicting_fields_truncated'] = True
        if record_bytes() > 12000:
            raise _Unavailable('metadata_output_too_large',
                               'The object identity and metadata exceed the targeted inspection budget.',
                               maximum_bytes=MAX_TABLE_OUTPUT_BYTES)
        info, columns = self.schema(row)
        unavailable = info['schema_status'] in ('unknown', 'conflicting', 'unsupported')
        # A bounded page makes every supported column reachable without forcing
        # a measurement or duplicating the generic investigator in the MCP.
        budget = 24000
        size, selected = len(json.dumps(record, ensure_ascii=False).encode()), []
        for position in range(offset, min(len(columns), offset + limit)):
            column = self.column(columns[position], position + 1)
            encoded_size = len(json.dumps(column, ensure_ascii=False).encode())
            if selected and size + encoded_size > budget:
                break
            selected.append(column)
            size += encoded_size
        next_offset = offset + len(selected) if offset + len(selected) < len(columns) else None
        record.update(columns=selected, columns_truncated=next_offset is not None)
        observed = self.service._edges_for(row['id'], 'both', ('join',), self.db, limit=51)
        joins, join_bytes = [], 0
        for edge in observed[:50]:
            item = {key: edge[key] for key in ('id', 'source', 'target', 'kind', 'provenance',
                                              'observed_at', 'snapshot_id') if key in edge}
            properties = edge.get('properties', {})
            item['properties'] = {key: properties[key] for key in (
                'constraint', 'type', 'validated', 'column_pairs', 'columns', 'source_column',
                'target_column', 'cardinality', 'confidence', 'healthy') if key in properties}
            if edge.get('dependency'):
                item['knowledge_dependencies'] = [edge['dependency']]
            entry_bytes = len(json.dumps(item, ensure_ascii=False).encode())
            if join_bytes + entry_bytes > 12000:
                break
            joins.append(item)
            join_bytes += entry_bytes
        return {'schema': schema, 'tables': [record], 'dataset_count': 1, 'returned_datasets': 1,
                'returned_columns': len(selected), 'detail_mode': 'table_detail',
                'truncated': next_offset is not None, 'column_offset': offset,
                'next_column_offset': next_offset, 'column_count': None if unavailable else len(columns),
                'bounds': {'columns': limit, 'target_bytes': budget, 'maximum_bytes': MAX_TABLE_OUTPUT_BYTES},
                'observed_joins': joins, 'joins_truncated': len(observed) > len(joins),
                'join_scope': 'Recorded declarations or knowledge; no new cardinality or orphan measurement.',
                'knowledge_lookup': {'tool': 'doc_lookup', 'db': row['source'],
                                     'schema_name': schema, 'table_name': table},
                'relations_lookup': {'tool': 'km_lookup', 'source_schema': schema,
                                     'source_table': table},
                'count_scope': 'Recorded schema columns only; no SQL query or live measurement.'}

    def find_columns(self, pattern, db='dwh'):
        tokens = _like_tokens(pattern)
        aliases = self.scope(db)
        clause, parameters = self.predicates(aliases)
        clause += " AND namespace NOT IN ('pg_catalog','information_schema')"
        rows = self.db.execute(f'SELECT * FROM resources WHERE {clause} ORDER BY namespace,name,source,id LIMIT ?',
                               [*parameters, MAX_SCAN + 1])
        matches, unavailable, inspected, truncated, size, unavailable_count = [], [], 0, False, 0, 0
        for dataset_index, row in enumerate(rows):
            if dataset_index >= MAX_SCAN:
                truncated = True
                break
            info, columns = self.schema(row)
            if info['schema_status'] in ('unknown', 'conflicting', 'unsupported'):
                unavailable_count += 1
                if len(unavailable) < MAX_MATCHES:
                    unavailable.append({'resource': row['id'], **info})
                continue
            for position, column in sorted(enumerate(columns, 1), key=lambda item: item[1]['name']):
                if inspected >= MAX_COLUMN_SCAN:
                    truncated = True
                    break
                inspected += 1
                if not _like(column['name'], tokens):
                    continue
                if len(matches) >= MAX_MATCHES:
                    truncated = True
                    break
                record = self.record(row)
                record.pop('columns')
                record.pop('columns_truncated')
                match = {'table_schema': row['namespace'], 'table_name': row['name'],
                         'column_name': column['name'], **self.column(column, position), 'dataset': record}
                match_size = len(json.dumps(match, ensure_ascii=False).encode())
                if size + match_size > MAX_OUTPUT_BYTES:
                    truncated = True
                    break
                size += match_size
                matches.append(match)
            if truncated:
                break
        return {'pattern': pattern, 'matches': matches,
                'returned_columns': len(matches), 'inspected_columns': inspected,
                'truncated': truncated, 'bounds': {'matches': MAX_MATCHES, 'datasets_scanned': MAX_SCAN,
                                                 'columns_scanned': MAX_COLUMN_SCAN,
                                                 'detail_bytes': MAX_OUTPUT_BYTES},
                'unavailable_schemas': unavailable,
                'unavailable_schema_count_in_scan': unavailable_count,
                'unavailable_schemas_truncated': unavailable_count > len(unavailable),
                'matching': {'operator': 'LIKE', 'case_sensitive': True, 'escape': '\\'},
                'count_scope': 'Returned matches, not a total count when truncated.'}
