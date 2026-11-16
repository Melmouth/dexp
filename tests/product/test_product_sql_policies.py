"""Fine product RLS and unrelated writes on an explicitly disposable PG."""
from contextlib import closing
import os
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness.persistence import PersistenceSettings, connect, migration_context
from harness.persistence.security import state_scope
from harness.product.store import ProductStore, ProductError


pytestmark = pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
                               reason='Explicit isolated PostgreSQL architecture recipe only')


@pytest.fixture
def authority(tmp_path):
    settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ.get('HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'),
        namespace='architecture-policy-' + uuid4().hex)
    with migration_context():
        initial = ProductStore(tmp_path, persistence=settings)
        initial.close()
    first = ProductStore(tmp_path, persistence=settings)
    second = ProductStore(tmp_path, persistence=settings)
    workspace = SimpleNamespace(id='business', policy_version='1', profile='business')
    first.ensure_workspace('business', 'tenant-a', 'alice', sources=['a', 'b'])
    first.set_member('business', 'alice', 'bob', 'analyst', sources=['a', 'b'])
    first.set_member('business', 'alice', 'eve', 'analyst', sources=['a', 'b'])
    session = first.create_session('alice', workspace, 'codex', 'alice-account', 'Private')
    first.event(session['id'], 'assistant.delta', {'text': 'private fixture'})
    try:
        yield settings, first, second, workspace, session
    finally:
        first.close()
        second.close()


def rows(settings, actor, statement, parameters=()):
    with state_scope(actor):
        with closing(connect(settings.database('product.sqlite3'))) as db:
            db.execute('BEGIN')
            try:
                return db.execute(statement, parameters).fetchall()
            finally:
                db.rollback()


def test_unfiltered_sql_does_not_disclose_a_private_conversation(authority):
    settings, first, _, _, session = authority
    assert rows(settings, None, 'SELECT * FROM sessions') == []
    assert rows(settings, 'bob', 'SELECT * FROM sessions') == []
    assert rows(settings, 'alice', 'SELECT id FROM sessions') == [(session['id'],)]
    assert rows(settings, 'bob', 'SELECT * FROM events') == []
    first.share_session(session['id'], 'alice', 'bob', 'reader')
    assert rows(settings, 'bob', 'SELECT id FROM sessions') == [(session['id'],)]
    assert rows(settings, 'eve', 'SELECT * FROM sessions') == []


def test_read_visibility_is_not_update_or_delete_authority(authority):
    settings, first, _, _, session = authority
    first.share_session(session['id'], 'alice', 'bob', 'reader')
    with state_scope('bob'), closing(connect(settings.database('product.sqlite3'))) as db:
        db.execute('BEGIN')
        assert db.execute("UPDATE sessions SET status='deleted'").rowcount == 0
        assert db.execute('DELETE FROM events').rowcount == 0
        db.rollback()
    assert first.session(session['id'], 'alice')['status'] == 'active'


def test_revoked_source_rights_remove_sql_visibility_without_app_filter(authority):
    settings, first, _, _, session = authority
    first.share_session(session['id'], 'alice', 'bob', 'contributor')
    assert rows(settings, 'bob', 'SELECT id FROM sessions')
    first.set_member('business', 'alice', 'bob', 'analyst', sources=['a'], expected_revision=1)
    assert rows(settings, 'bob', 'SELECT * FROM sessions') == []
    assert rows(settings, 'bob', 'SELECT * FROM events') == []


def test_native_state_and_private_auth_never_follow_conversation_sharing(authority):
    settings, first, _, _, session = authority
    first.share_session(session['id'], 'alice', 'bob', 'contributor')
    with first.db() as db:
        db.execute('INSERT INTO native_session_state VALUES(?,?,?,?)',
                   (session['binding_id'], 'fixture-private-native-id', 1, first.clock()))
        db.execute('INSERT INTO private_auth_state VALUES(?,?,?,?,?)',
                   ('cookie', 'fixture-hash', 'fixture-encrypted-bytes', first.clock() + 60, 1))
    assert rows(settings, 'bob', 'SELECT * FROM native_session_state') == []
    assert rows(settings, 'bob', 'SELECT * FROM private_auth_state') == []
    assert rows(settings, 'alice', 'SELECT native_session_id FROM native_session_state') == [('fixture-private-native-id',)]


def test_pool_reuse_does_not_keep_actor_or_policy_function_context(authority):
    settings, _, _, _, session = authority
    for _ in range(3):
        assert rows(settings, 'alice', 'SELECT id FROM sessions') == [(session['id'],)]
        assert rows(settings, 'bob', 'SELECT * FROM sessions') == []
        assert rows(settings, None, 'SELECT * FROM sessions') == []
        lookup = rows(settings, 'alice', "SELECT current_setting('harness.policy_lookup',true)")
        assert lookup[0][0] != 'true'


def test_unrelated_conversation_can_commit_while_another_writer_waits(authority):
    _, first, second, workspace, session = authority
    other = first.create_session('alice', workspace, 'codex', 'alice-account', 'Other')
    entered, release, completed = Event(), Event(), Event()
    errors = []

    def waiting_writer():
        try:
            with first.db() as db:
                first._event(db, session['id'], 'assistant.delta', {'text': 'held'})
                entered.set()
                assert release.wait(5)
        except BaseException as error:
            errors.append(error)

    def independent_writer():
        try:
            second.event(other['id'], 'assistant.delta', {'text': 'independent'})
        except BaseException as error:
            errors.append(error)
        finally:
            completed.set()

    a = Thread(target=waiting_writer)
    b = Thread(target=independent_writer)
    try:
        a.start()
        assert entered.wait(5)
        b.start()
        assert completed.wait(2), 'An unrelated conversation waited on a global writer lock'
    finally:
        release.set()
        a.join(5)
        b.join(5)
    assert not errors


def test_global_admission_count_is_not_narrowed_by_actor_rls(authority):
    _, first, second, workspace, session = authority
    first.create_task(session, 'one', 'first', per_user=2, total=1)
    other = second.create_session('eve', workspace, 'codex', 'eve-account', 'Other actor')
    with pytest.raises(ProductError, match='occupé'):
        second.create_task(other, 'two', 'second', per_user=2, total=1)
