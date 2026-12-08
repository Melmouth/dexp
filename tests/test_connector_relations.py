"""Complete relation observations remain portable, bounded and non-executing."""

from copy import deepcopy
import hashlib
import json

import pytest

from harness.connectors import DbtConnector, MetadataSnapshotConnector, SqlConnector, default_registry
from harness.connectors import postgres
from harness.connectors.relation_observations import MAX_SQL_BYTES, observe_sql_relations
from harness.data.sources import Source
from harness.graph import Edge, GraphSnapshot, Node, Provenance
from harness.relations import validate_definition
from harness.relations.models import validate_predicate


ORDER = "data://landing/raw/orders"
SUPPLIER = "data://landing/raw/suppliers"
TABLES = {("warehouse", "raw", "orders"): ORDER, ("warehouse", "raw", "suppliers"): SUPPLIER}
SQL = """SELECT "Purchasing buyer".id FROM "warehouse"."raw"."orders" AS "Purchasing buyer"
LEFT JOIN raw.suppliers AS "S" ON "Purchasing buyer".supplier_id = "S".supplier_id
AND "S".organisation_id = "Purchasing buyer".organisation_id
AND "Purchasing buyer".ordered_at >= "S".valid_from
AND ("Purchasing buyer".ordered_at < "S".valid_to OR "S".valid_to IS NULL)
AND "S".deleted = FALSE"""


def observe(sql=SQL, **kwargs):
    return observe_sql_relations(
        sql,
        tables=TABLES,
        dialect="postgres",
        operation="model.example.orders",
        provenance_ref="fixture:artifact",
        **kwargs,
    )


def declaration():
    return {
        "schema_version": 1,
        "name": "supplier in ordering organisation",
        "source": ORDER,
        "target": SUPPLIER,
        "keys": [
            {"source": "supplier_id", "target": "supplier_id"},
            {"source": "organisation_id", "target": "organisation_id"},
        ],
        "provenance": {"ref": "fixture:client-declaration", "method": "declared"},
    }


def dbt(tmp_path, sql=SQL, *, declarations=None, **kwargs):
    sources = {
        f"source.example.{name}": {
            "unique_id": f"source.example.{name}",
            "resource_type": "source",
            "name": name,
            "database": "warehouse",
            "schema": "raw",
            "identifier": name,
        }
        for name in ("orders", "suppliers")
    }
    model = {
        "unique_id": "model.example.result",
        "resource_type": "model",
        "name": "result",
        "database": "warehouse",
        "schema": "mart",
        "alias": "result",
        "config": {"materialized": "table"},
        "depends_on": {"nodes": list(sources)},
        "compiled_code": sql,
    }
    if declarations is not None:
        model["meta"] = {"harness": {"relations": declarations}}
    payload = {
        "metadata": {
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/manifest/v12.json",
            "generated_at": "2026-01-01T00:00:00Z",
            "project_name": "fixture",
            "adapter_type": "postgres",
        },
        "nodes": {"model.example.result": model},
        "sources": sources,
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(payload))
    return DbtConnector(
        "etl",
        path,
        mappings=[
            {"database": "warehouse", "schema": "raw", "source": "landing"},
            {"database": "warehouse", "schema": "mart", "source": "analytics"},
        ],
        **kwargs,
    )


def test_composite_and_temporal_and_deletion_conditions_are_preserved_with_quoted_roles():
    definitions, observation = observe()
    assert observation["status"] == "supported"
    assert observation["scope"] == "join_on"
    assert observation["expression_sha256"] == hashlib.sha256(SQL.encode()).hexdigest()
    (item,) = definitions
    value = item["definition"]
    assert item["join_type"] == "left"
    assert (item["source_alias"], item["target_alias"]) == ("Purchasing buyer", "S")
    assert value["source_role"].startswith("role_") and value["target_role"] == "S"
    assert value["source"] == ORDER and value["target"] == SUPPLIER
    assert value["keys"] == [
        {"source": "organisation_id", "target": "organisation_id"},
        {"source": "supplier_id", "target": "supplier_id"},
    ]
    expected = {
        "all": [
            {
                "op": "gte",
                "left": {"side": "source", "column": "ordered_at"},
                "right": {"side": "target", "column": "valid_from"},
            },
            {
                "any": [
                    {
                        "op": "lt",
                        "left": {"side": "source", "column": "ordered_at"},
                        "right": {"side": "target", "column": "valid_to"},
                    },
                    {"op": "is_null", "operand": {"side": "target", "column": "valid_to"}},
                ]
            },
            {
                "op": "eq",
                "left": {"side": "target", "column": "deleted"},
                "right": {"type": "boolean", "value": False},
            },
        ]
    }
    assert value["conditions"] == validate_predicate(expected)
    assert value["temporal"] is None  # No heuristic rewrite of the interval.
    assert value["cardinality"] == "unknown" and value["target_grain"] == []


