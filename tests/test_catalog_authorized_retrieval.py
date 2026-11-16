"""The same authorized resources remain describable, searchable and traversable."""

from datetime import datetime, timezone
import sqlite3

import pytest

from harness.data import DataService
from harness.graph import GraphSnapshot, Node, Edge, Provenance
from harness.knowledge import KnowledgeContext, KnowledgeError, install_schema, knowledge_scope


class Recorded:
    capabilities = frozenset({"discover"})

    def __init__(self, name):
        self.name = name

    def discover(self):
        raise AssertionError("Reads must not contact sources")


def fixture(tmp_path):
    service = DataService(tmp_path, connectors=[Recorded("owner"), Recorded("other")])
    with service._connect() as db:
        install_schema(db)
    p = Provenance("fixture:authorized")
    dataset = Node(
        "data://owner/main/records",
        "dataset",
        "records",
        "main",
        {"columns": [{"name": "id", "type": "text"}]},
        p,
    )
    operation = Node(
        "urn:operation:normalisation", "operation", "normalisation_clients", properties={}, provenance=p
    )
    edge = Edge("urn:edge:writes", operation.id, dataset.id, "writes", provenance=p)
    service.ingest(
        GraphSnapshot(
            "owner", "first", datetime.now(timezone.utc).isoformat(), (dataset, operation), (edge,)
        ).to_dict()
    )
    actor = KnowledgeContext(
        "t", "w", "a", frozenset({"owner"}), frozenset({"knowledge.consult"}), caller="model"
    )
    return service, actor, operation, dataset


def test_urn_source_from_producers_is_searchable_and_describable(tmp_path):
    service, actor, operation, _ = fixture(tmp_path)
    with knowledge_scope(actor):
        assert service.describe(operation.id)["resource"] == operation.id
        found = service.search("normalisation_clients")
    assert [item["resource"] for item in found["matches"]] == [operation.id]
    assert found["retrieval"]["engine"] == "authorized_keyword_prefix"


def test_every_observer_is_required_for_merged_urn_search_and_graph(tmp_path):
    service, actor, operation, dataset = fixture(tmp_path)
    service.ingest(
        GraphSnapshot("other", "other", datetime.now(timezone.utc).isoformat(), (operation,), ()).to_dict()
    )
    with knowledge_scope(actor):
        assert service.search("normalisation_clients")["matches"] == []
        with pytest.raises(KnowledgeError):
            service.describe(operation.id)
        assert operation.id not in service.lineage(dataset.id)["resources"]


def test_actor_adjacency_never_scans_the_entire_resource_catalog(tmp_path, monkeypatch):
    service, actor, operation, dataset = fixture(tmp_path)
    statements = []
    original = service._connect
    from contextlib import contextmanager

    @contextmanager
    def traced():
        with original() as db:
            db.set_trace_callback(statements.append)
            yield db

    monkeypatch.setattr(service, "_connect", traced)
    with knowledge_scope(actor):
        assert operation.id in service.lineage(dataset.id)["resources"]
    assert not any(sql.strip().upper() == "SELECT * FROM RESOURCES" for sql in statements)
    assert any("SELECT r.id FROM resources r WHERE r.id IN" in sql for sql in statements)
