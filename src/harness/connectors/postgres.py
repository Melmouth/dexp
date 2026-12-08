"""PostgreSQL catalog observations through the Source read-only connection."""
from __future__ import annotations

from collections import defaultdict

from harness.graph.models import MAX_EDGES, MAX_NODES, MAX_SNAPSHOT_BYTES
from harness.graph.signals import validate_public_text


MAX_VIEW_SQL_CHARACTERS = 1_000_000
VIEW_DEFINITION_KEY = '_view_definition'


SCHEMAS_SQL = """
SELECT n.nspname FROM pg_catalog.pg_namespace AS n
WHERE n.nspname <> 'information_schema'
  AND left(n.nspname, 3) <> 'pg_'
  AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
ORDER BY n.nspname
"""


RELATIONS_SQL = """
SELECT c.relname, c.relkind, a.attname,
       pg_catalog.format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
       COALESCE(a.attnum = ANY(pk.conkey), false), array_position(pk.conkey, a.attnum),
       pg_catalog.obj_description(c.oid, 'pg_class'), pg_catalog.col_description(c.oid, a.attnum)
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
LEFT JOIN pg_catalog.pg_attribute AS a
  ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_catalog.pg_constraint AS pk ON pk.conrelid = c.oid AND pk.contype = 'p'
WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
  AND pg_catalog.has_table_privilege(c.oid, 'SELECT')
ORDER BY c.relname, a.attnum
"""

FOREIGN_KEYS_SQL = """
SELECT fk.conname, origin.relname, target_ns.nspname, target.relname,
       ARRAY(SELECT a.attname FROM unnest(fk.conkey) WITH ORDINALITY AS k(attnum, position)
             JOIN pg_catalog.pg_attribute AS a ON a.attrelid = origin.oid AND a.attnum = k.attnum
             ORDER BY k.position),
       ARRAY(SELECT a.attname FROM unnest(fk.confkey) WITH ORDINALITY AS k(attnum, position)
             JOIN pg_catalog.pg_attribute AS a ON a.attrelid = target.oid AND a.attnum = k.attnum
             ORDER BY k.position),
       fk.convalidated, fk.confmatchtype, fk.confupdtype, fk.confdeltype
FROM pg_catalog.pg_constraint AS fk
JOIN pg_catalog.pg_class AS origin ON origin.oid = fk.conrelid
JOIN pg_catalog.pg_namespace AS origin_ns ON origin_ns.oid = origin.relnamespace
JOIN pg_catalog.pg_class AS target ON target.oid = fk.confrelid
JOIN pg_catalog.pg_namespace AS target_ns ON target_ns.oid = target.relnamespace
WHERE fk.contype = 'f' AND origin_ns.nspname = %s
  AND pg_catalog.has_schema_privilege(origin_ns.oid, 'USAGE')
  AND pg_catalog.has_table_privilege(origin.oid, 'SELECT')
ORDER BY origin.relname, fk.conname
"""

VIEW_DEPENDENCIES_SQL = """
SELECT DISTINCT view_relation.relname, target_ns.nspname, target.relname
FROM pg_catalog.pg_rewrite AS rewrite
JOIN pg_catalog.pg_class AS view_relation ON view_relation.oid = rewrite.ev_class
JOIN pg_catalog.pg_namespace AS view_ns ON view_ns.oid = view_relation.relnamespace
JOIN pg_catalog.pg_depend AS dependency
  ON dependency.classid = 'pg_catalog.pg_rewrite'::regclass AND dependency.objid = rewrite.oid
  AND dependency.refclassid = 'pg_catalog.pg_class'::regclass
JOIN pg_catalog.pg_class AS target ON target.oid = dependency.refobjid
JOIN pg_catalog.pg_namespace AS target_ns ON target_ns.oid = target.relnamespace
WHERE view_ns.nspname = %s AND view_relation.relkind IN ('v', 'm')
  AND rewrite.rulename = '_RETURN' AND target.oid <> view_relation.oid
  AND target.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND pg_catalog.has_schema_privilege(view_ns.oid, 'USAGE')
  AND pg_catalog.has_table_privilege(view_relation.oid, 'SELECT')
ORDER BY view_relation.relname, target_ns.nspname, target.relname
"""

# Fetch one expression per relation, never once per column. One extra character
# detects an oversized definition without returning an unbounded server value;
# that sentinel is rejected below and is never published as truncated SQL. The
# server also enforces the aggregate byte budget before libpq buffers results.
VIEW_DEFINITIONS_SQL = f"""
WITH definitions AS MATERIALIZED (
    SELECT c.relname, c.relkind,
           pg_catalog.left(pg_catalog.pg_get_viewdef(c.oid, false), {MAX_VIEW_SQL_CHARACTERS + 1}) AS expression
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = %s AND c.relkind IN ('v', 'm')
      AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
      AND pg_catalog.has_table_privilege(c.oid, 'SELECT')
)
SELECT relname, relkind,
       CASE WHEN pg_catalog.sum(pg_catalog.octet_length(expression)) OVER () <= {MAX_SNAPSHOT_BYTES}
            THEN expression ELSE NULL END
FROM definitions
ORDER BY relname
"""


