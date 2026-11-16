"""Offline maintenance releases SQLite handles before returning to its caller."""

from contextlib import closing
import gc
import json
import sqlite3

import pytest

from harness.persistence.backup import _reconcile_local_authority
from tools.qualify_methodology_behavior import prepare_fixture, query_receipts


@pytest.fixture
def no_automatic_gc():
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()
        gc.collect()


def test_reconciliation_commits_and_releases_wal_without_garbage_collection(tmp_path, no_automatic_gc):
    path = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL").fetchone()
        db.execute("CREATE TABLE idempotency(status TEXT)")
        db.execute("INSERT INTO idempotency VALUES('running')")
        db.execute("CREATE TABLE action_authorizations(revoked_at REAL)")
        db.execute("INSERT INTO action_authorizations VALUES(NULL)")
    _reconcile_local_authority(path)
    with closing(sqlite3.connect(path, timeout=.1)) as db:
        assert db.execute("SELECT status FROM idempotency").fetchone()[0] == "uncertain"
        assert db.execute("SELECT revoked_at FROM action_authorizations").fetchone()[0] is not None
        assert db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"


def test_reconciliation_failure_releases_the_database(tmp_path, no_automatic_gc):
    path = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL").fetchone()
        db.execute("CREATE TABLE alembic_version(version_num TEXT)")
        db.execute("INSERT INTO alembic_version VALUES('unknown-revision')")
    with pytest.raises(ValueError, match="Unknown SQLite state revision"):
        _reconcile_local_authority(path)
    with closing(sqlite3.connect(path, timeout=.1)) as db:
        assert db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"


def test_qualification_query_reader_closes_its_connection(tmp_path, no_automatic_gc):
    path = tmp_path / "runtime.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL").fetchone()
        db.execute("CREATE TABLE calls(id TEXT,capability TEXT,result TEXT)")
        db.execute("INSERT INTO calls VALUES(?,?,?)", ("call", "legacy.execute_sql", json.dumps({"ok": True})))
    assert query_receipts(path, ["call"]) == [{"capability": "legacy.execute_sql", "result": {"ok": True}}]
    with closing(sqlite3.connect(path, timeout=.1)) as db:
        assert db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"


def test_fixture_preparation_explicitly_closes_the_committed_source(tmp_path, monkeypatch):
    native = sqlite3.connect
    opened = []

    class TrackedConnection(sqlite3.Connection):
        explicitly_closed = False

        def close(self):
            self.explicitly_closed = True
            return super().close()

    def connect(*args, **kwargs):
        connection = native(*args, **dict(kwargs, factory=TrackedConnection))
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    root = tmp_path / "fixture"
    prepare_fixture(root)
    assert opened and all(connection.explicitly_closed for connection in opened)
    with closing(native(root / "source.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 5
