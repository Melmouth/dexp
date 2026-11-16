"""Provider echoes cannot silently substitute a selected model or effort."""
import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from harness.product.native_policy import ProviderAdmissionError
from harness.product.native_selection import observe_selection


def observe(*,provider='codex',model=None,effort=None,options=None):
    events=[]
    async def emit(kind,payload):events.append((kind,payload))
    profile=SimpleNamespace(provider=provider,model='selected-model',model_options=options or {})
    result=asyncio.run(observe_selection({},profile,emit,source='native.fixture',model=model,effort=effort))
    return result,events


def test_missing_echo_remains_unconfirmed():
    result,events=observe(options={'reasoning_effort':'high'})
    assert result=={'status':'submitted_not_confirmed','model_options':{},'confirmed_fields':[]}
    assert events[0][0]=='model.selection'
    assert events[0][1]['requested']['model_options']=={'reasoning_effort':'high'}


def test_exact_echo_is_confirmed_without_inventing_other_fields():
    result,_=observe(model='selected-model',effort='high',options={'reasoning_effort':'high'})
    assert result['status']=='confirmed' and result['model_id']=='selected-model'
    assert result['model_options']=={'reasoning_effort':'high'}
    partial,_=observe(model='selected-model',options={'reasoning_effort':'high'})
    assert partial['status']=='submitted_not_confirmed'


@pytest.mark.parametrize('model,effort',[('different-model','high'),('selected-model','low')])
def test_substitution_is_rejected(model,effort):
    with pytest.raises(ProviderAdmissionError) as error:
        observe(model=model,effort=effort,options={'reasoning_effort':'high'})
    assert error.value.code=='model_selection_mismatch'


def test_claude_option_name_is_adapter_owned():
    result,_=observe(provider='claude',model='selected-model',effort='high',options={'effort':'high'})
    assert result['status']=='confirmed' and result['model_options']=={'effort':'high'}


@pytest.mark.parametrize('echo,expected_error',[
    ({'model':'substituted-model','reasoningEffort':'high'},'model_selection_mismatch'),
    ({'model':'selected-model','reasoningEffort':'low'},'model_selection_mismatch'),
    ({},None),
    ({'model':'selected-model','reasoningEffort':'high'},None)])
@pytest.mark.parametrize('resume',[False,True])
def test_codex_stdio_echo_checked_before_turn_start(tmp_path,monkeypatch,echo,expected_error,resume):
    from harness.clients.security import business_approval_policy
    from harness.product.native_codex import CodexDriver
    from harness.product.providers import native_identity_sha256
    import harness.product.native_hooks as hooks
    account={'type':'chatgpt','email':'fixture@example.invalid','planType':'team'}
    responses={'initialize':{},'account/read':{'account':account},
        'thread/start':{'thread':{'id':'native-thread'},'approvalPolicy':business_approval_policy(),
            'approvalsReviewer':'user','sandbox':{'type':'readOnly','networkAccess':False},**echo},
        'mcpServerStatus/list':{'data':[{'name':'harness','connectionStatus':'connected','tools':{
            'harness_capabilities':{'name':'harness_capabilities','inputSchema':{'type':'object','properties':{}}}}}]},
        'turn/start':{'turn':{'id':'native-turn'}}}
    responses['thread/resume']=responses['thread/start']
    log=tmp_path/'requests.jsonl';script=tmp_path/'fixture-native'
    script.write_text('#!'+sys.executable+'\nimport sys,json\nresponses='+repr(responses)+'\nlog='+repr(str(log))+'''\nfor line in sys.stdin:
 frame=json.loads(line)
 if 'id' not in frame:continue
 with open(log,'a') as out:out.write(json.dumps(frame)+'\\n')
 print(json.dumps({'id':frame['id'],'result':responses[frame['method']]}),flush=True)
 if frame['method']=='turn/start':
  print(json.dumps({'method':'item/completed','params':{'item':{'type':'agentMessage','id':'native-message','text':'Réponse métier.'}}}),flush=True)
  print(json.dumps({'method':'turn/completed','params':{'turn':{'id':'native-turn','status':'completed'}}}),flush=True)
''');script.chmod(0o700)
    home=tmp_path/'home';(home/'workspace').mkdir(parents=True)
    profile=SimpleNamespace(provider='codex',executable=script,catalog=tmp_path/'models.json',model='selected-model',
        model_options={'reasoning_effort':'high'},settings={'mcp_tool_names':['harness_capabilities']})
    native_account=SimpleNamespace(native_workspace_id='fixture-workspace',native_identity_sha256=native_identity_sha256(account))
    async def admitted(*args,**kwargs):return {}
    monkeypatch.setattr(hooks,'admit_codex_hooks',admitted)
    events=[]
    async def scenario():
        async def emit(kind,payload):events.append((kind,payload))
        driver=CodexDriver(profile,native_account,home,'http://127.0.0.1:1/unused','fixture-token')
        try:
            if expected_error:
                with pytest.raises(ProviderAdmissionError) as error:
                    await asyncio.wait_for(driver.send({'provider':'codex',**({'native_session_id':'native-thread'} if resume else {})},'Question',emit),3)
                assert error.value.code==expected_error
            else:
                result=await asyncio.wait_for(driver.send({'provider':'codex',**({'native_session_id':'native-thread'} if resume else {})},'Question',emit),3)
                assert result['text']=='Réponse métier.' and result['message_id']=='native-message'
        finally:
            await driver.close()
    asyncio.run(scenario())
    calls=[json.loads(line) for line in log.read_text().splitlines()]
    thread_call=next(c for c in calls if c['method']==('thread/resume' if resume else 'thread/start'))
    assert thread_call['params']['model']=='selected-model'
    assert thread_call['params']['config']=={'model_reasoning_effort':'high'}
    if resume:assert thread_call['params']['threadId']=='native-thread'
    if expected_error:
        assert not any(c['method']=='turn/start' for c in calls)
        assert events[0][1]['effective']['status']=='rejected'
    else:
        turn=next(c for c in calls if c['method']=='turn/start')
        assert turn['params']['model']=='selected-model' and turn['params']['effort']=='high'
        selected=next(p for kind,p in events if kind=='model.selection')
        assert selected['effective']['status']==('confirmed' if echo else 'submitted_not_confirmed')
        final=next(p for kind,p in events if kind=='assistant.final')
        assert final['message_id']=='native-message' and final['channel']=='final'