def _rows(cursor, sql, namespace, limit):
    cursor.execute(sql, (namespace,))
    rows = cursor.fetchmany(limit + 1)
    if len(rows) > limit:
        raise ValueError('PostgreSQL metadata exceeds graph snapshot limits')
    return rows


def collect(source, *, include_view_sql=False):
    """Observe the primary namespace in one read-only source transaction."""
    return collect_many(source, (source.namespace,), include_view_sql=include_view_sql)[source.namespace]


def collect_many(source, namespaces, *, include_view_sql=False):
    """Collect an allowlist, or all accessible application schemas when None.

    One repeatable-read transaction covers every schema. A missing/inaccessible
    requested schema fails the collection; no partial catalog is returned.
    """
    if type(include_view_sql) is not bool:
        raise ValueError('include_view_sql must be a boolean')
    collected = {}
    remaining_relations, remaining_edges = MAX_NODES, MAX_EDGES
    with source.connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            if namespaces is None:
                cursor.execute(SCHEMAS_SQL)
                namespaces = tuple(row[0] for row in cursor.fetchmany(MAX_NODES + 1))
                if len(namespaces) > MAX_NODES:
                    raise ValueError('PostgreSQL schemas exceed graph snapshot limits')
            for namespace in namespaces:
                cursor.execute('SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace '
                    "WHERE nspname=%s AND pg_catalog.has_schema_privilege(oid, 'USAGE'))", (namespace,))
                found = cursor.fetchone()
                if found is None or found[0] is not True:
                    raise ValueError('A configured PostgreSQL schema is absent or inaccessible')
                relation_rows = _rows(cursor, RELATIONS_SQL, namespace, remaining_relations)
                remaining_relations -= len(relation_rows)
                foreign_keys = _rows(cursor, FOREIGN_KEYS_SQL, namespace, remaining_edges)
                remaining_edges -= len(foreign_keys)
                view_dependencies = _rows(cursor, VIEW_DEPENDENCIES_SQL, namespace, remaining_edges)
                remaining_edges -= len(view_dependencies)
                collected[namespace] = _materialize(relation_rows, foreign_keys, view_dependencies)
            if include_view_sql:
                # Restrict deparsing after the other metadata reads so names in
                # deployed SQL are qualified, without changing format_type above.
                cursor.execute('SET LOCAL search_path = pg_catalog')
                remaining_sql_bytes = MAX_SNAPSHOT_BYTES
                for namespace, (relations, _, _) in collected.items():
                    expected = {name: row['relation_type'] for name, row in relations.items()
                                if row['relation_type'] in {'view', 'materialized_view'}}
                    definitions = _rows(cursor, VIEW_DEFINITIONS_SQL, namespace, len(expected))
                    seen = set()
                    for name, kind, expression in definitions:
                        if (name not in expected or name in seen
                                or {'v': 'view', 'm': 'materialized_view'}.get(kind) != expected[name]):
                            raise ValueError('PostgreSQL view definition does not match the observed relation')
                        try:
                            validate_public_text(expression, 'PostgreSQL deployed view SQL',
                                                 maximum=MAX_VIEW_SQL_CHARACTERS)
                        except (ValueError, TypeError):
                            raise ValueError('PostgreSQL deployed view SQL is absent, unsafe or exceeds its bound') from None
                        remaining_sql_bytes -= len(expression.encode('utf-8'))
                        if remaining_sql_bytes < 0:
                            raise ValueError('PostgreSQL view definitions exceed graph snapshot limits')
                        relations[name][VIEW_DEFINITION_KEY] = expression
                        seen.add(name)
                    if seen != set(expected):
                        raise ValueError('PostgreSQL did not return every observed view definition')
    return collected


def _materialize(relation_rows, foreign_keys, view_dependencies):
    relations = {}
    primary_keys = defaultdict(list)
    kinds = {'r': 'table', 'p': 'partitioned_table', 'v': 'view', 'm': 'materialized_view', 'f': 'foreign_table'}
    for table, kind, column, datatype, nullable, primary, position, table_comment, column_comment in relation_rows:
        relation = relations.setdefault(table, {'columns': [], 'relation_type': kinds[kind],
                                                'comment': table_comment})
        if column is not None:
            relation['columns'].append({'name': column, 'type': datatype, 'nullable': nullable,
                                        'primary_key': primary, 'comment': column_comment})
            if primary:
                primary_keys[table].append((position, column))
    for table, relation in relations.items():
        relation['primary_key'] = [column for _, column in sorted(primary_keys[table])]
    return relations, foreign_keys, view_dependencies
