"""Admission failures remain diagnosable without copying private input to the UI."""
from copy import deepcopy
import json

from harness.core import Capability, Registry, Runtime
from harness.product.config import Workspace
from harness.product.presentation_history import PresentationHistory
from harness.product.projection import (
    RuntimeProjection, reader_presentation_payload, tool_failure_presentation_payload,
)
from harness.product.store import ProductStore


def test_rejected_call_has_safe_diagnostic_without_execution_or_receipt(tmp_path):
    product=ProductStore(tmp_path/'product')
    session=product.create_session('alice',Workspace('main'),'codex','fixture','Test')
    invoked=[]
    registry=Registry()
    registry.register(Capability('catalog.describe','Fixture',lambda a,c:invoked.append(a),
        input_schema={'type':'object','properties':{'scope':{'type':'string'}},'required':['scope']}))
    runtime=Runtime(registry,tmp_path/'runtime.sqlite3')
    runtime.subscribe('*',RuntimeProjection(product,runtime,{
        'session_id':session['id'],'task_id':'task-one','workspace_id':'main','user_id':'alice'}))
    try:
        result=runtime.call('catalog.describe',{'scope':['PRIVATE-VALIDATION-INPUT']})
        assert result.ok is False and result.error.code=='invalid_arguments'
        assert not invoked
        failure=next(e['payload'] for e in product.events(session['id']) if e['type']=='tool.failed')
        assert failure['error_code']==failure['code']=='invalid_arguments'
        assert failure['details']['result']['ok'] is False
        assert failure['details']['result']['error']=={
            'code':'invalid_arguments',
            'message':'Les paramètres transmis à cet outil ne correspondent pas à son contrat.'}
        assert 'PRIVATE-' not in json.dumps(failure) and 'arguments' not in failure['details']
        assert not any(e['topic']=='subscriber.failed' for e in runtime.store.events(result.run_id))
    finally:
        runtime.store.close();product.close()


def test_old_rejected_calls_gain_same_stream_and_history_diagnostic_without_journal_rewrite(tmp_path):
    product=ProductStore(tmp_path/'product')
    session=product.create_session('alice',Workspace('main'),'codex','fixture','Test')
    try:
        product.event(session['id'],'tool.failed',{'activity_id':'old-rejected-call',
            'name':'harness_capabilities','status':'failed','error':True,'code':'invalid_arguments'},'task-one')
        before=product.events(session['id'])
        history=PresentationHistory(product)
        streamed=next(e['payload'] for e in history.stream_events(session['id'],actor_id='alice')
                      if e['type']=='tool.failed')
        activity=next(item for item in history.page(session['id'],'alice')['items'] if item['kind']=='activity')
        assert streamed['error_code']==activity['error_code']=='invalid_arguments'
        assert streamed['details']==activity['details']
        assert 'contrat' in activity['details']['result']['error']['message']
        assert product.events(session['id'])==before
    finally:
        product.close()


def test_existing_detailed_failure_and_success_are_preserved_without_mutation():
    detailed={'status':'failed','details':{'result':{'ok':False,
        'error':{'code':'source_unavailable','message':'Diagnostic déjà autorisé.'}}}}
    before=deepcopy(detailed)
    projected=tool_failure_presentation_payload(detailed)
    assert projected['error_code']=='source_unavailable'
    assert projected['details']==detailed['details'] and detailed==before
    success={'status':'completed','details':{'result':{'ok':True}}}
    assert tool_failure_presentation_payload(success) is success


def test_unknown_failure_code_never_becomes_an_arbitrary_diagnostic_message():
    payload={'status':'failed','error':True,'code':'PRIVATE-BODY://arbitrary'}
    projected=tool_failure_presentation_payload(payload)
    assert projected['error_code']=='operation_failed'
    assert 'PRIVATE-' not in json.dumps(projected['details'])


def test_reader_privacy_still_precedes_failure_diagnostics():
    payload={'name':'harness_read_result','status':'failed','error':True,
        'details':{'arguments':{'ref':'PRIVATE-REF'},'result':{'ok':False,
            'data':{'content':'PRIVATE-CONTENT'},'error':{'code':'permission_denied',
                'message':'PRIVATE-MESSAGE','details':{'body':'PRIVATE-DETAIL'}}}}}
    projected=tool_failure_presentation_payload(reader_presentation_payload(payload))
    assert projected['error_code']=='permission_denied'
    assert 'PRIVATE-' not in json.dumps(projected)
