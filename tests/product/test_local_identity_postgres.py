"""Opt-in identity authority checks against disposable PostgreSQL state only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
from uuid import uuid4

import pytest

from harness.persistence import PersistenceSettings,connect,migration_context
from harness.persistence.security import state_scope
from harness.product.config import ProductConfig
from harness.product.identity import IdentityService
from harness.product.store import ProductStore,ProductError

pytestmark=pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
    reason='An explicit isolated PostgreSQL recipe is required')
PASSWORD='Sufficiently long test password!'


@pytest.fixture
def replicas(tmp_path):
    settings=PersistenceSettings(mode='postgres',dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],namespace='identity-test-'+uuid4().hex)
    with migration_context():
        initial=ProductStore(tmp_path,persistence=settings);initial.close()
    stores=[ProductStore(tmp_path,persistence=settings) for _ in range(2)]
    config=ProductConfig(state=tmp_path,authentication_mode='local')
    services=[IdentityService(store,config) for store in stores]
    services[0].admit_mode()
    try:yield services
    finally:
        for store in stores:store.close()
        import psycopg2
        from psycopg2 import sql
        with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db:
            with db.cursor() as cursor:
                cursor.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(settings.database('product.sqlite3').schema)))


def test_postgres_tokens_revoked_across_replicas_and_credentials_invisible(replicas):
    first,second=replicas
    admin=first.bootstrap_local('admin',PASSWORD,'Admin',force_change=False)
    token,principal=first.login('admin',PASSWORD)
    assert second.authenticate_local(token).user_id==principal.user_id
    with connect(first.store.path) as db:
        assert db.execute('SELECT count(*) FROM local_credentials').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM local_auth_tokens').fetchone()[0]==0
    with state_scope(actor_id=principal.user_id):
        with connect(first.store.path) as db:
            assert db.execute('SELECT count(*) FROM local_credentials').fetchone()[0]==0
    second.revoke_token(token)
    with pytest.raises(ProductError,match='authentication_required'):first.authenticate_local(token)
    _,principal=first.login('admin',PASSWORD)
    user=first.create_local('member',PASSWORD,'Member',actor=principal,force_change=False)
    token,user_principal=second.login('member',PASSWORD)
    first.reset_password(principal,user['user_id'],PASSWORD+' reset',idempotency_key='reset')
    with pytest.raises(ProductError,match='authentication_required'):second.authenticate_local(token)
    for _ in range(12):first._rate_limit('target','one')
    with pytest.raises(ProductError,match='login_rate_limited'):second._rate_limit('target','two')


def test_postgres_concurrent_admin_removal_never_removes_last_admin(replicas):
    first,second=replicas
    first.bootstrap_local('first',PASSWORD,'First',force_change=False)
    second.bootstrap_local('second',PASSWORD,'Second',force_change=False)
    _,one=first.login('first',PASSWORD)
    _,two=second.login('second',PASSWORD)
    def disable(item):
        service,actor,target=item
        try:service.set_enabled(actor,target.user_id,False);return 'disabled'
        except ProductError as exc:return exc.code
    with ThreadPoolExecutor(2) as pool:
        outcomes=list(pool.map(disable,[(first,one,two),(second,two,one)]))
    assert outcomes.count('disabled')==1
    with first._db() as db:
        assert db.execute("SELECT count(*) FROM product_identities WHERE credential_admin=1 AND status='active'").fetchone()[0]==1
