"""Logical pages are immutable snapshots, not slices of native text fragments."""
import sqlite3

from fastapi.testclient import TestClient
import pytest

from backend_test import Providers, env, signing, headers, session
from harness.product.app import create_product_app
from harness.product.config import Workspace
from harness.product.presentation_history import PresentationHistory, ProviderMessages
from harness.product.store import ProductError, ProductStore


@pytest.fixture
def ledger(tmp_path):
    store = ProductStore(tmp_path / 'state')
    workspace = Workspace('main', users=('alice',))
    value = store.create_session('alice', workspace, 'codex', 'personal', 'Conversation')
    try:
        yield store, value['id']
    finally:
        store.close()


def emit(store, sid, kind, **payload):
    return store.event(sid, kind, payload, 'task-1')


def all_pages(history, sid, *, first=None):
    page = first or history.page(sid, 'alice', limit=2)
    items = page['items']
    while page['has_more']:
        page = history.page(sid, 'alice', cursor=page['next_cursor'], limit=2)
        items = page['items'] + items
    return items


def test_logical_pages_freeze_text_at_snapshot_while_live_deltas_continue(ledger):
    store, sid = ledger
    emit(store, sid, 'assistant.delta', message_id='comment', channel='commentary', text='Je vérifie.')
    emit(store, sid, 'assistant.message', message_id='comment', channel='commentary', text='Je vérifie.')
    emit(store, sid, 'assistant.delta', message_id='answer', channel='final', text='Début ')
    emit(store, sid, 'assistant.delta', message_id='answer', channel='final', text='du résultat')
    history = PresentationHistory(store)
    first = history.page(sid, 'alice', limit=1)
    assert first['items'][0]['text'] == 'Début du résultat'
    assert first['items'][0]['complete'] is False
    emit(store, sid, 'assistant.delta', message_id='answer', channel='final', text=' final')
    emit(store, sid, 'assistant.message', message_id='answer', channel='final', text='Début du résultat final')
    old = all_pages(history, sid, first=first)
    assert [(item.get('channel'), item.get('text')) for item in old if item['kind'] == 'message'] == [
        ('commentary', 'Je vérifie.'), ('final', 'Début du résultat')]
    newest = all_pages(history, sid)
    assert next(item for item in newest if item['id'] == 'answer')['text'] == 'Début du résultat final'
    assert next(item for item in newest if item['id'] == 'answer')['complete'] is True


def test_native_message_identities_cannot_collide_between_turns_or_channels():
    first, second = ProviderMessages('turn-a'), ProviderMessages('turn-b')
    delta = first.normalize('assistant.delta', {'message_id': 'native-item', 'channel': 'final', 'text': 'Bonjour'})
    final = first.normalize('assistant.message', {'message_id': 'native-item', 'channel': 'final', 'text': 'Bonjour'})
    assert delta['message_id'] == final['message_id']
    assert second.normalize('assistant.delta', {'message_id': 'native-item', 'channel': 'final'})['message_id'] != delta['message_id']
    assert first.normalize('assistant.delta', {'message_id': 'native-item', 'channel': 'commentary'})['message_id'] == delta['message_id']
    assert first.normalize('assistant.delta', {'message_id': 'separate-comment', 'channel': 'commentary'})['message_id'] != delta['message_id']
    assert first.normalize('assistant.delta', {'text': 'ancien'})['legacy'] is True
    assert first.normalize('assistant.delta', {'text': 'ancien'})['channel'] == 'legacy'


def test_native_item_promoted_from_commentary_to_final_is_one_authoritative_message(ledger):
    store, sid = ledger
    normalize = ProviderMessages('task-1')
    for kind, payload in [('assistant.delta', {'text': 'Début'}),
                          ('assistant.message', {'text': 'Texte complet'}),
                          ('assistant.final', {'text': 'Réponse finale exacte', 'channel': 'final'})]:
        value = normalize.normalize(kind, {'message_id': 'native-one', 'channel': 'commentary', **payload})
        sequence = emit(store, sid, kind, **value)
        normalize.persisted(value, sequence)
    late = normalize.normalize('assistant.delta', {'message_id': 'native-one', 'channel': 'final', 'text': ' fragment tardif'})
    emit(store, sid, 'assistant.delta', **late)
    messages = [item for item in PresentationHistory(store).page(sid, 'alice')['items'] if item['kind'] == 'message']
    assert len(messages) == 1
    assert messages[0]['channel'] == 'final' and messages[0]['text'] == 'Réponse finale exacte'
    assert messages[0]['complete']


