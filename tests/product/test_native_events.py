import json
from copy import deepcopy

from harness.product.native_events import decode_mcp_result, project_mcp_result, result_failed


def test_native_transport_success_preserves_business_failure():
    receipt={'ok':False,'error':{'code':'execution_failed'},'run_id':'a'*32,'call_id':'b'*32,'evidence_ids':['c'*32]}
    result={'structuredContent':receipt,'content':[]}
    assert result_failed(result)
    events=project_mcp_result('harness','execute_sql',result)
    assert events[0]==('internal_identifiers',{'values':['a'*32,'b'*32,'c'*32]})
    assert next(payload for typ,payload in events if typ=='tool.completed')['status']=='failed'


def test_content_json_receipt_failure_is_detected():
    result={'content':[{'type':'text','text':json.dumps({'ok':False,'error':{'code':'denied'}})}]}
    assert result_failed(result)
    assert decode_mcp_result(result)['error']['code']=='denied'


def test_source_business_ok_column_is_not_recursively_interpreted_as_runtime_failure():
    result={'structuredContent':{'ok':True,'data':{'ok':False,'rows':[{'ok':False}]}}}
    assert not result_failed(result)


def test_transport_mcp_error_is_preserved_without_a_runtime_receipt():
    assert result_failed({'isError':True})
    events=project_mcp_result('harness','x',None,error={'message':'connection lost'},canonical_runtime_events=True)
    assert events[0][1]['status']=='failed'


def test_annotation_is_recorded_only_from_actual_success_and_exact_fixed_category():
    arguments={'category':'warning','content':'Texte exact avec réserve.','scope':'table','db':'source-a','schema_name':'silver','table_name':'orders'}
    result={'structuredContent':{'ok':True,'data':{'id':1}}}
    events=project_mcp_result('harness','doc_add',result,arguments=arguments)
    annotation=next(data for typ,data in events if typ=='annotation.recorded')
    assert annotation['category']=='warning' and annotation['content']==arguments['content']
    assert not any(typ=='annotation.proposed' for typ,_ in events)
    assert not any(typ=='annotation.recorded' for typ,_ in project_mcp_result('harness','doc_add',{'structuredContent':{'ok':False}},arguments=arguments))
    assert not any(typ=='annotation.recorded' for typ,_ in project_mcp_result('harness','doc_add',result,arguments={**arguments,'category':'business_rule'}))


def test_canonical_broker_projection_does_not_duplicate_driver_receipts():
    result={'structuredContent':{'ok':True,'run_id':'a'*32,'data':{'id':1}}}
    assert project_mcp_result('harness','doc_add',result,arguments={'category':'rule'},canonical_runtime_events=True)==[]


def test_business_identifiers_are_not_blanket_redacted_as_internal_receipts():
    result={'structuredContent':{'ok':True,'data':{'supplier_id':'a'*32,'session_id':'b'*32}}}
    assert not any(typ=='internal_identifiers' for typ,_ in project_mcp_result('harness','execute_sql',result))


def test_direct_control_is_bounded_in_canonical_and_native_transport_without_mutating_result():
    result = {'content': [{'type': 'text', 'text': json.dumps({'tools': [
        {'name': 'tool', 'inputSchema': {'description': 'PRIVATE-CATALOGUE' * 100000}}]})}]}
    original = deepcopy(result)
    references = []
    for options in ({'canonical_runtime_events': True}, {'transport_metadata_only': True}):
        events = project_mcp_result('harness', 'harness_capabilities', result,
                                    native_call_id='catalogue-call', **options)
        kind, payload = events[0]
        assert kind == 'tool.completed' and payload['status'] == 'completed'
        assert payload['native_call_id'] == 'catalogue-call'
        assert 'result' not in payload and 'PRIVATE-' not in json.dumps(events)
        assert len(json.dumps(events).encode()) < 1000
        assert payload['result_reference']['bytes'] > 1_000_000
        references.append(payload['result_reference'])
    assert references[0] == references[1]
    assert result == original


def test_transport_errors_remain_failed_and_oversized_provider_identifiers_are_bounded():
    events = project_mcp_result('harness', 'PRIVATE-' * 200000, None,
        error={'message': 'PRIVATE-CONNECTION-CONTEXT' * 100000},
        native_call_id='PRIVATE-' * 200000, transport_metadata_only=True)
    _, payload = events[0]
    assert payload['error'] is True and payload['status'] == 'failed'
    assert payload['name'].startswith('sha256:') and payload['native_call_id'].startswith('sha256:')
    assert 'PRIVATE-' not in json.dumps(events) and len(json.dumps(events).encode()) < 1000
