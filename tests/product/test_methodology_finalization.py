"""A provider cannot publish a final answer before the common evidence review."""
import asyncio
from copy import deepcopy
from dataclasses import replace

from fastapi.testclient import TestClient
import httpx
import pytest

from backend_test import Providers, env, headers, session, signing, wait_for  # noqa: F401
from harness.product.app import create_product_app
from harness.product.api_engine import APIEngine
from harness.product.methodology_continuation import partial_answer, review_candidate
from harness.product.native_policy import ProviderAdmissionError
from test_api_engine import binding, configured, connection, mcp, response  # noqa: F401


class PrematureFinal(Providers):
    async def send(self, context, text, emit):
        await emit('assistant.delta', {'message_id': 'answer', 'channel': 'final',
            'text': 'Le total est 999 euros ; aucune anomalie.'})
        await emit('assistant.final', {'message_id': 'answer', 'channel': 'final',
            'text': 'Le total est 999 euros ; aucune anomalie.'})
        return {'ok': True, 'text': 'Le total est 999 euros ; aucune anomalie.'}


def continuation_verdict(mode, number, instruction):
    pending = ('annotation_review' if mode in {'capitalization', 'new_evidence'} else
        'grain_completion' if mode == 'grain_controls' else 'empirical')
    return {'decision': 'continue' if number == 1 and mode != 'capitalization' else 'complete',
        'pending': [{'kind': pending}] if number == 1 and mode != 'capitalization' else [],
        'advisory': [{'kind': pending}] if mode == 'capitalization' else [],
        'pending_count': 1 if number == 1 and mode != 'capitalization' else 0, 'instruction': instruction,
        'blocking_business': mode == 'blocking',
        'business_evidence_fingerprint': ('b' if number > 1 and mode in {
            'grain_controls', 'new_evidence'} else 'a') * 64}


def test_common_application_gate_overrides_a_provider_which_ignores_review(env):
    config, auth, token = env
    with TestClient(create_product_app(config, authenticator=auth,
            provider_manager=PrematureFinal()), base_url='https://testserver') as client:
        credential = token(); sid = session(client, credential).json()['id']
        assert client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(credential),
            json={'text': 'Calcule le montant des achats et vérifie les anomalies.',
                'idempotency_key': 'empirical-gate'}).status_code == 202
        events = wait_for(client, credential, sid,
            lambda values: any(e['type'] == 'task.completed' for e in values))
        finals = [e['payload'] for e in events if e['type'] == 'assistant.final']
        assert len(finals) == 1
        assert finals[0]['methodology_status'] == 'partial'
        assert '999' not in finals[0]['text'] and 'aucune anomalie' not in finals[0]['text']
        assert len([e for e in events if e['type'] == 'user.message']) == 1
        assert any(e['type'] == 'workflow.review' and e['payload']['status'] == 'failed' for e in events)
        assert all(e['payload'].get('counts_as_operation') is False
            for e in events if e['type'] == 'workflow.review')
        assert any(e['type'] == 'assistant.candidate.delta' and e['payload']['channel'] == 'final'
            and e['payload']['complete'] is False for e in events)
        assert not any(e['type'] == 'assistant.delta' and '999' in e['payload'].get('text','') for e in events)


