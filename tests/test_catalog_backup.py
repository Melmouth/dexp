"""Operator catalogue backup uses committed WAL state and conservative retention."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import time

import pytest

from harness.persistence.catalog_backup import backup, main


def catalog(path):
    connection=sqlite3.connect(path)
    connection.execute('PRAGMA journal_mode=WAL')
    connection.execute('PRAGMA wal_autocheckpoint=0')
    connection.execute('CREATE TABLE "knowledge notes"(id INTEGER PRIMARY KEY, content TEXT, active INTEGER)')
    connection.executemany('INSERT INTO "knowledge notes" VALUES(?,?,?)',[(1,'Une règle durable',1),(2,'Ancienne règle',0)])
    connection.commit()
    return connection


def old(path,days=20):
    stamp=time.time()-days*86400
    os.utime(path,(stamp,stamp))
    return path


def test_backup_reads_committed_wal_with_live_writer_and_preserves_source(tmp_path):
    source=tmp_path/'catalog.db'
    with closing(catalog(source)) as writer:
        writer.execute('INSERT INTO "knowledge notes" VALUES(3,?,1)',('Version présente uniquement dans le WAL',))
        writer.commit()
        assert source.with_name(source.name+'-wal').stat().st_size>0
        before=writer.execute('SELECT * FROM "knowledge notes" ORDER BY id').fetchall()
        result=backup(source,tmp_path/'backups')
        target=Path(result['path'])
        assert result['created'] and result['tables']=={'knowledge notes':3}
        with closing(sqlite3.connect(target)) as copied:
            assert copied.execute('PRAGMA integrity_check').fetchone()==('ok',)
            assert copied.execute('SELECT * FROM "knowledge notes" ORDER BY id').fetchall()==before
        assert writer.execute('SELECT * FROM "knowledge notes" ORDER BY id').fetchall()==before
        writer.execute('INSERT INTO "knowledge notes" VALUES(4,?,1)',('Après sauvegarde',))
        writer.commit()
        with closing(sqlite3.connect(target)) as copied:
            assert copied.execute('SELECT count(*) FROM "knowledge notes"').fetchone()[0]==3
        if os.name=='posix':assert target.stat().st_mode&0o777==0o600


def test_invalid_database_does_not_publish_or_prune_and_keeps_previous_bytes(tmp_path):
    destination=tmp_path/'backups';destination.mkdir()
    previous=destination/('join_catalog_20260101T010101Z_'+'a'*32+'.db')
    previous.write_bytes(b'precious previous bytes');old(previous)
    invalid=tmp_path/'invalid.db';invalid.write_bytes(b'not sqlite')
    before={p.name:p.read_bytes() for p in destination.iterdir()}
    with pytest.raises(sqlite3.DatabaseError):backup(invalid,destination,retention_days=1)
    assert {p.name:p.read_bytes() for p in destination.iterdir()}==before
    assert main(['--source',str(invalid),'--dest',str(destination)])==1
    assert {p.name:p.read_bytes() for p in destination.iterdir()}==before


def test_retention_only_removes_expired_generated_backups_and_never_source(tmp_path):
    destination=tmp_path/'backups';destination.mkdir()
    source=destination/('join_catalog_20260101T010101Z_'+'b'*32+'.db')
    with closing(catalog(source)):pass
    old(source)
    previous=destination/('join_catalog_20260102T010101Z_'+'c'*32+'.db')
    with closing(catalog(previous)):pass
    old(previous)
    recent=destination/('join_catalog_20260103T010101Z_'+'d'*32+'.db');recent.write_bytes(b'recent')
    unrelated=destination/'join_catalog_personal.db';unrelated.write_bytes(b'personal');old(unrelated)
    invalid_uuid=destination/'join_catalog_20260101T010101Z_wrong.db';invalid_uuid.write_bytes(b'foreign');old(invalid_uuid)
    outside=tmp_path/'outside.db';outside.write_bytes(b'outside');old(outside)
    linked=destination/('join_catalog_20260104T010101Z_'+'e'*32+'.db');linked.symlink_to(outside)
    directory=destination/('join_catalog_20260105T010101Z_'+'f'*32+'.db');directory.mkdir();old(directory)
    result=backup(source,destination,retention_days=1)
    assert result['removed_backups']==1 and not previous.exists()
    assert source.is_file() and recent.read_bytes()==b'recent'
    assert unrelated.read_bytes()==b'personal' and invalid_uuid.read_bytes()==b'foreign'
    assert linked.is_symlink() and outside.read_bytes()==b'outside' and directory.is_dir()
    assert Path(result['path']).is_file()


def test_dry_run_does_not_create_destination_or_touch_wal(tmp_path):
    source=tmp_path/'catalog.db'
    with closing(catalog(source)):
        wal=source.with_name(source.name+'-wal');before=wal.read_bytes()
        destination=tmp_path/'backups'
        assert backup(source,destination,dry_run=True)['created'] is False
        assert not destination.exists() and wal.read_bytes()==before


@pytest.mark.parametrize('retention',[0,-1,True,1.5])
def test_invalid_retention_has_no_side_effect(tmp_path,retention):
    source=tmp_path/'catalog.db'
    with closing(catalog(source)):pass
    destination=tmp_path/'backups'
    with pytest.raises(ValueError):backup(source,destination,retention_days=retention)
    assert not destination.exists()
