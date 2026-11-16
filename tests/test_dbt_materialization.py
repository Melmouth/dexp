"""Declared dbt metadata is conserved without rewriting physical or source clocks."""

from copy import deepcopy
import json

import pytest

from harness.connectors import DbtConnector
from harness.data import DataService
from harness.graph import GraphSnapshot
from test_dbt_connector import manifest, MAPPINGS


def fixture(tmp_path):
    value = manifest()
    node = value["nodes"]["model.example.orders"]
    node["description"] = "Référentiel client décrit dans le projet."
    node["columns"] = {
        "client_id": {"name": "client_id", "data_type": "text", "description": "Identifiant métier stable."}
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(value))
    connector = DbtConnector("etl", path, mappings=MAPPINGS, include_sql=True)
    return value, path, connector


def test_declarations_are_separate_searchable_and_never_physical_types(tmp_path):
    _, _, connector = fixture(tmp_path)
    service = DataService(tmp_path / "state", connectors=[connector])
    service.refresh("etl")
    result = service.investigate("data://analytics/mart/orders", measure="never")
    assert result["metadata"]["schema_status"] == "unknown"
    properties = result["metadata"]["properties"]
    assert "columns" not in properties
    assert properties["declared_schema"]["physical_schema_verified"] is False
    assert properties["declared_schema"]["columns"][0]["name"] == "client_id"
    assert service.search("Identifiant métier stable")["matches"]


def test_exact_old_artifact_rematerializes_only_through_trusted_collector(tmp_path):
    value, path, connector = fixture(tmp_path)
    current = connector.discover()
    authority = connector.materialization_contract
    old = current.to_dict()
    old["snapshot_id"] = authority.predecessor_snapshot_id
    for node in old["nodes"]:
        if "declared_schema" in node["properties"]:
            for key in ("declared_schema", "description", "description_authority"):
                node["properties"].pop(key, None)
    previous = GraphSnapshot.from_dict(old)
    service = DataService(tmp_path / "state", connectors=[connector])
    service.ingest(previous.to_dict())
    with pytest.raises(ValueError, match="strictly newer"):
        service.ingest(current.to_dict())
    receipt = service.refresh("etl")
    assert receipt["observed_at"] == previous.observed_at
    assert receipt["materialization"]["revision"] == 3
    assert (
        service.graph_store.get_snapshot("etl", previous.snapshot_id).canonical_json()
        == previous.canonical_json()
    )
    assert (
        service.graph_store.get_snapshot("etl", current.snapshot_id).canonical_json()
        == current.canonical_json()
    )
    assert service.refresh("etl")["replayed"] is True
    changed = deepcopy(value)
    changed["nodes"]["model.example.orders"]["description"] = "Autre artefact, même date interdite."
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="strictly newer"):
        service.refresh("etl")
    assert len(service.snapshots()["snapshots"]) == 2