@pytest.mark.parametrize('terminal', ['partial', 'partial_result', 'repaired', 'model_text'])
def test_common_application_gate_keeps_an_adapter_finalization_partial_instead_of_upgrading_it(env, terminal):
    from harness.product.methodology_continuation import BusinessAnswerDraft
    class PartialFinalization(Providers):
        async def send(self, context, text, emit):
            draft = BusinessAnswerDraft()
            draft.observe('Ancienne réponse.', {'decision': 'continue', 'instruction': 'Comparer le KM.',
                'pending': [{'kind': 'annotation_review'}], 'pending_count': 1,
                'blocking_business': False, 'business_evidence_fingerprint': 'a' * 64})
            result = draft.observe('Bilan insuffisant.', {'decision': 'complete', 'instruction': '',
                'pending': [], 'pending_count': 0, 'blocking_business': False,
                'business_evidence_fingerprint': None})
            assert result['decision'] == 'partial'
            answer = partial_answer(draft.answer('Bilan insuffisant.', result), result)
            if terminal != 'partial_result':
                await emit('assistant.final', {'message_id': 'partial-answer', 'channel': 'final',
                    'text': answer, 'methodology_status': result['decision']})
            if terminal in {'repaired', 'model_text'}:
                answer = ('Réponse autonome après réparation.' if terminal == 'repaired' else
                    'Le texte « methodology_status: partial » n’est pas un statut serveur.')
                result = {'decision': 'complete'}
                await emit('assistant.final', {'message_id': 'repaired-answer', 'channel': 'final',
                    'text': answer, 'methodology_status': result['decision']})
            return {'ok': True, 'text': answer, 'methodology_status': result['decision']}
    config, auth, token = env
    with TestClient(create_product_app(config, authenticator=auth,
            provider_manager=PartialFinalization()), base_url='https://testserver') as client:
        credential = token();sid = session(client, credential).json()['id']
        assert client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(credential),
            json={'text': 'Décris uniquement le schéma.', 'idempotency_key': 'adapter-partial'}).status_code == 202
        events = wait_for(client, credential, sid,
            lambda values: any(e['type'] == 'task.completed' for e in values))
        finals = [e['payload'] for e in events if e['type'] == 'assistant.final']
        assert len(finals) == 1
        assert finals[0]['methodology_status'] == ('partial' if terminal.startswith('partial') else 'complete')
        assert 'Ancienne réponse.' not in finals[0]['text'] and 'Bilan insuffisant.' not in finals[0]['text']


@pytest.mark.parametrize('driver', ['openai_responses', 'anthropic_messages', 'litellm'])
@pytest.mark.parametrize('mode', ['blocking', 'capitalization', 'grain_controls', 'new_evidence'])
def test_api_review_continues_same_request_as_internal_context_then_publishes_once(connection, mcp, driver, mode):
    manager = configured(replace(connection, driver=driver, protocol=None))
    requests, events, reviewed = [], [], []
    async def review(text):
        reviewed.append(text)
        return continuation_verdict(mode, len(reviewed), 'INTERNAL-CONTROL: verify the missing measurement.')
    b = binding(manager, provider=driver, review_final=review)
    def transport(request):
        import json
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=response(driver,
            text=('Preliminary.', 'Verified.', 'Standalone.')[len(requests)-1], response_id=str(len(requests))))
    async def scenario():
        async def emit(kind, payload): events.append((kind, deepcopy(payload)))
        engine = APIEngine(manager.profile_for_binding(b), 'http://localhost/mcp', 'token', None,
            http_transport=httpx.MockTransport(transport))
        try: return await engine.send(b, 'Original question', emit)
        finally: await engine.close()
    assert asyncio.run(scenario())['ok']
    standalone = mode != 'capitalization'
    assert reviewed == (['Preliminary.', 'Verified.', 'Standalone.'] if standalone else ['Preliminary.'])
    assert len(requests) == (3 if standalone else 1)
    import json
    assert 'INTERNAL-CONTROL' not in json.dumps(requests[0])
    if standalone:assert 'INTERNAL-CONTROL' in json.dumps(requests[1])
    assert len([e for e in events if e[0] == 'assistant.final']) == 1
    final=next(p['text'] for k,p in events if k == 'assistant.final')
    assert final == 'Standalone.' if standalone else final == 'Preliminary.'
    assert final.startswith('Preliminary.') if mode == 'capitalization' else 'Preliminary.' not in final
    if standalone:assert 'complète et autonome' in json.dumps(requests[2], ensure_ascii=False)
    assert not any(k == 'user.message' for k,_ in events)
    if standalone:assert any(k == 'internal.context' and p.get('origin') == 'application' for k,p in events)