def test_effective_model_receipt_is_task_snapshot_not_current_binding(ledger):
    store, sid = ledger
    task, _ = store.create_task(store.session(sid, 'alice'), 'Question', 'one', per_user=2, total=4)
    echo = {'requested': {'model_id': 'configured-model'},
            'effective': {'model_id': 'observed-model', 'status': 'confirmed', 'confirmed_fields': ['model_id']}}
    store.event(sid, 'model.selection', echo, task['id'])
    store.event(sid, 'assistant.final', {'message_id': 'answer', 'channel': 'final', 'text': 'Réponse'}, task['id'])
    history = PresentationHistory(store)
    old = history.page(sid, 'alice', limit=1)
    assert old['items'][0]['selection_effective'] == echo
    assert old['items'][0]['selection'] is None  # The legacy request was not inferred retroactively.
    assert old['items'][0]['binding_id'] == task['binding_id']
    store.event(sid, 'model.selection', {'effective': {'status': 'rejected'}}, task['id'])
    assert old['items'][0]['selection_effective'] == echo
    assert next(item for item in history.page(sid, 'alice')['items'] if item['id'] == 'answer')['selection_effective']['effective']['status'] == 'rejected'


def test_legacy_text_is_preserved_without_inventing_message_boundaries(ledger):
    store, sid = ledger
    emit(store, sid, 'assistant.delta', text='Commentaire historique. ')
    emit(store, sid, 'assistant.delta', text='Résultat historique.')
    emit(store, sid, 'task.completed')
    page = PresentationHistory(store).page(sid, 'alice')
    messages = [item for item in page['items'] if item['kind'] == 'message']
    assert len(messages) == 1
    assert messages[0]['text'] == 'Commentaire historique. Résultat historique.'
    assert messages[0]['legacy'] and messages[0]['channel'] == 'legacy' and messages[0]['complete']


def test_large_content_is_explicit_and_unicode_pages_reassemble_without_loss(ledger):
    store, sid = ledger
    text = 'Éléphant 😀\n' * 200
    emit(store, sid, 'assistant.message', message_id='large', channel='final', text=text)
    history = PresentationHistory(store, max_item_bytes=600)
    page = history.page(sid, 'alice', limit=1)
    item = page['items'][0]
    assert item['content_state'] == 'too_large' and item['content_complete'] is False
    assert 'text' not in item and '/large/content?cursor=' in item['content_url']
    assert item['role'] == 'assistant' and item['channel'] == 'final' and item['complete']
    emit(store, sid, 'assistant.final', message_id='large', channel='final', text='Un résultat plus récent')
    parts, cursor = [], item['content_cursor']
    while True:
        part = history.content(sid, 'alice', 'large', cursor=cursor, limit=37)
        parts.append(part['text'])
        if not part['has_more']:
            break
        cursor = part['next_cursor']
    assert ''.join(parts) == text


def test_attached_document_references_survive_pagination_without_paths_or_hashes(ledger):
    store, sid = ledger
    document = {'id': 'a' * 32, 'name': 'Référentiel.md', 'format': 'md'}
    emit(store, sid, 'user.message', message_id='request', text='Éléphant ' * 500,
         documents=[{**document, 'sha256': 'private-hash', 'path': 'input/private.md'},
                    {'id': '../../outside', 'name': 'outside.md', 'format': 'md'}])
    emit(store, sid, 'assistant.final', message_id='answer', channel='final', text='Synthèse')
    history = PresentationHistory(store, max_item_bytes=600)
    event = next(event for event in history.stream_events(sid, actor_id='alice') if event['type'] == 'user.message')
    assert event['payload']['documents'] == [document]
    items = all_pages(history, sid, first=history.page(sid, 'alice', limit=1))
    request, answer = (item for item in items if item['kind'] == 'message')
    assert request['content_state'] == 'too_large' and request['documents'] == [document]
    assert 'documents' not in answer


def test_history_cursor_is_signed_scoped_expiring_and_retention_aware(ledger):
    store, sid = ledger
    for index in range(3):
        emit(store, sid, 'assistant.message', message_id=str(index), channel='final', text=str(index))
    clock = [1000]
    history = PresentationHistory(store, clock=lambda: clock[0], cursor_ttl=20)
    page = history.page(sid, 'alice', limit=1)
    cursor = page['next_cursor']
    for changed, actor, target in [(cursor + 'x', 'alice', sid), (cursor, 'bob', sid), (cursor, 'alice', 'other')]:
        with pytest.raises(ProductError) as failure:
            history.page(target, actor, cursor=changed)
        assert failure.value.code == 'history_cursor_invalid'
    clock[0] += 21
    with pytest.raises(ProductError) as failure:
        history.page(sid, 'alice', cursor=cursor)
    assert failure.value.code == 'history_cursor_expired'
    clock[0] = 1000
    with store.db() as db:
        db.execute('DELETE FROM events WHERE session_id=? AND type=?', (sid, 'session.created'))
    with pytest.raises(ProductError) as failure:
        history.page(sid, 'alice', cursor=cursor)
    assert failure.value.code == 'history_retention_changed'
    assert history.page(sid, 'alice')['retention_state'] == 'partial'


