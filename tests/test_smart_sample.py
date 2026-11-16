"""Real compatibility workers sample registered sources with dialect-native SQL."""

import hashlib
import json
import sqlite3

import pytest

from harness.app import create_app
from harness.config import Config
from harness.data.sources import Source
from harness.data.sampling import sqlite_sample_hash, sqlite_sample_order


@pytest.fixture
def sampled(tmp_path, monkeypatch):
    path = tmp_path / "source.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE suppliers(id INTEGER PRIMARY KEY,label TEXT,amount REAL,payload BLOB)")
        db.executemany(
            "INSERT INTO suppliers VALUES(?,?,?,?)",
            [
                (1, "Été", None, b"\x00\xff"),
                (2, "001", 1.5, None),
                (3, None, 0.0, b"four"),
                (4, "four", -2.0, b""),
            ],
        )
        db.execute("CREATE VIEW supplier_view AS SELECT * FROM suppliers")
        db.execute("CREATE TABLE compact(id TEXT PRIMARY KEY,label TEXT) WITHOUT ROWID")
        db.executemany(
            "INSERT INTO compact VALUES(?,?)", [("001", "a"), ("002", "b"), ("003", "c"), ("004", "d")]
        )
        db.execute("CREATE TABLE empty(id INTEGER,label TEXT)")
        db.execute("CREATE TABLE shadows(rowid TEXT,id INTEGER)")
        db.executemany("INSERT INTO shadows VALUES(?,?)", [("same", i) for i in range(4)])
        db.execute("CREATE TABLE wide(" + ",".join("c" + str(i) + " INTEGER" for i in range(160)) + ")")
        db.execute("INSERT INTO wide VALUES(" + ",".join("?" for _ in range(160)) + ")", list(range(160)))
    initial = hashlib.sha256(path.read_bytes()).hexdigest()
    runtime = create_app(
        Config(
            tmp_path,
            tmp_path / "state",
            grants=("read", "legacy"),
            compatibility=True,
            sources={"qa": {"driver": "sqlite", "location": str(path)}},
        )
    )
    queries = []
    real = Source.query_rows

    def query(source, sql, *args, **kwargs):
        result = real(source, sql, *args, **kwargs)
        queries.append((sql, result))
        return result

    monkeypatch.setattr(Source, "query_rows", query)
    yield runtime, queries, path
    runtime.store.close()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == initial


def call(runtime, table="suppliers", **options):
    return runtime.call(
        "legacy.smart_sample", {"db": "qa", "schema": "main", "table": table, "seed": "stable", **options}
    )


@pytest.mark.parametrize("table", ["suppliers", "supplier_view", "compact", "shadows", "wide", "empty"])
def test_real_worker_samples_all_supported_sqlite_table_shapes_and_preserves_source(sampled, table):
    runtime, queries, _ = sampled
    result = call(runtime, table, n=20)
    assert result.ok, result.to_dict()
    sql, observed = queries[-1]
    assert "harness_sample_hash" in sql and "ctid" not in sql and "::text" not in sql
    assert len(observed["rows"]) == (0 if table == "empty" else 1 if table == "wide" else 4)
    assert not observed["truncated"]
    observations = [
        json.loads(item["data"])
        for item in runtime.store.evidence_snapshot(result.run_id)["evidence"]
        if item["source"] == "assessment.observation"
    ]
    assert observations and any(
        item["query_sha256"] == hashlib.sha256(sql.encode()).hexdigest() for item in observations
    )


def test_seed_is_reproducible_filters_are_real_and_limit_is_capped(sampled):
    runtime, queries, _ = sampled
    assert call(runtime, n=2).ok
    first = queries[-1]
    assert call(runtime, n=2).ok
    assert queries[-1] == first
    assert call(runtime, n=2, seed="other").ok
    assert queries[-1][0] != first[0]
    assert call(runtime, n=1000, where="id >= 3").ok
    sql, result = queries[-1]
    assert "LIMIT 100" in sql and {row[0] for row in result["rows"]} == {3, 4}
    assert call(runtime, n=20, seed="a'quote").ok
    assert "a''quote" in queries[-1][0]


