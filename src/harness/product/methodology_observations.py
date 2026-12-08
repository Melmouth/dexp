"""Typed methodology over authorized observations; no source query or KM write."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from harness.data.sources import parse_resource, resource_id
from harness.graph.signals import SIGNAL_KEY, validate_expressions
from harness.knowledge import knowledge_scope
from harness.transports.tool_names import public_capabilities

from .methodology_sql import inspect_statement, observe_joins, predicate_key, relation_key


MAX_SUBJECTS = 32
MAX_OPERATIONS = 8
MAX_RELATIONS = 24
_REFERENCE_FIELDS = frozenset(
    {
        "resource",
        "dataset",
        "table",
        "source",
        "target",
        "id",
        "operation_id",
        "writer_operation_id",
        "processor_id",
        "flow_id",
    }
)
_ENVELOPES = frozenset(
    {
        "operation",
        "object",
        "node",
        "nodes",
        "matches",
        "dependencies",
        "upstream",
        "downstream",
        "relations",
        "results",
        "result",
        "items",
        "expressions",
        "writer_flows",
        "upstream_inputs",
        "lineage",
        "graph",
        "path",
        "paths",
        "definition",
        "content",
        "source_node",
        "target_node",
        "outputs",
        "inputs",
        "tables",
        "datasets",
        "operations",
        "resources",
        "data",
        "blocks",
        "meta",
        "scope",
    }
)
CATEGORIES = ("warning", "rule", "deprecation", "alias", "tip", "correction")


def _references(value):
    found = set()
    remaining = [2048]

    def visit(node, depth=0):
        remaining[0] -= 1
        if depth > 12 or remaining[0] < 0:
            return
        if isinstance(node, dict):
            for key, item in node.items():
                if (
                    key in _REFERENCE_FIELDS
                    and isinstance(item, str)
                    and item.startswith(("data://", "etl://", "urn:"))
                ):
                    found.add(item)
                elif key in _ENVELOPES and isinstance(item, (dict, list)):
                    visit(item, depth + 1)
        elif isinstance(node, list):
            for item in node:
                visit(item, depth + 1)

    visit(value)
    return found, remaining[0] < 0


def _tools(runtime):
    registry = getattr(runtime, "registry", None)
    if registry is None:
        return set()
    return {item["mcp_tool_name"] for item in public_capabilities(registry.describe())}


def _action(available, name, arguments, purpose, **extra):
    return (
        {
            "name": name,
            "arguments": arguments,
            "purpose": purpose,
            "automatic": False,
            "source_reexecution_required": name in {"validate_join", "check_duplicates"},
            **extra,
        }
        if name in available
        else None
    )


def _operation_sql(properties):
    """Choose an explicitly identified result, never an arbitrary SQL property.

    The review currently maps one statement to an operation's outputs. Multiple
    result expressions need an output mapping before that inference is sound.
    Their complete SQL remains available through the existing inspection tools.
    """
    if SIGNAL_KEY in properties and "expressions" in properties:
        try:
            expressions = validate_expressions(properties["expressions"])
        except ValueError:
            return {"review_issue": "invalid_sql_expressions"}
        sql = [(index, item) for index, item in enumerate(expressions) if item["language"] == "sql"]
        results = [(index, item) for index, item in sql if item.get("role") == "result"]
        if len(results) > 1:
            return {"review_issue": "multiple_result_expressions_unmapped"}
        if not results:
            return {"review_issue": "sql_result_role_unconfirmed"} if sql else None
        index, item = results[0]
        return {
            "expression": item["expression"],
            "expression_selection": {
                "expression_index": index,
                "expression_sha256": hashlib.sha256(item["expression"].encode()).hexdigest(),
                **{key: item[key] for key in ("name", "source_ref") if key in item},
            },
        }
    expression = properties.get("expression")
    if isinstance(expression, str) and properties.get("language") == "sql":
        return {"expression": expression}
    return None


class CatalogEvidence:
    """Resolve coordinates from the current authorized catalogue, never URI guesses."""

    def __init__(self, service, ctx, references, *, arguments=None, statements=()):
        from harness.data.visibility import authorized_ids, resource_predicate
        from harness.relations.observations import statement_coordinates

        self.service, self.ctx = service, ctx
        self.datasets = {}
        self.operations = {}
        self.operation_outputs = {}
        self.limits = []
        self.tables = {}
        self.columns = {}
        self.related = set(references)
        self.ambiguous_coordinates = set()
        self._blocked_coordinates = []
        if not ctx.sources:
            return
        sources = sorted(ctx.sources)
        marks = ",".join("?" for _ in sources)
        predicate, parameters = resource_predicate(ctx)
        with knowledge_scope(ctx), service._connect() as db:

            def datasets(rows):
                for row in rows:
                    if row["kind"] != "dataset":
                        continue
                    resource = dict(row)
                    try:
                        metadata = json.loads(row["metadata_json"])
                        columns = json.loads(row["columns_json"])
                        physical = row["id"].startswith("data://")
                        if physical:
                            coordinate = parse_resource(row["id"])
                            if resource_id(*coordinate) != row["id"] or coordinate != (
                                row["source"],
                                row["namespace"],
                                row["name"],
                            ):
                                continue
                        properties = metadata.get("properties", {})
                        database = properties.get("database", "")
                        if not isinstance(database, str):
                            continue
                        conflicts = metadata.get("conflicts", {})
                    except (ValueError, TypeError, KeyError):
                        continue
                    physical_conflict = "properties.database" in conflicts
                    if physical_conflict:
                        self.limits.append("conflicting_physical_coordinate")
                    self.datasets[row["id"]] = {
                        **resource,
                        "columns": columns,
                        "database": database,
                        "physical_coordinate": physical,
                        "physical_conflict": physical_conflict,
                        "schema_conflict": "properties.columns" in conflicts,
                    }
                    self.columns[row["id"]] = {
                        column["name"]
                        for column in columns
                        if isinstance(column, dict) and isinstance(column.get("name"), str)
                    }

            def exact(identifiers):
                identifiers = sorted(set(identifiers))
                if len(identifiers) > 128:
                    self.limits.append("reference_resolution_frontier")
                identifiers = identifiers[:128]
                if not identifiers:
                    return []
                placeholders = ",".join("?" for _ in identifiers)
                rows = db.execute(
                    f"SELECT r.* FROM resources r WHERE r.id IN ({placeholders}) "
                    f"AND r.status='active' AND {predicate} ORDER BY r.id",
                    [*identifiers, *parameters],
                ).fetchall()
                datasets(rows)
                return rows

            initial = exact(references)
            parents = []
            for row in initial:
                if row["kind"] == "column":
                    try:
                        parent = json.loads(row["metadata_json"]).get("properties", {}).get("dataset")
                    except (ValueError, TypeError):
                        continue
                    if isinstance(parent, str):
                        parents.append(parent)
            for row in exact(parents):
                self.related.add(row["id"])
            explicit = arguments or {}
            source = explicit.get("db") or explicit.get("source")
            namespace = explicit.get("schema") or explicit.get("schema_name")
            name = explicit.get("table") or explicit.get("table_name")
            if all(isinstance(value, str) and value for value in (source, namespace, name)):
                # This is a logical coordinate, unlike an SQL catalogue name.
                rows = db.execute(
                    f"SELECT r.* FROM resources r WHERE r.source=? AND r.namespace=? "
                    f"AND r.name=? AND r.kind='dataset' AND r.status='active' AND {predicate} ORDER BY r.id",
                    [source, namespace, name, *parameters],
                ).fetchall()
                datasets(rows)

            coordinate_reads = set()

            def coordinates(sql, dialect):
                observed = statement_coordinates(sql, dialect=dialect)
                if not observed.get("resolution_complete"):
                    self.limits.append("statement_coordinate_resolution_incomplete")
                for database, namespace, name in observed.get("coordinates", []):
                    key = (database, namespace, name)
                    if key in coordinate_reads:
                        continue
                    coordinate_reads.add(key)
                    remaining = max(0, 2048 - len(self.datasets))
                    if not remaining:
                        self.limits.append("coordinate_resolution_frontier")
                        self._blocked_coordinates.append(key)
                        continue
                    clauses = ["r.name=?", "r.kind='dataset'", "r.status='active'", predicate]
                    values = [name, *parameters]
                    if namespace:
                        clauses.append("r.namespace=?")
                        values.append(namespace)
                    if database:
                        clauses.append("COALESCE(json_extract(r.metadata_json,'$.properties.database'),'')=?")
                        values.append(database)
                    # The name-first index finds every visible alias for this
                    # exact physical name, including aliases outside a request's
                    # logical connection. A truncated set never becomes unique.
                    rows = db.execute(
                        "SELECT r.* FROM resources r WHERE "
                        + " AND ".join(clauses)
                        + " ORDER BY r.id LIMIT ?",
                        [*values, min(257, remaining + 1)],
                    ).fetchall()
                    if len(rows) > 256:
                        self.limits.append("coordinate_alias_resolution_frontier")
                        self._blocked_coordinates.append((database, namespace, name))
                    if len(rows) > remaining:
                        self.limits.append("coordinate_resolution_frontier")
                        self._blocked_coordinates.append(key)
                    datasets(rows[: min(256, remaining)])

            for sql, dialect in statements:
                coordinates(sql, dialect)

            # Adjacency is bounded and indexed by the referenced endpoints; no
            # global dataset catalogue is loaded to infer operation inputs.
            def adjacent(identifiers):
                identifiers = sorted(authorized_ids(db, identifiers, ctx))
                if len(identifiers) > 128:
                    self.limits.append("reference_resolution_frontier")
                identifiers = identifiers[:128]
                if not identifiers:
                    return []
                refs = ",".join("?" for _ in identifiers)
                rows = db.execute(
                    f"SELECT source,target,kind FROM graph_edges WHERE status='active' "
                    f"AND kind IN ('reads','writes') AND connector IN ({marks}) "
                    f"AND (source IN ({refs}) OR target IN ({refs})) ORDER BY id LIMIT 1001",
                    [*sources, *identifiers, *identifiers],
                ).fetchall()
                if len(rows) > 1000:
                    self.limits.append("operation_resolution_frontier")
                return rows[:1000]

            refs = self.related | set(self.datasets)
            edges = adjacent(refs)
            endpoints = {edge[key] for edge in edges for key in ("source", "target")}
            visible = authorized_ids(db, endpoints, ctx)
            self.related.update(visible)
            identifiers = sorted((visible | set(references)) - set(self.datasets))
            if len(identifiers) > 128:
                self.limits.append("operation_identity_frontier")
            identifiers = sorted(authorized_ids(db, identifiers[:128], ctx))
            if identifiers:
                placeholders = ",".join("?" for _ in identifiers)
                nodes = db.execute(
                    f"SELECT id,payload_json,connector,snapshot_id,observed_at FROM graph_nodes "
                    f"WHERE status='active' AND kind='operation' AND connector IN ({marks}) "
                    f"AND id IN ({placeholders}) ORDER BY id,connector",
                    [*sources, *identifiers],
                ).fetchall()
                for node in nodes:
                    value = json.loads(node["payload_json"])
                    properties = value.get("properties", {})
                    selected = _operation_sql(properties)
                    if selected is None:
                        continue
                    candidate = {**dict(node), **selected, "properties": properties}
                    previous = self.operations.get(node["id"])
                    if previous is not None and (
                        previous.get("conflict")
                        or any(previous.get(key) != selected.get(key)
                               for key in ("expression", "expression_selection", "review_issue"))
                    ):
                        self.operations[node["id"]] = {"conflict": True, "id": node["id"]}
                    elif previous is None:
                        self.operations[node["id"]] = candidate
            # Complete direct inputs/outputs of the selected operations. Other
            # operations encountered here do not recursively expand the graph.
            operation_edges = adjacent(self.operations)
            operation_endpoints = {edge[key] for edge in operation_edges for key in ("source", "target")}
            operation_visible = authorized_ids(db, operation_endpoints, ctx)
            for edge in operation_edges:
                if edge['kind']=='writes' and edge['source'] in self.operations and edge['target'] in operation_visible:
                    self.operation_outputs.setdefault(edge['source'],set()).add(edge['target'])
            self.related.update(operation_visible)
            exact(operation_visible)
            for operation in list(self.operations.values())[:MAX_OPERATIONS]:
                if not operation.get("conflict") and not operation.get("review_issue"):
                    coordinates(operation["expression"], self.dialect(operation))
            coordinates_by_uri = {}
            for uri, row in self.datasets.items():
                if row["physical_conflict"] or not row["physical_coordinate"]:
                    continue
                key = (row["database"], row["namespace"], row["name"])
                coordinates_by_uri.setdefault(key, set()).add(uri)
            self.ambiguous_coordinates = {key for key, uris in coordinates_by_uri.items() if len(uris) > 1}
            self.tables = {
                key: next(iter(uris))
                for key, uris in coordinates_by_uri.items()
                if len(uris) == 1
                and not any(
                    key[2] == name
                    and (not namespace or key[1] == namespace)
                    and (not database or key[0] == database)
                    for database, namespace, name in self._blocked_coordinates
                )
            }
            self.limits = list(dict.fromkeys(self.limits))

    def explicit_subject(self, arguments):
        table = arguments.get("table") or arguments.get("table_name")
        source = arguments.get("db") or arguments.get("source")
        namespace = arguments.get("schema") or arguments.get("schema_name")
        if all(isinstance(value, str) and value for value in (source, namespace, table)):
            matches = {
                uri
                for uri, row in self.datasets.items()
                if (row["source"], row["namespace"], row["name"]) == (source, namespace, table)
            }
            self.related.update(matches)
            return matches
        return set()

    def subjects(self):
        items = []
        for uri in sorted(self.related & set(self.datasets)):
            row = self.datasets[uri]
            items.append(
                {
                    "kind": "dataset",
                    "resource": uri,
                    "source": row["source"],
                    "namespace": row["namespace"],
                    "name": row["name"],
                    "provenance": {"basis": "authorized_catalogue", "observed_at": row["observed_at"]},
                }
            )
        return items

    def dialect(self, operation):
        from harness.connectors.contracts import metadata_contract

        try:
            connector = self.service.connector_registry.get(operation["connector"])
        except KeyError:
            connector = None
        declared = (
            (metadata_contract(connector).dialect or getattr(connector, "query_dialect", None))
            if connector is not None
            else None
        )
        if declared:
            return declared
        kinds = {
            getattr(self.service.sources.get(row["source"]), "driver", None)
            for row in self.datasets.values()
            if row["id"] in self.related
        }
        kinds.discard(None)
        # A unique configured execution dialect is a trusted port, not a guess
        # from an ETL name or URI. Mixed domains require explicit declaration.
        return next(iter(kinds)) if len(kinds) == 1 else None

    def measurement_support(self, definition):
        if "source.sample" not in self.ctx.permissions:
            return "source_measurement_not_authorized"
        connectors = []
        for side in ("source", "target"):
            row = self.datasets.get(definition[side])
            if row is None:
                return "relation_endpoint_not_observed"
            if row["source"] not in self.ctx.sources or not self.service.access_policy.allowed(row["source"]):
                return "relation_source_access_closed"
            try:
                connector = self.service.connector_registry.get(row["source"])
            except KeyError:
                return "measurement_connector_unavailable"
            if "relation_session" not in connector.capabilities:
                return "relation_measurement_unsupported"
            if not connector.execution_domain or not connector.relation_dialect:
                return "relation_execution_context_unconfirmed"
            connectors.append(connector)
        if (
            connectors[0].execution_domain != connectors[1].execution_domain
            or connectors[0].relation_dialect != connectors[1].relation_dialect
        ):
            return "relation_execution_domains_differ"
        return None

    def measured_schema_types(self, definition, fingerprint):
        """Use cached types only when their exact fingerprint matches the live control."""
        from harness.relations import compile_relation

        schemas = {}
        try:
            connector = self.service.connector_registry.get(parse_resource(definition["source"])[0])
            for side in ("source", "target"):
                row = self.datasets[definition[side]]
                if row.get("schema_conflict"):
                    return None
                observed = self.service.connector_registry.get(row["source"])
                schemas[definition[side]] = {
                    key: row[key] for key in ("source", "namespace", "name", "columns")
                }
                schemas[definition[side]].update(
                    schema_status="current",
                    execution_domain=observed.execution_domain,
                    temporal_timezone=getattr(observed, "temporal_timezone", None),
                )
            compiled = compile_relation(definition, schemas.__getitem__, dialect=connector.relation_dialect)
        except (ValueError, KeyError, AttributeError):
            return None
        return schemas if compiled.schema_fingerprint == fingerprint else None


def _definition_result(name, data):
    if not isinstance(data, dict):
        return None
    if data.get('kind')=='capitalization_decision':return None
    definition = data.get("definition")
    if not isinstance(definition, dict) and name in {"legacy.km_add", "data.relate", "knowledge.propose"}:
        definition = data.get("content")
    if not isinstance(definition, dict):
        return None
    try:
        item = {
            "id": relation_key(definition),
            "predicate_key": predicate_key(definition),
            "definition": definition,
            "predicate_complete": True,
            "status": "observed",
            "limitations": [],
        }
        context = data.get("source_state", {}).get("transformation_context")
        if isinstance(context, dict):
            for key in (
                "semantic_scope",
                "population_status",
                "population_scope_ref",
                "population_context",
                "pair_predicates",
                "unresolved_population_predicates",
            ):
                if key in context:
                    item[key] = deepcopy(context[key])
        return item
    except ValueError:
        return None


def _grain_completion(evidence, available, definition, schemas):
    from .relational_opportunities import declared_grains
    completions = []
    for side in ("source", "target"):
        if definition.get(side + "_grain"):
            continue
        row = evidence.datasets.get(definition[side], {})
        if not row:
            continue
        arguments = {"db": row["source"], "schema": row["namespace"], "table": row["name"]}
        actions = []
        describe = _action(available, "describe_schema", arguments, "read_observed_grain_columns")
        profile = _action(available, "profile_table", arguments, "observe_candidate_grain")
        duplicate = _action(
            available,
            "check_duplicates",
            arguments,
            "test_explicit_grain_candidate",
            requires_arguments=["columns"],
            selection_rule="Choose observed columns explicitly; no PK/SK convention is proof.",
        )
        if describe:
            actions.append(describe)
        if profile:
            actions.append(profile)
        if duplicate:
            actions.append(duplicate)
        columns=[{key: column[key] for key in ("name", "type", "nullable", "primary_key") if key in column}
                 for column in row["columns"][:200] if isinstance(column,dict)]
        resource=definition[side]
        schemas[resource]={**arguments,'columns':columns,'columns_complete':len(row['columns'])<=200,
            'declared_grain_hypotheses':declared_grains(row)}
        pointer='/methodology/review/observed_schemas/'+resource.replace('~','~0').replace('/','~1')
        completions.append(
            {
                "side": side,
                "resource": definition[side],
                "status": "declaration_and_measurement_required",
                "definition_path": "definition." + side + "_grain",
                "observed_columns": columns[:8],
                "observed_columns_complete":len(row['columns'])<=8,
                "observed_columns_ref":{"path":pointer+'/columns'},
                "columns_deferred": len(row["columns"]) > 8,
                "declared_grain_hypotheses_ref":{"path":pointer+'/declared_grain_hypotheses'},
                "next_actions": actions,
                "requires": "Declare the physical/business grain hypothesis, test uniqueness and NULLs, then validate the complete unchanged predicate.",
            }
        )
    return completions


def build_review(authority, binding, name, arguments, result, ctx, *, can_propose, measured, phase, source_call_id=None):
    """Typed findings drive the common finalization ledger and the next MCP call."""
    from .methodology_intent import classify_intent
    from harness.core.observations import claim_availability

    intent = binding.get("methodology_intent")
    if not isinstance(intent, dict):
        intent = classify_intent(binding.get("current_user_request", ""))
    from harness.compat.semantics import resolve

    semantic = resolve(name, (result.methodology or {}).get("capability_semantics"))
    if semantic.observation_adapter in {"document", "structured"}:
        from .analytical_contract import result_observation

        actual = result_observation(semantic, result.data)
        subjects = actual.get("subjects", [])
        return {
            "schema_version": 1,
            "intent": intent,
            "phase": phase,
            "focus_subjects": subjects,
            "observed_subjects": [
                {
                    "kind": "dataset" if resource.startswith("data://") else "document",
                    "resource": resource,
                    "provenance": {"basis": "committed_capability_observation"},
                }
                for resource in subjects
            ],
            "observation": actual,
            "relations": [],
            "empirical_checks": [],
            "annotation_review": {
                "status": "no_reusable_catalogue_finding",
                "eligible": False,
                "candidate": None,
                "next_actions": [],
            },
            "next_actions": [],
            "frontier": [],
            "deferred_count": 0,
            "business_acceptance": False,
            "limitations": [],
        }
    if name in {"legacy.doc_add", "legacy.km_add", "data.annotate", "data.relate", "knowledge.propose"}:
        # The immutable proposal already contains its content and support.
        # Repeating them here needlessly forces a small receipt into pagination.
        relation = _definition_result(name, result.data)
        relations = []
        if relation:
            relations = [
                {key: relation[key] for key in ("id", "predicate_key", "predicate_complete")}
                | {"status": "proposed", "definition_ref": "/data/content", "next_actions": []}
            ]
        data = result.data if isinstance(result.data, dict) else {}
        return {
            "schema_version": 1,
            "intent": intent,
            "phase": phase,
            "observed_subjects": [],
            "relations": relations,
            "empirical_checks": [],
            "annotation_review": {
                "status": "retained_existing" if data.get('kind')=='capitalization_decision' else "comparison_required"
                if data.get("outcome") == "comparison_required"
                else "already_known"
                if data.get("outcome") == "already_exists"
                else "proposed",
                "blocking": False,
                "eligible": False,
                "candidate": None,
                "next_actions": [],
            },
            "next_actions": [],
            "frontier": [],
            "deferred_count": 0,
            "business_acceptance": False,
            "limitations": [],
        }
    runtime = authority.bridge.runtime(authority.config.workspace(binding["workspace_id"]))
    service = runtime.data_service
    available = _tools(runtime)
    references, overflow = _references(result.data)
    request_refs, _ = _references(arguments)
    request_refs.update(arguments[key] for key in ('processor_id','operation_id')
        if isinstance(arguments.get(key),str) and arguments[key])
    references.update(request_refs)
    statement_inputs = []
    if semantic.observation_adapter == "sql":
        queries = arguments.get("queries") if isinstance(arguments.get("queries"), list) else [arguments]
        for query in queries:
            entry = {"sql": query} if isinstance(query, str) else query
            if not isinstance(entry, dict):
                continue
            source = entry.get("db", arguments.get("db", entry.get("source", arguments.get("source"))))
            try:
                connector = service.connector_registry.get(source)
            except (KeyError, TypeError):
                connector = None
            dialect = getattr(connector, "query_dialect", None)
            if not dialect:
                dialect = getattr(service.sources.get(source), "driver", None)
            statement_inputs.append((entry.get("sql"), dialect))
    evidence = CatalogEvidence(service, ctx, references, arguments=arguments, statements=statement_inputs)
    focused = evidence.explicit_subject(arguments) | (request_refs & set(evidence.datasets))
    focus_operations=(request_refs & set(evidence.operations)) | {
        operation for operation,outputs in getattr(evidence,'operation_outputs',{}).items() if outputs & focused}
    statement_observations = []
    executed_queries = []
    if semantic.observation_adapter == "sql":
        for sql, dialect in statement_inputs:
            observation = inspect_statement(sql, tables=evidence.tables, dialect=dialect)
            statement_observations.append(observation)
            evidence.related.update(observation.get("subjects", []))
            if isinstance(sql, str) and dialect:
                executed_queries.append((sql, dialect, observation.get("statement_sha256")))
    relations = []
    frontier = []
    if (
        "sql_expression" in semantic.supports
        or semantic.role == "metadata"
        and name in {"data.graph", "data.lineage"}
    ):
        operations = sorted(evidence.operations.values(),key=lambda item:(item['id'] not in focus_operations,item['id']))
        for operation in operations[:MAX_OPERATIONS]:
            issue = operation.get("review_issue") or (
                "conflicting_sql_observations" if operation.get("conflict") else None
            )
            if issue:
                frontier.append({"operation": operation["id"], "reason": issue})
                continue
            provenance_ref = operation["id"] + "@" + operation["snapshot_id"]
            selection = operation.get("expression_selection")
            if selection:
                provenance_ref += (
                    f":expressions:{selection['expression_index']}"
                    f":sha256:{selection['expression_sha256']}"
                )
            observed, limits = observe_joins(
                operation["expression"],
                tables=evidence.tables,
                columns=evidence.columns,
                dialect=evidence.dialect(operation),
                operation=operation["id"],
                provenance_ref=provenance_ref,
            )
            if selection:
                for relation in observed:
                    relation["expression_selection"] = {
                        **selection,
                        "connector": operation["connector"],
                        "snapshot_id": operation["snapshot_id"],
                        "observed_at": operation["observed_at"],
                    }
            for reason in limits:
                frontier.append({"operation": operation["id"], "reason": reason})
            relations.extend(observed)
        frontier.extend(
            {"operation": operation["id"], "reason": "operation_review_deferred"}
            for operation in operations[MAX_OPERATIONS:]
        )
    for sql, dialect, digest in executed_queries[:MAX_OPERATIONS]:
        operation = "urn:harness:executed-query:" + str(digest)
        observed, limits = observe_joins(
            sql,
            tables=evidence.tables,
            columns=evidence.columns,
            dialect=dialect,
            operation=operation,
            provenance_ref="runtime-query:" + str(digest),
            origin="executed_model_query",
        )
        for reason in limits:
            frontier.append({"operation": operation, "reason": reason})
        for relation in observed:
            relation["origin"] = "executed_model_query"
            relation["source_transformation_certified"] = False
        relations.extend(observed)
    frontier.extend(
        {"operation": "urn:harness:executed-query:" + str(digest), "reason": "query_review_deferred"}
        for _, _, digest in executed_queries[MAX_OPERATIONS:]
    )
    existing = _definition_result(name, result.data)
    if existing:
        relations = [existing]
    population_scopes = {}
    for relation in relations:
        if relation.get("definition"):
            evidence.related.update((relation["definition"]["source"], relation["definition"]["target"]))
        population = relation.pop("population_context", None)
        if population is not None:
            population_scopes[relation["population_scope_ref"]] = population
    subjects = evidence.subjects()
    seen = set()
    unique = []
    for relation in relations:
        key = (
            (relation["predicate_key"], relation.get("population_scope_ref"))
            if relation.get("predicate_key")
            else (relation.get("operation"), relation.get("position"))
        )
        if key not in seen:
            unique.append(relation)
            seen.add(key)
    relations = unique[:MAX_RELATIONS]
    frontier.extend(
        {"operation": item.get("operation"), "reason": "relation_review_deferred"}
        for item in unique[MAX_RELATIONS:]
    )
    checks = []
    observed_schemas = {}
    actions = []
    population_checks = set()
    binary_checks = set()
    empirical = intent.get("empirical_required") is True
    from .relational_opportunities import (
        build_opportunities, catalogue_covers, current_catalogue, grain_hypothesis, relational_request,
    )
    explore = (relational_request(binding.get("current_user_request", ""), intent)
        and current_catalogue((result.methodology or {}).get("catalog_freshness")))
    for relation in relations:
        definition = relation.get("definition")
        relation["next_actions"] = []
        if not isinstance(definition, dict):
            continue
        if name == "legacy.validate_join":
            from harness.relations.analytical_use import analytical_disposition, is_counterevidence
            disposition = analytical_disposition(result.data, intent)
            structure = (result.data or {}).get("structural_validity", {})
            relation.update(
                status="validated" if structure.get("status") == "valid" else "unresolved",
                structural_status=structure.get("status"),
                coverage=(result.data or {}).get("coverage"),
                measurement_status=(result.data or {}).get("status"),
            )
            if is_counterevidence(disposition):
                relation['analytical_disposition']=disposition
                relation['status']='counterevidence'
                checks.append({'id':relation['predicate_key'],'predicate_key':relation['predicate_key'],
                    'relation_id':relation['id'],'kind':'observed_source_row_multiplicity',
                    'status':'observed','required_when':'negative_aggregate_control',
                    'subjects':[definition['source'],definition['target']],
                    'analytical_disposition':disposition})
                continue
            for action in (result.data or {}).get("capitalization", {}).get("next_actions", []):
                if can_propose and action.get("name") in available:
                    relation["next_actions"].append(deepcopy(action))
            if any(
                item.get("code") == "grain_not_declared"
                for item in (result.data or {}).get("incomplete_checks", [])
            ):
                relation["grain_completion"] = _grain_completion(evidence, available, definition, observed_schemas)
                repairs = [
                    action for grain in relation["grain_completion"] for action in grain["next_actions"]
                ]
                relation["next_actions"].extend(repairs)
                completion = _action(
                    available,
                    "validate_join",
                    {"definition": definition},
                    "validate_completed_grain",
                    requires_arguments=[
                        "definition." + grain["side"] + "_grain" for grain in relation["grain_completion"]
                    ],
                )
                relation["completion_action"] = completion
                checks.append(
                    {
                        "id": relation["predicate_key"],
                        "predicate_key": relation["predicate_key"],
                        "relation_id": relation["id"],
                        "kind": "relation_structure_coverage_multiplicity",
                        "status": "required",
                        "required_when": "relation_used_in_answer",
                        "subjects": [definition["source"], definition["target"]],
                        "next_action": repairs[0] if repairs else completion,
                        "completion_action": completion,
                        "limits": ["Grain is not declared; do not repeat the same incomplete validation."],
                    }
                )
        elif name in {"legacy.km_add", "data.relate", "knowledge.propose"}:
            relation["status"] = "proposed"
        else:
            lookup = _action(
                available,
                "km_list",
                {
                    "format": "versioned",
                    "source": definition["source"],
                    "target": definition["target"],
                    "for_proposal": True,
                }
                if can_propose
                else {"format": "versioned", "source": definition["source"], "target": definition["target"]},
                "compare_existing_relation",
            )
            if lookup:
                relation["next_actions"].append(lookup)
            if empirical or explore and catalogue_covers(
                (result.methodology or {}).get('catalog_freshness'), definition, relation.get('operation')):
                # Explicit keys provide hypotheses for the validator's existing
                # uniqueness/NULL controls, never an inferred business grain.
                for side in ("source", "target"):
                    row = evidence.datasets.get(definition[side], {})
                    hypothesis = grain_hypothesis(row)
                    if hypothesis and not definition.get(side + "_grain"):
                        definition[side + "_grain"] = hypothesis['columns']
                        relation.setdefault('grain_hypotheses', {})[side] = hypothesis
                relation["id"] = relation_key(definition)
                unsupported = evidence.measurement_support(definition)
                action = (
                    _action(
                        available,
                        "validate_join",
                        {"definition": definition},
                        "measure_complete_relation",
                        claim_scope="physical_datasets_complete_on_predicate",
                    )
                    if unsupported is None
                    else None
                )
                grain_completion = (
                    _grain_completion(evidence, available, definition, observed_schemas) if unsupported is None else []
                )
                repairs = [repair for grain in grain_completion for repair in grain["next_actions"]]
                if grain_completion:
                    relation["grain_completion"] = grain_completion
                    if action:
                        action["requires_arguments"] = [
                            "definition." + grain["side"] + "_grain" for grain in grain_completion
                        ]
                    relation["completion_action"] = action
                check = {
                    "id": relation["predicate_key"],
                    "relation_id": relation["id"],
                    "predicate_key": relation["predicate_key"],
                    "kind": "relation_structure_coverage_multiplicity",
                    "status": "required" if action else "blocked",
                    "subjects": [definition["source"], definition["target"]],
                    "required_when": "relation_used_in_answer",
                    "next_action": repairs[0] if repairs else action,
                    "completion_action": action if grain_completion else None,
                    "limits": ["Join measurements do not certify the complete ETL population."]
                    + ([unsupported] if unsupported else []),
                }
                if empirical and relation["predicate_key"] not in binary_checks:
                    checks.append(check)
                    binary_checks.add(relation["predicate_key"])
                if grain_completion:
                    relation["next_actions"].extend(repairs)
                elif action:
                    relation["next_actions"].append(action)
                scope = relation.get("population_scope_ref")
                if (
                    empirical and relation.get("population_status") == "unresolved"
                    and scope not in population_checks
                    and relation.get("origin") != "executed_model_query"
                ):
                    population_checks.add(scope)
                    source = evidence.datasets.get(definition["source"], {}).get("source")
                    # The source is an exact observed endpoint. The tool does
                    # not invent a query or claim a binary check covers the
                    # other roles, filters and amount reconciliation.
                    next_action = _action(
                        available,
                        "execute_sql",
                        {"db": source},
                        "measure_transformation_population_effects",
                        requires_arguments=["sql"],
                        population_scope_ref=scope,
                        required_controls=[
                            "join_exclusion_counterexamples",
                            "multiplicity",
                            "temporal_boundaries",
                        ],
                        cannot_be_satisfied_by="unrelated_count_or_binary_join_validation",
                    )
                    checks.append(
                        {
                            "id": "population:" + scope,
                            "kind": "transformation_population_effects",
                            "status": "required" if next_action else "blocked",
                            "operation": relation.get("operation"),
                            "required_when": "transformation_effects_used_in_answer",
                            "population_scope_ref": scope,
                            "subjects": sorted(evidence.related & set(evidence.datasets)),
                            "next_action": next_action,
                            "limits": ["Binary ON validation does not resolve this check."],
                        }
                    )
                    if next_action:
                        relation["next_actions"].append(next_action)
        actions.extend(relation["next_actions"])
    from .methodology_annotations import observed_facts,comparison_subjects

    measured_schemas = (
        evidence.measured_schema_types(result.data["definition"], result.data.get("schema_fingerprint"))
        if name == "legacy.validate_join"
        and isinstance(result.data, dict)
        and isinstance(result.data.get("definition"), dict)
        else None
    )
    facts = observed_facts(name, arguments, result.data, schemas=measured_schemas) if can_propose and measured else []
    fact = facts[0] if facts else None
    annotation_actions = []
    if can_propose:
        # A fact can concern an input outside the broad transformation focus.
        # Its exact comparison must remain actionable before that focus is capped.
        annotation_subjects=subjects
        for found in reversed(facts):annotation_subjects=comparison_subjects(found,annotation_subjects)
        for subject in annotation_subjects[:8]:
            if subject["source"] not in service.sources:
                continue
            action = _action(
                available,
                "doc_lookup",
                {
                    "db": subject["source"],
                    "schema_name": subject["namespace"],
                    "table_name": subject["name"],
                    "for_proposal": True,
                },
                "compare_existing_annotations",
            )
            if action:
                annotation_actions.append(action)
    limits = list(evidence.limits)
    if overflow:
        limits.append("result_reference_frontier")
    if len(subjects) > MAX_SUBJECTS:
        limits.append("subject_review_deferred")
    if not subjects and not relations:
        limits.append("no_exact_dataset_subject_observed")
    unique_actions = {
        json.dumps(
            [action.get("name"), action.get("arguments"), action.get("purpose")],
            sort_keys=True,
            separators=(",", ":"),
        ): action
        for action in actions + annotation_actions
    }
    opportunities = build_opportunities(relations,
        request=binding.get("current_user_request", ""), intent=intent, focus=focused,
        freshness=(result.methodology or {}).get("catalog_freshness") or {}, evidence=evidence,
        focus_operations=focus_operations)
    for relation in relations:
        for grain in relation.get('grain_completion',[]):
            for key in ('observed_columns_ref','declared_grain_hypotheses_ref'):
                if source_call_id:grain[key]['result_id']=source_call_id
    return {
        "schema_version": 1,
        "intent": intent,
        "phase": phase,
        **({"claim_availability": claim_availability(result.data)}
            if claim_availability(result.data) is not None else {}),
        "observed_subjects": subjects[:MAX_SUBJECTS],
        "focus_subjects": sorted(focused),
        "focus_operations": sorted(focus_operations),
        "operation_inspections":{operation:action for operation in evidence.operations
            if (action:=_action(available,'etl_inspect_processor',{'processor_id':operation},'inspect_deferred_operation'))},
        "observed_schemas":observed_schemas,
        "relations": relations,
        "empirical_checks": checks,
        "relational_opportunities": opportunities,
        "annotation_review": {
            "status": "reusable_finding" if fact else "review_required" if can_propose else "not_authorized",
            "blocking": False,
            "candidate": fact,
            "candidates": facts,
            "eligible": bool(facts),
            "categories": list(CATEGORIES),
            "support_basis": "reported_measurements" if measured else "recorded_transformation_or_metadata",
            "next_actions": annotation_actions,
            "proposal_tool": "doc_add" if "doc_add" in available else None,
            "requires": "established_reusable_conclusion; no TODO or transient count",
        },
        "next_actions": list(unique_actions.values()),
        "population_scopes": population_scopes,
        "statement_observations": statement_observations,
        "frontier": frontier,
        "deferred_count": len(frontier) + max(0, len(subjects) - MAX_SUBJECTS),
        "scope": "observed_subjects_only; dependency_edges_are_not_joins",
        "business_acceptance": False,
        "limitations": limits,
    }
