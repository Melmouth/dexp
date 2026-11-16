"""Independent SQLite oracles for the named analytical compatibility tools.

These exercise the real runtime, connector snapshot, compatibility adapter and
proof ledger.  The source is disposable; neither PostgreSQL nor a model is used.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from harness.app import create_app
from harness.config import Config
from harness.knowledge.context import KnowledgeContext, knowledge_scope
from harness.product.methodology_review import MethodologyReview
from harness.product.store import ProductStore


@dataclass
class AnalyticalFixture:
    runtime: object
    source: Path
    source_sha: str

    @contextmanager
    def oracle(self):
        with sqlite3.connect(self.source.as_uri() + "?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            yield db

    def call(self, name, **arguments):
        result = self.runtime.call("legacy." + name, {"db": "business", **arguments})
        assert result.ok, (name, result.error)
        data = result.data
        assert data["format"] == "connector_measurement"
        assert data["tool"] == name and data["dialect"] == "sqlite"
        assert data["source_state"]["read_snapshot"]
        assert "_execution_receipts" not in data
        assert hashlib.sha256(self.source.read_bytes()).hexdigest() == self.source_sha
        return result


@pytest.fixture
def analytical(tmp_path):
    source = tmp_path / "business.sqlite3"
    with sqlite3.connect(source) as db:
        db.executescript("""
            CREATE TABLE items (
                item_id INTEGER PRIMARY KEY, supplier_id TEXT, category TEXT,
                amount NUMERIC, _modified_date TEXT, flag BOOLEAN, payload BLOB);
            CREATE TABLE suppliers (supplier_sk INTEGER PRIMARY KEY,
                supplier_id TEXT, display_name TEXT);
            CREATE TABLE empty_items AS SELECT * FROM items WHERE 0;
            CREATE TABLE ambiguous_dates (id INTEGER PRIMARY KEY, _modified_date TEXT,
                naive_value TEXT, date_only_value TEXT, invalid_value TEXT);
            CREATE TABLE scd_items (id INTEGER PRIMARY KEY, business_id TEXT,
                amount NUMERIC, _record_start_date TEXT, _record_end_date TEXT,
                is_deleted BOOLEAN, _modified_date TEXT);
        """)
        db.executemany(
            "INSERT INTO items VALUES (?,?,?,?,?,?,?)",
            [
                (1, "001", "A", 10, "2020-01-02T01:00:00+02:00", 1, b"\x00\xff"),
                (2, "001", "A", 20, "2020-01-02T00:00:00Z", 0, b"\x00\xff"),
                (3, "002", "B", None, None, None, None),
                (4, None, None, 40, "2020-01-01T23:00:00+00:00", 1, b"\x00"),
                (5, "010", "B", -5, "2019-12-31T00:00:00Z", 0, b"\xff"),
                (6, "bad", "C", 35, "2020-01-01T00:00:00Z", 1, b""),
            ],
        )
        db.executemany(
            "INSERT INTO suppliers VALUES (?,?,?)",
            [
                (101, "001", "First"),
                (102, "002", "Second"),
                (103, "010", "Third"),
                (104, "999", "Unreferenced"),
            ],
        )
        db.executemany(
            "INSERT INTO ambiguous_dates VALUES (?,?,?,?,?)",
            [
                (1, "2020-01-02 12:00:00", "2020-01-01T12:00:00", "2020-01-01", "1900-02-29T00:00:00Z"),
                (2, "2020-01-03", "2020-01-02 12:00:00", "2020-01-02", "2020-01-02T24:00:00Z"),
                (3, "2020-01-01T00:00:00Z", "2020-01-03T12:00:00", "2020-01-03", "2020-02-30T00:00:00Z"),
                (4, "invalid", None, None, None),
            ],
        )
        db.executemany(
            "INSERT INTO scd_items VALUES (?,?,?,?,?,?,?)",
            [
                (1, "A", 10, "2020-01-01", None, 0, "2020-01-01T00:00:00Z"),
                (2, "A", 20, "2020-02-01", None, 1, "2020-02-01T00:00:00Z"),
                (3, "B", 90, "2019-01-01", "2019-12-31", 0, "2020-04-01T00:00:00Z"),
                (4, "C", 80, "2020-03-01", "2020-02-01", 0, "2020-03-01T00:00:00Z"),
            ],
        )
    blocked = tmp_path / "blocked.sqlite3"
    with sqlite3.connect(blocked) as db:
        db.execute("CREATE TABLE private_items(secret TEXT)")
        db.execute("INSERT INTO private_items VALUES ('not an authorized result')")
    config = Config(
        tmp_path,
        tmp_path / "state",
        grants=("read", "legacy", "legacy.write", "data.write"),
        authorization={"mode": "trusted"},
        compatibility=True,
        sources={
            "business": {"driver": "sqlite", "location": str(source)},
            "blocked": {"driver": "sqlite", "location": str(blocked)},
        },
        protected_sources={"blocked": "business"},
    )
    runtime = create_app(config)
    assert runtime.call("catalog.refresh", {}, idempotency_key="initial-local-metadata").ok
    fixture = AnalyticalFixture(runtime, source, hashlib.sha256(source.read_bytes()).hexdigest())
    yield fixture
    runtime.store.close()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == fixture.source_sha


def block_rows(data, label):
    block = next(block for block in data["blocks"] if block["label"] == label)
    return [dict(zip(block["columns"], row)) for row in block["rows"]]


def assert_measured_receipts(fixture, result):
    receipts = [
        item["data"]
        for item in fixture.runtime.store.list_evidence(result.run_id)
        if item["source"] == "relation.query"
    ]
    assert receipts, "A successful business-data measurement must retain its source SQL receipts."
    assert all(
        receipt["read_snapshot"] == result.data["source_state"]["read_snapshot"]
        and receipt["sql"].strip()
        and not receipt["truncated"]
        for receipt in receipts
    )


def freshness_review_coverage(result, tmp_path):
    """Review an actual measured payload using a real durable product journal."""
    store = ProductStore(tmp_path / "review-state")
    workspace = SimpleNamespace(id="local-space", policy_version="test", profile="test")
    session = store.create_session("alice", workspace, "codex", "local-account", "Freshness test")
    task, _ = store.create_task(
        session, "Vérifie la fraîcheur des données.", "local-review", per_user=1, total=1
    )
    binding = {"session_id": session["id"], "task_id": task["id"], "user_id": "alice"}
    value = result.to_dict()
    value["methodology"] = {"phase": "observation", "review": {"focus_subjects": result.data["resources"]}}
    reviewed = MethodologyReview(store, binding, "Vérifie la fraîcheur des données.").evaluate(
        [
            {
                "call_id": result.call_id,
                "name": "legacy.check_freshness",
                "arguments": {"db": "business", "schema": "main", "table": result.data["table"]},
                "result": value,
            }
        ],
        available_tools={"check_freshness"},
    )
    return reviewed["state"]["coverage"]


@pytest.mark.parametrize("column", ["amount", "supplier_id", "flag"])
def test_profile_values_are_verified_by_independent_sql_and_source_is_read_only(analytical, column):
    with analytical.oracle() as db:
        oracle = dict(
            db.execute(
                f'SELECT COUNT(*) AS total,COUNT("{column}") AS non_null,'
                f'COUNT(DISTINCT "{column}") AS distinct_values,MIN("{column}") AS min_val,'
                f'MAX("{column}") AS max_val FROM items'
            ).fetchone()
        )
    result = analytical.call("profile_column", schema="main", table="items", column=column)
    profile = result.data["measurements"]["profile"]
    for name, value in oracle.items():
        assert profile[name] == value
    assert profile["null_pct"] == round(100 * (oracle["total"] - oracle["non_null"]) / oracle["total"], 2)
    if column == "supplier_id":
        assert profile["min_val"] == "001"
        assert all(isinstance(row["value"], str) for row in block_rows(result.data, "Distribution"))
    if column == "flag":
        assert {row["value"] for row in block_rows(result.data, "Distribution")} == {0, 1}
        assert all(row["stored_type"] == "integer" for row in block_rows(result.data, "Distribution"))
    assert_measured_receipts(analytical, result)


def test_distribution_uses_non_null_denominator_and_reports_the_omitted_tail(analytical):
    with analytical.oracle() as db:
        counts = dict(
            db.execute("SELECT category,COUNT(*) FROM items WHERE category IS NOT NULL GROUP BY category")
        )
    result = analytical.call("value_distribution", schema="main", table="items", column="category", limit=2)
    data, expected_total = result.data, sum(counts.values())
    rows = block_rows(data, "Distribution")
    assert [(row["value"], row["cnt"]) for row in rows] == [("A", 2), ("B", 2)]
    assert all(row["pct"] == round(100 * row["cnt"] / expected_total, 2) for row in rows)
    stats = data["measurements"]["distribution"]
    assert stats["lignes_non_nulles"] == expected_total == 5
    assert stats["valeurs_distinctes"] == len(counts) == 3
    assert stats["masse_top_n"] == 4 and stats["tail_rows"] == 1 and stats["tail_pct"] == 20
    entropy = -sum((n / expected_total) * math.log(n / expected_total) for n in counts.values()) / math.log(
        len(counts)
    )
    assert stats["entropie_normalisee"] == pytest.approx(entropy)
    assert stats["empty"] is False
    assert_measured_receipts(analytical, result)


def test_binary_distribution_retains_the_stored_type_and_exact_group_counts(analytical):
    with analytical.oracle() as db:
        counts = sorted(
            row[0]
            for row in db.execute("SELECT COUNT(*) FROM items WHERE payload IS NOT NULL GROUP BY payload")
        )
    result = analytical.call("value_distribution", schema="main", table="items", column="payload")
    rows = block_rows(result.data, "Distribution")
    assert sorted(row["cnt"] for row in rows) == counts == [1, 1, 1, 2]
    with analytical.oracle() as db:
        binary_counts = {
            row[0].hex(): row[1]
            for row in db.execute(
                "SELECT payload,COUNT(*) FROM items WHERE payload IS NOT NULL GROUP BY payload"
            )
        }
    assert {row["value"]["value"]: row["cnt"] for row in rows} == binary_counts
    assert all(row["value"]["encoding"] == "hex" for row in rows)
    assert all(row["stored_type"] == "blob" for row in rows)
    assert result.data["measurements"]["distribution"]["lignes_non_nulles"] == 5
    assert_measured_receipts(analytical, result)


def test_freshness_compares_explicit_offsets_rather_than_text_order(analytical, tmp_path):
    with analytical.oracle() as db:
        values = [
            row[0] for row in db.execute("SELECT _modified_date FROM items WHERE _modified_date IS NOT NULL")
        ]
    latest = max(datetime.fromisoformat(value.replace("Z", "+00:00")) for value in values)
    before = datetime.now(timezone.utc)
    result = analytical.call("check_freshness", schema="main", table="items")
    after = datetime.now(timezone.utc)
    stats = result.data["measurements"]["freshness"]
    observed = datetime.fromisoformat(stats["last_update"])
    assert observed.timestamp() == pytest.approx(latest.timestamp(), abs=0.001)
    assert stats["last_update_raw"] == max(values)
    assert stats["total_rows"] == 6 and stats["non_null_timestamps"] == stats["comparable_timestamps"] == 5
    assert stats["global_maximum_verified"] is True and stats["timezone_status"] == "explicit_offsets"
    assert (
        (before - latest).total_seconds() / 3600 - 0.001
        <= stats["delay_hours"]
        <= (after - latest).total_seconds() / 3600 + 0.001
    )
    assert result.data["claim_availability"]["claims"]["freshness"] is True
    assert freshness_review_coverage(result, tmp_path) == {"observation": True, "freshness": True}
    assert_measured_receipts(analytical, result)


def test_freshness_does_not_infer_timezone_for_naive_date_only_or_invalid_values(analytical, tmp_path):
    result = analytical.call("check_freshness", schema="main", table="ambiguous_dates")
    stats = result.data["measurements"]["freshness"]
    assert stats["total_rows"] == stats["non_null_timestamps"] == 4
    assert stats["comparable_timestamps"] == 1
    assert stats["last_update_raw"] == "invalid"
    assert stats["delay_hours"] is None and stats["last_update"] is None
    assert stats["global_maximum_verified"] is False
    assert stats["timezone_status"] == "unresolved_or_invalid_timestamps"
    assert result.data["limitations"]
    assert result.data["claim_availability"]["claims"]["observation"] is True
    assert result.data["claim_availability"]["claims"]["freshness"] is False
    assert freshness_review_coverage(result, tmp_path) == {"observation": True, "freshness": False}
    assert_measured_receipts(analytical, result)


@pytest.mark.parametrize("column", ["naive_value", "date_only_value", "invalid_value"])
def test_unqualified_date_populations_keep_observation_but_not_freshness_claim(analytical, tmp_path, column):
    if column == "invalid_value":
        with analytical.oracle() as db:
            for row in db.execute(
                "SELECT invalid_value FROM ambiguous_dates WHERE invalid_value IS NOT NULL"
            ):
                with pytest.raises(ValueError):
                    datetime.fromisoformat(row[0].replace("Z", "+00:00"))
    result = analytical.call("check_freshness", schema="main", table="ambiguous_dates", date_column=column)
    stats = result.data["measurements"]["freshness"]
    assert stats["total_rows"] == 4 and stats["non_null_timestamps"] == 3
    assert stats["comparable_timestamps"] == 0
    assert stats["delay_hours"] is None and stats["last_update"] is None
    assert freshness_review_coverage(result, tmp_path) == {"observation": True, "freshness": False}
    assert_measured_receipts(analytical, result)


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("profile_column", {"column": "amount"}),
        ("value_distribution", {"column": "category"}),
        ("check_freshness", {}),
        ("quality_score", {}),
        ("audit_table", {"columns": "category,amount"}),
    ],
)
def test_empty_population_does_not_become_a_zero_null_ratio_or_good_quality(analytical, name, arguments):
    result = analytical.call(name, schema="main", table="empty_items", **arguments)
    measured = result.data["measurements"]
    if name == "profile_column":
        assert (
            measured["profile"]["total"]
            == measured["profile"]["non_null"]
            == measured["profile"]["distinct_values"]
            == 0
        )
        assert measured["profile"]["null_pct"] is None
        assert measured["profile"]["min_val"] is None and measured["profile"]["max_val"] is None
    if name == "value_distribution":
        assert block_rows(result.data, "Distribution") == []
        assert measured["distribution"]["lignes_non_nulles"] == 0
        assert measured["distribution"]["empty"] is True
        assert measured["distribution"]["tail_pct"] is None
    if name == "check_freshness":
        assert measured["freshness"]["total_rows"] == 0
        assert measured["freshness"]["delay_hours"] is None
        assert measured["freshness"]["global_maximum_verified"] is False
    if name in ("quality_score", "audit_table"):
        quality = measured["quality"]
        assert quality["global_score"] is None and quality["grade"] == "?"
        assert not any(d["measured"] and d["applicable"] for d in quality["dimensions"])
    assert_measured_receipts(analytical, result)


def test_scd_conventional_current_filter_and_all_history_freshness_are_distinct(analytical):
    with analytical.oracle() as db:
        oracle = db.execute(
            "SELECT COUNT(*),MIN(amount),MAX(amount) FROM scd_items WHERE _record_end_date IS NULL"
        ).fetchone()
        latest = db.execute("SELECT MAX(_modified_date) FROM scd_items").fetchone()[0]
    profile = analytical.call("profile_column", schema="main", table="scd_items", column="amount")
    assert (
        tuple(profile.data["measurements"]["profile"][field] for field in ("total", "min_val", "max_val"))
        == tuple(oracle)
        == (2, 10, 20)
    )
    assert profile.data["scope"] == {"rows": "conventional_current_rows", "current_filter_applied": True,
        "conditions": {"op": "is_null", "operand": {"side": "source", "column": "_record_end_date"}}}
    fresh = analytical.call("check_freshness", schema="main", table="scd_items")
    assert fresh.data["measurements"]["freshness"]["total_rows"] == 4
    assert fresh.data["measurements"]["freshness"]["last_update_raw"] == latest == "2020-04-01T00:00:00Z"
    assert fresh.data["scope"] == {"rows": "all_visible_rows", "current_filter_applied": False}
    assert_measured_receipts(analytical, profile)
    assert_measured_receipts(analytical, fresh)


def test_audit_measures_duplicates_completeness_and_invalid_scd_periods(analytical):
    with analytical.oracle() as db:
        duplicates = db.execute(
            "SELECT COUNT(*),SUM(n) FROM (SELECT COUNT(*) n FROM items GROUP BY category HAVING COUNT(*)>1)"
        ).fetchone()
        fill = db.execute("SELECT 100.0*COUNT(category)/COUNT(*) FROM items").fetchone()[0]
        inconsistent = db.execute(
            "SELECT COUNT(*) FROM scd_items WHERE _record_start_date>_record_end_date"
        ).fetchone()[0]
    audit = analytical.call("audit_table", schema="main", table="items", columns="category")
    stats = audit.data["measurements"]
    assert stats["duplicates"]["duplicate_groups"] == duplicates[0] == 2
    assert stats["duplicates"]["implicated_rows"] == duplicates[1] == 4
    assert stats["duplicates"]["total_rows"] == 6
    assert stats["completeness"]["fill_pct"]["category"] == pytest.approx(fill)
    scd = analytical.call(
        "audit_table", schema="main", table="scd_items", columns="amount", code_column="business_id"
    )
    consistency = scd.data["measurements"]["consistency"]
    assert consistency["total_rows"] == 4
    assert consistency["incoherent_dates"] == inconsistent == 1
    assert consistency["active_duplicate_groups"] == 1 and consistency["duplicates_checked"] is True
    assert consistency["dates_checked"] is True
    assert_measured_receipts(analytical, audit)
    assert_measured_receipts(analytical, scd)


def test_quality_reads_real_thresholds_and_does_not_credit_unmeasured_dimensions(analytical):
    configured = analytical.runtime.call(
        "legacy.quality_set_threshold",
        {
            "scope": "completeness",
            "db": "business",
            "schema_name": "main",
            "table_name": "items",
            "column_name": "category",
            "value": 95.0,
            "reason": "Local analytical-port fixture only.",
        },
        idempotency_key="category-completeness-95",
    )
    assert configured.ok, configured.error
    configured_freshness = analytical.runtime.call(
        "legacy.quality_set_threshold",
        {
            "scope": "freshness_override",
            "db": "business",
            "schema_name": "main",
            "table_name": "items",
            "value": 24.0,
            "reason": "48",
        },
        idempotency_key="local-freshness-sla",
    )
    assert configured_freshness.ok, configured_freshness.error
    quality_result = analytical.call("quality_score", schema="main", table="items")
    measured = quality_result.data["measurements"]
    assert measured["completeness"]["columns"] == ["category"]
    assert measured["completeness"]["fill_pct"]["category"] == pytest.approx(100 * 5 / 6)
    quality = measured["quality"]
    dimensions = {dimension["name"]: dimension for dimension in quality["dimensions"]}
    assert dimensions["completeness"]["measured"] is True
    assert dimensions["completeness"]["score"] < 100
    assert dimensions["freshness"]["measured"] is True
    for name in ("referential", "volume", "consistency"):
        assert dimensions[name]["measured"] is False
    assert quality["coverage"] == 0.5
    assert quality["global_score"] is None and quality["grade"] == "?"
    assert_measured_receipts(analytical, quality_result)


@pytest.mark.parametrize("left_table", ["items", "empty_items"])
def test_join_column_candidates_are_physical_metadata_not_validated_relationships(analytical, left_table):
    with analytical.oracle() as db:
        left = {row["name"]: row["type"] for row in db.execute('PRAGMA table_info("' + left_table + '")')}
        right = {row["name"]: row["type"] for row in db.execute("PRAGMA table_info(suppliers)")}
    result = analytical.call(
        "find_join_columns", schema1="main", table1=left_table, schema2="main", table2="suppliers"
    )
    expected = [[name, left[name], right[name]] for name in left if name in right]
    assert result.data["measurements"]["matching_columns"] == expected == [["supplier_id", "TEXT", "TEXT"]]
    assert result.data["metadata_source"] == "physical_columns_in_connector_read_snapshot"
    assert len(result.data["resources"]) == 2
    assert not any(
        item["source"] == "relation.query" for item in analytical.runtime.store.list_evidence(result.run_id)
    )
    assert any("not validated relationships" in limitation for limitation in result.data["limitations"])


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("profile_column", {"schema": "main", "table": "items", "column": "amount"}),
        ("value_distribution", {"schema": "main", "table": "items", "column": "category"}),
        ("check_freshness", {"schema": "main", "table": "items"}),
        ("quality_score", {"schema": "main", "table": "items"}),
        ("audit_table", {"schema": "main", "table": "items", "columns": "category"}),
        (
            "find_join_columns",
            {"schema1": "main", "table1": "items", "schema2": "main", "table2": "suppliers"},
        ),
    ],
)
def test_analytical_ports_refuse_unknown_and_out_of_scope_sources(analytical, name, arguments):
    unknown = analytical.runtime.call("legacy." + name, {"db": "unknown_source", **arguments})
    assert not unknown.ok
    assert unknown.error.code in {"database_not_found", "source_not_found", "table_not_found"}
    locked = analytical.runtime.call("legacy." + name, {"db": "blocked", **arguments})
    assert not locked.ok and locked.error.code in {"access_denied", "source_access_denied"}
    actor = KnowledgeContext("tenant", "workspace", "restricted-reader", frozenset(), frozenset({"read"}))
    with knowledge_scope(actor):
        denied = analytical.runtime.call("legacy." + name, {"db": "business", **arguments})
    assert not denied.ok and denied.error.code in {
        "access_denied",
        "source_access_denied",
        "table_not_found",
        "database_not_found",
    }
    for rejected in (unknown, locked, denied):
        assert not any(
            item["source"] == "relation.query"
            for item in analytical.runtime.store.list_evidence(rejected.run_id)
        )
    assert hashlib.sha256(analytical.source.read_bytes()).hexdigest() == analytical.source_sha


def test_nonexistent_physical_column_is_rejected_without_claiming_a_measurement(analytical):
    result = analytical.runtime.call(
        "legacy.profile_column",
        {"db": "business", "schema": "main", "table": "items", "column": "not_a_column"},
    )
    assert not result.ok and result.error.code == "query_column_unknown"
    assert not any(
        item["source"] == "relation.query" for item in analytical.runtime.store.list_evidence(result.run_id)
    )


def test_existing_table_profile_contract_stays_intact(analytical):
    with analytical.oracle() as db:
        total = db.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        non_null = {
            row["name"]: db.execute('SELECT COUNT("' + row["name"] + '") FROM items').fetchone()[0]
            for row in db.execute("PRAGMA table_info(items)").fetchall()
        }
    result = analytical.runtime.call(
        "legacy.profile_table", {"db": "business", "schema": "main", "table": "items"}
    )
    assert result.ok, result.error
    assert result.data["format"] == "connector_profile"
    assert result.data["row_count"] == total == 6
    assert result.data["non_null"] == non_null
    assert result.data["knowledge_lookup"] == {
        "tool": "doc_lookup",
        "db": "business",
        "schema_name": "main",
        "table_name": "items",
    }
    assert hashlib.sha256(analytical.source.read_bytes()).hexdigest() == analytical.source_sha
