"""Historical review starts a private model task; only its later MCP can propose."""
import json
from types import SimpleNamespace

import pytest

from harness.knowledge import KnowledgeContext,KnowledgeError,KnowledgeService
from harness.persistence.security import state_scope
from harness.product.industrial_permissions import PERMISSIONS
from harness.product.store import ProductError
from harness.product.verification import ProductVerifications

from test_knowledge_authority import system  # noqa: F401


def historical(system):
    authority,store,data,binding=system
    with state_scope(service=True),store.db() as db:
        db.execute('INSERT INTO authz_profiles VALUES(?,?,?,?,1)',('review-fixture','Reviewer',json.dumps(sorted(PERMISSIONS)),0))
        db.execute("UPDATE authz_assignments SET profile_ids='[\"review-fixture\"]' WHERE user_id='alice'")
    with data._connect() as db:
        db.execute('INSERT INTO annotations VALUES(?,?,?,?,?,?,?)',
            ('old-note','data://business/main/orders','warning','Historical contract to check.','proposed','original source','2026-01-01'))
    operator=KnowledgeContext('company','space','operator',{'business'},{'knowledge.migrate'},caller='operator')
    report=KnowledgeService(data._connect).import_legacy(idempotency_key='history',context=operator)
    item=authority.service('space').get(report['items'][0]['id'],context=authority.context('alice','space'))
    return authority,store,data,binding,item


def test_historical_reassessment_keeps_original_and_links_only_later_model_proposal(system):
    authority,store,_,_,item=historical(system)
    assert item['status']=='historical' and item['requester_id'].startswith('legacy-unassigned:')
    assert item['capabilities']['can_verify']
    admitted=lambda user,ws,item:{'provider':'codex','account_id':'personal','selection':None,
        'admission_fingerprint':None,'dispatch_context':None}
    service=ProductVerifications(authority.config,store,authority,admitted)
    body={'version_id':item['version_id'],'expected_revision':item['state_revision'],'idempotency_key':'reassess'}
    first=service.create('space',item['id'],SimpleNamespace(user_id='alice'),body)
    second=service.create('space',item['id'],SimpleNamespace(user_id='alice'),dict(body,idempotency_key='other-key'))
    assert first['session_id']==second['session_id'] and second['replayed']
    assert 'historique non validé' in first['task']['text']
    ctx=authority.context('alice','space')
    original=authority.service('space').get(item['id'],context=ctx)
    assert original['version_id']==item['version_id'] and original['status']=='historical'
    assert original['requester_id']==item['requester_id']
    assert authority.decorate(original,ctx)['capabilities']['can_verify'] is False
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1
    binding=store.binding(first['session']['binding_id'])|{'task_id':first['task']['id']}
    model=authority.context('alice','space',first['session_id'],first['task']['id'],'model')
    assert model.verification_origin==(item['id'],item['version_id'])
    handled,new=authority.intercept(binding,'data.annotate',{'resource':'data://business/main/orders',
        'kind':'warning','text':'A scoped finding from reassessment.','provenance':{
            'evidence':'fixture metadata','_harness_verification_origin':{'id':'forged','version_id':'foreign'}}},'new-candidate')
    assert handled and new['id']!=item['id'] and new['requester_id']=='alice'
    assert new['status']=='proposed' and new['acceptance_status']=='proposed' and new['certification_status']=='none'
    assert not new['capabilities']['can_exploit']
    assert new['provenance']['_harness_verification_origin']=={
        'id':item['id'],'version_id':item['version_id'],'revision':item['revision'],'sources':['business']}
    assert authority.service('space').get(item['id'],context=ctx)==original
    assert service.create('space',item['id'],SimpleNamespace(user_id='alice'),body)['replayed']


def test_historical_reassessment_rejects_nonreviewer_stale_or_revoked_actor(system):
    authority,store,_,binding,item=historical(system)
    service=ProductVerifications(authority.config,store,authority,lambda *_: pytest.fail('must not admit a provider'))
    body={'version_id':item['version_id'],'expected_revision':item['state_revision'],'idempotency_key':'denied'}
    for actor,command in [('bob',body),('alice',dict(body,expected_revision=item['state_revision']+1))]:
        with pytest.raises(ProductError) as denied:
            service.create('space',item['id'],SimpleNamespace(user_id=actor),command)
        assert denied.value.code=='knowledge_verification_denied'
    ctx=authority.context('alice','space')
    model=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    new=authority.service('space').propose(kind='annotation',content='Independent model proposal.',
        scope={'resource':'data://business/main/orders'},category='warning',
        provenance={'evidence':'fixture','_harness_verification_origin':{'id':item['id'],'version_id':item['version_id']}},
        idempotency_key='not-a-verification',context=model)
    assert '_harness_verification_origin' not in new['provenance']
    with pytest.raises(KnowledgeError):
        authority.service('space').decide(item['id'],decision='accept',version_id=item['version_id'],
            expected_revision=item['state_revision'],idempotency_key='no-original-accept',context=ctx)
