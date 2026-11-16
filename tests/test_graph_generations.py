"""Large local collection, exact pages, atomic publication and immutable replay."""

from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

from harness.connectors import SqlConnector
from harness.data.sources import Source
from harness.graph import GraphGeneration, GraphSnapshot, GraphStore, Node, Provenance, build_observation


STAMP = "2026-01-01T00:00:00Z"


def generation(identifier="g"):
    p = Provenance("fixture:generation")
    pages = tuple(
        GraphSnapshot(
            "fixture",
            f"{identifier}:{index}",
            STAMP,
            (Node(f"urn:operation:{index}", "operation", str(index), provenance=p),),
            (),
            False,
        )
        for index in range(2)
    )
    return GraphGeneration("fixture", identifier, STAMP, pages)


def test_real_local_schema_100_tables_100_columns_uses_validated_pages(tmp_path):
    database = tmp_path / "source.sqlite"
    with sqlite3.connect(database) as db:
        for index in range(100):
            db.execute(
                "CREATE TABLE t"
                + str(index)
                + "("
                + ",".join("c" + str(i) + " TEXT" for i in range(100))
                + ")"
            )
    source = Source("warehouse", "sqlite", str(database))
    observed = SqlConnector(source).discover()
    assert isinstance(observed, GraphGeneration)
    assert len(observed.nodes) == 10100 and len(observed.edges) == 10000
    assert all(
        not page.complete and len(page.nodes) <= 10000 and len(page.edges) <= 50000 for page in observed.pages
    )
    path = tmp_path / "catalog.sqlite"
    store = GraphStore(path)
    receipt = store.ingest(observed)
    assert receipt["nodes"] == 10100 and receipt["edges"] == 10000 and receipt["pages"] >= 2
    with sqlite3.connect(path) as db:
        manifest = db.execute("SELECT payload_json FROM graph_snapshots").fetchone()[0]
        assert len(manifest) < 4096 and "properties" not in manifest
        assert db.execute("SELECT count(*) FROM graph_snapshot_pages").fetchone()[0] == len(observed.pages)
    restored = GraphStore(path).get_snapshot("warehouse", observed.snapshot_id)
    assert restored.canonical_json() == observed.canonical_json()
    assert store.ingest(observed)["replayed"] is True


