"""Trusted health metadata uses a closed port while arbitrary SQL stays guarded."""

import hashlib
import json
import sqlite3

import pytest

from harness.app import create_app
from harness.config import Config
from harness.compat.query_broker import QueryClient, QueryDispatcher, QueryFailure, serve
from harness.data.orchestration import initialize_catalog


@pytest.fixture
def health_runtime(tmp_path):
    source = tmp_path / "source.sqlite3"
    with sqlite3.connect(source) as db:
        db.executescript("""CREATE TABLE orders(id INTEGER,supplier_id INTEGER);
            CREATE TABLE suppliers(id INTEGER PRIMARY KEY);
            INSERT INTO orders VALUES(1,1),(2,1),(3,2);
            INSERT INTO suppliers VALUES(1),(2);
            CREATE VIEW supplier_view AS SELECT id FROM suppliers;""")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    runtime = create_app(
        Config(
            tmp_path,
            tmp_path / "state",
            authorization={"mode": "trusted"},
            grants=("read", "data.write", "legacy", "legacy.write"),
            compatibility=True,
            sources={"qa": {"driver": "sqlite", "location": str(source)}},
        )
    )
    initialize_catalog(runtime)
    yield runtime
    runtime.store.close()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_closed_metadata_port_handles_views_missing_tables_and_schema_without_relaxing_sql(health_runtime):
    service = health_runtime.data_service
    receipts = []
    with serve(QueryDispatcher(service, observation_recorder=receipts.append)) as endpoint:
        client = QueryClient(endpoint)
        for table, column, exists in [
            ("orders", "id", True),
            ("supplier_view", "id", True),
            ("missing", "id", False),
            ("orders", "missing", False),
            ("orders');DROP TABLE orders;--", "id", False),
        ]:
            result = client.column_exists("qa", "main", table, column)
            assert bool(result["rows"]) is exists
        assert not client.column_exists("qa", "other", "orders", "id")["rows"]
        with pytest.raises(QueryFailure):
            client.query("qa", "SELECT * FROM pragma_table_info('orders')")
        with pytest.raises(QueryFailure):
            client.column_exists("unknown", "main", "orders", "id")
    completed = [r for r in receipts if r.get("execution_status") == "completed"]
    assert len(completed) == 5
    assert all(
        r["query_sha256"]
        == hashlib.sha256(b"SELECT name AS column_name FROM pragma_table_info(?) WHERE name=?").hexdigest()
        for r in completed
    )


def test_closed_metadata_port_rechecks_protected_source_before_any_schema_lookup(health_runtime):
    from harness.access import SourceAccessPolicy

    service = health_runtime.data_service
    service.access_policy = SourceAccessPolicy({"qa": "production_identity_only"})
    with serve(QueryDispatcher(service)) as endpoint:
        client = QueryClient(endpoint)
        for schema in ("main", "other"):
            with pytest.raises(QueryFailure) as refused:
                client.column_exists("qa", schema, "orders", "id")
            assert refused.value.code == "source_access_denied"


@pytest.mark.parametrize(
    "target_table,target_column,schema,expected",
    [
        ("suppliers", "id", "main", "healthy"),
        ("supplier_view", "id", "main", "healthy"),
        ("missing", "id", "main", "unhealthy"),
        ("suppliers", "absent", "main", "unhealthy"),
        ("suppliers", "id", "absent", "unhealthy"),
    ],
)
def test_seeded_legacy_join_health_is_measured_and_retains_catalogue(
    health_runtime, target_table, target_column, schema, expected
):
    runtime = health_runtime
    seeded = runtime.call(
        "legacy.km_add",
        {
            "source_schema": "main",
            "source_table": "orders",
            "source_column": "supplier_id",
            "target_schema": schema,
            "target_table": target_table,
            "target_column": target_column,
            "cardinality": "N:1",
            "source_db": "qa",
            "target_db": "qa",
        },
        idempotency_key="seed",
    )
    assert seeded.ok, seeded.to_dict()
    result = runtime.call("legacy.km_healthcheck", {}, idempotency_key="health")
    assert result.ok, result.to_dict()
    with runtime.data_service._connect() as db:
        rows = db.execute("SELECT healthy,health_details FROM join_catalog").fetchall()
    assert len(rows) == 1
    details = json.loads(rows[0]["health_details"])
    assert details["status"] == expected, details
    assert rows[0]["healthy"] == (expected == "healthy")
    if expected == "healthy":
        assert details["checks"]["existence_source"]["passed"]
        assert details["checks"]["existence_target"]["passed"]
        assert details["checks"]["cardinality"]["actual"] == "N:1"
    receipts = [
        json.loads(item["data"])
        for item in runtime.store.evidence_snapshot(result.run_id)["evidence"]
        if item["source"] == "assessment.observation"
    ]
    assert receipts and all(item["execution_status"] == "completed" for item in receipts)