@pytest.mark.parametrize("n", [0, -1, True, 1.5])
def test_invalid_sample_size_is_not_an_unbounded_query(sampled, n):
    runtime, queries, _ = sampled
    result = call(runtime, n=n)
    assert not result.ok and not queries


def test_unknown_source_missing_table_and_hostile_filter_are_explicit_failures(sampled):
    runtime, queries, _ = sampled
    for arguments in ({"db": "unknown"}, {"table": "missing"}, {"where": "1=1; DELETE FROM suppliers; --"}):
        result = call(runtime, **arguments)
        assert not result.ok, result.to_dict()
    assert not queries


def test_hash_preserves_types_utf8_null_blobs_and_boundaries():
    values = [None, 1, 1.0, "1", "Été", b"1", b"\x00\xff", ""]
    assert len({sqlite_sample_hash(value) for value in values}) == len(values)
    assert sqlite_sample_hash("a", "bc") != sqlite_sample_hash("ab", "c")
    assert sqlite_sample_hash("stable", "Été") == sqlite_sample_hash("stable", "Été")
    assert sqlite_sample_hash("stable", "Été") != sqlite_sample_hash("other", "Été")
    expression = sqlite_sample_order(["x" + str(i) for i in range(2000)], "seed")
    assert expression.count("harness_sample_hash") > 2
    # Exercise SQLite's actual 2000-column table limit, including a query
    # longer than the historical caller-SQL budget, without unbounded args.
    from harness.data.sampling import sample_statement

    columns = ["long_column_" + str(i) for i in range(2000)]
    with sqlite3.connect(":memory:") as db:
        db.create_function("harness_sample_hash", -1, sqlite_sample_hash, deterministic=True)
        db.execute("CREATE TABLE wide(" + ",".join(name + " INTEGER" for name in columns) + ")")
        db.execute("INSERT INTO wide VALUES(" + ",".join("?" for _ in columns) + ")", list(range(2000)))
        statement = sample_statement("main", "wide", columns, dialect="sqlite", seed="seed")
        assert db.execute(statement).fetchone() == tuple(range(2000))


def test_sqlite_scd2_filter_keeps_original_database_scope_and_actual_columns(tmp_path):
    path = tmp_path / "history.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE history(id INTEGER,_record_end_date TEXT)")
        db.executemany("INSERT INTO history VALUES(?,?)", [(1, None), (2, "2026-01-01"), (3, None)])
    runtime = create_app(
        Config(
            tmp_path,
            tmp_path / "state",
            grants=("read", "legacy"),
            compatibility=True,
            sources={"dwh": {"driver": "sqlite", "location": str(path)}},
        )
    )
    try:
        result = runtime.call(
            "legacy.smart_sample",
            {"schema": "main", "table": "history", "db": "dwh", "n": 20, "seed": "stable"},
        )
        assert result.ok, result.to_dict()
        receipts = [
            json.loads(item["data"])
            for item in runtime.store.evidence_snapshot(result.run_id)["evidence"]
            if item["source"] == "assessment.observation"
        ]
        assert receipts[-1]["coverage"]["returned_rows"] == 2
    finally:
        runtime.store.close()


def test_sample_protected_source_never_reads_metadata_or_rows_without_admission(sampled):
    from harness.access import SourceAccessPolicy

    runtime, queries, _ = sampled
    policy = SourceAccessPolicy({"qa": "production_identity_only"})
    runtime.data_service.access_policy = policy
    result = call(runtime, n=20)
    assert not result.ok and not queries


