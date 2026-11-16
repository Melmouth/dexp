"""Custom backend ports exercise the full lifecycle without network or model."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness.connectors import ConnectorRegistry, MetadataContract
from harness.connectors.identity import source_identity, ConnectorIdentityError
from harness.connectors.contracts import file_delivery_settings
from harness.data import DataService
from harness.data.file_delivery import delivery_sources, frozen_delivery, validate_delivery
from harness.data.orchestration import CatalogOrchestrator
from harness.graph import GraphSnapshot, Node, Provenance


def snapshot(name="custom", identifier=None):
    return GraphSnapshot(
        name,
        identifier or uuid4().hex,
        datetime.now(timezone.utc).isoformat(),
        (
            Node(
                "data://custom/main/records",
                "dataset",
                "records",
                "main",
                {"columns": [{"name": "id", "type": "text"}]},
                Provenance("fixture:custom"),
            ),
        ),
        (),
    )


class LiveCustom:
    name = "custom"
    capabilities = frozenset({"discover", "observe"})
    discover = lambda self: snapshot()
    observe = discover


class ArtifactCustom:
    capabilities = frozenset({"discover"})
    metadata_contract = MetadataContract("artifact")

    def __init__(self, name, path):
        self.name, self.path = name, Path(path)

    def discover(self):
        return GraphSnapshot.from_dict(json.loads(self.path.read_text()))

    @property
    def artifact_paths(self):
        return {"location": self.path}

    def with_artifacts(self, paths):
        return type(self)(self.name, paths["location"])


def context():
    return SimpleNamespace(
        check_cancelled=lambda: None,
        emit=lambda *a, **k: None,
        invalidate=lambda *a: None,
        record_evidence=lambda *a, **k: None,
    )


def test_custom_observer_refreshes_as_live_without_concrete_class_dispatch(tmp_path):
    service = DataService(tmp_path, connectors=[LiveCustom()])
    orchestrator = CatalogOrchestrator(service, {"custom": {"driver": "custom"}})
    result = orchestrator.refresh(
        context(), policy=SimpleNamespace(delivery_contract="live_observation", max_age_seconds=900)
    )
    assert isinstance(result, dict) and result["published"] is True
    assert result["catalog"]["initialized"] is True
    clock = result["catalog"]["source_clocks"][0]
    assert clock["delivery_contract"] == "live_observation" and clock["authoritative_checked_at"]
    assert clock["freshness"] == "fresh"


def test_unspecified_discoverer_cannot_claim_live_freshness(tmp_path):
    class Recorded:
        name = "custom"
        capabilities = frozenset({"discover"})
        discover = lambda self: snapshot()

    service = DataService(tmp_path, connectors=[Recorded()])
    result = CatalogOrchestrator(service, {}).refresh(
        context(), policy=SimpleNamespace(delivery_contract="live_observation")
    )
    assert not result.ok and result.error.code == "catalog_publication_failed"
    assert service.snapshots()["snapshots"] == []


def test_stale_live_collection_rolls_back_without_repainting_the_previous_head(tmp_path, monkeypatch):
    plugin = LiveCustom()
    service = DataService(tmp_path, connectors=[plugin])
    orchestrator = CatalogOrchestrator(service, {})
    policy = SimpleNamespace(delivery_contract="live_observation", max_age_seconds=900)
    assert orchestrator.refresh(context(), policy=policy)["published"] is True
    previous = service.snapshots()
    previous_clock = orchestrator.status()["source_clocks"]
    current = snapshot(identifier="stale").to_dict()
    current["observed_at"] = "2000-01-01T00:00:00Z"
    monkeypatch.setattr(plugin, "discover", lambda: GraphSnapshot.from_dict(current))
    result = orchestrator.refresh(context(), policy=policy)
    assert not result.ok and result.error.code == "catalog_discovery_failed"
    assert service.snapshots() == previous
    assert orchestrator.status()["source_clocks"] == previous_clock


def test_factory_delivery_configuration_and_capture_use_adapter_ports(tmp_path, monkeypatch):
    location = tmp_path / "head.json"
    receipt = tmp_path / "receipt.json"
    registry = ConnectorRegistry()
    registry.register(
        "custom",
        lambda name, settings, workspace: ArtifactCustom(name, Path(settings["location"])),
        delivery_settings=file_delivery_settings,
    )
    now = datetime.now(timezone.utc)
    policy = SimpleNamespace(
        connector="custom",
        delivery_location=location,
        delivery_run_results=None,
        delivery_contract="current_delivery",
        delivery_receipt=receipt,
        max_age_seconds=900,
    )
    settings = {"custom": {"driver": "custom", "location": str(tmp_path / "obsolete.json")}}
    # Registration, configuration and construction never open an artifact.
    with monkeypatch.context() as safe:
        safe.setattr(Path, "open", lambda *a, **k: pytest.fail("Construction performed IO"))
        updated = delivery_sources(settings, policy, connector_registry=registry)
        connector = registry.create("custom", updated["custom"], tmp_path)
    assert settings["custom"]["location"].endswith("obsolete.json")
    original = snapshot().to_dict()
    location.write_text(json.dumps(original))
    receipt.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "head_checked_at": now.isoformat(),
                "expires_at": (now + timedelta(minutes=10)).isoformat(),
                "artifacts": {location.name: hashlib.sha256(location.read_bytes()).hexdigest()},
            }
        )
    )
    with frozen_delivery(connector, policy, now=now.timestamp() + 1) as (captured, proof):
        assert proof["head_checked_at"] == now.isoformat()
        location.write_text("source changed after immutable capture")
        assert captured.discover().to_dict() == original
        assert captured.path != connector.path
    with pytest.raises(ValueError, match="does not match"):
        validate_delivery(connector, policy, now=now.timestamp() + 2)


def test_missing_artifact_port_and_rebinding_are_not_accepted(tmp_path):
    policy = SimpleNamespace(
        delivery_contract="current_delivery", delivery_location=tmp_path / "x", delivery_run_results=None
    )
    with pytest.raises(ValueError, match="capture port"):
        validate_delivery(LiveCustom(), policy)
    artifact = ArtifactCustom("custom", tmp_path / "other")
    with pytest.raises(ValueError, match="origin"):
        validate_delivery(artifact, policy)


def test_identity_port_validates_public_data_and_namespace_fallback():
    plugin = LiveCustom()
    with pytest.raises(ConnectorIdentityError) as absent:
        source_identity(plugin)
    assert absent.value.code == "source_namespace_required"
    assert source_identity(plugin, operator_namespace="customer-declared") == {
        "operator_namespace": "customer-declared"
    }
    plugin.identity_contract = {"endpoint": "https://metadata.example.invalid", "catalogue": "business"}
    assert source_identity(plugin)["catalogue"] == "business"
    for bad in (
        {"password": "secret"},
        {"endpoint": "https://user:password@example.invalid"},
        {"token_env": "PRIVATE_ENV"},
        {"endpoint": "https://example.invalid?api_key=secret"},
    ):
        plugin.identity_contract = bad
        with pytest.raises(ConnectorIdentityError) as error:
            source_identity(plugin)
        assert error.value.code == "source_identity_unavailable"
