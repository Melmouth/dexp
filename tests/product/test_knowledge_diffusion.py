"""Real catalogue, IAM and HTTP contracts for explicit KM publication audiences."""
from types import SimpleNamespace
import json
from pathlib import Path
import subprocess

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from harness.knowledge import KnowledgeError
from harness.product.knowledge_routes import mount_knowledge_routes
from harness.product.store import ProductError
from test_knowledge_authority import system, proposal, accepted  # noqa: F401


def attach(authority, store):
    store.admin = authority.admin
    store.knowledge_authority = authority


def publish(authority, binding, *, policy=None):
    item = accepted(authority, proposal(authority, binding))
    return authority.service('space').certify(item['id'], expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key='certify', policy=policy,
        context=authority.context('steward', 'space'))


def use(authority, binding, item):
    context = authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')
    used = authority.service('space').get(item['id'], version_id=item['version_id'], purpose='exploit', context=context)
    authority.record_dependencies(binding, used)


def client_command(action, item, key, policy):
    """Serialize through the actual console client, then submit to real routes."""
    console = Path(__file__).resolve().parents[2] / 'apps' / 'console'
    result = subprocess.run(['node', '--import', 'tsx', 'scripts/knowledge-wire.ts', json.dumps({
        'workspace': 'space', 'action': action, 'item': item, 'key': key, 'policy': policy,
    })], cwd=console, text=True, capture_output=True, check=True, timeout=30)
    return json.loads(result.stdout)


@pytest.mark.parametrize('share_first', [False, True])
def test_certified_history_is_readable_by_viewer_regardless_of_share_order(system, share_first):
    authority, store, _, binding = system
    attach(authority, store)
    if share_first:
        store.share_session(binding['session_id'], 'alice', 'viewer', 'reader')
    item = publish(authority, binding)
    use(authority, binding, item)
    if not share_first:
        store.share_session(binding['session_id'], 'alice', 'viewer', 'reader')
    assert authority.authorize_conversation(binding['session_id'], 'viewer')['authorized']
    assert store.authorize_session(binding['session_id'], 'viewer')['access'] == 'reader'
    with pytest.raises(ProductError):
        authority.authorize_conversation(binding['session_id'], 'viewer', purpose='exploit')
    with pytest.raises(ProductError):
        store.share_session(binding['session_id'], 'alice', 'viewer', 'contributor', expected_revision=1)


def test_consultation_only_audience_cannot_be_upgraded_to_contributor(system):
    authority, store, _, binding = system
    attach(authority, store)
    item = publish(authority, binding, policy={'consult': ['*'], 'exploit': ['alice']})
    use(authority, binding, item)
    store.share_session(binding['session_id'], 'alice', 'bob', 'reader')
    assert authority.authorize_conversation(binding['session_id'], 'bob')['authorized']
    with pytest.raises(ProductError) as blocked:
        store.share_session(binding['session_id'], 'alice', 'bob', 'contributor', expected_revision=1)
    assert blocked.value.code == 'conversation_knowledge_share_denied'
    item = authority.service('space').change_policy(item['id'], policy={'consult': ['*'], 'exploit': ['*']},
        version_id=item['version_id'], expected_revision=item['state_revision'], idempotency_key='allow-exploit',
        context=authority.context('steward', 'space'))
    store.share_session(binding['session_id'], 'alice', 'bob', 'contributor', expected_revision=1)
    assert authority.authorize_conversation(binding['session_id'], 'bob', purpose='exploit')['authorized']
    authority.service('space').change_policy(item['id'], policy={'consult': ['*'], 'exploit': ['alice']},
        version_id=item['version_id'], expected_revision=item['state_revision'], idempotency_key='withdraw-exploit',
        context=authority.context('steward', 'space'))
    assert authority.authorize_conversation(binding['session_id'], 'bob')['authorized']
    with pytest.raises(KnowledgeError):
        authority.service('space').get(item['id'], purpose='exploit', context=authority.context('bob', 'space'))
    with pytest.raises(ProductError):
        authority.authorize_conversation(binding['session_id'], 'bob', purpose='exploit')


def test_reader_share_still_rechecks_consultation_and_source_revocation(system):
    authority, store, _, binding = system
    attach(authority, store)
    item = publish(authority, binding)
    use(authority, binding, item)
    store.share_session(binding['session_id'], 'alice', 'viewer', 'reader')
    item = authority.service('space').change_policy(item['id'], policy={'consult': ['alice'], 'exploit': ['alice']},
        version_id=item['version_id'], expected_revision=item['state_revision'], idempotency_key='restrict-consult',
        context=authority.context('steward', 'space'))
    with pytest.raises(ProductError):
        authority.authorize_conversation(binding['session_id'], 'viewer')
    item = authority.service('space').change_policy(item['id'], policy={'consult': ['*'], 'exploit': ['*']},
        version_id=item['version_id'], expected_revision=item['state_revision'], idempotency_key='restore-consult',
        context=authority.context('steward', 'space'))
    assert authority.authorize_conversation(binding['session_id'], 'viewer')['authorized']
    with store.read_db() as db:
        revision = db.execute("SELECT revision FROM collab_memberships WHERE workspace_id='space' AND user_id='viewer'").fetchone()[0]
    store.set_member('space', 'alice', 'viewer', 'viewer', sources=[], expected_revision=revision)
    with pytest.raises(ProductError):
        authority.authorize_conversation(binding['session_id'], 'viewer')
    with pytest.raises(ProductError):
        store.share_session(binding['session_id'], 'alice', 'viewer', 'reader', expected_revision=1)


