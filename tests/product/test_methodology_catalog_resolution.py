"""Indexed, authorized subjects are independent of unrelated catalogue volume."""

from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3

from harness.data import DataService, Source
from harness.graph import GraphSnapshot, Node, Provenance
from harness.knowledge import KnowledgeContext, install_schema, knowledge_scope
from harness.product.methodology_observations import CatalogEvidence
from harness.relations.observations import inspect_statement, statement_coordinates


class Recorded:
    capabilities = frozenset({"discover"})

    def __init__(self, name):
        self.name = name

    def discover(self):
        raise AssertionError("Catalogue resolution must not contact a source")


def catalogue(tmp_path):
    source = tmp_path / "source.sqlite3"
    with sqlite3.connect(source) as db:
        db.executescript(
            "CREATE TABLE zz_orders(id INTEGER PRIMARY KEY); CREATE TABLE zz_partners(id INTEGER PRIMARY KEY)"
        )
    data = DataService(
        tmp_path / "catalogue", [Source("business", "sqlite", str(source))], connectors=[Recorded("other")]
    )
    data.refresh("business")
    with data._connect() as db:
        install_schema(db)
        db.executemany(
            "INSERT INTO resources(id,source,namespace,name,columns_json,observed_at,kind,metadata_json) VALUES(?,?,?,?,?,?,?,?)",
            [
                (
                    f"data://business/main/a{i:05}",
                    "business",
                    "main",
                    f"a{i:05}",
                    "[]",
                    "2026-01-01T00:00:00+00:00",
                    "dataset",
                    "{}",
                )
                for i in range(5005)
            ],
        )
    actor = KnowledgeContext(
        "t", "w", "a", frozenset({"business"}), frozenset({"knowledge.consult"}), caller="model"
    )
    return data, actor


def test_table_after_five_thousand_others_resolves_by_index_without_loading_catalogue(tmp_path, monkeypatch):
    data, actor = catalogue(tmp_path)
    statements = []
    original = data._connect

    @contextmanager
    def traced():
        with original() as db:
            db.set_trace_callback(statements.append)
            yield db

    monkeypatch.setattr(data, "_connect", traced)
    sql = "SELECT COUNT(*) FROM zz_orders"
    evidence = CatalogEvidence(data, actor, set(), statements=[(sql, "sqlite")])
    assert set(evidence.datasets) == {"data://business/main/zz_orders"}
    observed = inspect_statement(sql, tables=evidence.tables, dialect="sqlite")
    assert observed["resolution_complete"] and observed["subjects"] == ["data://business/main/zz_orders"]
    assert not evidence.limits
    selects = [value for value in statements if value.startswith("SELECT r.* FROM resources")]
    assert len(selects) == 1 and "r.name='zz_orders'" in selects[0]
    with original() as db:
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + selects[0])]
    assert any("SEARCH r USING INDEX methodology_resource_name (name=?" in detail for detail in plan)
    assert not any("SCAN r" in detail for detail in plan)


def test_explicit_uri_and_logical_coordinate_do_not_depend_on_global_order(tmp_path):
    data, actor = catalogue(tmp_path)
    uri = "data://business/main/zz_partners"
    evidence = CatalogEvidence(
        data, actor, {uri}, arguments={"db": "business", "schema": "main", "table": "zz_partners"}
    )
    assert set(evidence.datasets) == {uri}
    assert evidence.explicit_subject({"db": "business", "schema": "main", "table": "zz_partners"}) == {uri}
    assert evidence.subjects()[0]["resource"] == uri


