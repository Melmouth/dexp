"""A disconnected state transaction must always return its pool checkout."""
from contextlib import closing
import os
from uuid import uuid4

import pytest

from harness.persistence import PersistenceSettings, connect, migration_context


@pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_MIGRATION_DSN'),
                    reason='Explicit disposable PostgreSQL operator connection required')
def test_terminated_backend_is_invalidated_and_returned_even_if_rollback_fails():
    import psycopg2
    from psycopg2 import sql
    settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ.get('HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'),
        namespace='disconnect-qa-'+uuid4().hex)
    target = settings.database('runtime.db')
    try:
        with migration_context(), closing(connect(target)):
            pass
        connection = connect(target)
        pool = connection.core.engine.pool
        baseline = pool.checkedout()-1
        connection.execute('BEGIN')
        backend = connection._raw.get_backend_pid()
        with psycopg2.connect(os.environ[settings.migration_dsn_env]) as operator, operator.cursor() as cursor:
            cursor.execute('SELECT pg_terminate_backend(%s)', (backend,))
            assert cursor.fetchone() == (True,)
        with pytest.raises(psycopg2.Error):
            connection.close()
        assert connection._closed and connection.core.closed
        assert pool.checkedout() == baseline
        connection.close()
        with closing(connect(target)) as replacement:
            assert replacement.execute('SELECT 42').fetchone()[0] == 42
    finally:
        with psycopg2.connect(os.environ[settings.migration_dsn_env]) as operator, operator.cursor() as cursor:
            cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(target.schema)))
