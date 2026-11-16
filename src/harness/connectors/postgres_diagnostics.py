"""Explicit read-only PostgreSQL infrastructure checks through one source session."""

from __future__ import annotations

from harness.analysis.plans import ReadPlan, ReadStep, PlanExecutor
from harness.core import Failure, Result

STATEMENTS = (
    (
        "Recovery & Uptime",
        "SELECT pg_is_in_recovery() AS in_recovery,\n       pg_postmaster_start_time() AS started_at,\n       NOW() - pg_postmaster_start_time() AS uptime",
    ),
    (
        "Réplication WAL",
        "SELECT pg_last_wal_receive_lsn() AS last_receive_lsn,\n       pg_last_wal_replay_lsn() AS last_replay_lsn,\n       pg_last_xact_replay_timestamp() AS last_replay_ts,\n       NOW() - pg_last_xact_replay_timestamp() AS replay_lag",
    ),
    (
        "Tables UNLOGGED",
        "SELECT n.nspname AS schema, c.relname AS table_name,\n       c.reltuples::bigint AS est_rows,\n       pg_size_pretty(pg_total_relation_size(c.oid)) AS total_size\nFROM pg_class c\nJOIN pg_namespace n ON n.oid = c.relnamespace\nWHERE c.relpersistence = 'u' AND c.relkind = 'r'\n  AND n.nspname NOT LIKE 'pg_%'\nORDER BY pg_total_relation_size(c.oid) DESC\nLIMIT 50",
    ),
    (
        "Conflits réplication",
        "SELECT confl_tablespace, confl_lock, confl_snapshot,\n       confl_bufferpin, confl_deadlock\nFROM pg_stat_database_conflicts\nWHERE datname = current_database()",
    ),
    (
        "Stats base",
        "SELECT numbackends, xact_commit, xact_rollback,\n       blks_read, blks_hit,\n       CASE WHEN blks_hit + blks_read > 0\n            THEN round(100.0 * blks_hit / (blks_hit + blks_read), 2)\n            ELSE 0 END AS cache_hit_pct,\n       tup_returned, tup_fetched,\n       conflicts, deadlocks\nFROM pg_stat_database\nWHERE datname = current_database()",
    ),
    (
        "Config serveur",
        "SELECT name, setting\nFROM pg_settings\nWHERE name IN (\n  'hot_standby', 'hot_standby_feedback',\n  'max_standby_streaming_delay', 'max_standby_archive_delay',\n  'wal_level', 'max_worker_processes',\n  'shared_buffers', 'effective_cache_size', 'work_mem'\n)\nORDER BY name",
    ),
)


def diagnose(session, alias):
    plan = ReadPlan(
        tuple(ReadStep(str(index), label, sql) for index, (label, sql) in enumerate(STATEMENTS)), "postgres"
    )
    receipts = PlanExecutor(session, "postgres").execute(plan)
    blocks, errors = [], []
    for index, receipt in enumerate(receipts):
        measured = receipt.get("result", {})
        block = {
            "index": index,
            "label": receipt["label"],
            "status": receipt["status"],
            "columns": measured.get("columns", []),
            "rows": measured.get("rows", []),
            "total": None if measured.get("truncated") or not measured else len(measured["rows"]),
            "truncated": measured.get("truncated", False),
            "source": alias,
        }
        if receipt.get("error"):
            block["error"] = receipt["error"]
            errors.append(receipt["error"])
        blocks.append(block)
    data = {
        "format": "tool_result",
        "schema_version": 1,
        "tool": "infra_check",
        "family": "query",
        "status": "partial" if errors else "completed",
        "data": {},
        "blocks": blocks,
        "meta": {
            "executed": True,
            "coverage": {},
            "claim_availability": {"schema_version": 1, "claims": {"observation": not bool(errors)}},
            "source_state": {"read_snapshot": session.snapshot_id},
            "scope": {"kind": "source_infrastructure", "db": alias},
            "limitations": ["Infrastructure observations do not measure business data quality."],
            "errors": errors,
        },
        "_execution_receipts": list(session.receipts),
    }
    return Result(
        ok=not bool(errors),
        data=data,
        error=Failure(errors[0]["code"], errors[0]["message"]) if errors else None,
    )