def test_visible_physical_aliases_remain_ambiguous_and_hidden_aliases_do_not_leak(tmp_path):
    from dataclasses import replace

    data, actor = catalogue(tmp_path)
    with data._connect() as db:
        db.execute(
            "INSERT INTO resources(id,source,namespace,name,columns_json,observed_at,kind,metadata_json) VALUES(?,?,?,?,?,?,?,?)",
            (
                "data://other/main/zz_orders",
                "other",
                "main",
                "zz_orders",
                "[]",
                "2026-01-01T00:00:00+00:00",
                "dataset",
                "{}",
            ),
        )
    sql = "SELECT * FROM main.zz_orders"
    restricted = CatalogEvidence(data, actor, set(), statements=[(sql, "sqlite")])
    assert inspect_statement(sql, tables=restricted.tables, dialect="sqlite")["resolution_complete"]
    broad = CatalogEvidence(
        data, replace(actor, sources=frozenset({"business", "other"})), set(), statements=[(sql, "sqlite")]
    )
    assert set(broad.datasets) == {"data://business/main/zz_orders", "data://other/main/zz_orders"}
    assert ("", "main", "zz_orders") in broad.ambiguous_coordinates
    assert not inspect_statement(sql, tables=broad.tables, dialect="sqlite")["resolution_complete"]


def test_operation_reference_loads_only_its_actual_sql_inputs_and_common_urn_rights(tmp_path):
    data, actor = catalogue(tmp_path)
    p = Provenance("fixture:operation")
    operation = Node(
        "urn:operation:lookup",
        "operation",
        "lookup",
        properties={
            "language": "sql",
            "expression": "SELECT o.id,p.id FROM main.zz_orders o JOIN main.zz_partners p ON o.id=p.id",
        },
        provenance=p,
    )
    # Exact referenced operation without graph edges still resolves its actual
    # physical names; no dependency edge is required or invented as a join.
    data.ingest(
        GraphSnapshot(
            "business", "operation", datetime.now(timezone.utc).isoformat(), (operation,), (), complete=False
        ).to_dict()
    )
    evidence = CatalogEvidence(data, actor, {operation.id})
    assert set(evidence.datasets) == {"data://business/main/zz_orders", "data://business/main/zz_partners"}
    assert list(evidence.operations) == [operation.id]
    data.ingest(
        GraphSnapshot("other", "merged", datetime.now(timezone.utc).isoformat(), (operation,), ()).to_dict()
    )
    blocked = CatalogEvidence(data, actor, {operation.id})
    assert not blocked.operations and not blocked.datasets


def test_authorized_urn_column_resolves_only_its_explicit_observed_parent(tmp_path):
    data, actor = catalogue(tmp_path)
    column = Node(
        "urn:column:logical",
        "column",
        "id",
        "domain",
        {"dataset": "data://business/main/zz_orders"},
        Provenance("fixture:logical"),
    )
    data.ingest(
        GraphSnapshot(
            "business", "logical", datetime.now(timezone.utc).isoformat(), (column,), (), complete=False
        ).to_dict()
    )
    evidence = CatalogEvidence(data, actor, {column.id})
    assert evidence.subjects()[0]["resource"] == "data://business/main/zz_orders"
    assert len(evidence.tables) == 1
    with knowledge_scope(actor):
        assert data.describe(column.id)["resource"] == column.id


def test_shared_sql_coordinate_parser_preserves_reachable_cte_union_and_quoted_names():
    sql = 'WITH unused AS (SELECT * FROM hidden), chosen AS (SELECT * FROM "Main"."Orders") SELECT * FROM chosen UNION ALL SELECT * FROM main.partners'
    result = statement_coordinates(sql, dialect="postgres")
    assert result["resolution_complete"]
    assert result["coordinates"] == [("", "Main", "Orders"), ("", "main", "partners")]


def test_truncated_unqualified_alias_set_never_becomes_a_unique_coordinate(tmp_path):
    data, actor = catalogue(tmp_path)
    with data._connect() as db:
        db.executemany(
            "INSERT INTO resources(id,source,namespace,name,columns_json,observed_at,kind,metadata_json) VALUES(?,?,?,?,?,?,?,?)",
            [
                (
                    f"data://business/s{i:03}/shared",
                    "business",
                    f"s{i:03}",
                    "shared",
                    "[]",
                    "2026-01-01T00:00:00+00:00",
                    "dataset",
                    "{}",
                )
                for i in range(257)
            ],
        )
    sql = "SELECT * FROM shared"
    evidence = CatalogEvidence(data, actor, set(), statements=[(sql, "sqlite")])
    assert "coordinate_alias_resolution_frontier" in evidence.limits
    assert evidence.tables == {}
    assert not inspect_statement(sql, tables=evidence.tables, dialect="sqlite")["resolution_complete"]
