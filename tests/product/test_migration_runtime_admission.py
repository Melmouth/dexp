"""Fresh offline migration seals only proven pristine workspace authorities."""
from contextlib import closing
from dataclasses import asdict, replace
import json
import os
import sqlite3
from uuid import uuid4

import pytest

from harness.config import Config
from harness.data.sources import Source
from harness.persistence import PersistenceSettings, connect
from harness.persistence.migrations import migrate_product, migrate_workspace
from harness.product.config import ProductConfig, Workspace
from harness.product.runtime_bridge import RuntimeBridge
from harness.product.store import ProductError, ProductStore
from harness.product_admin import initialize_catalog


@pytest.fixture(params=['sqlite', 'postgres'])
def migration_env(tmp_path, request, monkeypatch):
    settings = None
    if request.param == 'postgres':
        references = ('HARNESS_PERSISTENCE_TEST_DSN', 'HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
                      'HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE')
        if not all(os.environ.get(name) for name in references):
            pytest.skip('Explicit disposable nonowner PostgreSQL state roles are required')
        import psycopg2
        with closing(psycopg2.connect(os.environ[references[0]])) as db, db.cursor() as cursor:
            cursor.execute('SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user')
            assert cursor.fetchone() == (os.environ[references[2]], False, False)
        settings = PersistenceSettings(mode='postgres', dsn_env=references[0], migration_dsn_env=references[1],
            application_role=os.environ[references[2]], namespace='migration-admission-'+uuid4().hex)
        from cryptography.fernet import Fernet
        monkeypatch.setenv('HARNESS_MIGRATION_TEST_AUTH_STATE_KEY',Fernet.generate_key().decode())
    source = tmp_path/'source.sqlite3'
    with closing(sqlite3.connect(source)) as db, db:
        db.execute('CREATE TABLE suppliers(id INTEGER, name TEXT)')
        db.execute("INSERT INTO suppliers VALUES(1,'Supplier')")
    harness = tmp_path/'harness.toml'
    harness.write_text('[harness]\nstate="business-state"\ncompatibility=true\n'
        'grants=["read","legacy","data.write"]\n'
        '[sources.business]\ndriver="sqlite"\nlocation='+json.dumps(str(source))+'\n')
    workspace = Workspace('main', config_path=harness, sources=('business',), capabilities=('read','legacy'),
                          exposed_root=tmp_path/'public')
    config = ProductConfig(tmp_path/'product', issuer='https://identity.example.test',
                           workspaces=(workspace,), persistence=settings,
                           auth_state_key_env='HARNESS_MIGRATION_TEST_AUTH_STATE_KEY' if settings else None)
    return config, workspace, tmp_path/'product.json'


def state_store(config):
    return ProductStore(config.state, persistence=config.persistence.scoped(config.tenant_id) if config.persistence else None)


def scope_key(config, workspace):
    return ('postgres:'+config.persistence.scoped(config.tenant_id+'/'+workspace.id).namespace
            if config.persistence and config.persistence.mode=='postgres' else str(Config.load(workspace.config_path).state))


def test_pristine_migration_then_catalog_and_runtime_without_migration_context(migration_env, monkeypatch):
    config, workspace, path = migration_env
    original_connect = Source.connect
    def forbidden(*args, **kwargs):
        pytest.fail('Migration contacted a source')
    with monkeypatch.context() as local:
        local.setattr(Source, 'connect', forbidden)
        migrated = migrate_product(config)
        assert migrated['runtime_admission_complete']
        assert migrated['admissions'] == [{'workspace_id':'main','status':'admitted'}]
        store = state_store(config)
        original = store.runtime_scope(scope_key(config,workspace))
        store.close()
        assert migrate_product(config)['runtime_admission_complete']
        store = state_store(config)
        assert store.runtime_scope(scope_key(config,workspace)) == original
        store.close()
    assert Source.connect is original_connect
    path.write_text(json.dumps(asdict(config), default=str))
    initialized = initialize_catalog(path,'main',confirm_source_access=True,idempotency_key='pristine-catalog')
    assert initialized['initialized'] and initialized['models_called']==0
    store = state_store(config)
    bridge = RuntimeBridge(config,store)
    try:
        assert bridge.runtime(workspace).call('catalog.status',{}).ok
    finally:
        bridge.close()
        store.close()