@pytest.mark.parametrize(
    "tail",
    [
        "WHERE o.active = TRUE",
        "GROUP BY o.id",
        "LIMIT 5",
        "ORDER BY o.id",
        "UNION SELECT o.id FROM raw.orders o",
    ],
)
def test_context_filters_and_query_modifiers_never_publish_a_partial_relation(tail):
    definitions, observation = observe(
        "SELECT o.id FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id " + tail
    )
    assert definitions == [] and observation["status"] == "unsupported"
    assert observation["reasons"]


@pytest.mark.parametrize(
    "sql",
    [
        "WITH o AS (SELECT * FROM raw.orders) SELECT * FROM o JOIN raw.suppliers s ON o.id=s.id",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s USING (supplier_id)",
        "SELECT * FROM raw.orders o NATURAL JOIN raw.suppliers s",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON coalesce(o.id,0)=s.id",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id OR s.active=TRUE",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON id=s.id",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id AND s.price=0.1",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id AND s.price=1e999999",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id AND s.deleted IS FALSE",
        "SELECT * FROM raw.orders o RIGHT JOIN raw.suppliers s ON o.id=s.id",
        "SELECT * FROM raw.orders o JOIN missing.suppliers s ON o.id=s.id",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id; DELETE FROM raw.orders",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id JOIN raw.orders x ON abs(x.id)=s.id",
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id JOIN raw.orders x ON x.id=s.id AND x.org=o.org",
        "SELECT (SELECT id FROM raw.orders) FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id",
        "not valid SQL [",
    ],
)
def test_unsupported_sql_retains_observation_but_no_executable_subset(sql):
    definitions, observation = observe(sql)
    assert definitions == []
    assert observation["status"] == "unsupported"
    assert observation["expression_sha256"] == hashlib.sha256(sql.encode()).hexdigest()
    assert observation["provenance"]["ref"] == "fixture:artifact"


def test_null_negation_and_untrusted_literals_are_structured_data():
    definitions, _ = observe(
        "SELECT * FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id "
        "AND s.deleted_at IS NOT NULL AND s.note='x''; DROP TABLE orders; --'"
    )
    value = definitions[0]["definition"]["conditions"]["all"]
    assert {"op": "is_not_null", "operand": {"side": "target", "column": "deleted_at"}} in value
    assert any(
        item.get("right") == {"type": "string", "value": "x'; DROP TABLE orders; --"} for item in value
    )


def test_self_join_roles_and_multiple_relations_are_distinct():
    items, observation = observe(
        "SELECT * FROM raw.orders buyer JOIN raw.orders manager ON buyer.manager_id=manager.id "
        "JOIN raw.orders owner ON buyer.owner_id=owner.id"
    )
    assert observation["relation_count"] == 2
    assert all(i["definition"]["source"] == i["definition"]["target"] == ORDER for i in items)
    assert {i["definition"]["target_role"] for i in items} == {"manager", "owner"}
    assert len({i["definition"]["name"] for i in items}) == 2


def test_missing_dialect_and_ambiguous_dependencies_fail_closed():
    args = dict(operation="fixture", provenance_ref="fixture:artifact")
    for tables, dialect in [
        (TABLES, None),
        ({**TABLES, ("other", "raw", "orders"): "data://other/raw/orders"}, "postgres"),
    ]:
        items, observation = observe_sql_relations(
            "SELECT * FROM raw.orders o JOIN raw.suppliers s ON o.id=s.id",
            tables=tables,
            dialect=dialect,
            **args,
        )
        assert items == [] and observation["status"] == "unsupported"


def test_extraction_size_is_bounded():
    items, observation = observe(" " * (MAX_SQL_BYTES + 1))
    assert items == [] and "byte limit" in observation["reasons"][0]


