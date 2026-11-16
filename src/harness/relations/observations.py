"""Lossless observations of independent physical SQL joins, never SQL execution.

The graph supplies exact physical coordinates and authorized dataset identifiers.
An unsupported predicate remains blocked in its entirety. Other independent joins
in the same SELECT may still be observed, without claiming full query semantics.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from harness.connectors.relation_observations import (
    DIALECTS,
    MAX_AST_NODES,
    MAX_JOINS,
    MAX_SQL_BYTES,
    dialect_name,
    observe_sql_relations,
)
from harness.relations import validate_definition

GENERIC_SCOPE_DESCRIPTION = (
    "Cette relation couvre le rapprochement de ces deux tables, selon les conditions observées. "
    "Les filtres et les autres étapes du flux restent hors de sa portée."
)


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def relation_key(definition):
    """Exact semantic revision, independent of a display label or provenance time."""
    value = validate_definition(definition)
    return _digest(
        {key: item for key, item in value.items() if key not in {"name", "description", "provenance"}}
    )


def predicate_key(definition):
    """Match an observed predicate when a later control completes grain/cardinality."""
    value = validate_definition(definition)
    return _digest(
        {
            key: value[key]
            for key in ("source", "target", "source_role", "target_role", "keys", "conditions", "temporal")
            if key in value
        }
    )


def _statement_scope(sql, dialect):
    """One bounded lexical traversal for discovery and committed observations."""
    from sqlglot import exp, parse
    from sqlglot.errors import ParseError, TokenError
    from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

    if not isinstance(sql, str) or len(sql.encode()) > MAX_SQL_BYTES or dialect not in DIALECTS:
        return {"resolution_complete": False, "subjects": [], "reason": "statement_scope_unavailable"}
    try:
        queries = parse(sql, read=dialect)
    except (ParseError, TokenError, RecursionError):
        return {"resolution_complete": False, "subjects": [], "reason": "statement_scope_unavailable"}
    if len(queries) != 1 or queries[0] is None or sum(1 for _ in queries[0].walk()) > MAX_AST_NODES:
        return {"resolution_complete": False, "subjects": [], "reason": "statement_scope_unavailable"}
    query = normalize_identifiers(queries[0], dialect=dialect)
    from sqlglot.optimizer.scope import Scope, traverse_scope
    from sqlglot.errors import OptimizeError

    complete = True
    physical = []
    local_nodes = []
    try:
        scopes = traverse_scope(query)
        if not scopes:
            return {"resolution_complete": False, "subjects": [], "reason": "statement_scope_unavailable"}
        pending = [scopes[-1]]
        seen = set()
        while pending:
            scope = pending.pop()
            if id(scope) in seen:
                continue
            seen.add(id(scope))
            for _, source in scope.selected_sources.values():
                if isinstance(source, Scope):
                    pending.append(source)
                    continue
                if not isinstance(source, exp.Table):
                    complete = False
                    continue
                physical.append((source.catalog, source.db, source.name))
            pending.extend(scope.subquery_scopes)
            pending.extend(scope.set_operation_scopes)
            # Traverse only reachable lexical scopes. Unused CTEs must not
            # fabricate table access, joins or aggregation evidence.
            expression = scope.expression
            local_nodes.extend(
                expression.walk(
                    prune=lambda node: (
                        isinstance(node, (exp.CTE, exp.Subquery))
                        or isinstance(node, exp.Query)
                        and node is not expression
                    )
                )
            )
    except (OptimizeError, ValueError, RecursionError):
        return {
            "resolution_complete": False,
            "subjects": [],
            "reason": "statement_scope_unavailable",
        }
    return {"resolution_complete": complete, "coordinates": sorted(set(physical)), "nodes": local_nodes}


def statement_coordinates(sql, *, dialect):
    """Exact reachable physical names; CTE names and unused CTEs are excluded."""
    parsed = _statement_scope(sql, dialect)
    return {key: value for key, value in parsed.items() if key != "nodes"}


def inspect_statement(sql, *, tables, dialect):
    """Describe the already executed statement without interpreting its truth."""
    from sqlglot import exp

    parsed = _statement_scope(sql, dialect)
    if "reason" in parsed:
        return parsed
    subjects = set()
    complete = parsed["resolution_complete"]
    for database, namespace, name in parsed["coordinates"]:
        matches = {
            uri
            for (catalogue, schema, table), uri in tables.items()
            if table == name
            and (not namespace or schema == namespace)
            and (not database or catalogue == database)
        }
        if len(matches) == 1:
            subjects.update(matches)
        else:
            complete = False
    local_nodes = parsed["nodes"]
    return {
        "resolution_complete": complete,
        "subjects": sorted(subjects),
        "join_count": sum(isinstance(node, exp.Join) for node in local_nodes),
        "aggregates": sorted(
            {node.sql_name().lower() for node in local_nodes if isinstance(node, exp.AggFunc)}
        ),
        "has_filter": any(isinstance(node, exp.Where) for node in local_nodes),
        "has_null_test": any(
            isinstance(node, exp.Is) and isinstance(node.expression, exp.Null) for node in local_nodes
        ),
        "statement_sha256": hashlib.sha256(sql.encode()).hexdigest(),
        "scope": "executed_statement_shape; no semantic or business validation inferred",
    }


def observe_joins(
    sql, *, tables, columns, dialect, operation, provenance_ref, origin="connector_observation"
):
    """Return complete per-join observations plus an explicit unsupported frontier."""
    from sqlglot import exp, parse
    from sqlglot.errors import ParseError, TokenError
    from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

    if not isinstance(sql, str) or len(sql.encode()) > MAX_SQL_BYTES:
        return [], ["sql_observation_size_exceeded"]
    dialect = dialect_name(dialect)
    if dialect not in DIALECTS:
        return [], ["sql_dialect_unavailable"]
    try:
        statements = parse(sql, read=dialect)
    except (ParseError, TokenError, RecursionError):
        return [], ["sql_observation_parse_failed"]
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        return [], ["single_select_required"]
    query = statements[0]
    if sum(1 for _ in query.walk()) > MAX_AST_NODES:
        return [], ["sql_observation_ast_exceeded"]
    query = normalize_identifiers(query, dialect=dialect)
    joins = query.args.get("joins") or []
    if len(joins) > MAX_JOINS:
        return [], ["sql_join_frontier_exceeded"]
    # Keep the complete population context, separate from reusable binary ON
    # predicates. A binary measurement never proves a whole ETL's exclusions.
    population = [
        {
            "kind": key,
            "sql": query.args[key].sql(dialect=dialect),
            "sha256": _digest(query.args[key].sql(dialect=dialect)),
        }
        for key in ("where", "having", "qualify", "limit", "offset", "group", "distinct")
        if query.args.get(key)
    ]
    population_context = {
        "schema_version": 1,
        "operation_ref": operation,
        "provenance_ref": provenance_ref,
        "origin": origin,
        "expression_sha256": hashlib.sha256(sql.encode()).hexdigest(),
        "clauses": population,
        "joins": [
            {
                "position": index,
                "sql": join.sql(dialect=dialect),
                "sha256": _digest(join.sql(dialect=dialect)),
            }
            for index, join in enumerate(joins)
        ],
    }
    roles = {}
    ctes = {
        item.alias_or_name
        for item in (query.args.get("with_").expressions if query.args.get("with_") else [])
    }

    def physical(node):
        if (
            not isinstance(node, exp.Table)
            or not isinstance(node.this, exp.Identifier)
            or (not node.db and not node.catalog and node.name in ctes)
            or any(value for key, value in node.args.items() if key not in {"this", "db", "catalog", "alias"})
        ):
            return None
        alias = node.args.get("alias")
        if alias is not None and (not isinstance(alias.this, exp.Identifier) or alias.args.get("columns")):
            return None
        matches = {
            uri
            for (database, namespace, name), uri in tables.items()
            if name == node.name
            and (not node.db or namespace == node.db)
            and (not node.catalog or database == node.catalog)
        }
        return (node.alias_or_name, matches.pop(), node) if len(matches) == 1 else None

    # Every physical source used by the complete population context is a
    # dependency, including tables inside lateral subqueries. A CTE label is
    # not a new source; its underlying tables are visited separately.
    source_resources = set()
    unresolved_sources = 0
    for table in query.find_all(exp.Table):
        if not table.db and not table.catalog and table.name in ctes:
            continue
        resolved = physical(table)
        if resolved:
            source_resources.add(resolved[1])
        else:
            unresolved_sources += 1
    from harness.data.sources import parse_resource

    population_context.update(
        source_resources=sorted(source_resources),
        sources=sorted({parse_resource(uri)[0] for uri in source_resources}),
        source_resolution_complete=unresolved_sources == 0,
        unresolved_source_count=unresolved_sources,
    )
    population_ref = _digest(population_context)

    base = query.args.get("from_")
    if base is not None:
        first = physical(base.this)
        if first:
            roles[first[0]] = first
    observed = []
    for position, join in enumerate(joins):
        target = physical(join.this)
        record = {
            "operation": operation,
            "position": position,
            "status": "blocked",
            "definition": None,
            "origin": origin,
            "predicate_complete": False,
            "limitations": [],
            "provenance": {
                "ref": provenance_ref,
                "expression_sha256": hashlib.sha256(sql.encode()).hexdigest(),
                "scope": "join_on",
            },
        }
        reason = None
        if target is None:
            reason = "join_target_not_an_unambiguous_physical_dataset"
        elif target[0] in roles:
            reason = "duplicate_sql_role"
        elif join.args.get("method") or any(
            value for key, value in join.args.items() if key not in {"this", "on", "using", "side", "kind"}
        ):
            reason = "unsupported_join_modifier"
        else:
            on = join.args.get("on")
            using = join.args.get("using")
            source = None
            if using:
                owners = []
                for column in using:
                    if not isinstance(column, exp.Identifier):
                        break
                    candidates = [
                        role for role, (_, uri, _) in roles.items() if column.name in columns.get(uri, set())
                    ]
                    if len(roles) == 1:
                        candidates = list(roles)
                    if len(candidates) != 1:
                        break
                    owners.append(candidates[0])
                if len(owners) != len(using) or len(set(owners)) != 1:
                    reason = "using_left_role_is_ambiguous"
                else:
                    source = roles[owners[0]]
                    terms = [
                        exp.EQ(
                            this=exp.column(column.name, table=source[0]),
                            expression=exp.column(column.name, table=target[0]),
                        )
                        for column in using
                    ]
                    on = terms[0]
                    for term in terms[1:]:
                        on = exp.and_(on, term)
            elif on is not None:
                referenced = {column.table for column in on.find_all(exp.Column)}
                sources = referenced - {target[0]}
                if len(sources) == 1 and sources <= set(roles) and target[0] in referenced:
                    source = roles[next(iter(sources))]
                else:
                    reason = "complete_predicate_requires_more_than_two_resolved_roles"
            else:
                reason = "explicit_join_predicate_required"
            if source is not None and reason is None:
                # SQL's NOT boolean-column is exactly column = FALSE, including
                # NULL's three-valued behavior. No arbitrary expression is run.
                def boolean(node):
                    if isinstance(node, exp.Not) and isinstance(node.this, exp.Column):
                        return exp.EQ(this=node.this.copy(), expression=exp.false())
                    return node

                on = on.copy().transform(boolean)

                def translate(predicate):
                    isolated = exp.Select(expressions=[exp.Star()]).from_(source[2].copy())
                    isolated.set(
                        "joins",
                        [
                            exp.Join(
                                this=target[2].copy(),
                                on=predicate,
                                side=join.args.get("side"),
                                kind=join.args.get("kind"),
                            )
                        ],
                    )
                    return observe_sql_relations(
                        isolated.sql(dialect=dialect),
                        tables=tables,
                        dialect=dialect,
                        operation=f"{operation}:join:{position}",
                        provenance_ref=provenance_ref,
                    )

                definitions, observation = translate(on)
                if len(definitions) != 1:
                    reason = (observation.get("reasons") or ["complete_predicate_unrepresentable"])[0]
                else:
                    pair_predicates = []
                    unresolved = []
                    where = query.args.get("where")
                    if where is not None:
                        terms = []
                        stack = [where.this]
                        while stack:
                            term = stack.pop()
                            if isinstance(term, exp.And):
                                stack.extend((term.expression, term.this))
                            else:
                                terms.append(term)
                        for term in terms:
                            referenced = {column.table for column in term.find_all(exp.Column)}
                            metadata = {
                                "sql": term.sql(dialect=dialect),
                                "sha256": _digest(term.sql(dialect=dialect)),
                                "foreign_roles": sorted(referenced - {source[0], target[0]}),
                            }
                            if referenced and referenced <= {source[0], target[0]}:
                                updated = exp.and_(on.copy(), term.copy().transform(boolean))
                                complete, _ = translate(updated)
                                if len(complete) == 1:
                                    on = updated
                                    definitions = complete
                                    pair_predicates.append({**metadata, "status": "included_in_definition"})
                                    if join.args.get("side") == "LEFT":
                                        unresolved.append(
                                            {
                                                **metadata,
                                                "reason": "outer_join_population_not_represented_by_on",
                                            }
                                        )
                                    continue
                                metadata["reason"] = "pair_population_expression_unrepresentable"
                            else:
                                metadata["reason"] = "population_requires_other_roles_or_explicit_scope"
                            unresolved.append(metadata)
                    for clause in population:
                        if clause["kind"] != "where":
                            unresolved.append({**clause, "reason": "whole_query_modifier"})
                    if len(joins) > 1:
                        unresolved.append(
                            {
                                "reason": "other_join_population_effects",
                                "other_join_positions": [
                                    index for index in range(len(joins)) if index != position
                                ],
                            }
                        )
                    definition = deepcopy(definitions[0]["definition"])
                    definition["provenance"] = {
                        "ref": f"{provenance_ref}:join:{position}",
                        "method": "observed",
                    }
                    if unresolved:
                        definition["description"] = GENERIC_SCOPE_DESCRIPTION
                    record.update(
                        status="observed",
                        definition=definition,
                        predicate_complete=True,
                        join_type=definitions[0]["join_type"],
                        source=source[1],
                        target=target[1],
                        source_alias=source[0],
                        target_alias=target[0],
                        id=relation_key(definition),
                        predicate_key=predicate_key(definition),
                        semantic_scope="binary_join_predicate_only",
                        population_scope_ref=population_ref,
                        population_status="unresolved" if unresolved else "represented_in_binary_definition",
                        population_context=population_context,
                        pair_predicates=pair_predicates,
                        unresolved_population_predicates=unresolved,
                    )
        if reason:
            record["limitations"] = [reason]
        observed.append(record)
        # A blocked predicate must not hide a physical alias from subsequent
        # independent predicates. It does not make its own relation executable.
        if target and target[0] not in roles:
            roles[target[0]] = target
    return observed, []