@pytest.mark.parametrize('changed',['issuer','source'])
def test_migration_refuses_changed_scope_before_workspace_migration(migration_env, monkeypatch, changed):
    config, workspace, _ = migration_env
    assert migrate_product(config)['runtime_admission_complete']
    store = state_store(config)
    original = store.runtime_scope(scope_key(config,workspace))
    store.close()
    if changed == 'issuer':
        config = replace(config,issuer='https://another.example.test')
    else:
        text = workspace.config_path.read_text()
        workspace.config_path.write_text(text.replace('source.sqlite3','other-source.sqlite3'))
    import harness.persistence.migrations as module
    monkeypatch.setattr(module,'migrate_workspace',lambda *args:pytest.fail('Changed scope migrated'))
    with pytest.raises(ProductError,match='périmètre') as caught:
        migrate_product(config)
    assert caught.value.code == 'workspace_state_scope_changed'
    store = state_store(config)
    assert store.runtime_scope(scope_key(config,workspace)) == original
    store.close()


def test_existing_unsealed_authorities_are_never_adopted(migration_env):
    config, workspace, _ = migration_env
    base = Config.load(workspace.config_path)
    scoped = config.persistence.scoped(config.tenant_id+'/'+workspace.id) if config.persistence else None
    migrate_workspace(replace(base,persistence=scoped))
    with closing(connect(base.state/'runtime.db')) as db, db:
        db.execute("INSERT INTO tag_versions(tag,version) VALUES('retained-business-evidence',7)")
    migrated = migrate_product(config)
    assert not migrated['runtime_admission_complete']
    assert migrated['admissions'] == [{'workspace_id':'main','status':'not_admitted',
                                      'reason':'workspace_state_scope_unverified'}]
    store = state_store(config)
    bridge = RuntimeBridge(config,store)
    try:
        assert store.runtime_scope(scope_key(config,workspace)) is None
        with pytest.raises(ProductError) as caught:
            bridge.runtime(workspace)
        assert caught.value.code == 'workspace_state_scope_unverified'
    finally:
        bridge.close()
        store.close()


def test_schema_only_unconfigured_workspace_is_reported(tmp_path):
    config=ProductConfig(tmp_path/'product',workspaces=(Workspace('main'),))
    migrated=migrate_product(config)
    assert not migrated['runtime_admission_complete']
    assert migrated['admissions']==[{'workspace_id':'main','status':'schema_only'}]


def test_unadmitted_new_policy_is_explicit_not_silently_ready(migration_env):
    config, workspace, _ = migration_env
    workspace.config_path.write_text(workspace.config_path.read_text().replace('"read","legacy","data.write"','"read"'))
    migrated=migrate_product(config)
    assert not migrated['runtime_admission_complete']
    assert migrated['admissions']==[{'workspace_id':'main','status':'not_admitted','reason':'permissions_not_admitted'}]


def test_existing_scope_cannot_bypass_invalid_policy_during_migration(migration_env, monkeypatch):
    config, workspace, _ = migration_env
    assert migrate_product(config)['runtime_admission_complete']
    workspace.config_path.write_text(workspace.config_path.read_text().replace('"read","legacy","data.write"','"read"'))
    import harness.persistence.migrations as module
    monkeypatch.setattr(module,'migrate_workspace',lambda *args:pytest.fail('Invalid owned scope migrated'))
    with pytest.raises(ProductError) as caught:
        migrate_product(config)
    assert caught.value.code=='permissions_not_admitted'
