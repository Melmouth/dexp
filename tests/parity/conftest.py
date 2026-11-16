"""Parity fixtures must never reach a database, API or personal transcript store."""
from pathlib import Path
import os
import socket

import pytest


_OFFLINE_STARTUP = '''import socket
_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
def _deny(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        raise RuntimeError("Network access forbidden in parity tests")
    return _connect(self, address)
def _deny_ex(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        raise RuntimeError("Network access forbidden in parity tests")
    return _connect_ex(self, address)
socket.socket.connect = _deny
socket.socket.connect_ex = _deny_ex
try:
    import psycopg2
    def _deny_pg(*args, **kwargs):
        raise RuntimeError("Live PostgreSQL forbidden in parity tests")
    psycopg2.connect = _deny_pg
except ImportError:
    pass
'''


@pytest.fixture(autouse=True)
def isolated_parity_environment(tmp_path, monkeypatch):
    original = socket.socket.connect
    def offline(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            raise AssertionError('Network access forbidden in parity tests')
        return original(sock, address)
    monkeypatch.setattr(socket.socket, 'connect', offline)
    monkeypatch.setattr(socket.socket, 'connect_ex', offline)
    try:
        import psycopg2
    except ImportError:
        pass
    else:
        def deny_postgres(*args, **kwargs):
            raise AssertionError('Live PostgreSQL forbidden in parity tests')
        monkeypatch.setattr(psycopg2, 'connect', deny_postgres)
    guard = tmp_path / 'offline_startup'
    guard.mkdir()
    (guard / 'sitecustomize.py').write_text(_OFFLINE_STARTUP)
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join(filter(None, (str(guard), os.environ.get('PYTHONPATH')))))
    for key in tuple(os.environ):
        if key.startswith('NIFI_') or (key.startswith('HLK_') and key.endswith('_URL')):
            monkeypatch.delenv(key)
    state = tmp_path / 'isolated_state'
    state.mkdir()
    for name, path in {
        'HARNESS_STATE_DIR': state, 'HARNESS_REPO_ROOT': tmp_path,
        'JOIN_CATALOG_PATH': state / 'catalog.sqlite3',
        'HLK_EVIDENCE_PATH': state / 'evidence.sqlite3',
        'ETL_SNAPSHOT_PATH': state / 'etl.sqlite3',
        'COST_REGISTRY_PATH': state / 'costs.sqlite3',
        'CLAUDE_CONFIG_DIR': tmp_path / 'fixture_transcripts',
    }.items():
        monkeypatch.setenv(name, str(path))
    monkeypatch.setenv('COLUMN_INDEX_REBUILD', 'never')
    monkeypatch.delenv('HARNESS_CONTEXT_PACK', raising=False)
