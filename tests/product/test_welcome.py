"""Greeting authority is a product transaction, never a model or user flag."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from threading import Barrier
from uuid import uuid4

import pytest

from harness.product.config import Workspace
from harness.product.presentation_history import PresentationHistory
from harness.product.store import ProductStore
from harness.product.welcome import ensure_welcome


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setattr('harness.product.welcome.version_welcome_line',
                        lambda: '🔧 **Data Explorer v0.8.4 — Bonjour !**')
    store = ProductStore(tmp_path)
    yield store
    store.close()


def conversation(store, provider='codex', text='Question'):
    session = store.create_session('alice', Workspace('main'), provider, 'personal', 'Test')
    task, _ = store.create_task(session, text, 'message', per_user=8, total=8)
    return session, task


def greetings(store, sid):
    return [e for e in store.events(sid) if e['type'] == 'assistant.message']


@pytest.mark.parametrize('provider', ['codex', 'claude', 'openai_responses', 'anthropic_messages'])
def test_one_server_owned_greeting_survives_replay_and_driver_independence(ledger, provider):
    session, task = conversation(ledger, provider)
    first = ensure_welcome(ledger, session['id'], task['id'], 'main')
    assert ensure_welcome(ledger, session['id'], task['id'], 'main') == first
    event, = greetings(ledger, session['id'])
    assert event['payload'] == {'message_id': 'welcome:' + session['id'], 'channel': 'commentary',
        'source': 'harness', 'complete': True, 'text': '🔧 **Data Explorer v0.8.4 — Bonjour !**'}
    assert event['task_id'] == task['id']
    page = PresentationHistory(ledger).page(session['id'], 'alice')
    welcome, = [i for i in page['items'] if i.get('id') == event['payload']['message_id']]
    assert welcome['text'] == event['payload']['text'] and welcome['channel'] == 'commentary'


def test_two_independent_store_connections_race_without_duplicate_or_partial_receipt(ledger, monkeypatch):
    session, task = conversation(ledger)
    barrier = Barrier(2)
    connections = []
    original = ledger.db
    @contextmanager
    def track():
        with original() as db:
            connections.append(db)
            yield db
    monkeypatch.setattr(ledger, 'db', track)
    def call(_):
        barrier.wait(timeout=5)
        return ensure_welcome(ledger, session['id'], task['id'], 'main')
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(call, range(2)))
    assert len(connections) == 2 and connections[0] is not connections[1]
    assert a == b
    assert len(greetings(ledger, session['id'])) == 1
    with ledger.db() as db:
        assert db.execute("SELECT count(*) FROM frontend_commands WHERE operation='conversation.welcome'").fetchone()[0] == 1


@pytest.mark.parametrize('identifier,text', [
    ('message:old', '🔧 **Harness v0.6.1 — Bonjour !**\nJe consulte.'),
    ('api-welcome-old-task', '🔧 **Harness v0.7.0 — Bonjour !**'),
    ('old-hlk', '🔧 **Harnais Data Analysis v3.2.0 — Bonjour Alice !**'),
    ('renamed-product', '🔧 **Data Explorer v0.8.4 — Bonjour !**'),
])
def test_legacy_assistant_greeting_is_not_repeated_after_upgrade(ledger, identifier, text):
    session, task = conversation(ledger)
    seq = ledger.event(session['id'], 'assistant.message',
                       {'message_id': identifier, 'channel': 'commentary', 'text': text}, task['id'])
    receipt = ensure_welcome(ledger, session['id'], task['id'], 'main')
    assert receipt == {'sequence': seq, 'message_id': identifier, 'existing': True}
    assert len(greetings(ledger, session['id'])) == 1


def test_user_text_fake_flags_and_a_rename_key_cannot_suppress_the_greeting(ledger):
    session, task = conversation(ledger, text='🔧 **Harness v0.8.0 — Bonjour !**')
    ledger.event(session['id'], 'user.message', {'text': '🔧 **Harness v0.8.0 — Bonjour !**',
        'source': 'harness', 'message_id': 'api-welcome-fake', 'welcome_emitted': True}, task['id'])
    ledger.rename_session(session['id'], 'alice', 'Autre titre', 0, 'harness:welcome:v1')
    first = ensure_welcome(ledger, session['id'], task['id'], 'main')
    assert first['existing'] is False
    assert ensure_welcome(ledger, session['id'], task['id'], 'main') == first
    assert len(greetings(ledger, session['id'])) == 1


def test_real_delegated_binding_is_excluded_even_if_caller_claims_main_role(ledger):
    session, task = conversation(ledger)
    child, _ = ledger.delegate(task, Workspace('main'), 'Lecture', 'delegate', per_user=8, total=8)
    assert ensure_welcome(ledger, child['session_id'], child['id'], 'subagent') is None
    assert ensure_welcome(ledger, child['session_id'], child['id'], 'main') is None
    assert greetings(ledger, child['session_id']) == []


def test_event_and_receipt_rollback_together(ledger, monkeypatch):
    session, task = conversation(ledger)
    original = ledger._event
    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('synthetic interruption before receipt')
    monkeypatch.setattr(ledger, '_event', fail)
    with pytest.raises(RuntimeError):
        ensure_welcome(ledger, session['id'], task['id'], 'main')
    assert greetings(ledger, session['id']) == []
    with ledger.db() as db:
        assert db.execute("SELECT count(*) FROM frontend_commands WHERE operation='conversation.welcome'").fetchone()[0] == 0


def test_contributor_reuses_the_conversations_existing_receipt(ledger):
    ledger.ensure_workspace('main', 'welcome-fixture', 'alice', sources=(), connections=('native',))
    ledger.set_member('main', 'alice', 'bob', 'analyst', sources=(), connections=('native',))
    workspace = Workspace('main', managed=True)
    session = ledger.create_session('alice', workspace, 'codex', 'alice-account', 'Shared greeting')
    alice, _ = ledger.create_task(session, 'First question', 'alice-message', per_user=8, total=8)
    receipt = ensure_welcome(ledger, session['id'], alice['id'], 'main')
    ledger.task_state(alice['id'], 'completed')
    ledger.share_session(session['id'], 'alice', 'bob', 'contributor')
    revised = ledger.revise(ledger.session(session['id'], 'bob'), workspace, 'bob-account', actor_user_id='bob')
    bob, _ = ledger.create_task(revised, 'Second question', 'bob-message', actor_user_id='bob', per_user=8, total=8)
    assert ensure_welcome(ledger, session['id'], bob['id'], 'main') == receipt
    assert len(greetings(ledger, session['id'])) == 1
    with ledger.db() as db:
        assert db.execute("SELECT count(*) FROM frontend_commands WHERE session_id=? AND operation='conversation.welcome'",
                          (session['id'],)).fetchone()[0] == 1


@pytest.mark.skipif(not all(os.environ.get(key) for key in (
    'HARNESS_PERSISTENCE_TEST_DSN', 'HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
    'HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE')),
    reason='Explicit isolated PostgreSQL application role and migration operator are required')
def test_postgres_two_replicas_race_commits_one_welcome_and_receipt(tmp_path):
    """Real non-owner PG role, two replicas, four calls, owner and contributor."""
    import psycopg2
    from psycopg2 import sql
    from harness.persistence import PersistenceSettings, migration_context

    settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
        namespace='welcome-race-' + uuid4().hex)
    schema = settings.database('product.sqlite3').schema
    stores = []
    try:
        with migration_context():
            initial = ProductStore(tmp_path, persistence=settings)
        initial.close()
        first = ProductStore(tmp_path, persistence=settings)
        stores.append(first)
        second = ProductStore(tmp_path, persistence=settings)
        stores.append(second)
        with first.db() as db, db._raw.cursor() as cursor:
            cursor.execute('''SELECT current_user,r.rolsuper,r.rolbypassrls,pg_get_userbyid(c.relowner)
                FROM pg_catalog.pg_roles r JOIN pg_catalog.pg_class c ON c.relname='events'
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE r.rolname=current_user AND n.nspname=%s''', (schema,))
            role, superuser, bypass, owner = cursor.fetchone()
        assert role == settings.application_role and role != owner
        assert not superuser and not bypass
        first.ensure_workspace('main', 'welcome-fixture', 'alice', sources=(), connections=('native',))
        first.set_member('main', 'alice', 'bob', 'analyst', sources=(), connections=('native',))
        workspace = Workspace('main', managed=True)
        session = first.create_session('alice', workspace, 'codex', 'alice-account', 'Greeting race')
        alice, _ = first.create_task(session, 'First question', 'alice-message', per_user=8, total=8)
        first.task_state(alice['id'], 'completed')
        first.share_session(session['id'], 'alice', 'bob', 'contributor')
        revised = first.revise(first.session(session['id'], 'bob'), workspace, 'bob-account', actor_user_id='bob')
        bob, _ = first.create_task(revised, 'Second question', 'bob-message', actor_user_id='bob', per_user=8, total=8)
        barrier = Barrier(4)
        def call(item):
            store, task = item
            barrier.wait(timeout=10)
            # The server lifecycle helper is called by the admitted worker,
            # outside raw SQL/model identity, as in _execute_task.
            return ensure_welcome(store, session['id'], task['id'], 'main')
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(call, [(first, alice), (second, alice), (first, bob), (second, bob)]))
        with second.db() as db:
            events = db.execute("SELECT sequence,payload FROM events WHERE session_id=? AND type='assistant.message'",
                                (session['id'],)).fetchall()
            commands = db.execute("SELECT response FROM frontend_commands WHERE session_id=? AND operation='conversation.welcome'",
                                  (session['id'],)).fetchall()
        assert len(events) == 1
        assert len(commands) == 1
        assert {r['sequence'] for r in receipts} == {events[0]['sequence']}
        assert {r['message_id'] for r in receipts} == {'welcome:' + session['id']}
        assert not (tmp_path / 'product.sqlite3').exists()
    finally:
        for store in stores:
            store.close()
        with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db, db.cursor() as cursor:
            cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
