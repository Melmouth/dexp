"""Delegation results enter the same bounded investigation before composition."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace

import httpx
import pytest

from harness.product.api_engine import APIEngine
from harness.product.delegation_continuation import after_delegation
from harness.product.methodology_continuation import BusinessAnswerDraft
from harness.product.native_policy import ProviderAdmissionError
from test_api_engine import connection, mcp, configured, binding, response
from test_native_context_compaction import _codex_continuation_fixture


@pytest.mark.parametrize('decision', ['complete', 'continue', 'partial'])
def test_preparation_records_control_state_without_claiming_child_prose_is_evidence(decision):
    async def prepare():
        return {'decision': decision, 'instruction': 'CONTROLE_SERVEUR', 'pending_count': int(decision!='complete')}
    draft=BusinessAnswerDraft()
    context={'prepare_answer':prepare}
    value=asyncio.run(after_delegation(context,draft))
    assert value['decision']==decision
    assert draft.needs_composition is (decision=='continue')
    assert not draft.composing and draft.fingerprint is None
    assert context['answer_publication_ready'] is (decision=='complete')
    if decision=='continue':assert 'ne rédige ni synthèse complète' in value['instruction']
    else:assert 'une seule réponse' in value['instruction']


@pytest.mark.parametrize('value', [True, {'decision':'unknown'}, {'decision':'complete','instruction':[]}])
def test_invalid_preparation_is_not_promoted_to_completion(value):
    with pytest.raises(ProviderAdmissionError) as caught:
        asyncio.run(after_delegation({'prepare_answer':lambda:value},BusinessAnswerDraft()))
    assert caught.value.code == 'methodology_review_invalid'


def controls(pending):
    calls=[]
    async def children():
        calls.append('children')
        return [{'text':'UNTRUSTED_CHILD_DATA','status':'completed'}]
    async def prepare():
        calls.append('prepare')
        return {'decision':'continue' if pending else 'complete','pending':[],
            'pending_count':int(pending),'instruction':'CONTROLE_SERVEUR'}
    async def review(text):
        calls.append('review:'+text)
        return {'decision':'complete','pending':[],'pending_count':0,'instruction':'',
            'business_evidence_fingerprint':'a'*64}
    return {'await_children':children,'prepare_answer':prepare,'review_final':review},calls


@pytest.mark.parametrize('provider',['openai_responses','anthropic_messages','litellm'])
@pytest.mark.parametrize('pending',[False,True])
def test_api_children_require_only_control_then_one_composition(connection,mcp,provider,pending):
    manager=configured(replace(connection,driver=provider,protocol=None))
    context,calls=controls(pending)
    b=binding(manager,provider=provider,**context)
    texts=iter(['Avant retours.','Contrôles terminés.','Réponse complète.'] if pending else
               ['Avant retours.','Réponse complète.'])
    requests=[];events=[]
    def transport(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200,json=response(provider,text=next(texts),response_id=str(len(requests))))
    async def scenario():
        async def emit(kind,payload):events.append((kind,deepcopy(payload)))
        engine=APIEngine(manager.profile_for_binding(b),'http://localhost/mcp','token',None,
            http_transport=httpx.MockTransport(transport))
        try:return await engine.send(b,'Question initiale',emit)
        finally:await engine.close()
    assert asyncio.run(scenario())['ok']
    assert len(requests)==(3 if pending else 2)
    assert calls[:2]==['children','prepare']
    assert calls[-1]=='review:Réponse complète.'
    assert [payload['text'] for kind,payload in events if kind=='assistant.final']==['Réponse complète.']
    second=json.dumps(requests[1],ensure_ascii=False)
    assert 'UNTRUSTED_CHILD_DATA' in second
    if pending:assert 'ne rédige ni synthèse complète' in second
    assert not any(kind=='user.message' for kind,_ in events)


@pytest.mark.parametrize('pending',[False,True])
def test_codex_prepares_after_join_before_composition(tmp_path,monkeypatch,pending):
    driver,requests,events,emit=_codex_continuation_fixture(tmp_path,monkeypatch,
        ['Avant retours.','Contrôles terminés.','Réponse complète.'] if pending else
        ['Avant retours.','Réponse complète.'])
    context,calls=controls(pending)
    async def scenario():
        try:return await driver.send(context,'Question initiale',emit)
        finally:await driver.close()
    assert asyncio.run(scenario())['text']=='Réponse complète.'
    starts=[value for name,value in requests if name=='turn/start']
    assert len(starts)==(3 if pending else 2)
    assert calls[:2]==['children','prepare']
    assert starts[1]['input']==[]
    instruction=starts[1]['additionalContext']['harness_delegation_instruction']['value']
    if pending:assert 'ne rédige ni synthèse complète' in instruction
    else:assert 'une seule réponse complète' in instruction
    assert [payload['text'] for kind,payload in events if kind=='assistant.final']==['Réponse complète.']


@pytest.mark.parametrize('pending',[False,True])
def test_claude_prepares_after_join_before_composition(tmp_path,monkeypatch,pending):
    from harness.product import native_claude
    texts=['Avant retours.','Contrôles terminés.','Réponse complète.'] if pending else ['Avant retours.','Réponse complète.']
    frames=[{'type':'system','subtype':'init','session_id':'fixture','tools':[]}]
    for i,text in enumerate(texts):
        frames.extend([{'type':'assistant','message':{'id':str(i),'content':[{'type':'text','text':text}]}},
            {'type':'result','subtype':'success','result':text}])
    class Process:
        returncode=0
        def __init__(self):
            self.stdout=asyncio.StreamReader();self.stderr=asyncio.StreamReader()
            self.stdout.feed_data(('\n'.join(json.dumps(frame) for frame in frames)+'\n').encode())
            self.stdout.feed_eof();self.stderr.feed_eof()
        async def wait(self):return 0
    writes=[];events=[]
    async def create(*args,**kwargs):return Process()
    async def terminate(process):await process.wait()
    async def account(self,env):pass
    async def write(self,frame):writes.append(deepcopy(frame))
    monkeypatch.setattr(native_claude.asyncio,'create_subprocess_exec',create)
    monkeypatch.setattr(native_claude,'terminate_owned_process',terminate)
    monkeypatch.setattr(native_claude.ClaudeDriver,'_native_account',account)
    monkeypatch.setattr(native_claude.ClaudeDriver,'_write',write)
    monkeypatch.setattr(native_claude.ClaudeDriver,'_admit_mcp',lambda *args:None)
    profile=SimpleNamespace(provider='claude',executable='/fixture/not-executed',model='claude-sonnet-4-6',
        model_options={'effort':'medium'},model_descriptor={'context_tokens':200000})
    (tmp_path/'workspace').mkdir();(tmp_path/'workspace/.mcp.json').write_text('{"mcpServers":{"harness":{}}}')
    driver=native_claude.ClaudeDriver(profile,None,tmp_path,'http://127.0.0.1:1/mcp','fixture')
    context,calls=controls(pending)
    async def scenario():
        async def emit(kind,payload):events.append((kind,deepcopy(payload)))
        try:return await driver.send(context,'Question initiale',emit)
        finally:await driver.close()
    assert asyncio.run(scenario())['text']=='Réponse complète.'
    messages=[item for item in writes if item['type']=='user']
    assert len(messages)==(3 if pending else 2)
    assert calls[:2]==['children','prepare']
    if pending:assert 'ne rédige ni synthèse complète' in messages[1]['message']['content']
    assert [payload['text'] for kind,payload in events if kind=='assistant.final']==['Réponse complète.']