def test_registered_logarithm_has_explicit_null_domain_and_no_sqlite_math_extension(sampled):
    runtime, _, _ = sampled
    source = runtime.data_service.connector_registry.get("qa").source
    with source.connect() as db:
        values = db.execute("SELECT harness_ln(1),harness_ln(NULL),harness_ln(0),harness_ln(-1)").fetchone()
        assert values == (0.0, None, None, None)


def test_postgres_tables_keep_original_sql_and_views_use_content_identity(tmp_path, monkeypatch):
    import os
    from uuid import uuid4

    if not os.environ.get("HARNESS_PERSISTENCE_TEST_DSN"):
        pytest.skip("Explicit disposable PostgreSQL required")
    import psycopg2
    from psycopg2 import sql

    namespace = "sample_" + uuid4().hex
    operator = os.environ["HARNESS_PERSISTENCE_TEST_MIGRATION_DSN"]
    role = os.environ["HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE"]
    with psycopg2.connect(operator) as db, db.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(namespace)))
        cursor.execute(
            sql.SQL("CREATE TABLE {}.suppliers(id INTEGER,label TEXT)").format(sql.Identifier(namespace))
        )
        cursor.execute(
            sql.SQL("INSERT INTO {}.suppliers VALUES (1,'Été'),(2,NULL),(3,'001'),(4,'four')").format(
                sql.Identifier(namespace)
            )
        )
        cursor.execute(
            sql.SQL("CREATE VIEW {}.supplier_view AS SELECT * FROM {}.suppliers").format(
                sql.Identifier(namespace), sql.Identifier(namespace)
            )
        )
        cursor.execute(
            sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(namespace), sql.Identifier(role))
        )
        cursor.execute(
            sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(
                sql.Identifier(namespace), sql.Identifier(role)
            )
        )
    queries = []
    real = Source.query_rows

    def query(source, statement, *args, **kwargs):
        result = real(source, statement, *args, **kwargs)
        queries.append((statement, result))
        return result

    monkeypatch.setattr(Source, "query_rows", query)
    runtime = None
    try:
        runtime = create_app(
            Config(
                tmp_path,
                tmp_path / "state",
                grants=("read", "legacy", "legacy.write", "data.write"),
                authorization={"mode": "trusted"},
                compatibility=True,
                sources={
                    "qa": {
                        "driver": "postgres",
                        "location": "HARNESS_PERSISTENCE_TEST_DSN",
                        "schema": namespace,
                    }
                },
            )
        )
        for table in ("suppliers", "supplier_view"):
            arguments = {"db": "qa", "schema": namespace, "table": table, "n": 20, "seed": "stable"}
            assert runtime.call("legacy.smart_sample", arguments).ok
            first = queries[-1]
            assert len(first[1]["rows"]) == 4
            assert runtime.call("legacy.smart_sample", arguments).ok
            assert queries[-1] == first
            assert "row_to_json" in first[0] and "ctid" not in first[0]
        from harness.data.orchestration import initialize_catalog

        initialize_catalog(runtime)
        seeded = runtime.call(
            "legacy.km_add",
            {
                "source_schema": namespace,
                "source_table": "suppliers",
                "source_column": "id",
                "target_schema": namespace,
                "target_table": "supplier_view",
                "target_column": "id",
                "cardinality": "1:1",
                "source_db": "qa",
                "target_db": "qa",
            },
            idempotency_key="pg-seed",
        )
        assert seeded.ok, seeded.to_dict()
        health = runtime.call("legacy.km_healthcheck", {}, idempotency_key="pg-health")
        assert health.ok, health.to_dict()
        with runtime.data_service._connect() as catalog:
            status = catalog.execute("SELECT healthy FROM join_catalog").fetchone()
        assert status[0] == 1
        assert any("information_schema.columns" in statement for statement, _ in queries)
    finally:
        if runtime:
            runtime.store.close()
        with psycopg2.connect(operator) as db, db.cursor() as cursor:
            cursor.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(namespace)))