def test_real_http_policy_requires_version_and_atomic_certification_returns_audience(system):
    authority, _, _, binding = system
    item = accepted(authority, proposal(authority, binding))
    service = authority.service('space')
    item = service.change_policy(item['id'], policy={'consult': [], 'exploit': []},
        expected_revision=item['state_revision'], version_id=item['version_id'], idempotency_key='empty',
        context=authority.context('steward', 'space'))
    app = FastAPI()
    principal = SimpleNamespace(user_id='steward')
    mount_knowledge_routes(app, authority, lambda: principal, lambda *_: None)
    url = '/api/v1/workspaces/space/knowledge/' + item['id']
    body = {'version_id': item['version_id'], 'expected_revision': item['state_revision'], 'idempotency_key': 'http-certify'}
    with TestClient(app) as client:
        response = client.post(url+'/certification', json=body)
        assert response.status_code == 409 and response.json()['detail']['code'] == 'knowledge_audience_required'
        policy_command = client_command('policy', item, 'http-policy', {'consult': ['viewer'], 'exploit': []})
        policy_body = policy_command['body']
        without_version = {key: value for key, value in policy_body.items() if key != 'version_id'}
        assert client.put(url+'/policy', json=without_version).status_code == 422
        response = client.request(policy_command['method'], policy_command['path'], json=policy_body)
        assert response.status_code == 200
        updated = response.json()['item']
        assert updated['policy'] == policy_body['policy']
        certification = client_command('certify', updated, 'http-certify', {'consult': ['bob', 'viewer'], 'exploit': []})
        response = client.request(certification['method'], certification['path'], json=certification['body'])
        assert response.status_code == 200, response.text
        certified = response.json()['item']
        assert certified['status'] == 'certified' and certified['policy']['consult'] == ['bob', 'viewer']
        assert certified['state_revision'] == updated['state_revision'] + 1
        assert client.post(url+'/certification', json=dict(body, idempotency_key='stale')).status_code == 409
    assert service.get(item['id'], context=authority.context('viewer', 'space'))['status'] == 'certified'
    # Workspace identities are supplied by server authority, never by the request body.
    with pytest.raises(ProductError):
        authority.context('viewer', 'other')


def test_http_replay_projects_current_policy_and_withdrawal_without_changing_receipt(system):
    authority, store, _, binding = system
    item = accepted(authority, proposal(authority, binding))
    service, context = authority.service('space'), authority.context('steward', 'space')
    app = FastAPI()
    mount_knowledge_routes(app, authority, lambda: SimpleNamespace(user_id='steward'), lambda *_: None)
    url = '/api/v1/workspaces/space/knowledge/' + item['id']
    body = {'version_id': item['version_id'], 'expected_revision': item['state_revision'],
        'idempotency_key': 'http-replay-certify', 'policy': {'consult': ['*'], 'exploit': []}}
    with TestClient(app) as client:
        first = client.post(url+'/certification', json=body)
        assert first.status_code == 200
        with service._db(context) as db:
            receipt = dict(db.execute("SELECT * FROM knowledge_receipts WHERE idempotency_key='http-replay-certify'").fetchone())
        changed = service.change_policy(item['id'], version_id=item['version_id'],
            expected_revision=first.json()['item']['state_revision'], policy={'consult': ['steward'], 'exploit': []},
            idempotency_key='narrow', context=context)
        replay = client.post(url+'/certification', json=body)
        assert replay.status_code == 200
        assert replay.json()['item']['policy'] == changed['policy']
        assert replay.json()['item']['state_revision'] == changed['state_revision']
        withdrawn = service.certify(item['id'], decision='withdraw', version_id=item['version_id'],
            expected_revision=changed['state_revision'], idempotency_key='withdraw', reason='Rule superseded.', context=context)
        replay = client.post(url+'/certification', json=body)
        assert replay.status_code == 200
        current = replay.json()['item']
        assert current['replayed'] and current['version_id'] == item['version_id']
        assert current['certification_status'] == 'withdrawn'
        assert current['state_revision'] == withdrawn['state_revision']
        with service._db(context) as db:
            assert dict(db.execute("SELECT * FROM knowledge_receipts WHERE idempotency_key='http-replay-certify'").fetchone()) == receipt
        store.set_member('space', 'alice', 'steward', 'curator', sources=[], expected_revision=1)
        assert client.post(url+'/certification', json=body).status_code == 404