def test_partial_answer_removes_unverified_claims_but_preserves_verified_business_answer_for_deposit_only():
    text = 'Le total est de 999 euros. Aucun doublon.'
    missing = {'pending': [{'kind': 'empirical', 'message': 'Mesurer les montants.'}]}
    assert '999' not in partial_answer(text, missing)
    assert 'Aucun doublon' not in partial_answer(text, missing)
    for kind in ('relation_proposal','annotation_proposal','annotation_review'):
        deposit = {'pending': [{'kind': kind, 'message': 'Déposer la connaissance.'}]}
        answer = partial_answer(text, deposit)
        assert answer.startswith(text) and partial_answer(answer, deposit) == answer
    grain={'pending':[{'kind':'grain_completion','message':'Compléter la relation réutilisable.'}],
        'blocking_business':False}
    assert partial_answer(text,grain).startswith(text)
    assert not partial_answer(text,{**grain,'blocking_business':True}).startswith(text)


@pytest.mark.parametrize('value', [None, {}, {'decision': 'grant'}, {'decision': 'continue', 'instruction': 1}])
def test_invalid_review_is_closed_without_new_authorization(value):
    with pytest.raises(ProviderAdmissionError) as caught:
        asyncio.run(review_candidate({'review_final': lambda _: value}, 'Candidate'))
    assert caught.value.code == 'methodology_review_invalid'


@pytest.mark.parametrize('mode', ['blocking', 'capitalization', 'grain_controls', 'new_evidence'])
def test_codex_driver_uses_empty_input_and_preserves_model_and_effort_during_review(tmp_path, monkeypatch, mode):
    from types import SimpleNamespace
    from harness.clients.security import business_approval_policy
    from harness.product import native_codex, native_hooks
    from harness.product.providers import native_identity_sha256
    calls, events, candidates = [], [], []
    account = {'type': 'chatgpt', 'email': 'fixture@example.invalid'}
    driver = None
    class LocalRPC:
        def __init__(self, *args, **kwargs): pass
        async def start(self): pass
        async def notify(self, *args): pass
        async def close(self): pass
        async def call(self, method, params):
            calls.append((method, deepcopy(params)))
            if method == 'initialize': return {}
            if method == 'account/read': return {'account': account}
            if method == 'thread/start':
                return {'thread': {'id': 'native-thread'}, 'model': 'gpt-6.1-sol',
                    'reasoningEffort': 'medium', 'approvalPolicy': business_approval_policy(),
                    'approvalsReviewer': 'user', 'sandbox': {'type': 'readOnly', 'networkAccess': False}}
            if method == 'turn/start':
                number = sum(name == method for name,_ in calls)
                driver.final_text = ('Preliminary.', 'Verified.', 'Standalone.')[number-1]
                driver.final_message_id = 'answer-' + str(number)
                driver.finished.set_result(None)
                return {'turn': {'id': 'turn-' + str(number)}}
            raise AssertionError(method)
    async def admitted(*args, **kwargs): return {'admitted': True}
    async def mcp(self): self.admitted_schemas = {}
    async def review(text):
        candidates.append(text)
        return continuation_verdict(mode, len(candidates), 'Verify missing checks.')
    monkeypatch.setattr(native_codex, 'NativeRPC', LocalRPC)
    monkeypatch.setattr(native_hooks, 'admit_codex_hooks', admitted)
    monkeypatch.setattr(native_codex.CodexDriver, '_admit_mcp', mcp)
    profile = SimpleNamespace(provider='codex', version='codex-cli 0.167.0', model='gpt-6.1-sol',
        model_descriptor={'context_tokens': 272000}, executable='/fixture/no-process',
        catalog=tmp_path/'catalog.json', model_options={'reasoning_effort': 'medium'})
    identity = SimpleNamespace(native_workspace_id='fixture', native_identity_sha256=native_identity_sha256(account))
    driver = native_codex.CodexDriver(profile, identity, tmp_path, 'http://127.0.0.1:1/mcp', 'fixture-token')
    async def scenario():
        async def emit(kind, payload): events.append((kind, deepcopy(payload)))
        try: return await driver.send({'review_final': review}, 'Original question', emit)
        finally: await driver.close()
    answer=asyncio.run(scenario())['text']
    standalone = mode != 'capitalization'
    assert answer == 'Standalone.' if standalone else answer == 'Preliminary.'
    assert answer.startswith('Preliminary.') if mode == 'capitalization' else 'Preliminary.' not in answer
    starts = [p for name,p in calls if name == 'turn/start']
    assert [len(p['input']) for p in starts] == ([1, 0, 0] if standalone else [1])
    assert all(p['model'] == 'gpt-6.1-sol' and p['effort'] == 'medium' for p in starts)
    if standalone:assert starts[1]['additionalContext']['harness_methodology_review']['kind'] == 'application'
    assert candidates == (['Preliminary.', 'Verified.', 'Standalone.'] if standalone else ['Preliminary.'])
    if standalone:assert 'complète et autonome' in starts[2]['additionalContext']['harness_methodology_review']['value']
    assert [p['text'] for kind,p in events if kind == 'assistant.final'] == [answer]


