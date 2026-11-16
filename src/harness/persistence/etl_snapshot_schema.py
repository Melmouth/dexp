"""Immutable snapshot schema used only to resume published state migrations.

Graph execution and connector ingestion are owned by harness.graph.
This module retains the exact historical DDL, without a source driver.
"""
from __future__ import annotations

import sqlite3


def _init_schema(conn: sqlite3.Connection) -> None:
    """Crée les tables du snapshot si elles n'existent pas."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS snapshot_meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS table_nodes (
            name        TEXT PRIMARY KEY,
            layer       TEXT NOT NULL,
            schema_name TEXT NOT NULL,
            sources     TEXT NOT NULL DEFAULT '[]',
            targets     TEXT NOT NULL DEFAULT '[]',
            processors  TEXT NOT NULL DEFAULT '[]',
            groups_list TEXT NOT NULL DEFAULT '[]',
            read_count  INTEGER NOT NULL DEFAULT 0,
            write_count INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS sql_entries (
            rowid_pk       INTEGER PRIMARY KEY AUTOINCREMENT,
            processor_name TEXT NOT NULL,
            processor_id   TEXT NOT NULL,
            group_path     TEXT NOT NULL,
            sql_text       TEXT NOT NULL,
            source_tables  TEXT NOT NULL DEFAULT '[]',
            target_tables  TEXT NOT NULL DEFAULT '[]',
            column_mapping TEXT NOT NULL DEFAULT '{}',
            is_ddl         INTEGER NOT NULL DEFAULT 0,
            has_template_target INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS processor_info (
            proc_id           TEXT PRIMARY KEY,
            name              TEXT NOT NULL,
            proc_type         TEXT NOT NULL,
            group_path        TEXT NOT NULL,
            state             TEXT NOT NULL DEFAULT 'UNKNOWN',
            implicit_table    TEXT NOT NULL DEFAULT '',
            implicit_statement TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS connections (
            rowid_pk         INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id        TEXT NOT NULL,
            source_name      TEXT NOT NULL,
            source_type      TEXT NOT NULL,
            destination_id   TEXT NOT NULL,
            destination_name TEXT NOT NULL,
            destination_type TEXT NOT NULL,
            relationships    TEXT NOT NULL DEFAULT '[]',
            group_path       TEXT NOT NULL DEFAULT ''
        );

        CREATE INDEX IF NOT EXISTS idx_sql_proc_id
            ON sql_entries(processor_id);
        CREATE INDEX IF NOT EXISTS idx_sql_target
            ON sql_entries(target_tables);
        CREATE INDEX IF NOT EXISTS idx_conn_src
            ON connections(source_id);
        CREATE INDEX IF NOT EXISTS idx_conn_dst
            ON connections(destination_id);
    """)
