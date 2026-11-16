"""Operator oracle equivalences preserve full SQL three-valued predicates."""

from copy import deepcopy

import pytest

from tools.qualify_methodology_behavior import equivalent_relation, inspect_knowledge, GateError


def column(side, name):
    return {"side": side, "column": name}


def relation():
    return {
        "schema_version": 1,
        "source": "data://qa/main/orders",
        "target": "data://qa/main/suppliers",
        "keys": [
            {"source": "supplier_id", "target": "supplier_id"},
            {"source": "organization_id", "target": "organization_id"},
        ],
        "source_grain": ["order_id"],
        "target_grain": ["supplier_sk"],
        "cardinality": "N:1",
        "conditions": {
            "op": "eq",
            "left": column("target", "is_deleted"),
            "right": {"type": "integer", "value": 0},
        },
        "temporal": {
            "at": column("source", "order_date"),
            "start": column("target", "valid_from"),
            "end": column("target", "valid_to"),
            "start_inclusive": True,
            "end_inclusive": False,
            "open_start": False,
            "open_end": True,
        },
    }


def expanded():
    value = relation()
    value["temporal"] = None
    value["conditions"] = {
        "all": [
            {
                "any": [
                    {"op": "is_null", "operand": column("target", "valid_to")},
                    {
                        "op": "gt",
                        "left": column("target", "valid_to"),
                        "right": column("source", "order_date"),
                    },
                ]
            },
            {"op": "lte", "left": column("target", "valid_from"), "right": column("source", "order_date")},
            value["conditions"],
        ]
    }
    value["keys"].reverse()
    return value


def test_commutative_keys_and_full_explicit_temporal_predicates_are_equivalent():
    assert equivalent_relation(expanded(), relation(), dialect="sqlite")
    assert equivalent_relation(relation(), expanded(), dialect="sqlite")
    value = expanded()
    value["conditions"]["all"].reverse()
    assert equivalent_relation(value, relation(), dialect="sqlite")


@pytest.mark.parametrize(
    "mutation", ["key", "start", "closed_end", "null_end", "deleted", "or", "grain", "cardinality"]
)
def test_no_lost_key_bound_deletion_grain_or_broader_alternative_is_admitted(mutation):
    value = relation()
    if mutation == "key":
        value["keys"].pop()
    elif mutation == "start":
        value["temporal"]["start_inclusive"] = False
    elif mutation == "closed_end":
        value["temporal"]["end_inclusive"] = True
    elif mutation == "null_end":
        value["temporal"]["open_end"] = False
    elif mutation == "deleted":
        value["conditions"] = None
    elif mutation == "or":
        value = expanded()
        value["conditions"] = {"any": value["conditions"]["all"]}
    elif mutation == "grain":
        value["source_grain"] = []
    else:
        value["cardinality"] = "unknown"
    assert not equivalent_relation(value, relation(), dialect="sqlite")


def test_boolean_false_and_integer_zero_are_equivalent_only_in_sqlite():
    value = relation()
    value["conditions"]["right"] = {"type": "boolean", "value": False}
    assert equivalent_relation(value, relation(), dialect="sqlite")
    assert not equivalent_relation(value, relation(), dialect="postgres")


def test_versioned_knowledge_oracle_checks_semantics_without_changing_human_decisions():
    oracle = {"relation_equivalence_version": 1, "sql_dialect": "sqlite", "relations": [relation()]}
    item = {"kind": "relation", "status": "proposed", "certification_status": "none", "content": expanded()}
    inspect_knowledge([item], oracle)
    item["content"]["keys"].pop()
    with pytest.raises(GateError, match="complete_reusable_relation_missing"):
        inspect_knowledge([item], oracle)
    item["content"] = expanded()
    item["status"] = "accepted"
    with pytest.raises(GateError, match="human_decision_changed"):
        inspect_knowledge([item], oracle)


def test_annotation_oracle_matches_only_declared_equivalent_object_scopes():
    expected = {
        "category": "warning",
        "scopes": [{"resource": "data://qa/main/orders"}],
        "patterns": ["risque"],
    }
    oracle = {"relation_equivalence_version": 1, "annotations": [expected]}
    note = {
        "kind": "annotation",
        "status": "proposed",
        "certification_status": "none",
        "category": "warning",
        "scope": {"scope": "table", "source": "qa", "namespace": "main", "resource": "data://qa/main/orders"},
        "content": "Le rapprochement par identifiant seul comporte un risque de double comptage.",
    }
    inspect_knowledge([note], oracle)
    note["scope"]["resource"] = "data://qa/main/unrelated"
    with pytest.raises(GateError, match="reusable_annotation_missing"):
        inspect_knowledge([note], oracle)