def test_api_waits_for_children_and_synthesizes_before_review(connection, mcp):
    import json
    manager=configured(connection);events=[];requests=[];joined=[];reviewed=[]
    async def join():
        joined.append(True)
        return [{'text':'UNTRUSTED_CHILD_OBSERVATION','status':'completed'}]
    async def review(text):
        assert joined
        reviewed.append(text)
        return {'decision':'complete','pending':[],'pending_count':0,'instruction':''}
    async def prepare():
        assert joined
        return {'decision':'complete','pending':[],'pending_count':0,'instruction':''}
    b=binding(manager,review_final=review,await_children=join,prepare_answer=prepare)
    def transport(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200,json=response('openai_responses',
            text='Preliminary.' if len(requests)==1 else 'Synthesis.',response_id=str(len(requests))))
    async def scenario():
        async def emit(kind,payload):events.append((kind,deepcopy(payload)))
        engine=APIEngine(manager.profile_for_binding(b),'http://localhost/mcp','token',None,
            http_transport=httpx.MockTransport(transport))
        try:return await engine.send(b,'Original question',emit)
        finally:await engine.close()
    assert asyncio.run(scenario())['ok']
    assert len(joined)==1 and reviewed==['Synthesis.']
    assert 'UNTRUSTED_CHILD_OBSERVATION' not in json.dumps(requests[0])
    assert 'UNTRUSTED_CHILD_OBSERVATION' in json.dumps(requests[1])
    assert [p['text'] for kind,p in events if kind=='assistant.final']==['Synthesis.']
    assert not any(kind=='user.message' for kind,_ in events)


@pytest.mark.parametrize('driver', ['openai_responses', 'anthropic_messages', 'litellm'])
def test_api_resumes_the_required_standalone_answer_without_restoring_the_discarded_draft(connection, mcp, driver):
    import json
    manager = configured(replace(connection, driver=driver, protocol=None))
    requests, events, reviewed, saved = [], [], [], []
    interrupted = False
    class StoppedAfterCheckpoint(Exception):pass
    async def save(state):
        nonlocal interrupted
        saved.append(deepcopy(state))
        standalone = (state.get('business_answer_draft') or {}).get('composing')
        if state['stage'] == 'results' and standalone  and not interrupted:
            interrupted = True
            raise StoppedAfterCheckpoint()
    async def review(text):
        reviewed.append(text)
        return continuation_verdict('grain_controls', len(reviewed), 'Contrôler les grains.')
    b = binding(manager, provider=driver, review_final=review, checkpoint_save=save)
    def transport(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=response(driver,
            text=('Ancienne analyse.', 'Grains corrigés.', 'Réponse autonome actuelle.')[len(requests)-1],
            response_id=str(len(requests))))
    async def scenario():
        async def emit(kind, payload):events.append((kind, deepcopy(payload)))
        async def send(current):
            engine = APIEngine(manager.profile_for_binding(current), 'http://localhost/mcp', 'token', None,
                http_transport=httpx.MockTransport(transport))
            try:return await engine.send(current, 'Original question', emit)
            finally:await engine.close()
        with pytest.raises(StoppedAfterCheckpoint):await send(b)
        checkpoint = deepcopy(saved[-1])
        assert checkpoint['resume_safe'] and 'text' not in checkpoint['business_answer_draft']
        assert checkpoint['business_answer_draft']['composing'] is True
        assert not any(kind == 'assistant.final' for kind, _ in events)
        return await send({**b, 'checkpoint_load': lambda: checkpoint})
    assert asyncio.run(scenario())['ok']
    assert reviewed == ['Ancienne analyse.', 'Grains corrigés.', 'Réponse autonome actuelle.']
    assert len(requests) == 3 and 'complète et autonome' in json.dumps(requests[-1], ensure_ascii=False)
    assert [value['text'] for kind, value in events if kind == 'assistant.final'] == ['Réponse autonome actuelle.']
    assert saved[-1]['business_answer_draft'] is None


