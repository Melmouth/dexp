"""Offline CLI recovery accepts the published 0003 state without lowering fences."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

from alembic import command
from alembic.config import Config as AlembicConfig
import pytest

from harness.persistence import PersistenceSettings
from harness.persistence.backup import backup_sqlite_product, restore_sqlite_product
from harness.persistence.revisions import HEAD
from harness.persistence.sqlite_core import SQLiteCoreConnection
from harness.product.config import ProductConfig

from test_sqlite_product_backup import full_archive  # noqa: F401


OLD = '0003_product_industrialization'


def old_authority(path, logical, revision=OLD):
    """Execute the real frozen Alembic revisions through 0003, without 0004."""
    from harness.persistence import revisions
    path.parent.mkdir(parents=True, exist_ok=True)
    settings = PersistenceSettings()
    database = SQLiteCoreConnection(path, logical, settings)
    database.target = SimpleNamespace(settings=settings, logical_name=logical, schema=None)
    configuration = AlembicConfig()
    configuration.set_main_option('script_location', str(Path(revisions.__file__).with_name('alembic')))
    configuration.attributes.update(connection=database.core, adapter=database)
    command.upgrade(configuration, revision)
    from harness.persistence.industrialization import contract_extension
    canonical, objects = revisions.baseline_for(logical)
    published = {'canonical_authority': canonical, 'objects': objects, 'operator_extension': objects is None,
        'industrialization': contract_extension(database.target)}
    if revision in ('0004_catalog_maintenance','0005_conversation_artifacts','0006_module_synergy'):
        from harness.persistence.alembic.maintenance_0004 import contract_extension as maintenance
        published['catalog_maintenance']=maintenance(database.target)
    if revision in ('0005_conversation_artifacts','0006_module_synergy'):
        migration_root=Path(revisions.__file__).with_name('alembic')
        published['conversation_artifacts']=[hashlib.sha256((migration_root/name).read_bytes()).hexdigest()
            for name in ('versions/0005_conversation_artifacts.py','fence_0005.py')]
    if revision=='0006_module_synergy':
        published['module_synergy']=[hashlib.sha256((migration_root/name).read_bytes()).hexdigest()
            for name in ('versions/0006_module_synergy.py','synergy_0006.py','fence_0006.py')]
    database.core.exec_driver_sql('UPDATE harness_schema_contracts SET baseline_sha256=? WHERE id=1',
        (hashlib.sha256(json.dumps(published, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),))
    database.commit()
    database.create_function('harness_writer_revision', 0, lambda: revision)
    return database


def test_revision_0004_preserves_artifacts_and_upgrades_only_system_document_profiles(tmp_path):
    from harness.persistence import migration_context
    from harness.product.store import ProductStore

    path=tmp_path/'product.sqlite3'
    with closing(old_authority(path,'product.sqlite3','0004_catalog_maintenance')) as database, database:
        database.execute("INSERT INTO meta VALUES('schema_version','1')")
        database.execute("INSERT INTO sessions VALUES('session','alice','main','codex','personal','Kept','binding','active',1)")
        database.execute("""INSERT INTO private_artifacts
            VALUES('artifact','session','alice','old.md','storage-key','source-sha',4,'ready','receipt',1)""")
        database.execute("INSERT INTO authz_profiles VALUES('user','User','[\"document.read\"]',1,1)")
        database.execute("INSERT INTO authz_profiles VALUES('custom','Custom','[\"document.read\"]',0,1)")
    with migration_context():
        store=ProductStore(tmp_path)
    try:
        with store.read_db() as database:
            artifact=database.execute("SELECT * FROM private_artifacts WHERE id='artifact'").fetchone()
            assert artifact['object_key']=='storage-key' and artifact['path_version'] is None
            assert dict(database.execute('SELECT id,permissions FROM authz_profiles'))=={
                'user':'["document.read","document.render","document.write"]','custom':'["document.read"]'}
            assert database.execute('SELECT version_num FROM alembic_version').fetchone()[0]==HEAD
    finally:
        store.close()


def rows(path, table):
    with closing(sqlite3.connect(path)) as database:
        return sorted(database.execute('SELECT * FROM "' + table + '"').fetchall())


def cli(*arguments):
    completed = subprocess.run([sys.executable, '-m', 'harness.product_cli', *map(str, arguments)],
        capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


@pytest.fixture(params=[OLD,'0005_conversation_artifacts','0006_module_synergy'])
def previous(tmp_path,request):
    state, workspace_state = tmp_path / 'old-product', tmp_path / 'old-workspace'
    primary, catalog = state / 'product.sqlite3', workspace_state / 'data/catalog.sqlite3'
    with closing(old_authority(primary, 'product.sqlite3',request.param)) as database, database:
        database.execute("INSERT INTO meta VALUES('schema_version','1')")
        database.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)',
            ('session', 'alice', 'main', 'codex', 'personal', 'Kept conversation', 'binding', 'active', 1.0))
        database.execute('INSERT INTO bindings VALUES(?,?,?,?,?)', ('binding', 'session', 1, '{}', 1.0))
        database.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            ('task', 'session', 'alice', 'binding', 'key', 'hash', 'Kept request', 'completed', None, 1.0, 1.0))
        database.execute('INSERT INTO events(session_id,task_id,type,payload,created_at) VALUES(?,?,?,?,?)',
            ('session','task','assistant.message','{"text":"Original answer"}',1.0))
        database.execute('INSERT INTO private_auth_state(kind,key_hash,content,expires_at) VALUES(?,?,?,?)',
            ('fixture', 'fixture-only-not-a-credential', '{}', 1.0))
    with closing(old_authority(catalog, 'data/catalog.sqlite3',request.param)) as database, database:
        database.execute('INSERT INTO resources(id,source,namespace,name,columns_json,observed_at) VALUES(?,?,?,?,?,?)',
            ('data://business/main/orders', 'business', 'main', 'orders', '[]', '2026-01-01'))
        database.execute('INSERT INTO annotations VALUES(?,?,?,?,?,?,?)',
            ('note', 'data://business/main/orders', 'rule', 'Keep the original date.', 'confirmed', 'fixture', '2026-01-01'))
        database.execute('INSERT INTO join_catalog(source_schema,source_table,source_column,target_schema,target_table,target_column,cardinality,notes) VALUES(?,?,?,?,?,?,?,?)',
            ('main','orders','buyer_id','main','buyers','buyer_id','many-to-one','Preserve the buyer relation.'))
    config_path = tmp_path / 'old-server.json'
    harness = tmp_path / 'old-harness.toml'
    harness.write_text('[harness]\nstate=' + json.dumps(str(workspace_state)) + '\ncompatibility=true\ngrants=["read","legacy"]\n')
    config_path.write_text(json.dumps({'state': str(state), 'workspaces': [{'id': 'main', 'config_path': str(harness)}]}))
    target_harness, target_path = tmp_path / 'new-harness.toml', tmp_path / 'new-server.json'
    target_state, target_workspace = tmp_path / 'new-product', tmp_path / 'new-workspace'
    target_harness.write_text(harness.read_text().replace(str(workspace_state), str(target_workspace)))
    target_path.write_text(json.dumps({'state': str(target_state), 'workspaces': [{'id': 'main', 'config_path': str(target_harness)}]}))
    return SimpleNamespace(config_path=config_path, target_path=target_path, primary=primary, catalog=catalog,revision=request.param,
        target_primary=target_state / 'product.sqlite3', target_catalog=target_workspace / 'data/catalog.sqlite3',
        archive=tmp_path / 'archive')


def test_current_offline_cli_backs_up_retained_revision_restores_then_explicitly_migrates_without_row_changes(previous):
    item = previous
    expected = {table: rows(item.primary, table) for table in ('sessions', 'bindings', 'tasks','events')}
    knowledge = {table:rows(item.catalog,table) for table in ('annotations','join_catalog')}
    assert cli('backup', '--config', item.config_path, '--output', item.archive, '--quiescent')['status'] == 'backed_up'
    assert len(rows(item.primary, 'private_auth_state')) == 1
    manifest = json.loads((item.archive / 'manifest.json').read_text())
    product_copy = next(entry for entry in manifest['databases'] if entry['scope'] == 'product')
    assert rows(item.archive / product_copy['archive'], 'private_auth_state') == []
    restored = cli('restore-state', '--config', item.target_path, '--backup', item.archive)
    assert restored['status'] == 'restored' and restored['requires_explicit_migration'] is True
    assert rows(item.target_primary, 'alembic_version') == [(item.revision,)]
    assert rows(item.target_primary, 'private_auth_state') == []
    for table, values in expected.items():
        assert rows(item.target_primary, table) == values
    for table,values in knowledge.items():assert rows(item.target_catalog,table)==values
    with closing(sqlite3.connect(item.target_primary)) as database:
        database.create_function('harness_writer_revision', 0, lambda: HEAD)
        with pytest.raises(sqlite3.IntegrityError, match='obsolete state writer'):
            database.execute("UPDATE sessions SET title='blocked' WHERE id='session'")
    migrated = cli('migrate-state', '--config', item.target_path)
    assert migrated['sources_contacted'] is migrated['models_contacted'] is False
    assert rows(item.target_primary, 'alembic_version') == [(HEAD,)]
    for table, values in expected.items():
        assert rows(item.target_primary, table) == values
    for table,values in knowledge.items():assert rows(item.target_catalog,table)==values
    assert rows(item.target_catalog, 'knowledge_assistance') == []
    assert rows(item.target_catalog, 'knowledge_identity_index') == []
    with closing(sqlite3.connect(item.target_primary)) as database:
        database.create_function('harness_writer_revision', 0, lambda: OLD)
        with pytest.raises(sqlite3.IntegrityError, match='obsolete state writer'):
            database.execute("UPDATE sessions SET title='blocked' WHERE id='session'")


@pytest.mark.parametrize('revision', ['0003_unknown', '9999_future'])
def test_unknown_archive_revision_is_still_refused_before_restore(previous, revision):
    item = previous
    cli('backup', '--config', item.config_path, '--output', item.archive, '--quiescent')
    manifest_path = item.archive / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    entry = next(entry for entry in manifest['databases'] if entry['scope'] == 'product')
    archived = item.archive / entry['archive']
    with sqlite3.connect(archived) as database:
        database.execute('UPDATE alembic_version SET version_num=?', (revision,))
    value = archived.read_bytes()
    entry.update(sha256=hashlib.sha256(value).hexdigest(), bytes=len(value))
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='Unknown SQLite state revision'):
        restore_sqlite_product(ProductConfig.load(item.target_path), item.archive)
    assert not item.target_primary.exists()


def test_backup_retains_0004_assistance_identity_and_their_writer_fences(full_archive):
    from harness.config import Config
    item = full_archive
    catalog = item.core.state / 'data/catalog.sqlite3'
    with sqlite3.connect(catalog) as database:
        database.create_function('harness_writer_revision', 0, lambda: HEAD)
        database.execute('''INSERT INTO knowledge_assistance VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            ('assist', item.config.tenant_id, 'managed', item.actor, item.context.session_id, 'task', 'call',
             'relation', '{}', '{"historical_evidence":true}', '{}', '["business"]', 'hash', '2026-01-01', '2026-01-02'))
    expected = {table: rows(catalog, table) for table in ('knowledge_assistance', 'knowledge_identity_index')}
    assert all(expected.values())
    archive = item.archive.parent / 'with-assistance'
    backup_sqlite_product(item.config, archive, quiescent=True)
    restore_sqlite_product(item.target, archive)
    from harness.product.admin_service import resolve_persisted_workspace
    with sqlite3.connect(item.target.state / 'product.sqlite3') as database:
        database.row_factory = sqlite3.Row
        record = dict(database.execute("SELECT * FROM authz_workspaces WHERE id='managed'").fetchone())
    workspace = resolve_persisted_workspace(item.target, record)
    restored = Config.load(workspace.config_path).state / 'data/catalog.sqlite3'
    for table, values in expected.items():
        assert rows(restored, table) == values
    with sqlite3.connect(restored) as database:
        database.create_function('harness_writer_revision', 0, lambda: OLD)
        database.create_function('harness_service_scope', 0, lambda: 0)
        for table in expected:
            with pytest.raises(sqlite3.IntegrityError, match='obsolete state writer'):
                database.execute('DELETE FROM ' + table)
