"""Explicit operator backup of a SQLite catalogue, including committed WAL pages."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import sqlite3
from uuid import uuid4


def backup(source: Path, destination: Path, *, retention_days=14, dry_run=False):
    source, destination = Path(source).resolve(strict=True), Path(destination).resolve()
    if not source.is_file() or type(retention_days) is not int or retention_days < 1:
        raise ValueError('An existing SQLite catalogue and positive retention are required')
    if dry_run:
        return {'created': False, 'dry_run': True, 'source': str(source), 'destination': str(destination)}
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    target = destination / ('join_catalog_' + stamp + '_' + uuid4().hex + '.db')
    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
            with closing(sqlite3.connect(target)) as copied:
                original.backup(copied)
                copied.execute('PRAGMA journal_mode=DELETE')
                if copied.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                    raise ValueError('The backup failed its integrity check')
                tables = [row[0] for row in copied.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
                counts = {name: copied.execute('SELECT count(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
                    for name in tables}
        with target.open('rb') as stream:
            os.fsync(stream.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    # Prune only this command's recognized regular files, after a verified copy.
    cutoff = datetime.now(timezone.utc).timestamp() - retention_days * 86400
    removed = 0
    for previous in destination.glob('join_catalog_*.db'):
        recognized = re.fullmatch(r'join_catalog_[0-9]{8}T[0-9]{6}Z_[0-9a-f]{32}\.db', previous.name)
        if (recognized and previous not in {target, source} and not previous.is_symlink()
                and previous.is_file() and previous.stat().st_mtime < cutoff):
            previous.unlink()
            removed += 1
    return {'created': True, 'path': str(target), 'tables': counts, 'removed_backups': removed}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--dest', type=Path, required=True)
    parser.add_argument('--retention-days', type=int, default=14)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    try:
        result = backup(args.source, args.dest, retention_days=args.retention_days, dry_run=args.dry_run)
    except (ValueError, OSError, sqlite3.Error):
        print(json.dumps({'ok': False, 'error': 'catalog_backup_failed'}))
        return 1
    print(json.dumps({'ok': True, **result}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
