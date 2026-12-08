"""Explicit SQLite adoption retains data and the shared Alembic history."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from harness.persistence import PersistenceSettings, connect, migration_context, register_tree
from harness.persistence.connection import MigrationRequired
from harness.persistence.revisions import HEAD, baseline_inventory


def test_identity_import_refuses_rekey_before_opening_target(tmp_path):
    from types import SimpleNamespace
    from harness.persistence.migrations import plan_sqlite_import,import_sqlite
    from harness.product.store import ProductStore
    store=ProductStore(tmp_path/'source')
    with store.db() as db:
        db.execute("INSERT INTO authz_users VALUES('stable-user','Local user','active')")
    store.close()
    source=tmp_path/'source'/'product.sqlite3'
    target=SimpleNamespace(settings=SimpleNamespace(mode='postgres'),schema='no_target_connection')
    before=hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(ValueError,match='retain their user_id'):
        import_sqlite(source,target,actor_mapping={'stable-user':'another-user'})
    assert hashlib.sha256(source.read_bytes()).hexdigest()==before
    plan=plan_sqlite_import(source,target,actor_mapping={'stable-user':'stable-user'})
    assert plan['actors']==['stable-user'] and plan['unmapped_actors']==[]
    assert not plan['writes_performed']


def historical_runtime(path):
    with sqlite3.connect(path) as database:
        for item in baseline_inventory()['schemas']['runtime.db']:
            database.execute(item['sql'])
        database.execute("INSERT INTO tag_versions(tag,version) VALUES(?,7)", ('WHERE 1 50% :scope 漢字',))


def test_fresh_registered_sqlite_state_uses_core_and_real_alembic_revisions(tmp_path):
    register_tree(tmp_path, PersistenceSettings())
    with closing(connect(tmp_path/'runtime.db')) as database:
        assert database.core.dialect.name == 'sqlite'
        assert database.execute('SELECT version_num FROM alembic_version').fetchone()[0] == HEAD
        tables = {row[0] for row in database.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {'runs','calls','events','idempotency','harness_schema_contracts'} <= tables
    with sqlite3.connect(tmp_path/'runtime.db') as raw:
        assert raw.execute('SELECT namespace_hash,logical_name FROM harness_schema_contracts').fetchone()[1] == 'runtime.db'


def test_historical_sqlite_requires_explicit_adoption_and_keeps_existing_values(tmp_path):
    path = tmp_path/'runtime.db'
    historical_runtime(path)
    before = hashlib.sha256(path.read_bytes()).digest()
    register_tree(tmp_path, PersistenceSettings())
    with pytest.raises(MigrationRequired, match='explicitly'):
        connect(path)
    assert hashlib.sha256(path.read_bytes()).digest() == before
    with migration_context(), closing(connect(path)) as database:
        assert database.execute("SELECT tag FROM tag_versions WHERE version=7").fetchone()[0] == 'WHERE 1 50% :scope 漢字'
        assert database.execute('SELECT version_num FROM alembic_version').fetchone()[0] == HEAD
    with closing(connect(path)) as database:
        assert database.execute("SELECT tag FROM tag_versions WHERE version=7").fetchone()[0] == 'WHERE 1 50% :scope 漢字'


def test_runtime_ddl_cannot_create_an_unreviewed_sqlite_table(tmp_path):
    register_tree(tmp_path, PersistenceSettings())
    with closing(connect(tmp_path/'runtime.db')) as database:
        with pytest.raises(MigrationRequired, match='Alembic'):
            database.execute('CREATE TABLE unreviewed(payload TEXT)')
        assert not database.execute("SELECT 1 FROM sqlite_master WHERE name='unreviewed'").fetchone()
        # Retained constructors can reassert their complete original schema.
        for item in baseline_inventory()['schemas']['runtime.db']:
            database.execute(item['sql'])


def test_sqlite_unknown_historical_objects_are_not_silently_adopted_or_removed(tmp_path):
    path = tmp_path/'runtime.db'
    historical_runtime(path)
    with sqlite3.connect(path) as database:
        database.execute('CREATE TABLE customer_extension(id TEXT PRIMARY KEY,content TEXT)')
        database.execute("INSERT INTO customer_extension VALUES('private','keep')")
    register_tree(tmp_path, PersistenceSettings())
    with pytest.raises(MigrationRequired, match='Unknown'):
        with migration_context(), closing(connect(path)):
            pass
    with sqlite3.connect(path) as database:
        assert database.execute('SELECT * FROM customer_extension').fetchall() == [('private','keep')]
        assert not database.execute("SELECT 1 FROM sqlite_master WHERE name='alembic_version'").fetchone()


def test_sqlite_read_only_probe_never_bootstraps_a_schema(tmp_path):
    path = tmp_path/'runtime.db'
    path.touch()
    register_tree(tmp_path, PersistenceSettings())
    with pytest.raises(MigrationRequired, match='Read-only'):
        connect(path.as_uri()+'?mode=ro', uri=True)
    assert path.stat().st_size == 0


def test_missing_historical_check_constraint_is_not_stamped_as_compatible(tmp_path):
    from sqlglot import exp, parse_one
    path=tmp_path/'runtime.db'
    with sqlite3.connect(path) as database:
        for item in baseline_inventory()['schemas']['runtime.db']:
            statement=item['sql']
            if item['name']=='call_roles':
                tree=parse_one(statement,read='sqlite')
                for check in list(tree.find_all(exp.CheckColumnConstraint)):
                    check.parent.pop()
                statement=tree.sql(dialect='sqlite')
            database.execute(statement)
    register_tree(tmp_path,PersistenceSettings())
    with pytest.raises(MigrationRequired,match='constraints'):
        with migration_context(),closing(connect(path)):
            pass
    with sqlite3.connect(path) as database:
        assert not database.execute("SELECT 1 FROM sqlite_master WHERE name='alembic_version'").fetchone()


def test_registered_old_sqlite_backup_and_restore_do_not_run_migrations(tmp_path):
    from harness.product_release import backup_state,restore_state
    original=tmp_path/'old';original.mkdir()
    historical_runtime(original/'runtime.db')
    register_tree(original,PersistenceSettings())
    before=(original/'runtime.db').read_bytes()
    backup=tmp_path/'backup';restored=tmp_path/'restored'
    backup_state(original,backup,quiescent=True)
    restore_state(backup,restored)
    assert (original/'runtime.db').read_bytes()==before
    with sqlite3.connect(restored/'runtime.db') as database:
        assert database.execute('SELECT tag,version FROM tag_versions').fetchall()==[('WHERE 1 50% :scope 漢字',7)]
        assert not database.execute("SELECT 1 FROM sqlite_master WHERE name='alembic_version'").fetchone()


def test_client_hook_authority_is_versioned_before_and_after_workspace_registration(tmp_path):
    from harness.clients.hooks import _journal
    root=tmp_path/'workspace'
    root.mkdir()
    with _journal(root) as database:
        assert database.core.dialect.name=='sqlite'
        database.execute("INSERT INTO sessions(client,session,state) VALUES('codex','existing','{}')")
    # A remote workspace must not route its client receipt journal to that DB.
    register_tree(root/'.harness', PersistenceSettings(mode='postgres',dsn_env='UNSET_HOOK_TEST_DSN',
                                                       namespace='remote-workspace'))
    with _journal(root) as database:
        assert database.execute('SELECT version_num FROM alembic_version').fetchone()[0]==HEAD
        assert database.execute("SELECT session FROM sessions").fetchall()==[('existing',)]
        assert database.execute('SELECT logical_name FROM harness_schema_contracts').fetchone()[0]=='clients/hooks.sqlite3'


def test_historical_external_client_hook_requires_explicit_local_migration(tmp_path,monkeypatch):
    from harness.clients.hooks import _journal
    from harness.persistence.migrations import migrate_local
    root=tmp_path/'workspace';root.mkdir()
    base=tmp_path/'private';base.mkdir(mode=0o700)
    monkeypatch.setenv('HARNESS_CLIENT_STATE_DIR',str(base))
    path=base/hashlib.sha256(str(root.resolve()).encode()).hexdigest()/'hooks.sqlite3'
    path.parent.mkdir(mode=0o700)
    with sqlite3.connect(path) as database:
        for item in baseline_inventory()['schemas']['clients/hooks.sqlite3']:
            database.execute(item['sql'])
        database.execute("INSERT INTO sessions VALUES('codex','retained','{}')")
    before=path.read_bytes()
    with pytest.raises(MigrationRequired,match='explicitly'):
        with _journal(root):
            pass
    assert path.read_bytes()==before
    result=migrate_local(path,'clients/hooks.sqlite3')
    assert result['sources_contacted'] is result['models_contacted'] is False
    with _journal(root) as database:
        assert database.execute('SELECT session FROM sessions').fetchall()==[('retained',)]


def test_packaged_alembic_graph_retains_all_concrete_revisions():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    import harness.persistence.revisions as revisions
    configuration = Config()
    configuration.set_main_option('script_location', str(Path(revisions.__file__).with_name('alembic')))
    directory = ScriptDirectory.from_config(configuration)
    assert directory.get_heads() == [HEAD]
    assert [revision.revision for revision in directory.walk_revisions()] == [
        HEAD, '0007_knowledge_retention', '0006_module_synergy', '0005_conversation_artifacts', '0004_catalog_maintenance', '0003_product_industrialization',
        '0002_state_contracts', '0001_state_baseline']
    inventory = baseline_inventory()
    assert inventory['seed_rows_excluded'] is True and inventory['row_data_included'] is False
    assert {'data/catalog.sqlite3','legacy/evidence.sqlite3','legacy/etl.sqlite3'} <= inventory['schemas'].keys()
    # The historical table/column definitions are structured migration input,
    # not a dump of customer source rows or a URL extension point.
    assert json.loads(json.dumps(inventory))['source_version'] == '0.6.1'


def test_synergy_upgrade_preserves_0005_runtime_rows_and_fences_the_previous_writer(tmp_path, monkeypatch):
    import harness.persistence.revisions as revisions
    import harness.persistence.sqlite_revisions as sqlite_revisions
    register_tree(tmp_path, PersistenceSettings())
    path = tmp_path/'runtime.db'
    with monkeypatch.context() as patch:
        patch.setattr(revisions, 'HEAD', '0005_conversation_artifacts')
        patch.setattr(sqlite_revisions, 'HEAD', '0005_conversation_artifacts')
        with closing(connect(path)) as db:
            db.execute("INSERT INTO tag_versions VALUES('retained',7)")
            db.commit()
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='runtime_event_consumers'").fetchone()
    with pytest.raises(MigrationRequired):
        connect(path)
    with migration_context(), closing(connect(path)) as db:
        assert db.execute("SELECT version FROM tag_versions WHERE tag='retained'").fetchone()[0] == 7
        assert db.execute("SELECT version_num FROM alembic_version").fetchone()[0] == HEAD
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='runtime_event_consumers'").fetchone()
        db.create_function('harness_writer_revision', 0, lambda:'0005_conversation_artifacts')
        with pytest.raises(Exception, match='obsolete state writer'):
            db.execute("INSERT INTO tag_versions VALUES('old_writer',1)")
