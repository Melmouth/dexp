"""Operator bootstrap is confined to a private worker journal, never live state."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import sqlite3

import pytest

from harness.clients.hooks import handle_event
from harness.persistence import connect_local_state
from harness.persistence.connection import MigrationRequired
from harness.persistence.revisions import HEAD
from harness.product.native_hooks import prepare_hook_journal
from harness.product.native_policy import ProviderAdmissionError


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.delenv('HARNESS_CLIENT_STATE_DIR', raising=False)
    root = tmp_path / 'workers'
    home = root / ('a' * 64)
    workspace = home / 'workspace'
    root.mkdir(mode=0o700)
    home.mkdir(mode=0o700)
    workspace.mkdir(mode=0o700)
    return root, home, workspace


def journal_path(worker):
    return worker[2] / '.harness' / 'clients' / 'hooks.sqlite3'


def historical_copy(worker):
    path = journal_path(worker)
    path.parent.mkdir(parents=True, mode=0o700)
    with sqlite3.connect(path) as db:
        db.executescript('''CREATE TABLE sessions(client TEXT NOT NULL,session TEXT NOT NULL,
            state TEXT NOT NULL,PRIMARY KEY(client,session));
            CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT,client TEXT NOT NULL,
            session TEXT NOT NULL,event TEXT NOT NULL,status TEXT NOT NULL,created_at REAL NOT NULL);''')
        db.execute('INSERT INTO sessions VALUES(?,?,?)', ('codex', 'old-session', '{"receipt":"ancienne épreuve"}'))
        db.execute('INSERT INTO events VALUES(?,?,?,?,?,?)', (17, 'codex', 'old-session', 'SessionStart', 'observed', 123.5))
    return path


def contents(path):
    with sqlite3.connect(f'file:{path}?mode=ro', uri=True) as db:
        return {table: db.execute('SELECT * FROM ' + table + ' ORDER BY 1').fetchall()
                for table in ('sessions', 'events')}


def test_private_historical_journal_is_explicitly_migrated_without_losing_rows_or_credentials(worker):
    path = historical_copy(worker)
    before = contents(path)
    credentials = worker[1] / '.codex' / 'auth.json'
    credentials.parent.mkdir(mode=0o700)
    credentials.write_bytes(b'{"fixture_only":"not-a-real-credential"}\n')
    credential_hash = hashlib.sha256(credentials.read_bytes()).hexdigest()
    with pytest.raises(MigrationRequired), closing(connect_local_state(path, logical_name='clients/hooks.sqlite3')):
        pass
    result = prepare_hook_journal(*worker)
    assert result == {'path': str(path), 'revision': HEAD, 'prepared': True}
    assert contents(path) == before
    assert prepare_hook_journal(*worker) == result
    assert contents(path) == before
    assert hashlib.sha256(credentials.read_bytes()).hexdigest() == credential_hash
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == (HEAD,)
        assert db.execute('SELECT logical_name FROM harness_schema_contracts').fetchone() == ('clients/hooks.sqlite3',)
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_fresh_preparation_allows_real_hook_event_and_keeps_obsolete_writers_fenced(worker, client):
    result = prepare_hook_journal(*worker)
    assert result['revision'] == HEAD
    event = handle_event(worker[2], client, 'SessionStart', {'session_id': 'fixture-main', 'source': 'startup'})
    assert event['hookSpecificOutput']['hookEventName'] == 'SessionStart'
    with sqlite3.connect(result['path']) as db:
        assert db.execute('SELECT count(*) FROM sessions WHERE client=?', (client,)).fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM events WHERE client=?', (client,)).fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError, match='harness_writer_revision'):
            db.execute('DELETE FROM sessions')


@pytest.mark.parametrize('variant', ['relative', 'invalid-type', 'public-root', 'public-home', 'bad-home', 'outside-home', 'external-workspace'])
def test_untrusted_worker_layouts_are_rejected_before_journal_creation(worker, tmp_path, variant):
    root, home, workspace = worker
    if variant == 'relative':
        root = Path('workers')
    elif variant == 'invalid-type':
        root = None
    elif variant == 'public-root':
        root.chmod(0o755)
    elif variant == 'public-home':
        home.chmod(0o755)
    elif variant == 'bad-home':
        home = root / 'not-a-server-worker'
    elif variant == 'outside-home':
        home = tmp_path / ('a' * 64)
        workspace = home / 'workspace'
    else:
        workspace = tmp_path / 'customer-source'
    with pytest.raises(ProviderAdmissionError) as error:
        prepare_hook_journal(root, home, workspace)
    assert error.value.code == 'unsafe_hook_journal'
    assert not journal_path(worker).exists()


@pytest.mark.parametrize('location', ['root', 'home', 'workspace', 'harness', 'clients', 'journal', 'wal', 'hardlink'])
def test_symlinks_and_hardlinked_source_files_are_never_adopted(worker, tmp_path, location):
    root, home, workspace = worker
    source = tmp_path / 'customer-source.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE private_source(value TEXT)')
        db.execute("INSERT INTO private_source VALUES('fixture-source')")
    before = source.read_bytes()
    journal = journal_path(worker)
    if location == 'root':
        alias = tmp_path / 'worker-alias'
        alias.symlink_to(root, target_is_directory=True)
        root, home, workspace = alias, alias / home.name, alias / home.name / 'workspace'
    elif location == 'home':
        alias = root / ('b' * 64)
        alias.symlink_to(home, target_is_directory=True)
        home, workspace = alias, alias / 'workspace'
    elif location == 'workspace':
        workspace.rmdir()
        workspace.symlink_to(tmp_path, target_is_directory=True)
    elif location in ('harness', 'clients'):
        directory = workspace / '.harness'
        if location == 'clients':
            directory.mkdir()
            directory /= 'clients'
        directory.symlink_to(tmp_path, target_is_directory=True)
    else:
        journal.parent.mkdir(parents=True, mode=0o700)
        if location == 'hardlink':
            journal.hardlink_to(source)
        else:
            Path(str(journal) + ('-wal' if location == 'wal' else '')).symlink_to(source)
    with pytest.raises(ProviderAdmissionError) as error:
        prepare_hook_journal(root, home, workspace)
    assert error.value.code == 'unsafe_hook_journal'
    assert source.read_bytes() == before


def test_local_journal_ignores_remote_registry_environment_and_never_connects_postgres(worker, monkeypatch):
    import harness.persistence.connection as connection
    import harness.persistence.settings as settings
    path = journal_path(worker)
    remote = settings.PersistenceSettings(mode='postgres', dsn_env='TEST_HOOK_PG_DSN', namespace='fixture-remote')
    registry = {worker[0]: remote}
    monkeypatch.setattr(settings, '_TREES', registry)
    monkeypatch.setattr(connection, '_REMOTE', {'paths': {str(path)}})
    monkeypatch.setenv('TEST_HOOK_PG_DSN', 'postgresql://127.0.0.1:1/must-not-connect')
    def forbidden(*args, **kwargs):
        raise AssertionError('Local hook admission must not connect or register remote state')
    monkeypatch.setattr(connection, 'PGConnection', forbidden)
    monkeypatch.setattr(settings, 'register_tree', forbidden)
    assert prepare_hook_journal(*worker)['revision'] == HEAD
    assert registry == {worker[0]: remote}


def test_unknown_schema_at_the_exact_path_is_refused_without_adopting_customer_tables(worker):
    path = journal_path(worker)
    path.parent.mkdir(parents=True, mode=0o700)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE customer_data(value TEXT)')
        db.execute("INSERT INTO customer_data VALUES('fixture-source')")
    with pytest.raises(ProviderAdmissionError) as error:
        prepare_hook_journal(*worker)
    assert error.value.code == 'hook_journal_preparation_failed'
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT * FROM customer_data').fetchall() == [('fixture-source',)]
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='alembic_version'").fetchall()


def test_different_worker_homes_can_prepare_concurrently_without_crossed_migrations(worker):
    root = worker[0]
    workers = []
    for number in range(4):
        home = root / f'{number:064x}'
        home.mkdir(mode=0o700)
        workspace = home / 'workspace'
        workspace.mkdir(mode=0o700)
        workers.append((root, home, workspace))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda paths: prepare_hook_journal(*paths), workers))
    assert len({item['path'] for item in results}) == 4
    for result in results:
        assert result['revision'] == HEAD
        with sqlite3.connect(result['path']) as db:
            assert db.execute('SELECT version_num FROM alembic_version').fetchone() == (HEAD,)
            assert db.execute('SELECT count(*) FROM sessions').fetchone() == (0,)
