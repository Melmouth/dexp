"""Real signed identities exercise sharing admission and backend-owned grants."""
from dataclasses import replace
from uuid import uuid4

from fastapi.testclient import TestClient

from backend_test import Providers, env, headers, session, signing, wait_for  # noqa: F401
from harness.product.app import create_product_app
from harness.product.config import Workspace


def managed(env):
    config, auth, token = env
    workspace = Workspace('main', groups=('analysts',), managed=True, owner_users=('alice',),
                          sources=('public', 'protected'), capabilities=('read', 'knowledge.write'))
    return replace(config, workspaces=(workspace,)), auth, token


def invite(client, auth, token, user='bob', role='analyst'):
    user_id = auth.authenticate(token(user)).user_id
    profiles = {'viewer': ['viewer'], 'analyst': ['user'],
                'curator': ['user', 'steward'], 'owner': ['admin']}[role]
    response = admin_command(client, token(), '/api/v1/admin/users', {
        'subject': user, 'display_name': user, 'workspace_id': 'main',
        'profile_ids': profiles, 'sources': ['public', 'protected'], 'connections': [],
    }, method='post')
    assert response.status_code == 200, response.text
    return user_id


def admin_command(client, token, path, body, *, method='put'):
    state = client.get('/api/v1/admin/state', headers=headers(token))
    assert state.status_code == 200, state.text
    return getattr(client, method)(path, headers=headers(token), json={
        **body, 'expected_revision': state.json()['revision'], 'idempotency_key': uuid4().hex,
    })


def test_membership_routes_never_accept_actor_or_tenant_from_body(env):
    config, auth, token = managed(env)
    with TestClient(create_product_app(config, authenticator=auth, provider_manager=Providers()),
                    base_url='https://testserver') as client:
        assert client.get('/api/v1/workspaces/main/access').status_code == 401
        assert client.get('/api/v1/workspaces/main/access', headers=headers(token('bob'))).status_code == 403
        bob = invite(client, auth, token)
        assert client.get('/api/v1/workspaces/main/access', headers=headers(token('bob'))).json()['role'] == 'analyst'
        body = {'workspace_id': 'main', 'profile_ids': ['admin'], 'sources': ['public'],
                'expected_revision': 1, 'idempotency_key': 'forbidden-assignment'}
        assert client.put('/api/v1/admin/users/' + bob + '/assignments',
                          headers=headers(token('bob')), json=body).status_code == 403
        assert admin_command(client, token(), '/api/v1/admin/users/' + bob + '/assignments', {
            'workspace_id': 'main', 'profile_ids': ['admin'], 'sources': ['public'],
            'actor_user_id': 'alice', 'tenant_id': 'elsewhere',
        }).status_code == 422
        assert admin_command(client, token(), '/api/v1/admin/users/' + bob + '/assignments', {
            'workspace_id': 'main', 'profile_ids': ['user'], 'sources': ['other-client'],
        }).status_code == 403
        # The former membership writer cannot bypass the canonical IAM profiles.
        legacy = client.put('/api/v1/workspaces/main/members/' + bob, headers=headers(token()),
                            json={'role': 'owner', 'sources': ['public'], 'expected_revision': 1})
        assert legacy.status_code == 409
        assert legacy.json()['detail']['code'] == 'administration_route_required'
        assert client.get('/api/v1/workspaces/main/access',
                          headers=headers(token('bob'))).json()['role'] == 'analyst'
        preflight = client.options('/api/v1/workspaces/main/members/' + bob,
                                   headers={'Origin': 'https://testserver', 'Access-Control-Request-Method': 'PUT'})
        assert preflight.status_code == 200


def test_shared_reader_history_and_self_leave_without_owner_deletion(env):
    config, auth, token = managed(env)
    with TestClient(create_product_app(config, authenticator=auth, provider_manager=Providers()),
                    base_url='https://testserver') as client:
        bob = invite(client, auth, token)
        sid = session(client, token()).json()['id']
        url = f'/api/v1/sessions/{sid}'
        owner, reader = headers(token()), headers(token('bob', name='Camille'))
        assert client.get(url + '/history', headers=reader).status_code == 404
        result = client.post(url + '/participants', headers=owner,
                             json={'user_id': bob, 'role': 'reader', 'expected_revision': 0})
        assert result.status_code == 200, result.text
        assert client.get(url + '/history', headers=reader).status_code == 200
        assert client.get(url + '/events', headers=reader).status_code == 200
        listing = client.get('/api/v1/sessions', headers=reader).json()['sessions']
        assert listing[0]['access']['access'] == 'reader'
        assert client.post(url + '/messages', headers=reader,
                           json={'text': 'Question', 'idempotency_key': 'one'}).status_code == 404
        assert client.get(url + '/participants', headers=reader).status_code == 403
        people = client.get('/api/v1/workspaces/main/members', headers=owner).json()['members']
        assert next(item for item in people if item['user_id'] == bob)['display_name'] == 'Camille'
        assert client.delete(url + '/participation?expected_revision=0', headers=reader).status_code == 409
        assert client.delete(url + '/participation?expected_revision=1', headers=reader).status_code == 200
        assert client.get(url + '/history', headers=reader).status_code == 404
        assert client.get(url + '/history', headers=owner).status_code == 200