def test_generation_pages_and_projection_roll_back_as_one_transaction(tmp_path):
    store = GraphStore(tmp_path / "catalog.sqlite")
    observed = generation()

    def fail(*args):
        raise RuntimeError("synthetic projection failure")

    with pytest.raises(RuntimeError):
        store.ingest(observed, project=fail)
    with sqlite3.connect(store.path) as db:
        for table in ("graph_snapshots", "graph_snapshot_pages", "graph_nodes", "graph_edges"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
    assert store.ingest(observed)["nodes"] == 2


@pytest.mark.parametrize("corruption", ["missing", "changed", "manifest"])
def test_generation_cannot_be_read_or_replayed_with_missing_or_changed_pages(tmp_path, corruption):
    store = GraphStore(tmp_path / "catalog.sqlite")
    observed = generation()
    store.ingest(observed)
    with sqlite3.connect(store.path) as db:
        if corruption == "missing":
            db.execute("DELETE FROM graph_snapshot_pages WHERE page_index=1")
        elif corruption == "changed":
            db.execute("UPDATE graph_snapshot_pages SET payload_json='{}' WHERE page_index=1")
        else:
            payload = json.loads(db.execute("SELECT payload_json FROM graph_snapshots").fetchone()[0])
            payload["pages"][0]["nodes"] = 100
            db.execute("UPDATE graph_snapshots SET payload_json=?", (json.dumps(payload),))
    with pytest.raises(ValueError):
        store.get_snapshot("fixture", "g")
    with pytest.raises(ValueError):
        store.ingest(observed)


def test_cross_page_collisions_and_page_completeness_are_rejected():
    observed = generation()
    first = observed.pages[0]
    duplicate = GraphSnapshot("fixture", "new", STAMP, first.nodes, (), False)
    with pytest.raises(ValueError, match="duplicate"):
        GraphGeneration("fixture", "g", STAMP, (first, duplicate))
    complete = GraphSnapshot("fixture", "complete", STAMP, first.nodes, (), True)
    with pytest.raises(ValueError, match="completeness"):
        GraphGeneration("fixture", "g", STAMP, (complete,))


def test_small_snapshot_keeps_v1_wire_contract_and_page_readback(tmp_path):
    old = GraphSnapshot("fixture", "small", STAMP, (), ())
    current = build_observation("fixture", "small", STAMP, (), ())
    assert type(current) is GraphSnapshot and current.canonical_json() == old.canonical_json()
    store = GraphStore(tmp_path / "catalog.sqlite")
    store.ingest(generation())
    page = store.snapshot_page("fixture", "g", 0)
    assert (
        page["page_index"] == 0 and page["next_page"] == 1 and page["content_sha256"] == generation().digest
    )
    assert store.snapshot_page("fixture", "g", 1)["next_page"] is None


def test_data_snapshot_generation_pages_are_bounded_and_lossless(tmp_path):
    from harness.data import DataService

    class Recorded:
        name = "fixture"
        capabilities = frozenset({"discover"})

        def discover(self):
            raise AssertionError("A stored read must perform no source IO")

    service = DataService(tmp_path, connectors=[Recorded()])
    observed = generation()
    service.ingest(observed.to_dict())
    arguments = {"source": "fixture", "snapshot_id": "g", "limit": 1}
    identifiers = []
    while arguments:
        result = service.snapshots(**arguments)
        assert result["snapshot"]["content_sha256"] == observed.digest
        assert result["page"]["returned"] <= 1
        identifiers.extend(node["id"] for node in result["page"]["nodes"])
        arguments = result["next_arguments"]
    assert identifiers == [node.id for node in observed.nodes]
    with pytest.raises(ValueError):
        service.snapshots("fixture", "g", limit=201)


def test_fragmented_generation_sql_locator_reads_exact_same_observation():
    from types import SimpleNamespace
    from harness.core import Result
    from harness.core.store import digest
    from harness.context.observations import read_observation
    from harness.data.observations import _record

    p = Provenance("fixture:sql")
    pages = tuple(
        GraphSnapshot(
            "fixture",
            f"p{index}",
            STAMP,
            (
                Node(
                    f"urn:sql:{index}",
                    "operation",
                    "sql",
                    properties={"language": "sql", "expression": "SELECT " + ("x" * 6000)},
                    provenance=p,
                ),
            ),
            (),
            False,
        )
        for index in range(2)
    )
    observed = GraphGeneration("fixture", "sql", STAMP, pages)
    entries = {}

    def record(value, source):
        identifier = str(len(entries))
        entries[identifier] = {"data": value, "source": source, "sha256": digest(value)}
        return identifier

    context = SimpleNamespace(
        runtime=SimpleNamespace(max_result_bytes=4096), check_cancelled=lambda: None, record_evidence=record
    )
    proof = _record(observed, context)
    assert proof["_sql_locations"]["urn:sql:1"]["0"] == "/observation/pages/1/nodes/0/properties/expression"
    payload, checksum = read_observation(
        SimpleNamespace(get_evidence=entries.__getitem__),
        Result(evidence_ids=list(entries)),
        next(iter(entries)),
    )
    assert checksum == observed.digest
    assert payload["observation"] == json.loads(observed.canonical_json())


def test_generation_schema_is_self_contained_and_pages_are_incomplete():
    from pathlib import Path
    from jsonschema import Draft202012Validator
    import harness.graph

    schema = json.loads((Path(harness.graph.__file__).parent / "generation-v1.json").read_text())
    validator = Draft202012Validator(schema)
    value = generation().to_dict()
    validator.validate(value)
    value["pages"][0]["complete"] = True
    assert list(validator.iter_errors(value))