@pytest.mark.parametrize('mode', ['blocking', 'capitalization', 'grain_controls', 'new_evidence'])
def test_claude_stream_preserves_a_checked_answer_during_capitalization_only(tmp_path,monkeypatch,mode):
    import json
    from types import SimpleNamespace
    from harness.product import native_claude
    frames=[{'type':'system','subtype':'init','model':'claude-sonnet-4-6','effort':'medium',
        'tools':[],'session_id':'fixture-native'}]
    standalone = mode != 'capitalization'
    texts = ['Analyse complète vérifiée.', 'Une règle proposée.'] + (['Réponse autonome.'] if standalone else [])
    for number,text in enumerate(texts,1):
        frames.extend([{'type':'assistant','message':{'id':f'answer-{number}',
            'content':[{'type':'text','text':text}]}},
            {'type':'result','subtype':'success','result':text}])
    writes,events,reviewed=[],[],[]
    class Process:
        returncode=0
        def __init__(self):
            self.stdout=asyncio.StreamReader();self.stderr=asyncio.StreamReader()
            self.stdout.feed_data(('\n'.join(json.dumps(frame) for frame in frames)+'\n').encode())
            self.stdout.feed_eof();self.stderr.feed_eof()
        async def wait(self):return 0
    async def create(*args,**kwargs):return Process()
    async def terminate(process):await process.wait()
    async def account(self,env):pass
    async def write(self,frame):writes.append(deepcopy(frame))
    async def review(text):
        reviewed.append(text)
        return continuation_verdict(mode, len(reviewed), 'Comparer le KM.')
    monkeypatch.setattr(native_claude.asyncio,'create_subprocess_exec',create)
    monkeypatch.setattr(native_claude,'terminate_owned_process',terminate)
    monkeypatch.setattr(native_claude.ClaudeDriver,'_native_account',account)
    monkeypatch.setattr(native_claude.ClaudeDriver,'_write',write)
    monkeypatch.setattr(native_claude.ClaudeDriver,'_admit_mcp',lambda *args:None)
    profile=SimpleNamespace(provider='claude',executable='/fixture/not-executed',model='claude-sonnet-4-6',
        model_options={'effort':'medium'},model_descriptor={'context_tokens':200000})
    (tmp_path/'workspace').mkdir();(tmp_path/'workspace/.mcp.json').write_text('{"mcpServers":{"harness":{}}}')
    driver=native_claude.ClaudeDriver(profile,None,tmp_path,'http://127.0.0.1:1/mcp','unit-only')
    async def scenario():
        async def emit(kind,payload):events.append((kind,deepcopy(payload)))
        try:return await driver.send({'review_final':review},'Demande initiale',emit)
        finally:await driver.close()
    final=asyncio.run(scenario())['text']
    assert final == 'Réponse autonome.' if standalone else final == 'Analyse complète vérifiée.'
    assert final.startswith('Analyse complète vérifiée.') if mode == 'capitalization' else 'Analyse complète vérifiée.' not in final
    assert [value['text'] for kind,value in events if kind=='assistant.final']==[final]
    assert not any(kind=='user.message' for kind,_ in events)
    assert len([frame for frame in writes if frame['type']=='user']) == (3 if standalone else 1)
    if standalone:assert 'complète et autonome' in writes[-1]['message']['content']
