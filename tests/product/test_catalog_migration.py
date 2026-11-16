"""Additive 0004 state stays private and rejects the previous writer epoch."""
from datetime import datetime,timedelta,timezone
import json
import sqlite3

import pytest

from harness.knowledge import knowledge_scope
from harness.persistence import connect
from harness.persistence.revisions import HEAD
from harness.persistence.security import state_scope

from test_knowledge_authority import system,proposal  # noqa: F401


@pytest.fixture
def maintained_system(system):
    if not system[1].is_postgres:
        from harness.persistence.alembic.maintenance_0004 import install_catalog_schema
        with system[2]._connect() as db:install_catalog_schema(db)
    return system


def test_new_tables_are_additive_and_old_0003_writer_is_fenced(maintained_system):
    system=maintained_system
    authority,store,data,binding=system
    item=proposal(authority,binding)
    with data._connect() as db:
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==0
    actor=authority.context('alice','space')
    with knowledge_scope(actor),authority.service('space')._db(actor) as db:
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0]==1
    with store.read_db() as db:
        assert db.execute('SELECT version_num FROM alembic_version').fetchone()[0]==HEAD
    if store.is_postgres:
        with state_scope(service=True),connect(store.path) as stale:
            stale.execute('SELECT 1')
            stale.core.exec_driver_sql("SET LOCAL harness.writer_revision='0003_product_industrialization'")
            with pytest.raises(sqlite3.IntegrityError,match='obsolete state writer'):
                stale.execute('UPDATE sessions SET title=? WHERE id=?',('Obsolete',binding['session_id']))
            stale.rollback()
    else:
        with sqlite3.connect(store.path) as stale:
            stale.create_function('harness_writer_revision',0,lambda:'0003_product_industrialization')
            with pytest.raises(sqlite3.IntegrityError,match='obsolete state writer'):
                stale.execute('UPDATE sessions SET title=? WHERE id=?',('Obsolete',binding['session_id']))
    assert store.session(binding['session_id'],'alice')['title']=='Orders'
    assert authority.service('space').get(item['id'],context=authority.context('alice','space'))['content']==item['content']


def test_additive_schema_installer_matches_the_native_migration_on_repeated_calls(maintained_system):
    from harness.persistence.alembic.maintenance_0004 import install_catalog_schema
    from harness.persistence import migration_context
    data=maintained_system[2]
    with state_scope(service=True),migration_context(),data._connect() as db:
        install_catalog_schema(db)
        install_catalog_schema(db)
        assert db.execute('SELECT count(*) FROM knowledge_identity_index').fetchone()[0]==0


def test_assistance_is_immutable_but_explicit_service_purge_is_allowed(maintained_system):
    system=maintained_system
    _,_,data,binding=system
    now=datetime.now(timezone.utc)
    values=('assistance','company','space','alice',binding['session_id'],binding['task_id'],'call',
            'relation','{}','{}','{}',json.dumps(['business']),'f'*64,now.isoformat(),(now+timedelta(minutes=5)).isoformat())
    with state_scope(service=True),data._connect() as db:
        db.execute('INSERT INTO knowledge_assistance VALUES('+','.join('?'*len(values))+')',values)
    with state_scope(service=True),data._connect() as db:
        with pytest.raises(sqlite3.IntegrityError,match='immutable|23514'):
            db.execute("UPDATE knowledge_assistance SET payload_hash='changed' WHERE id='assistance'")
    with state_scope(service=True),data._connect() as db:
        if not getattr(db,'is_postgres',False):
            from harness.persistence.security import current_state_scope
            db.create_function('harness_service_scope',0,lambda:int(current_state_scope().service))
        db.execute("DELETE FROM knowledge_assistance WHERE id='assistance'")
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==0


def test_raw_postgres_assistance_and_identity_index_require_current_actor_session_and_source(maintained_system):
    system=maintained_system
    authority,store,data,binding=system
    if not store.is_postgres:pytest.skip('Raw actor RLS requires disposable PostgreSQL')
    item=proposal(authority,binding)
    now=datetime.now(timezone.utc)
    with state_scope(service=True),data._connect() as db:
        db.execute('''INSERT INTO knowledge_assistance VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            ('private','company','space','alice',binding['session_id'],binding['task_id'],'call',
             'relation','{}','{}','{}',json.dumps(['business']),'a'*64,now.isoformat(),(now+timedelta(minutes=5)).isoformat()))
        db.execute('''INSERT INTO knowledge_identity_index
            (tenant_id,workspace_id,object_id,actor_id,kind,identity_version,identity_hash,scope_hash,version_id,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING''',
            ('company','space',item['id'],'alice','annotation',1,'private-hash','private-scope',item['version_id'],now.isoformat()))
    actor=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(actor),authority.service('space')._db(actor) as db:
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM knowledge_identity_index').fetchone()[0]>=1
    for context in (authority.context('bob','space'),authority.context('alice','space')):
        with knowledge_scope(context),authority.service('space')._db(context) as db:
            assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==0
            if context.actor_id=='bob':
                assert db.execute('SELECT count(*) FROM knowledge_identity_index').fetchone()[0]==0
