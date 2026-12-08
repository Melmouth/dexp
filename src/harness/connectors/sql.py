"""SQL-specific discovery and measurements behind the connector contract."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from urllib.parse import quote
from uuid import uuid4

from .base import CONNECTOR_API_VERSION


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SqlConnector:
    """Adapt an existing read-only Source without duplicating connection policy.

    PostgreSQL also observes primary/foreign keys and relation dependencies of
    views. Cross-schema identities require an explicit schema-to-source map.
    """

    api_version = CONNECTOR_API_VERSION
    capabilities = frozenset({"discover", "query", "profile", "relation_session"})
    discovery_scope = (
        "Tables, columns and containment only; joins and ETL flows are not discovered. "
        "Metadata collection uses separate reads, not a transactional source snapshot."
    )

    def __init__(self, source, *, schema_sources=None, schemas=None, include_view_sql=False):
        from harness.data.sources import Source

        if not isinstance(source, Source):
            raise ValueError("SqlConnector requires a Source")
        if type(include_view_sql) is not bool:
            raise ValueError('include_view_sql must be a boolean')
        if include_view_sql and source.driver != 'postgres':
            raise ValueError('include_view_sql is only supported for PostgreSQL')
        self.include_view_sql = include_view_sql
        if schema_sources is not None and not isinstance(schema_sources, dict):
            raise ValueError("schema_sources must be a mapping")
        if schema_sources and source.driver != "postgres":
            raise ValueError("schema_sources is only supported for PostgreSQL")
        self.discover_accessible_schemas = schemas == 'accessible'
        if self.discover_accessible_schemas:
            if source.driver != 'postgres':
                raise ValueError('Automatic schema discovery requires PostgreSQL')
            schemas = (source.namespace,)
        elif schemas is None:
            schemas = (source.namespace,)
        elif (source.driver != 'postgres' or not isinstance(schemas, (list, tuple))
                or not 1 <= len(schemas) <= 64
                or any(not isinstance(value, str) or not value or '\x00' in value
                       or len(value) > 256 for value in schemas)
                or len(set(schemas)) != len(schemas) or source.namespace not in schemas):
            raise ValueError('schemas must be a nonempty unique PostgreSQL namespace allowlist including the primary schema')
        self.namespaces = tuple(schemas)
        self.source = source
        self.name = source.name
        self.schema_sources = dict(schema_sources or {})
        from .base import validate_name

        for schema, alias in self.schema_sources.items():
            if not isinstance(schema, str) or not schema or "\x00" in schema:
                raise ValueError("Schema mapping keys must be nonempty strings without NUL")
            validate_name(alias)
        if self.namespace in self.schema_sources and self.schema_sources[self.namespace] != self.name:
            raise ValueError("Schema mapping conflicts with this SQL connector identity")
        for namespace in self.namespaces:
            if self.schema_sources.get(namespace, self.name) != self.name:
                raise ValueError('An admitted schema cannot map to another source alias')
            self.schema_sources[namespace] = self.name
        if self.source.driver == "postgres":
            self.discovery_scope = (
                "Accessible relations, physical columns, primary/foreign keys and view "
                "relation dependencies, observed in one read-only repeatable-read transaction. "
                "Cross-schema edges require schema_sources; unresolved dependencies remain "
                "explicit metadata. No ETL SQL parsing or column lineage is inferred."
            )
            if self.include_view_sql:
                self.discovery_scope += (
                    " Deployed view and materialized-view SQL definitions are observed in the "
                    "same transaction; execution and refresh state are not observed."
                )

    @property
    def metadata_contract(self):
        from .contracts import MetadataContract

        return MetadataContract("live", self.source.driver)

    @property
    def query_dialect(self):
        return self.source.driver

    @property
    def namespace(self):
        return self.source.namespace

    @property
    def relation_dialect(self):
        return self.source.driver

    @property
    def temporal_timezone(self):
        return self.source.temporal_timezone

    @property
    def execution_domain(self):
        import json

        return hashlib.sha256(json.dumps([self.source.driver, self.source.location]).encode()).hexdigest()

    def relation_session(self):
        from harness.data.query_session import query_session

        return query_session(self.source)

    def discover(self):
        if self.source.driver == "postgres":
            return self._discover_postgres()
        from harness.data.sources import resource_id
        from harness.graph import Edge, Node, Provenance, build_observation

        observed_at = utc_now()
        nodes, edges = [], []
        # Collection finishes before ingestion: an interrupted source cannot
        # replace a complete catalogue with a partially collected snapshot.
        for table in self.source.tables():
            dataset = resource_id(self.name, self.namespace, table)
            columns = self.source.columns(table)
            provenance = Provenance(ref="schema:" + dataset, method="observed")
            nodes.append(
                Node(
                    id=dataset,
                    kind="dataset",
                    name=table,
                    namespace=self.namespace,
                    properties={"columns": columns},
                    provenance=provenance,
                )
            )
            for column in columns:
                column_id = "column://" + "/".join(
                    quote(value, safe="") for value in (self.name, self.namespace, table, column["name"])
                )
                nodes.append(
                    Node(
                        id=column_id,
                        kind="column",
                        name=column["name"],
                        namespace=self.namespace,
                        properties={**column, "dataset": dataset},
                        provenance=provenance,
                    )
                )
                edge_id = (
                    "urn:harness:edge:"
                    + hashlib.sha256(("contains\x00" + dataset + "\x00" + column_id).encode()).hexdigest()
                )
                edges.append(
                    Edge(
                        id=edge_id,
                        source=dataset,
                        target=column_id,
                        kind="contains",
                        properties={},
                        provenance=provenance,
                    )
                )
        return build_observation(
            connector=self.name,
            snapshot_id=uuid4().hex,
            observed_at=observed_at,
            nodes=tuple(nodes),
            edges=tuple(edges),
            complete=True,
        )

    def _discover_postgres(self):
        from .postgres import collect, collect_many
        from harness.graph import build_observation
        options = {'include_view_sql': self.include_view_sql}
        observations = (collect_many(self.source, None, **options) if self.discover_accessible_schemas else
            {self.namespace: collect(self.source, **options)} if len(self.namespaces) == 1
            else collect_many(self.source, self.namespaces, **options))
        mappings = dict(self.schema_sources)
        if self.discover_accessible_schemas:
            mappings = {key:value for key,value in mappings.items() if value != self.name}
            for namespace in observations:
                if mappings.get(namespace, self.name) != self.name:
                    raise ValueError('An accessible schema conflicts with another source alias')
                mappings[namespace] = self.name
        nodes, edges = {}, {}
        for namespace, (relations, foreign_keys, views) in observations.items():
            local_nodes, local_edges = self._postgres_graph(namespace, relations, foreign_keys, views, mappings)
            for identity, node in local_nodes.items():
                if identity not in nodes or node.properties:
                    nodes[identity] = node
            edges.update(local_edges)
        snapshot = build_observation(self.name, uuid4().hex, utc_now(), tuple(nodes.values()), tuple(edges.values()))
        if self.discover_accessible_schemas:
            self.namespaces, self.schema_sources = tuple(observations), mappings
        return snapshot

    def _postgres_graph(self, namespace, relations, foreign_keys, view_dependencies, mappings):
        from harness.data.sources import resource_id
        from harness.graph import Edge, Node, Provenance
        from harness.graph.signals import SIGNAL_KEY
        from .postgres import VIEW_DEFINITION_KEY
        nodes, edges = {}, {}
        view_operations = {}

        def dataset(schema, table, properties=None):
            alias = mappings.get(schema)
            if alias is None:
                return None
            value = resource_id(alias, schema, table)
            nodes.setdefault(
                value,
                Node(
                    value,
                    "dataset",
                    table,
                    schema,
                    properties or {},
                    Provenance("schema:" + value, "observed"),
                ),
            )
            return value

        def edge(origin, target, kind, identity="", **properties):
            key = (
                "urn:harness:edge:"
                + hashlib.sha256("\x00".join((kind, origin, target, identity)).encode()).hexdigest()
            )
            edges[key] = Edge(
                key,
                origin,
                target,
                kind,
                properties,
                Provenance("postgres:" + self.name + ":" + identity, "observed"),
            )

        # Resolve edges before materializing dataset properties, so unresolved
        # dependencies remain visible without manufacturing source identities.
        pending = []
        for (
            constraint,
            table,
            schema,
            target,
            columns,
            target_columns,
            valid,
            match,
            update,
            delete,
        ) in foreign_keys:
            if table not in relations:
                continue
            if not columns or len(columns) != len(target_columns):
                raise ValueError("PostgreSQL returned an invalid composite foreign key")
            properties = {
                "constraint": constraint,
                "type": "foreign_key",
                "validated": valid,
                "column_pairs": [
                    {"source": left, "target": right} for left, right in zip(columns, target_columns)
                ],
                "match": match,
                "on_update": update,
                "on_delete": delete,
            }
            if schema not in mappings:
                relations[table].setdefault("unresolved_dependencies", []).append(
                    {
                        **properties,
                        "target_schema": schema,
                        "target_table": target,
                        "reason": "missing_schema_source_mapping",
                    }
                )
            else:
                pending.append((namespace, table, schema, target, "join", constraint, properties))
        for view, schema, table in view_dependencies:
            if view not in relations:
                continue
            if schema not in mappings:
                relations[view].setdefault("unresolved_dependencies", []).append(
                    {
                        "type": "view_dependency",
                        "target_schema": schema,
                        "target_table": table,
                        "reason": "missing_schema_source_mapping",
                    }
                )
            else:
                pending.append(
                    (
                        schema,
                        table,
                        namespace,
                        view,
                        "lineage",
                        "view_dependency",
                        {"type": "view_dependency"},
                    )
                )
        for table, properties in relations.items():
            properties = dict(properties)
            definition = properties.pop(VIEW_DEFINITION_KEY, None)
            parent = dataset(namespace, table, properties)
            if definition is not None:
                operation_id = 'etl://' + '/'.join(
                    quote(value, safe='') for value in (self.name, 'views', namespace, table))
                reference = 'pg_catalog.pg_get_viewdef:' + parent
                unresolved = properties.get('unresolved_dependencies', ())
                view_operations[parent] = operation_id
                nodes[operation_id] = Node(operation_id, 'operation', table, namespace, {
                    SIGNAL_KEY: {
                        'version': 1,
                        'operation': {
                            'kind': 'view_definition',
                            'implementation': ('PostgreSQL materialized view'
                                               if properties['relation_type'] == 'materialized_view'
                                               else 'PostgreSQL view'),
                        },
                        'coverage': {'complete': not unresolved, 'omitted': [],
                                     'unsupported': ['missing_schema_source_mapping'] if unresolved else []},
                    },
                    'expressions': [{
                        'name': 'deployed_definition', 'language': 'sql', 'expression': definition,
                        'expression_sha256': hashlib.sha256(definition.encode('utf-8')).hexdigest(),
                        'role': 'result', 'source_ref': reference,
                    }],
                }, Provenance(reference, 'observed'))
                edge(operation_id, parent, 'writes', 'view_definition')
            for column in properties["columns"]:
                column_id = "column://" + "/".join(
                    quote(value, safe="") for value in (self.name, namespace, table, column["name"])
                )
                nodes[column_id] = Node(
                    column_id,
                    "column",
                    column["name"],
                    namespace,
                    {**column, "dataset": parent},
                    Provenance("schema:" + parent, "observed"),
                )
                edge(parent, column_id, "contains", "column")
        for origin_schema, origin_table, target_schema, target_table, kind, identity, properties in pending:
            origin, target = dataset(origin_schema, origin_table), dataset(target_schema, target_table)
            if kind == "join":
                from harness.relations import validate_definition
                from .relation_observations import relation_name

                properties["relation_definition"] = validate_definition(
                    {
                        "schema_version": 1,
                        "name": relation_name(f"{origin_schema}.{origin_table}.{identity}"),
                        "source": origin,
                        "target": target,
                        "keys": properties["column_pairs"],
                        "cardinality": "unknown",
                        "provenance": {"ref": origin + "#" + identity, "method": "observed"},
                    }
                )
            edge(origin, target, kind, identity, **properties)
            if kind == 'lineage' and target in view_operations:
                edge(origin, view_operations[target], 'reads', 'view_dependency')
        return nodes, edges

    def query(self, sql: str, parameters=(), limit: int = 100) -> dict:
        return self.source.query(sql, parameters=parameters, limit=limit)

    def query_rows(
        self,
        sql: str,
        parameters=(),
        max_rows: int = 500,
        timeout_seconds: int = 120,
        include_total: bool = True,
    ) -> dict:
        return self.source.query_rows(sql, parameters, max_rows, timeout_seconds, include_total)

    def supports_profile(self, resource: str) -> bool:
        from harness.data.sources import parse_resource

        source, namespace, _table = parse_resource(resource)
        return source == self.name and (self.discover_accessible_schemas or namespace in self.namespaces)

    def profile(self, resource: str) -> dict:
        from harness.data.sources import identifier, parse_resource

        source_name, namespace, table = parse_resource(resource)
        if not self.supports_profile(resource):
            raise ValueError("Resource does not belong to this SQL connector")
        from dataclasses import replace
        source = self.source if namespace == self.namespace else replace(self.source, schema=namespace)
        columns = source.columns(table)
        if not columns:
            raise ValueError("Resource no longer exists or has no visible columns")
        counts = ["COUNT(*)"] + [f"COUNT({identifier(column['name'])})" for column in columns]
        sql = f"SELECT {', '.join(counts)} FROM {identifier(namespace)}.{identifier(table)}"
        query = self.source.query(sql, limit=1)
        rows = query.get("rows")
        if (
            not isinstance(rows, list)
            or len(rows) != 1
            or not isinstance(rows[0], (list, tuple))
            or len(rows[0]) != len(columns) + 1
        ):
            raise ValueError("Profiling source returned an invalid measurement shape")
        values = rows[0]
        if any(type(value) is not int or value < 0 for value in values):
            raise ValueError("Profiling source returned invalid counts")
        total = values[0]
        if any(count > total for count in values[1:]):
            raise ValueError("Column counts exceed the measured row count")
        return {
            "resource": resource,
            "row_count": total,
            "columns": columns,
            "non_null": {column["name"]: count for column, count in zip(columns, values[1:])},
            "observed_at": utc_now(),
            "sql": sql,
            "query_evidence": {
                "sql": sql,
                "returned_rows": len(rows),
                "truncated": query.get("truncated", False),
                "population": total,
            },
            "scope": "Exact row count and non-null counts; no quality verdict inferred",
        }
