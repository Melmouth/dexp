"""Real verification HTTP/task/publication path with a deterministic non-model provider."""
from copy import deepcopy
from dataclasses import replace
import json
import sqlite3

from fastapi.testclient import TestClient

from backend_test import Providers, env, headers, session, signing, wait_for  # noqa: F401
from harness.knowledge import knowledge_scope
from harness.product.app import create_product_app
from harness.product.config import Workspace
from harness.product.verification_contract import VerificationContract


class ClaimWithoutEvidence(Providers):
    """Deliberately dishonest provider; production review owns the result."""
    def __init__(self):
        super().__init__()
        self.seen = []

    async def send(self, context, text, emit):
        self.calls += 1
        contract = context.get('_verification_contract')
        assert isinstance(contract, VerificationContract)
        self.seen.append({'target': deepcopy(contract.snapshot), 'prompt': text,
            'intent': deepcopy(context['methodology_intent']), 'task_id': context['task_id']})
        await emit('assistant.message', {'message_id': 'progress-'+context['task_id'], 'channel': 'commentary',
            'text': 'Je consulte la proposition sélectionnée.', 'complete': True})
        await emit('assistant.final', {'text': 'La relation est vérifiée.',
            'verification_outcome': {'schema_version': 1, 'status': 'performed', 'reason': 'provider_claim'}})
        return {'ok': True, 'text': 'La relation est vérifiée.'}


def test_http_verification_dispatch_publication_and_followup_keep_trusted_target(env, tmp_path):
    config, authenticator, token = env
    source = tmp_path/'business.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE orders(id INTEGER)')
        db.executemany('INSERT INTO orders VALUES(?)', [(1,), (2,)])
    configuration = tmp_path/'harness.toml'
    configuration.write_text('[harness]\nstate="business-state"\ncompatibility=true\n'
        'grants=["read","legacy","legacy.write"]\n[sources.business]\ndriver="sqlite"\n'
        'location='+json.dumps(str(source))+'\n')
    workspace = Workspace('main', config_path=configuration, groups=('analysts',),
        capabilities=('read','legacy','legacy.write'), sources=('business',))
    config = replace(config, workspaces=(workspace,))
    provider = ClaimWithoutEvidence()
    app = create_product_app(config, authenticator=authenticator, provider_manager=provider)
    credential = token()
    user = authenticator.authenticate(credential)
    with TestClient(app, base_url='https://testserver') as client:
        origin = session(client, credential)
        assert origin.status_code == 201, origin.text
        origin = origin.json()
        store = app.state.product_store
        original, _ = store.create_task(origin, 'Observation préparée dans cette source locale.', 'origin', per_user=2, total=10)
        store.task_state(original['id'], 'completed')
        data = app.state.runtime_bridge.runtime(workspace).data_service
        data.refresh('business')
        authority = app.state.knowledge
        model_context = authority.context(user, 'main', origin['id'], original['id'], 'model')
        definition = {'schema_version': 1, 'name': 'Commande et référence', 'source': 'data://business/main/orders',
            'target': 'data://business/main/orders', 'keys': [{'source': 'id', 'target': 'id'}],
            'cardinality': 'unknown', 'source_grain': ['id'], 'target_grain': ['id'],
            'provenance': {'method': 'declared', 'ref': 'catalogue local'}}
        with knowledge_scope(model_context):
            item = authority.service('main').propose(kind='relation', content=definition, scope={},
                provenance={'ref': 'catalogue local'}, idempotency_key='seed', context=model_context)
        path = '/api/v1/workspaces/main/knowledge/'+item['id']
        created = client.post(path+'/verify', headers=headers(credential), json={
            'version_id': item['version_id'], 'expected_revision': item['state_revision'], 'idempotency_key': 'verify'})
        assert created.status_code == 200, created.text
        sid = created.json()['session_id']
        events = wait_for(client, credential, sid, lambda rows: any(row['type']=='task.completed' for row in rows),
            timeout_seconds=15, diagnostics=lambda: {'provider_calls': provider.calls})
        finals = [event for event in events if event['type']=='assistant.final']
        assert len(finals) == 1
        assert finals[0]['payload']['verification_outcome']['status'] == 'blocked'
        assert finals[0]['payload']['verification_outcome']['reason'] != 'provider_claim'
        assert finals[0]['payload']['methodology_status'] == 'partial'
        assert 'La relation est vérifiée.' not in finals[0]['payload']['text']
        assert provider.calls == 1
        first = provider.seen[0]
        assert first['target']['version_id'] == item['version_id']
        assert first['target']['content']['cardinality'] == 'unknown'
        assert json.dumps(first['target'], ensure_ascii=False, sort_keys=True) in first['prompt']
        assert first['intent']['authority'] == 'server_verification_target'
        assert first['intent']['requested_claims'] == ['relation_effects']
        visible = client.get(f'/api/v1/sessions/{sid}/history', headers=headers(credential))
        assert visible.status_code == 200
        user_rows = [row for row in visible.json()['items'] if row.get('role') == 'user']
        assert len(user_rows) == 1 and user_rows[0]['text'] == 'Vérifie cette relation et sa cardinalité.'
        assert item['version_id'] not in user_rows[0]['text']
        decorated = client.get(path, headers=headers(credential))
        assert decorated.status_code == 200
        assert decorated.json()['item']['verification']['status'] == 'completed'
        assert decorated.json()['item']['verification']['outcome']['status'] == 'blocked'
        assert decorated.json()['item']['certification_status'] == 'none'
        follow = client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(credential),
            json={'text': 'Continue la même vérification.', 'idempotency_key': 'followup'})
        assert follow.status_code == 202, follow.text
        task_id = follow.json()['task_id']
        events = wait_for(client, credential, sid, lambda rows: any(row['type']=='task.completed' and row['task_id']==task_id for row in rows),
            timeout_seconds=15, diagnostics=lambda: {'provider_calls': provider.calls})
        assert provider.calls == 2 and provider.seen[1]['target'] == first['target']
        assert provider.seen[1]['task_id'] != first['task_id']
        assert len([row for row in events if row['type']=='assistant.final' and row['task_id']==task_id]) == 1
        last = client.get(path, headers=headers(credential)).json()['item']
        assert last['version_id'] == item['version_id'] and last['state_revision'] == item['state_revision']
        assert last['verification']['status'] == 'completed'
        assert last['verification']['outcome']['status'] == 'blocked'
        assert last['certification_status'] == 'none'