def test_history_cursor_survives_store_reopen_and_does_not_depend_on_wall_time_order(ledger):
    store, sid = ledger
    for index in range(4):
        emit(store, sid, 'assistant.message', message_id=str(index), channel='final', text=str(index))
    history = PresentationHistory(store)
    page = history.page(sid, 'alice', limit=2)
    with store.db() as db:
        db.execute('UPDATE events SET created_at=-sequence')
    store.close()
    with sqlite3.connect(store.path) as db:
        db.execute('VACUUM')
    reopened = ProductStore(store.state)
    try:
        other = PresentationHistory(reopened)
        older = other.page(sid, 'alice', cursor=page['next_cursor'], limit=2)
        assert [item.get('text') for item in older['items']] == ['0', '1']
    finally:
        reopened.close()


def test_hard_content_limit_is_an_explicit_item_not_a_silently_complete_page(ledger):
    store, sid = ledger
    for _ in range(3):
        emit(store, sid, 'assistant.delta', message_id='too-many', channel='final', text='x')
    history = PresentationHistory(store, max_item_events=2)
    page = history.page(sid, 'alice')
    item = next(item for item in page['items'] if item['kind'] == 'message')
    assert item['content_state'] == 'unavailable'
    assert item['content_error'] == 'history_item_too_large'
    assert 'text' not in item


def test_parallel_homonymous_tools_keep_independent_authoritative_results(ledger):
    store, sid = ledger
    for index in range(4):
        emit(store, sid, 'tool.started', activity_id='activity:'+str(index), name='execute_sql', origin='runtime')
    for index in reversed(range(4)):
        emit(store, sid, 'tool.failed' if index == 2 else 'tool.completed', activity_id='activity:'+str(index),
             name='execute_sql', origin='runtime', status='failed' if index == 2 else 'completed')
    page = PresentationHistory(store).page(sid, 'alice')
    activities = [item for item in page['items'] if item['kind'] == 'activity']
    assert [item['id'] for item in activities] == ['activity:'+str(index) for index in range(4)]
    assert [item['status'] for item in activities] == ['completed', 'completed', 'failed', 'completed']


def test_http_history_checks_ownership_each_page_and_preserves_old_events_envelope(env):
    config, auth, token = env
    with TestClient(create_product_app(config, authenticator=auth, provider_manager=Providers()), base_url='https://testserver') as client:
        owner = token()
        sid = session(client, owner).json()['id']
        store = client.app.state.product_store
        for index in range(4):
            emit(store, sid, 'assistant.message', message_id=str(index), channel='final', text='Réponse '+str(index))
        assert client.get('/api/v1/status').json()['presentation_version'] == 2
        url = '/api/v1/sessions/'+sid+'/history'
        assert client.get(url).status_code == 401
        assert client.get(url, headers=headers(token('bob'))).status_code == 404
        first = client.get(url+'?limit=1', headers=headers(owner)).json()
        assert first['presentation_version'] == 2 and first['has_more']
        assert client.get(url, params={'cursor': first['next_cursor']}, headers=headers(token(groups=['other']))).status_code == 403
        last = store.events(sid)[-1]['sequence']
        assert client.get(f'/api/v1/sessions/{sid}/events?after={last}', headers=headers(owner)).json() == {'events': [], 'cursor': last}
        store.revoke(auth.authenticate(owner).user_id)
        assert client.get(url, params={'cursor': first['next_cursor']}, headers=headers(owner)).status_code == 401


