"""Independent negative checks for exact-target outcomes and bounded recovery."""
from copy import deepcopy
import json

import pytest

from harness.product.context_recovery import claim_recovery, continuation
from harness.product.verification_contract import VerificationContract
from harness.relations.models import definition_revision, validate_definition
from test_reassessment_revisions import relation


def target(cardinality='unknown'):
    definition=validate_definition(relation()|{'cardinality':cardinality,
        'source_grain':['id'],'target_grain':['id']})
    return VerificationContract(json.dumps({'id':'object','version_id':'version','revision':'revision',
        'kind':'relation','content':definition}))


def observation(contract,cardinality=None,status='valid'):
    definition=deepcopy(contract.snapshot['content'])
    if cardinality is not None:definition['cardinality']=cardinality
    return {'name':'legacy.validate_join','result':{'ok':True,'evidence_ids':['canonical-evidence'],
        'data':{'definition':definition,'relation_revision':definition_revision(definition),
            'status':status,'source_state':{'read_snapshot':'observed'},'observed_cardinality':'N:1',
            'measurements':{
                'source_matches':{'rows':2,'unmatched_rows':0,'single_match_rows':2,'multi_match_rows':0,
                    'joined_rows':2,'max_matches':1},
                'target_matches':{'rows':1,'unmatched_rows':0,'single_match_rows':0,'multi_match_rows':1,
                    'joined_rows':2,'max_matches':2}}}}}


def test_added_cardinality_hypothesis_cannot_contradict_the_original_unknown_rule():
    contract=target()
    record=observation(contract,'1:1','invalid')
    record['result']['data']['violations']=[{'code':'cardinality_exceeded','side':'target','count':1}]
    assert contract.assess([record])['status']=='partial'
    assert contract.assess([observation(contract)])['status']=='performed'


@pytest.mark.parametrize('changed',['role','grain','revision','missing_snapshot','impossible_counts','failed','incomplete'])
def test_changed_or_incomplete_measurement_never_verifies_the_target(changed):
    contract=target();record=observation(contract);report=record['result']['data']
    if changed=='role':report['definition']['source_role']='different'
    elif changed=='grain':report['definition']['target_grain']=['not_id']
    elif changed=='revision':report['relation_revision']='different'
    elif changed=='missing_snapshot':report['source_state']={}
    elif changed=='impossible_counts':report['measurements']['source_matches']['joined_rows']=300
    elif changed=='failed':record['result']['ok']=False
    elif changed=='incomplete':report['status']='incomplete'
    assert contract.assess([record])['status'] in {'blocked','partial'}


@pytest.mark.parametrize('flag',['cached','replayed'])
def test_old_receipt_without_full_applicability_cannot_verify_current_scope(flag):
    contract=target();record=observation(contract)
    record['result'][flag]=True
    record['result']['methodology']={'review':{'applicability':{'source':True,'population':True,'period':True,
        'state':True,'freshness':False}}}
    assert contract.assess([record])['status']=='blocked'


def recovery():
    return {'refusal_id':'a'*32,'handler_executed':False,'call_allocated':False,
        'observation_revision':0,'current_observation_revision':1,'result_limit':4096,
        'tool_name':'fixture_write','arguments':{'value':{'business':'content'}},
        'run_id':'b'*32,'idempotency_key':'exact-original-action'}


@pytest.mark.parametrize('change',[{'handler_executed':True},{'handler_executed':None},
    {'call_allocated':True},{'call_allocated':0},{'observation_revision':True},
    {'current_observation_revision':0},{'result_limit':4095},{'result_limit':True},
    {'refusal_id':'not-a-refusal'},{'tool_name':'forged.tool'}, {'arguments':[]}])
def test_recovery_consumer_rejects_missing_execution_or_capacity_proof_without_accessing_storage(change):
    # None is deliberate: invalid evidence must not reach a transaction.
    assert claim_recovery(None,{},recovery()|change) is False


def test_recovery_instruction_preserves_exact_arguments_and_idempotency_without_mutation():
    candidate=recovery();original=deepcopy(candidate)
    verdict={'decision':'partial','pending':[],'pending_count':0}
    result=continuation(verdict,candidate)
    action=result['pending'][0]['actions'][0]
    assert action['arguments']=={'value':{'business':'content'},
        'runtime_context':{'run_id':'b'*32,'idempotency_key':'exact-original-action'}}
    assert candidate==original and verdict['decision']=='partial'
