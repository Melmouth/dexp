"""An open legacy writer cannot keep modifying an adopted authority."""
import json
import os
import sqlite3
from uuid import uuid4

import pytest

from harness.persistence import PersistenceSettings,connect,migration_context
from harness.persistence.security import state_scope
from harness.product.config import Workspace
from harness.product.store import ProductStore


def test_sqlite_unadmitted_writer_is_fenced_while_current_repository_remains_writable(tmp_path):
    store=ProductStore(tmp_path)
    legacy=sqlite3.connect(store.path)
    # Simulate the function installed by a prior admitted application process,
    # rather than testing only the absence of a function on an unknown client.
    legacy.create_function('harness_writer_revision',0,lambda:'0002_state_contracts')
    session=store.create_session('alice',Workspace('main'),'codex','own','Original')
    try:
        with pytest.raises(sqlite3.IntegrityError,match='obsolete state writer'):
            legacy.execute('UPDATE sessions SET title=? WHERE id=?',('Stale',session['id']))
        legacy.rollback()
        assert store.session(session['id'],'alice')['title']=='Original'
        renamed=store.rename_session(session['id'],'alice','Current',expected_revision=0,idempotency_key='rename')
        assert renamed['title']=='Current'
    finally:
        legacy.close();store.close()


@pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),reason='Explicit disposable PostgreSQL is required')
def test_postgres_admitted_application_connection_with_old_generation_is_fenced(tmp_path):
    settings=PersistenceSettings(mode='postgres',dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],namespace='v08-fence-'+uuid4().hex)
    with migration_context():store=ProductStore(tmp_path,persistence=settings)
    store.ensure_workspace('main','fixture','alice',sources=())
    session=store.create_session('alice',Workspace('main',managed=True),'codex','own','Original')
    try:
        with state_scope('alice','main'),connect(settings.database('product.sqlite3')) as db:
            db.execute('SELECT 1')
            db.core.exec_driver_sql("SET LOCAL harness.writer_revision='0002_state_contracts'")
            with pytest.raises(sqlite3.IntegrityError,match='obsolete state writer'):
                db.execute('UPDATE sessions SET title=? WHERE id=?',('Stale',session['id']))
            db.rollback()
        assert store.session(session['id'],'alice')['title']=='Original'
    finally:store.close()
