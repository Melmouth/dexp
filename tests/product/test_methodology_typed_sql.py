"""Typed connector SQL feeds the existing review without claiming measurements."""

from copy import deepcopy
import hashlib

import pytest

from harness.connectors import sql as sql_connector
from harness.data.sources import Source
from harness.graph import SIGNAL_KEY
from harness.product.methodology_observations import CatalogEvidence

from test_methodology_observations import (
    PURCHASE_SQL,
    RECEIPT_SQL,
    base_system,  # noqa: F401
    buyer_system,  # noqa: F401
    review,
    system,  # noqa: F401
)


def expression(sql, *, role="result", name="deployed_definition"):
    return {
        "language": "sql",
        "expression": sql,
        "expression_sha256": hashlib.sha256(sql.encode()).hexdigest(),
        "name": name,
        "source_ref": "fixture:deployed:" + name,
        "role": role,
    }


def publish(buyer_system, expressions, *, scalar=None):
    _, _, data, _, operations = buyer_system
    snapshot = data.graph_store.get_snapshot("business", "methodology-fixture").to_dict()
    snapshot["snapshot_id"] = "typed-sql"
    snapshot["observed_at"] = sql_connector.utc_now()
    node = next(item for item in snapshot["nodes"] if item["id"] == operations[0])
    node["properties"] = {
        SIGNAL_KEY: {"version": 1, "operation": {"kind": "view_definition"}},
        "expressions": expressions,
    }
    if scalar:
        node["properties"].update(expression=scalar, language="sql")
    data.ingest(snapshot)
    return operations[0], snapshot


def test_result_expression_keeps_complete_relations_and_exact_provenance_without_source_query(buyer_system, monkeypatch):
    selected = expression(PURCHASE_SQL)
    operation, snapshot = publish(
        buyer_system,
        [expression(RECEIPT_SQL, role="precondition", name="check"), selected],
        scalar="SELECT 1",  # A typed result is authoritative over the scalar fallback.
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("Reviewing catalogued SQL must not contact the source")

    monkeypatch.setattr(Source, "connect", forbidden)
    observed = review(buyer_system, "Vérifie les attributions des achats.")
    relations = [item for item in observed["relations"] if item["operation"] == operation]
    assert len(relations) == 3
    assert all(item["status"] == "observed" for item in relations)
    for item in relations:
        assert item["definition"]["cardinality"] == "unknown"
        assert item["expression_selection"] == {
            "expression_index": 1,
            "expression_sha256": selected["expression_sha256"],
            "name": selected["name"],
            "source_ref": selected["source_ref"],
            "connector": "business",
            "snapshot_id": snapshot["snapshot_id"],
            "observed_at": snapshot["observed_at"],
        }
        pointer = item["definition"]["provenance"]["ref"]
        assert operation + "@typed-sql:expressions:1:sha256:" + selected["expression_sha256"] in pointer
    checks = [item for item in observed["empirical_checks"] if item["kind"] == "relation_structure_coverage_multiplicity"]
    assert len(checks) == 4 and all(item["status"] == "required" for item in checks)
    assert observed["annotation_review"]["support_basis"] == "recorded_transformation_or_metadata"
    authority, _, _, binding, _ = buyer_system
    ctx = authority.context("alice", "space", binding["session_id"], binding["task_id"], "model")
    with authority.service("space")._db(ctx) as db:
        assert db.execute("SELECT COUNT(*) FROM knowledge_objects").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM knowledge_assistance").fetchone()[0] == 0


@pytest.mark.parametrize("role", ["unknown", "command", "precondition", "postcondition", None])
def test_unconfirmed_result_never_falls_back_to_scalar_sql(buyer_system, role):
    typed = expression(PURCHASE_SQL, role=role)
    if role is None:
        typed.pop("role")
    operation, _ = publish(buyer_system, [typed], scalar=PURCHASE_SQL)
    observed = review(buyer_system, "Documente le schéma sans interroger les données.")
    assert not any(item["operation"] == operation for item in observed["relations"])
    assert {"operation": operation, "reason": "sql_result_role_unconfirmed"} in observed["frontier"]


def test_multiple_results_are_unmapped_not_falsely_conflicting_or_merged(buyer_system):
    operation, _ = publish(
        buyer_system,
        [expression(PURCHASE_SQL), expression(RECEIPT_SQL, name="other_result")],
        scalar=PURCHASE_SQL,
    )
    observed = review(buyer_system, "Documente le schéma sans interroger les données.")
    assert not any(item["operation"] == operation for item in observed["relations"])
    assert {"operation": operation, "reason": "multiple_result_expressions_unmapped"} in observed["frontier"]
    assert observed["operation_inspections"][operation]["arguments"] == {"processor_id": operation}


def test_conflicting_observations_remain_conflicting_after_a_third_producer(buyer_system):
    from dataclasses import replace

    authority, _, data, binding, operations = buyer_system
    operation, snapshot = publish(buyer_system, [expression(PURCHASE_SQL)])
    from test_methodology_catalog_resolution import Recorded

    for index, sql in enumerate((RECEIPT_SQL, PURCHASE_SQL)):
        source = "other" + str(index)
        data.connector_registry.bind(Recorded(source))
        copied = deepcopy(snapshot)
        copied.update(connector=source, snapshot_id=source, observed_at=sql_connector.utc_now(), complete=False)
        copied["nodes"] = [item for item in copied["nodes"] if item["id"] == operation]
        copied["nodes"][0]["properties"]["expressions"] = [expression(sql)]
        copied["edges"] = []
        data.ingest(copied)
    ctx = authority.context("alice", "space", binding["session_id"], binding["task_id"], "model")
    ctx = replace(ctx, sources=ctx.sources | {"other0", "other1"})
    evidence = CatalogEvidence(data, ctx, {operations[0]})
    assert evidence.operations[operation] == {"id": operation, "conflict": True}