def test_dbt_graph_retains_full_definition_and_source_sql_without_querying(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Artifact ingestion must never query or execute a source")

    monkeypatch.setattr(Source, "connect", forbidden)
    connector = dbt(tmp_path, include_sql=True, extract_relations=True)
    first, replay = connector.discover(), connector.discover()
    assert first.canonical_json() == replay.canonical_json()
    (join,) = [edge for edge in first.edges if edge.kind == "join"]
    assert join.properties["relation_definition"]["conditions"]
    assert join.properties["source_alias"] == "Purchasing buyer"
    (operation,) = [node for node in first.nodes if node.kind == "operation"]
    assert operation.properties["expression"] == SQL
    assert operation.properties["relation_observation"]["status"] == "supported"
    assert len([edge for edge in first.edges if edge.kind == "reads"]) == 2


def test_dbt_unsupported_sql_retains_dependencies_expression_and_reason(tmp_path):
    sql = SQL.replace('"S".deleted = FALSE', 'COALESCE("S".deleted, FALSE) = FALSE')
    snapshot = dbt(tmp_path, sql, include_sql=True, extract_relations=True).discover()
    assert not any(edge.kind == "join" for edge in snapshot.edges)
    (operation,) = [node for node in snapshot.nodes if node.kind == "operation"]
    assert operation.properties["expression"] == sql
    assert operation.properties["relation_observation"]["status"] == "unsupported"
    assert len([edge for edge in snapshot.edges if edge.kind == "reads"]) == 2


def test_dbt_filtered_relation_uses_shared_domain_and_keeps_outer_population_scope(tmp_path):
    sql = SQL + ' WHERE "S".active = TRUE'
    snapshot = dbt(tmp_path, sql, include_sql=True, extract_relations=True).discover()
    (join,) = [edge for edge in snapshot.edges if edge.kind == "join"]
    assert join.properties["population_scope_unresolved"] is True
    (operation,) = [node for node in snapshot.nodes if node.kind == "operation"]
    reference = join.properties["population_scope_ref"]
    context = operation.properties["relation_population_contexts"][reference]
    assert context["source_resolution_complete"] is True
    assert {clause["kind"] for clause in context["clauses"]} == {"where"}
    assert "active" in str(join.properties["relation_definition"]["conditions"])


def test_explicit_canonical_declarations_work_without_sql_disclosure(tmp_path):
    snapshot = dbt(tmp_path, declarations=[declaration()]).discover()
    (join,) = [edge for edge in snapshot.edges if edge.kind == "join"]
    assert join.to_dict()["properties"]["relation_definition"] == validate_definition(declaration())
    assert SQL not in snapshot.canonical_json()
    assert join.properties["type"] == "declared_relation"


@pytest.mark.parametrize("change", ["endpoint", "provenance", "unknown_property", "duplicate"])
def test_invalid_explicit_declarations_fail_before_any_snapshot(tmp_path, change):
    value = declaration()
    if change == "endpoint":
        value["target"] = "data://landing/raw/undeclared"
    elif change == "provenance":
        value["provenance"]["method"] = "observed"
    elif change == "unknown_property":
        value["sql"] = "DROP TABLE orders"
    values = [value, deepcopy(value)] if change == "duplicate" else [value]
    with pytest.raises(ValueError):
        dbt(tmp_path, declarations=values).discover()


@pytest.mark.parametrize(
    "settings",
    [
        {"extract_relations": True},
        {"extract_relations": "true"},
        {"sql_dialect": "not_a_dialect"},
        {"sql_dialect": None},
    ],
)
def test_relation_configuration_is_explicit(tmp_path, settings):
    with pytest.raises(ValueError):
        default_registry().create(
            "etl",
            {
                "driver": "dbt",
                "location": "manifest.json",
                "mappings": [{"database": "warehouse", "schema": "raw", "source": "landing"}],
                **settings,
            },
            tmp_path,
        )


def test_postgres_composite_fk_uses_complete_observed_definition(monkeypatch):
    monkeypatch.setattr(
        postgres,
        "collect",
        lambda source, *, include_view_sql=False: (
            {"orders": {"columns": []}},
            [
                (
                    "order_supplier_fk",
                    "orders",
                    "crm",
                    "suppliers",
                    ["supplier_id", "organisation_id"],
                    ["id", "organisation_id"],
                    False,
                    "s",
                    "a",
                    "a",
                )
            ],
            [],
        ),
    )
    snapshot = SqlConnector(
        Source("landing", "postgres", "UNSET_DSN", "raw"), schema_sources={"crm": "crm"}
    ).discover()
    (join,) = [edge for edge in snapshot.edges if edge.kind == "join"]
    value = join.to_dict()["properties"]["relation_definition"]
    assert value["source"] == ORDER and value["target"] == "data://crm/crm/suppliers"
    assert len(value["keys"]) == 2
    assert value["provenance"] == {"method": "observed", "ref": ORDER + "#order_supplier_fk"}
    assert value["conditions"] is None and value["temporal"] is None
    assert value["cardinality"] == "unknown" and not join.properties["validated"]


@pytest.mark.parametrize("change", [None, "source", "unknown_property", "kind"])
def test_snapshot_validates_canonical_relations_against_graph_endpoints(tmp_path, change):
    definition = declaration()
    if change == "source":
        definition["source"] = SUPPLIER
    elif change == "unknown_property":
        definition["sql"] = "arbitrary expression"
    provenance = Provenance("fixture:relation")
    nodes = (
        Node(ORDER, "dataset", "orders", "raw", provenance=provenance),
        Node(SUPPLIER, "dataset", "suppliers", "raw", provenance=provenance),
    )
    edge = Edge(
        "urn:fixture:join",
        ORDER,
        SUPPLIER,
        "lineage" if change == "kind" else "join",
        {"relation_definition": definition},
        Provenance("fixture:relation"),
    )
    snapshot = GraphSnapshot("flow", "v1", "2026-01-01T00:00:00Z", nodes, (edge,))
    path = tmp_path / "snapshot.json"
    path.write_text(snapshot.canonical_json())
    connector = MetadataSnapshotConnector("flow", path)
    if change:
        with pytest.raises(ValueError):
            connector.discover()
    else:
        (observed,) = connector.discover().edges
        assert observed.to_dict()["properties"]["relation_definition"] == validate_definition(declaration())
