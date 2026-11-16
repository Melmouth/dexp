"""Artifact translation, identity resolution and fail-closed dbt discovery."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from harness.connectors import DbtConnector, default_registry
from harness.data import DataService
from harness.data.sources import Source
from harness.graph.store import GraphStore


MAPPINGS = [
    {"database": "warehouse", "schema": "raw", "source": "landing"},
    {"database": "warehouse", "schema": "mart", "source": "analytics"},
]


def manifest(version=12):
    def model(name, refs, materialized="table"):
        return {
            "unique_id": "model.example." + name,
            "resource_type": "model",
            "name": name,
            "database": "warehouse",
            "schema": "mart",
            "alias": name,
            "config": {"materialized": materialized, "enabled": True},
            "depends_on": {"nodes": refs},
            "compiled_code": "select id from upstream",
            "columns": {"invented": {"name": "invented", "data_type": "integer"}},
        }

    return {
        "metadata": {
            "dbt_schema_version": f"https://schemas.getdbt.com/dbt/manifest/v{version}.json",
            "generated_at": "2026-01-01T00:00:00Z",
            "project_name": "example",
            "invocation_id": "invocation-1",
            "env": {"PRIVATE": "DO_NOT_EXPORT"},
        },
        "nodes": {
            "model.example.stage": model("stage", ["source.example.orders"], "ephemeral"),
            "model.example.orders": model("orders", ["model.example.stage"]),
        },
        "sources": {
            "source.example.orders": {
                "unique_id": "source.example.orders",
                "resource_type": "source",
                "name": "orders",
                "database": "warehouse",
                "schema": "raw",
                "identifier": "sales orders",
            }
        },
        "disabled": {},
    }


def write_connector(tmp_path, payload=None, **kwargs):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(payload if payload is not None else manifest()))
    return DbtConnector("etl", path, mappings=MAPPINGS, **kwargs)


def run_results(version=6):
    return {
        "metadata": {
            "dbt_schema_version": f"https://schemas.getdbt.com/dbt/run-results/v{version}.json",
            "generated_at": "2026-01-01T00:01:00Z",
            "invocation_id": "invocation-1",
        },
        "args": {"vars": {"token": "DO_NOT_EXPORT"}},
        "results": [
            {
                "unique_id": "model.example.orders",
                "status": "success",
                "execution_time": 1.25,
                "message": "DO_NOT_EXPORT",
                "adapter_response": {"secret": "DO_NOT_EXPORT"},
            }
        ],
    }


@pytest.mark.parametrize("version", [8, 9, 10, 11, 12])
def test_supported_manifest_versions_produce_replayable_graph_without_inventing_columns(tmp_path, version):
    connector = write_connector(tmp_path, manifest(version))
    first, replay = connector.discover(), connector.discover()
    assert first.canonical_json() == replay.canonical_json()
    assert first.observed_at == "2026-01-01T00:00:00.000000+00:00"
    assert first.snapshot_id.startswith("dbt-")
    assert first.complete
    datasets = [n for n in first.nodes if n.kind == "dataset"]
    assert {n.id for n in datasets} == {"data://landing/raw/sales%20orders", "data://analytics/mart/orders"}
    assert all("columns" not in n.properties for n in datasets)
    assert len([n for n in first.nodes if n.kind == "operation"]) == 2
    assert {e.kind for e in first.edges} == {"contains", "reads", "lineage", "writes"}
    assert "DO_NOT_EXPORT" not in first.canonical_json()
    assert all("expression" not in n.properties for n in first.nodes)
    service = DataService(tmp_path / "state", connectors=[connector])
    receipt = service.refresh("etl")
    assert receipt
    result = service.investigate("data://analytics/mart/orders")
    assert result["profile"]["status"] == "unavailable"
    assert "data://landing/raw/sales%20orders" in result["lineage"]["resources"]
    assert service.refresh("etl")  # Stable replay is accepted by the ingestion service.


def test_sql_text_is_explicit_opt_in_and_never_executed(tmp_path):
    snapshot = write_connector(tmp_path, include_sql=True).discover()
    operations = [n for n in snapshot.nodes if n.kind == "operation"]
    assert all(n.properties["expression"] == "select id from upstream" for n in operations)
    assert all(len(n.properties["expression_sha256"]) == 64 for n in operations)


def test_config_and_factory_perform_no_source_or_artifact_io(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Construction performed I/O")

    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(Path, "is_file", forbidden)
    monkeypatch.setattr(Source, "connect", forbidden)
    settings = {
        "driver": "dbt",
        "location": "not-present/manifest.json",
        "run_results": "not-present/run_results.json",
        "mappings": MAPPINGS,
    }
    connector = default_registry().create("etl", settings, tmp_path)
    assert connector.path == tmp_path / "not-present/manifest.json"
    assert connector.capabilities == frozenset({"discover"})


@pytest.mark.parametrize(
    "changes",
    [
        {"location": "https://example.test/manifest.json"},
        {"mappings": []},
        {"mappings": MAPPINGS + [MAPPINGS[0]]},
        {"mappings": [MAPPINGS[0], {"database": "other", "schema": "raw", "source": "landing"}]},
        {"mappings": [{"database": "warehouse", "schema": "raw", "source": "bad source"}]},
        {"mappings": [{"database": "warehouse", "schema": "raw", "source": "landing", "password": "bad"}]},
        {"include_sql": "yes"},
        {"password": "bad"},
        {"run_results": None},
    ],
)
def test_bad_or_ambiguous_configuration_is_rejected(tmp_path, changes):
    settings = {"driver": "dbt", "location": "manifest.json", "mappings": MAPPINGS, **changes}
    with pytest.raises(ValueError):
        default_registry().create("etl", settings, tmp_path)


@pytest.mark.parametrize("version", [0, 7, 13, 99])
def test_unsupported_manifest_versions_fail_before_translation(tmp_path, version):
    with pytest.raises(ValueError, match="schema version"):
        write_connector(tmp_path, manifest(version)).discover()


@pytest.mark.parametrize(
    "mode", ["missing", "disabled", "disabled_config", "cycle", "duplicate", "unknown_mapping"]
)
def test_invalid_dependency_graph_fails_without_partial_snapshot(tmp_path, mode):
    value = manifest()
    if mode == "missing":
        value["nodes"]["model.example.stage"]["depends_on"]["nodes"] = ["model.example.absent"]
    elif mode == "disabled":
        value["disabled"]["source.example.orders"] = [value["sources"].pop("source.example.orders")]
    elif mode == "disabled_config":
        value["sources"]["source.example.orders"]["config"] = {"enabled": False}
    elif mode == "cycle":
        value["nodes"]["model.example.stage"]["depends_on"]["nodes"] = ["model.example.orders"]
    elif mode == "duplicate":
        value["nodes"]["model.example.stage"]["depends_on"]["nodes"] *= 2
    else:
        value["sources"]["source.example.orders"]["database"] = "unmapped"
    with pytest.raises(ValueError):
        write_connector(tmp_path, value).discover()


def test_disabled_unreferenced_node_is_ignored_without_resolving_its_schema(tmp_path):
    value = manifest()
    disabled = deepcopy(value["nodes"]["model.example.orders"])
    disabled.update(unique_id="model.example.disabled", database="unmapped")
    disabled["config"]["enabled"] = False
    value["nodes"][disabled["unique_id"]] = disabled
    assert len(write_connector(tmp_path, value).discover().nodes) == 5


def test_two_producers_of_same_physical_output_are_rejected(tmp_path):
    value = manifest()
    copy = deepcopy(value["nodes"]["model.example.orders"])
    copy.update(unique_id="model.example.other", name="other")
    value["nodes"][copy["unique_id"]] = copy
    with pytest.raises(ValueError, match="same physical output"):
        write_connector(tmp_path, value).discover()


@pytest.mark.parametrize("version", [5, 6])
def test_run_results_are_linked_and_allowlisted(tmp_path, version):
    path = tmp_path / "run_results.json"
    path.write_text(json.dumps(run_results(version)))
    snapshot = write_connector(tmp_path, run_results=path).discover()
    operation = next(n for n in snapshot.nodes if n.name == "orders" and n.kind == "operation")
    assert operation.properties["run_result"] == {"status": "success", "execution_time": 1.25}
    assert snapshot.observed_at == "2026-01-01T00:01:00.000000+00:00"
    assert "DO_NOT_EXPORT" not in snapshot.canonical_json()


@pytest.mark.parametrize(
    "mode", ["version", "invocation", "unknown", "duplicate", "negative", "infinite", "status"]
)
def test_incompatible_run_results_fail_closed(tmp_path, mode):
    value = run_results()
    if mode == "version":
        value["metadata"]["dbt_schema_version"] = "https://schemas.getdbt.com/dbt/run-results/v7.json"
    elif mode == "invocation":
        value["metadata"]["invocation_id"] = "another-run"
    elif mode == "unknown":
        value["results"][0]["unique_id"] = "model.example.unknown"
    elif mode == "duplicate":
        value["results"] *= 2
    elif mode == "status":
        value["results"][0]["status"] = "something invented"
    else:
        value["results"][0]["execution_time"] = -1 if mode == "negative" else float("inf")
    path = tmp_path / "run_results.json"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        write_connector(tmp_path, run_results=path).discover()


def test_digest_ignores_json_whitespace_and_object_key_order(tmp_path):
    connector = write_connector(tmp_path)
    first = connector.discover()
    connector.path.write_text(json.dumps(manifest(), indent=4, sort_keys=True))
    assert connector.discover().canonical_json() == first.canonical_json()


# Obtained by running the exact DbtConnector from release wheel 0.1.7
# (data-harness-0.1.7-f8d15f662cc3) against the fixtures above. These graph
# fingerprints cover every node/edge/property/provenance, not just snapshot ID.
@pytest.mark.parametrize(
    "include_sql,with_runs,expected_digest",
    [
        (False, False, "9c24be905d406189c6d758304de96716a4ba0d83127a1ab68703a398df2337a5"),
        (False, True, "5e45ce9bdb47f6adac4e03618683d09a7840026f3f9904d12789e84f5e2f9ca4"),
        (True, False, "48e3fc92519b16fd37aecec937e1ebb9207e4e5175615a26b0dfb2b49f28b0e2"),
        (True, True, "6621ccbb0bd6a5965e722ea3d8090ca6b79023e2b915b378e8addeb7ff07396b"),
    ],
)
def test_disabled_relation_extraction_preserves_017_graph_bytes(
    tmp_path, include_sql, with_runs, expected_digest
):
    import hashlib

    options = {"include_sql": include_sql}
    artifacts = {
        "manifest": manifest(),
        "mappings": sorted((item["database"], item["schema"], item["source"]) for item in MAPPINGS),
        "include_sql": include_sql,
    }
    if with_runs:
        runs = tmp_path / "run_results.json"
        runs.write_text(json.dumps(run_results()))
        options["run_results"] = runs
        artifacts["run_results"] = run_results()
    snapshot = write_connector(tmp_path, **options).discover()
    legacy_digest = hashlib.sha256(
        json.dumps(
            artifacts, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()
    assert snapshot.snapshot_id == "dbt-v3-" + legacy_digest
    # The sole additive schema change is explicit declared-column metadata;
    # every prior graph field/provenance remains exactly the installed fixture.
    from harness.graph import GraphSnapshot

    normalized = snapshot.to_dict()
    normalized["snapshot_id"] = "dbt-" + legacy_digest
    for node in normalized["nodes"]:
        declared = node["properties"].pop("declared_schema", None)
        if declared is not None:
            assert declared["authority"] == "declared" and declared["physical_schema_verified"] is False
            assert declared["columns"] == [{"name": "invented", "type": "integer"}]
    assert GraphSnapshot.from_dict(normalized).digest == expected_digest
    # A configured dialect has no effect while the parser is disabled.
    inactive = write_connector(
        tmp_path, **options, extract_relations=False, sql_dialect="postgres"
    ).discover()
    assert inactive.canonical_json() == snapshot.canonical_json()
    store = GraphStore(tmp_path / "graph.sqlite")
    assert not store.ingest(snapshot)["replayed"]
    assert store.ingest(inactive)["replayed"]


def test_enabling_relation_extraction_requires_newer_artifact_timestamp(tmp_path):
    connector = write_connector(tmp_path, include_sql=True)
    before = connector.discover()
    store = GraphStore(tmp_path / "graph.sqlite")
    store.ingest(before)
    enabled = write_connector(tmp_path, include_sql=True, extract_relations=True)
    after = enabled.discover()
    assert after.snapshot_id != before.snapshot_id
    assert after.observed_at == before.observed_at
    with pytest.raises(ValueError, match="strictly newer"):
        store.ingest(after)
    payload = manifest()
    payload["metadata"]["generated_at"] = "2026-01-02T00:00:00Z"
    newer = write_connector(tmp_path, payload, include_sql=True, extract_relations=True).discover()
    assert not store.ingest(newer)["replayed"]


@pytest.mark.parametrize("payload", ['{"metadata":{},"metadata":{}}', '{"metadata":NaN}', "{}", "[]"])
def test_malformed_artifacts_are_rejected(tmp_path, payload):
    connector = write_connector(tmp_path)
    connector.path.write_text(payload)
    with pytest.raises(ValueError):
        connector.discover()