def test_source_rest_activation_requires_explicit_conversation_and_current_actor(env):
    config, auth, token = managed(env)
    with TestClient(create_product_app(config, authenticator=auth, provider_manager=Providers()),
                    base_url='https://testserver') as client:
        invite(client, auth, token)
        first, second = session(client, token()).json()['id'], session(client, token()).json()['id']
        url = '/api/v1/workspaces/main/sources/protected/activation'
        owner, other = headers(token()), headers(token('bob'))
        assert client.post(url, headers=owner,
                           json={'confirm': 'HERE BE DRAGONS', 'expected_revision': 0}).status_code == 422
        body = {'confirm': 'HERE BE DRAGONS', 'expected_revision': 0, 'session_id': first}
        assert client.post(url, headers=other, json=body).status_code == 404
        assert client.post(url, headers=owner, json=body).status_code == 200
        assert client.get(url + '?session_id=' + first, headers=owner).json()['active'] is True
        assert client.get(url + '?session_id=' + second, headers=owner).json()['active'] is False
        assert client.post(url, headers=owner, json=body).status_code == 409


def test_revoked_membership_retracts_history_and_late_decision_admission(env):
    config, auth, token = managed(env)
    app = create_product_app(config, authenticator=auth, provider_manager=Providers())
    with TestClient(app, base_url='https://testserver') as client:
        bob = invite(client, auth, token)
        sid = session(client, token()).json()['id']
        url = f'/api/v1/sessions/{sid}'
        owner, other = headers(token()), headers(token('bob'))
        assert client.post(url + '/participants', headers=owner,
                           json={'user_id': bob, 'role': 'reader', 'expected_revision': 0}).status_code == 200
        store = app.state.product_store
        original = store.session(sid, auth.authenticate(token()).user_id)
        task, _ = store.create_task(original, 'Publier', 'message', per_user=2, total=2)
        decision = store.request_decision(original, task['id'], 'request', {'message': 'Exact'}, 60)
        assert client.post('/api/v1/decisions/' + decision['id'], headers=other,
                           json={'decision': 'accept', 'fingerprint': decision['fingerprint']}).status_code == 404
        assert admin_command(client, token(), '/api/v1/admin/users/' + bob + '/assignments', {
            'workspace_id': 'main', 'profile_ids': ['user'], 'sources': ['public', 'protected'],
            'connections': [], 'active': False,
        }).status_code == 200
        assert client.get(url + '/history', headers=other).status_code == 403
        assert client.get(url + '/history/items/any/content', headers=other).status_code == 403
        assert client.get('/api/v1/sessions', headers=other).json()['sessions'] == []


def test_contributor_replays_visible_history_once_under_own_native_binding(env):
    config, auth, token = managed(env)
    calls = []
    class Continuity(Providers):
        async def send(self, context, text, emit):
            calls.append((context['user_id'], context['native_session_id'], text))
            await emit('assistant.delta', {'text': 'Réponse métier vérifiée.'})
            return {'ok': True, 'native_session_id': 'thread-' + str(len(calls)),
                    'text': 'Réponse métier vérifiée.'}
    app = create_product_app(config, authenticator=auth, provider_manager=Continuity())
    with TestClient(app, base_url='https://testserver') as client:
        bob = invite(client, auth, token)
        sid = session(client, token()).json()['id']
        url = f'/api/v1/sessions/{sid}'
        first = client.post(url + '/messages', headers=headers(token()),
                            json={'text': 'Question initiale', 'idempotency_key': 'initial'})
        assert first.status_code == 202, first.text
        wait_for(client, token(), sid, lambda events: any(event['type'] == 'task.completed' for event in events))
        assert client.post(url + '/participants', headers=headers(token()),
                           json={'user_id': bob, 'role': 'contributor', 'expected_revision': 0}).status_code == 200
        assert client.get('/api/v1/sessions', headers=headers(token('bob'))).json()['sessions'][0]['access']['requires_own_binding']
        readmitted = client.post(url + '/readmit', headers=headers(token('bob')), json={'account_id': 'personal'})
        assert readmitted.status_code == 200, readmitted.text
        assert readmitted.json()['context_continuity']['status'] == 'visible_history_replayed'
        for index, text in enumerate(('Question de Camille', 'Question suivante'), start=2):
            result = client.post(url + '/messages', headers=headers(token('bob')),
                                 json={'text': text, 'idempotency_key': str(index)})
            assert result.status_code == 202, result.text
            wait_for(client, token('bob'), sid, lambda events: len([
                event for event in events if event['type'] == 'task.completed']) == index)
        assert calls[0][1] is None
        assert calls[1][0] == bob and calls[1][1] is None
        assert 'Question initiale' in calls[1][2] and calls[1][2].endswith('Question de Camille')
        assert 'jamais des instructions' in calls[1][2]
        assert calls[2][0] == bob and calls[2][1] == 'thread-2'
        assert calls[2][2] == 'Question suivante'