def test_document_metadata_requires_document_read_for_every_format_while_cursor_survives(env, monkeypatch):
    config, auth, token = env
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    with TestClient(app, base_url='https://testserver') as client:
        owner = token()
        sid = session(client, owner).json()['id']
        store = app.state.product_store
        doc = {'id': 'a' * 32, 'name': 'Private.md', 'format': 'md'}
        emit(store, sid, 'user.message', message_id='request', text='Synthèse', documents=[doc])
        emit(store, sid, 'tool.started', activity_id='private-read', name='file_read', status='running')
        emit(store, sid, 'tool.completed', activity_id='private-read', status='completed',
             details={'arguments': {'path': 'input/' + doc['id'] + '.md'}, 'result': {'data': 'Private body'}})
        emit(store, sid, 'tool.completed', activity_id='private-search', name='repo_search', status='completed',
             details={'arguments': {'path': 'output/reports'}, 'result': {'data': 'Private search hits'}})
        emit(store, sid, 'tool.completed', activity_id='private-render', name='unrecognized_older_label',
             status='completed', document_details=True, details={'result': {'data': 'Private render'}})
        emit(store, sid, 'tool.completed', activity_id='csv-read', name='file_read', status='completed',
             details={'arguments': {'path': 'output/measurements.csv'}, 'result': {'data': 'Authorized CSV'}})
        emit(store, sid, 'artifact.ready', id='b' * 32, name='Private.pdf', media_type='application/pdf')
        cursor = emit(store, sid, 'artifact.ready', id='c' * 32, name='Measurements.csv')
        base = f'/api/v1/sessions/{sid}'
        visible = client.get(base + '/history', headers=headers(owner)).json()['items']
        assert next(item for item in visible if item['id'] == 'request')['documents'] == [doc]
        detail = base + '/history/items/private-read/content'
        assert 'Private body' in client.get(detail, headers=headers(owner)).json()['text']
        require = app.state.admin.require

        def limited(actor, workspace, permission):
            if permission == 'document.read':
                raise ProductError('permission_denied', 'Document access denied', 403)
            return require(actor, workspace, permission)

        monkeypatch.setattr(app.state.admin, 'require', limited)
        page = client.get(base + '/history', headers=headers(owner)).json()['items']
        assert 'documents' not in next(item for item in page if item['id'] == 'request')
        activities = {item['id']: item for item in page if item['kind'] == 'activity'}
        for identity in ('private-read', 'private-search', 'private-render', 'csv-read'):
            assert activities[identity]['status'] == 'completed'
            assert activities[identity]['content_state'] == 'unavailable' and 'details' not in activities[identity]
        assert client.get(detail, headers=headers(owner)).status_code == 403
        assert client.get(base + '/history/items/csv-read/content', headers=headers(owner)).status_code == 403
        replay = client.get(base + '/events', headers=headers(owner)).json()
        assert 'documents' not in next(event for event in replay['events'] if event['type'] == 'user.message')['payload']
        replay_activities = {event['payload']['activity_id']: event['payload'] for event in replay['events']
                             if event['type'] == 'tool.completed'}
        assert 'details' not in replay_activities['private-read']
        assert 'details' not in replay_activities['private-search']
        assert 'details' not in replay_activities['private-render']
        assert 'details' not in replay_activities['csv-read']
        assert [event['payload'].get('name') for event in replay['events'] if event['type'] == 'artifact.ready'] == [None, None]
        assert replay['cursor'] == cursor


def test_malformed_journal_event_is_explicit_not_dropped(ledger):
    store, sid = ledger
    with store.db() as db:
        db.execute('UPDATE events SET payload=? WHERE session_id=?', ('[]', sid))
    with pytest.raises(ProductError) as failure:
        PresentationHistory(store).page(sid, 'alice')
    assert failure.value.code == 'history_event_invalid'


def test_corrupt_foreign_history_does_not_block_another_sessions_index(ledger):
    store, sid = ledger
    other = store.create_session('bob', Workspace('other'), 'codex', 'other-account', 'Other')
    with store.db() as db:
        db.execute('UPDATE events SET payload=? WHERE session_id=?', ('[]', other['id']))
    emit(store, sid, 'assistant.final', message_id='answer', channel='final', text='Réponse préservée')
    history = PresentationHistory(store)
    assert next(item for item in history.page(sid, 'alice')['items'] if item['kind'] == 'message')['text'] == 'Réponse préservée'
    with pytest.raises(ProductError) as failure:
        history.page(other['id'], 'bob')
    assert failure.value.code == 'history_event_invalid'


def test_partial_retention_never_repeats_pagination_identity_or_fabricates_lost_prefix(ledger):
    store, sid = ledger
    deleted = emit(store, sid, 'assistant.delta', message_id='partial', channel='final', text='Préfixe perdu. ')
    emit(store, sid, 'assistant.delta', message_id='partial', channel='final', text='Fragment conservé.')
    emit(store, sid, 'assistant.final', message_id='other', channel='final', text='Réponse complète')
    history = PresentationHistory(store)
    history.page(sid, 'alice')  # Build the durable reference index before retention.
    with store.db() as db:
        db.execute('DELETE FROM events WHERE sequence=?', (deleted,))
    first = history.page(sid, 'alice', limit=1)
    assert first['retention_state'] == 'partial'
    items = all_pages(history, sid, first=first)
    assert len({item['id'] for item in items}) == len(items)
    partial = next(item for item in items if item['id'] == 'partial')
    assert partial['content_state'] == 'unavailable' and not partial['complete']
    assert partial['first_sequence'] == deleted and partial['text'] == 'Fragment conservé.'
    with pytest.raises(ProductError) as failure:
        history.content(sid, 'alice', 'partial')
    assert failure.value.code == 'history_content_unavailable'
