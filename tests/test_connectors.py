"""Connector contracts exercised with real local sources and hostile snapshots."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import pytest

from harness.connectors import (
    ConnectorRegistry,
    MetadataSnapshotConnector,
    SqlConnector,
    UnsupportedCapability,
    default_registry,
    require_capability,
)
from harness.data.sources import Source
from harness.graph import GraphSnapshot, Node, Provenance


def metadata_snapshot(name="flow", **changes):
    values = dict(
        connector=name,
        snapshot_id="revision-1",
        observed_at="2026-01-01T00:00:00+00:00",
        nodes=(
            Node(
                id="etl://flow/orders",
                kind="operation",
                name="orders",
                properties={"expression": "map(value)"},
                provenance=Provenance("fixture:flow"),
            ),
        ),
        edges=(),
        complete=True,
    )
    values.update(changes)
    return GraphSnapshot(**values)


@pytest.fixture
def sql_connector(tmp_path):
    path = tmp_path / "source.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.executescript(
            "CREATE TABLE orders(id INTEGER PRIMARY KEY, amount REAL); "
            "INSERT INTO orders VALUES(1, 10),(2, NULL),(3, 15); "
            "CREATE TABLE empty_table(value TEXT)"
        )
    return SqlConnector(Source("warehouse", "sqlite", str(path)))


def test_custom_metadata_connector_is_registered_without_database_assumptions(tmp_path):
    events = []

    class WorkflowConnector:
        capabilities = frozenset({"discover"})

        def __init__(self, name):
            self.name = name

        def discover(self):
            events.append("discover")
            return metadata_snapshot(self.name)

    def validate(name, settings):
        events.append("validate")
        if set(settings) != {"driver", "project"} or not isinstance(settings["project"], str):
            raise ValueError("Expected an explicit project")

    registry = ConnectorRegistry()
    registry.register(
        "workflow", lambda name, settings, workspace: WorkflowConnector(name), validate_settings=validate
    )
    settings = {"driver": "workflow", "project": "sample"}
    registry.validate("workflow_source", settings)
    connector = registry.create("workflow_source", settings, tmp_path)
    assert events == ["validate", "validate"]
    assert len(registry) == 0  # Factories do not silently retain configured instances.
    registry.bind(connector)
    assert registry.get("workflow_source") is connector
    assert registry.describe()[0]["capabilities"] == ["discover"]
    assert registry.describe()[0]["api_version"] == 1  # Versionless small plugins use the v1 contract.
    assert connector.discover().connector == "workflow_source"
    with pytest.raises(UnsupportedCapability, match="does not support query"):
        require_capability(connector, "query")
    assert events == ["validate", "validate", "discover"]


def test_duplicate_factory_or_configured_instance_is_never_replaced(tmp_path):
    registry = default_registry()
    with pytest.raises(ValueError, match="already registered"):
        registry.register("sqlite", lambda *args: None)
    first = registry.create("same", {"driver": "snapshot", "location": "one.json"}, tmp_path)
    second = registry.create("same", {"driver": "snapshot", "location": "two.json"}, tmp_path)
    registry.bind(first)
    with pytest.raises(ValueError, match="already registered"):
        registry.bind(second)
    assert registry.get("same") is first


@pytest.mark.parametrize(
    "settings",
    [
        {"driver": "package.module.Class", "location": "file"},
        {"driver": "postgres", "location": "postgres://user:fixture@host/database"},
        {"driver": "postgres", "location": "DSN", "password": "fixture"},
        {"driver": "sqlite", "location": "source.sqlite3", "schema": "elsewhere"},
        {"driver": "sqlite", "location": True},
        {"driver": "sqlite", "location": "source\x00.sqlite3"},
        {"driver": "snapshot", "location": "https://example.test/graph.json"},
        {"driver": "snapshot", "location": "graph.json", "schema": "public"},
        {"driver": "snapshot", "location": "  "},
        {"driver": []},
    ],
)
def test_bad_or_implicit_connector_configuration_is_rejected_without_io(tmp_path, monkeypatch, settings):
    def forbidden(*args, **kwargs):
        raise AssertionError("Validation must not inspect a source")

    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(Source, "connect", forbidden)
    with pytest.raises(ValueError):
        default_registry().validate("fixture", settings)


def test_validation_and_creation_defer_source_access(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("No source should be accessed during composition")

    monkeypatch.setattr(Source, "connect", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    registry = default_registry()
    for settings in (
        {"driver": "sqlite", "location": "does-not-exist.sqlite3"},
        {"driver": "postgres", "location": "UNSET_CONNECTOR_DSN"},
        {"driver": "snapshot", "location": "does-not-exist.json"},
    ):
        registry.validate("fixture", settings)
        connector = registry.create("fixture", settings, tmp_path)
        assert connector.name == "fixture"
    assert connector.path == tmp_path / "does-not-exist.json"


@pytest.mark.parametrize(
    "capabilities",
    [frozenset(), frozenset({"discover", "write"}), {"discover"}, frozenset({"discover", "query"})],
)
def test_declared_connector_operations_must_be_supported_and_implemented(tmp_path, capabilities):
    class InvalidConnector:
        name = "fixture"

        def discover(self):
            return metadata_snapshot("fixture")

    InvalidConnector.capabilities = capabilities
    registry = ConnectorRegistry()
    registry.register("invalid", lambda *args: InvalidConnector())
    with pytest.raises(ValueError):
        registry.create("fixture", {"driver": "invalid"}, tmp_path)


def test_factory_cannot_substitute_a_different_source_name(tmp_path):
    registry = ConnectorRegistry()
    registry.register("wrong", lambda *args: MetadataSnapshotConnector("other", tmp_path / "metadata.json"))
    with pytest.raises(ValueError, match="different configured name"):
        registry.create("fixture", {"driver": "wrong"}, tmp_path)


def test_sql_discovery_preserves_stable_entities_and_records_only_observed_classes(sql_connector):
    first, second = sql_connector.discover(), sql_connector.discover()
    assert first.snapshot_id != second.snapshot_id
    assert {node.id for node in first.nodes} == {node.id for node in second.nodes}
    assert {edge.id for edge in first.edges} == {edge.id for edge in second.edges}
    assert {node.kind for node in first.nodes} == {"dataset", "column"}
    assert {edge.kind for edge in first.edges} == {"contains"}
    assert first.complete and first.connector == "warehouse"
    orders = next(node for node in first.nodes if node.id == "data://warehouse/main/orders")
    assert [column["name"] for column in orders.to_dict()["properties"]["columns"]] == ["id", "amount"]
    assert orders.provenance.method == "observed"
    registry = ConnectorRegistry()
    registry.bind(sql_connector)
    assert "joins and ETL flows are not discovered" in registry.describe()[0]["discovery_scope"]


def test_sql_measurements_are_exact_and_have_no_invented_quality_verdict(sql_connector):
    measured = sql_connector.profile("data://warehouse/main/orders")
    assert measured["row_count"] == 3
    assert measured["non_null"] == {"id": 3, "amount": 2}
    assert "verdict" not in measured and "metrics" not in measured
    assert measured["observed_at"] and measured["sql"]
    assert sql_connector.profile("data://warehouse/main/empty_table")["row_count"] == 0
    assert sql_connector.query("SELECT amount FROM orders WHERE id = ?", parameters=(1,))["rows"] == [[10.0]]
    assert sql_connector.query("SELECT * FROM orders", limit=1)["truncated"]
    with pytest.raises(ValueError):
        sql_connector.query("DELETE FROM orders")
    assert sql_connector.profile("data://warehouse/main/orders")["row_count"] == 3


def test_sql_profile_cannot_query_a_resource_of_another_connector(sql_connector, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Mismatched resource must be rejected before source access")

    monkeypatch.setattr(Source, "columns", forbidden)
    for resource in ("data://different/main/orders", "data://warehouse/other/orders"):
        with pytest.raises(ValueError, match="does not belong"):
            sql_connector.profile(resource)


@pytest.mark.parametrize(
    "rows", [[], [None], [3], [[3]], [[3, 3, 4]], [[-1, 0, 0]], [[3, True, 1]], [[3, 3, None]]]
)
def test_sql_profile_rejects_corrupted_measurements(sql_connector, monkeypatch, rows):
    monkeypatch.setattr(Source, "query", lambda *args, **kwargs: {"rows": rows})
    with pytest.raises(ValueError, match="Profiling|counts"):
        sql_connector.profile("data://warehouse/main/orders")


def test_sql_discovery_quotes_unusual_names_and_columns(tmp_path):
    path = tmp_path / "unusual.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE "orders/odd" ("amount""value" INTEGER)')
        connection.execute('INSERT INTO "orders/odd" VALUES(10)')
    connector = SqlConnector(Source("odd", "sqlite", str(path)))
    snapshot = connector.discover()
    assert any(node.id == "data://odd/main/orders%2Fodd" for node in snapshot.nodes)
    assert any(node.id == "column://odd/main/orders%2Fodd/amount%22value" for node in snapshot.nodes)
    assert connector.profile("data://odd/main/orders%2Fodd")["non_null"] == {'amount"value': 1}


def test_metadata_snapshot_preserves_origin_and_has_no_sql_capability(tmp_path):
    original = metadata_snapshot()
    path = tmp_path / "metadata.json"
    path.write_text(json.dumps(original.to_dict()), encoding="utf-8")
    connector = MetadataSnapshotConnector("flow", path)
    first, second = connector.discover(), connector.discover()
    assert first.to_dict() == original.to_dict() == second.to_dict()
    assert connector.capabilities == frozenset({"discover"})
    assert not hasattr(connector, "query") and not hasattr(connector, "profile")
    with pytest.raises(UnsupportedCapability):
        require_capability(connector, "profile")


@pytest.mark.parametrize(
    "change",
    [
        lambda value: value.update(schema_version=999),
        lambda value: value.update(connector="different"),
        lambda value: value.update(complete="yes"),
        lambda value: value.update(nodes=value["nodes"] * 2),
        lambda value: value.update(observed_at="yesterday"),
        lambda value: value.update(unexpected="ignored?"),
    ],
)
def test_snapshot_rejects_incompatible_or_ambiguous_metadata(tmp_path, change):
    value = deepcopy(metadata_snapshot().to_dict())
    change(value)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        MetadataSnapshotConnector("flow", path).discover()


@pytest.mark.parametrize(
    "payload",
    [b"not json", b"\xff", b'{"field":1,"field":2}', b'{"number":NaN}', b'{"number":Infinity}', b"[]"],
)
def test_snapshot_json_is_strict(tmp_path, payload):
    path = tmp_path / "bad.json"
    path.write_bytes(payload)
    with pytest.raises(ValueError):
        MetadataSnapshotConnector("flow", path).discover()


def test_snapshot_file_size_and_type_are_bounded(tmp_path):
    path = tmp_path / "large.json"
    path.write_bytes(b" " * 128)
    with pytest.raises(ValueError, match="size limit"):
        MetadataSnapshotConnector("flow", path, max_bytes=64).discover()
    for invalid in (tmp_path, tmp_path / "missing.json"):
        with pytest.raises(ValueError, match="regular file"):
            MetadataSnapshotConnector("flow", invalid).discover()


def test_factory_and_validator_cannot_mutate_shared_configuration(tmp_path):
    settings = {"driver": "custom", "options": {"project": "original"}}

    def validate(name, received):
        received["options"]["project"] = "validator"

    def create(name, received, workspace):
        assert received["options"]["project"] == "original"
        received["options"]["project"] = "factory"
        return MetadataSnapshotConnector(name, workspace / "snapshot.json")

    registry = ConnectorRegistry()
    registry.register("custom", create, validate_settings=validate)
    registry.create("fixture", settings, tmp_path)
    assert settings["options"]["project"] == "original"


def test_sql_discovery_pages_at_the_canonical_graph_limit(sql_connector, monkeypatch):
    import harness.graph.models as models
    from harness.graph import GraphGeneration

    monkeypatch.setattr(models, "MAX_NODES", 1)
    observed = sql_connector.discover()
    assert isinstance(observed, GraphGeneration)
    assert all(len(page.nodes) <= 1 and not page.complete for page in observed.pages)
    assert len(observed.nodes) > 1


@pytest.mark.parametrize("version", [2, True, "1", None])
def test_connector_api_versions_fail_before_any_source_access(tmp_path, version):
    class FutureConnector:
        name = "future"
        capabilities = frozenset({"discover"})
        api_version = version

        def discover(self):
            raise AssertionError("Version validation must precede source access")

    registry = ConnectorRegistry()
    registry.register("future", lambda *args: FutureConnector())
    with pytest.raises(ValueError, match="api_version"):
        registry.create("future", {"driver": "future"}, tmp_path)
    with pytest.raises(ValueError, match="api_version"):
        registry.bind(FutureConnector())


def test_builtin_descriptors_declare_api_version_without_source_access(tmp_path):
    registry = default_registry()
    for kind in ("sqlite", "postgres", "snapshot"):
        location = "UNSET_CONNECTOR_DSN" if kind == "postgres" else "missing.file"
        connector = registry.create(kind, {"driver": kind, "location": location}, tmp_path)
        assert connector.api_version == 1
        registry.bind(connector)
    assert all(item["api_version"] == 1 for item in registry.describe())


def test_configured_connector_name_matches_snapshot_length_limit_without_io(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Name validation must not access a source")

    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(Source, "connect", forbidden)
    registry = default_registry()
    settings = {"driver": "snapshot", "location": "missing.json"}
    registry.validate("a" * 128, settings)
    with pytest.raises(ValueError, match="128"):
        registry.validate("a" * 129, settings)
