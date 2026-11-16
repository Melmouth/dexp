"""A loupe keeps one logical object and never overrides a human decision."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from harness.knowledge import KnowledgeContext, KnowledgeError, KnowledgeService, knowledge_scope
from harness.persistence.security import state_scope
from harness.product.store import ProductError
from harness.product.verification import ProductVerifications

from test_historical_reassessment import historical
from test_knowledge_authority import system  # noqa: F401
from backend_test import env, signing  # noqa: F401


RESOURCE='data://business/main/orders'


def relation():
    return {'schema_version':1,'name':'Observed temporal rule','source':RESOURCE,'target':RESOURCE,
        'keys':[{'source':'id','target':'id'}], 'cardinality':'N:1',
        'provenance':{'ref':'local metadata','method':'declared'}}


def seed(system,kind='annotation'):
    authority,_,_,binding=system
    if kind=='relation':
        args={'kind':'relation','content':relation(),'scope':{},'provenance':{'evidence':'local metadata'}}
        return authority.intercept(binding,'knowledge.propose',args,'initial')[1]
    return authority.intercept(binding,'data.annotate',{'resource':RESOURCE,'kind':'warning',
        'text':'Initial warning.','provenance':{'evidence':'local metadata'}},'initial')[1]


def open_review(system,item):
    authority,store,_,_=system
    service=ProductVerifications(authority.config,store,authority,lambda *_:{'provider':'codex','account_id':'personal',
        'selection':None,'admission_fingerprint':None,'dispatch_context':None})
    job=service.create('space',item['id'],SimpleNamespace(user_id='alice'),{'version_id':item['version_id'],
        'expected_revision':item['state_revision'],'idempotency_key':'review'})
    binding=store.binding(job['session']['binding_id'])|{'task_id':job['task']['id']}
    return job,binding


def annotation(content='Evidence supports the scoped warning.'):
    return {'scope':'table','db':'business','schema_name':'main','table_name':'orders',
        'category':'warning','content':content,'source':'auto'}


def following(system,job):
    _,store,_,_=system
    # A finished initial exchange releases the normal capacity slot. Follow-up
    # submission remains the real store path and receives a fresh task identity.
    with store.db() as db:
        db.execute("UPDATE tasks SET status='completed' WHERE id=?",(job['task']['id'],))
    task,_=store.create_task(job['session'],'Continue the same reassessment.','followup',per_user=3,total=10)
    return store.binding(job['session']['binding_id'])|{'task_id':task['id']}


@pytest.mark.parametrize('kind',['annotation','relation'])
def test_normal_reassessment_revises_exact_object_and_chains_version(system,kind):
    authority,_,data,_=system
    item=seed(system,kind);job,binding=open_review(system,item)
    name,args=('legacy.doc_add',annotation()) if kind=='annotation' else ('legacy.km_add',{'definition':relation()})
    handled,revised=authority.intercept(binding,name,args,'deposit')
    assert handled and revised['id']==item['id'] and revised['version_id']!=item['version_id']
    assert revised['kind']==item['kind'] and revised['category']==item['category'] and revised['scope']==item['scope']
    assert revised['state_revision']==item['state_revision']+1
    assert revised['status']=='proposed' and revised['acceptance_status']=='proposed'
    assert revised['certification_status']=='none' and not revised['capabilities']['can_exploit']
    assert revised['session_id']==job['session_id']
    with knowledge_scope(authority.context('alice','space')),data._connect() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1
        assert db.execute('SELECT parent_version_id FROM knowledge_versions WHERE id=?',
                          (revised['version_id'],)).fetchone()[0]==item['version_id']


def test_legacy_relation_revision_arguments_cannot_retarget_or_break_safe_replay(system):
    authority,_,_,_=system
    item=seed(system,'relation');_,binding=open_review(system,item)
    args={'definition':relation(),'relation_id':item['id'],'expected_revision':item['revision']}
    first=authority.intercept(binding,'legacy.km_add',args,'first')[1]
    replay=authority.intercept(binding,'legacy.km_add',args,'second')[1]
    assert first['id']==replay['id']==item['id'] and first['version_id']==replay['version_id']
    assert replay['replayed']
    wrong=dict(args,relation_id='somewhere-else')
    with pytest.raises(KnowledgeError) as denied:
        authority.intercept(binding,'legacy.km_add',wrong,'retarget')
    assert denied.value.code=='knowledge_verification_scope_mismatch'


@pytest.mark.parametrize('change',['category','scope','kind'])
def test_mismatched_category_scope_or_kind_is_typed_and_writes_nothing(system,change):
    authority,_,data,_=system
    item=seed(system);_,binding=open_review(system,item)
    args=annotation();name='legacy.doc_add'
    if change=='category':args['category']='correction'
    elif change=='scope':args.update(scope='column',column_name='id')
    else:name,args='legacy.km_add',{'definition':relation()}
    with pytest.raises(KnowledgeError) as rejected:
        authority.intercept(binding,name,args,'invalid')
    assert rejected.value.code=='knowledge_verification_'+change+'_mismatch'
    assert authority.service('space').get(item['id'],context=authority.context('alice','space'))['version_id']==item['version_id']
    with knowledge_scope(authority.context('alice','space')),data._connect() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0]==1


@pytest.mark.parametrize('change',['role','endpoint'])
def test_relation_reassessment_cannot_change_roles_or_endpoints(system,change):
    authority,_,data,_=system
    item=seed(system,'relation');job,_=open_review(system,item)
    definition=relation()
    definition.update({'source_role':'another_role'} if change=='role' else {'target':'data://business/main/other'})
    ctx=authority.context('alice','space',job['session_id'],job['task']['id'],'model')
    # URI authorization only: this boundary must not query a customer source.
    domain=KnowledgeService(data._connect)
    with pytest.raises(KnowledgeError) as denied:
        domain.propose(kind='relation',content=definition,scope={},provenance={'evidence':'local metadata'},
            idempotency_key='wrong-identity',context=ctx)
    assert denied.value.code=='knowledge_verification_scope_mismatch'


@pytest.mark.parametrize('decision',['accept','refuse','archive','revise','certify'])
def test_human_change_during_analysis_fences_the_initial_state_and_version(system,decision):
    authority,store,_,original_binding=system
    item=seed(system);_,binding=open_review(system,item);service=authority.service('space')
    if decision=='archive':
        permissions=authority.admin.effective('alice','space')['permissions']|{'knowledge.archive'}
        with state_scope(service=True),store.db() as db:
            db.execute('INSERT INTO authz_profiles VALUES(?,?,?,?,1)',('archive-fixture','Archive',json.dumps(sorted(permissions)),0))
            db.execute("UPDATE authz_assignments SET profile_ids='[\"archive-fixture\"]' WHERE user_id='alice'")
    human=authority.context('alice','space')
    if decision=='revise':
        changed=service.revise(item['id'],content='An independently requested revision.',
            expected_revision=item['state_revision'],version_id=item['version_id'],idempotency_key='outside',
            context=authority.context('alice','space',original_binding['session_id'],original_binding['task_id'],'model'))
    else:
        changed=service.decide(item['id'],decision='accept' if decision=='certify' else decision,
            expected_revision=item['state_revision'],version_id=item['version_id'],idempotency_key='human',
            reason='The requester changed their decision.',context=human)
        if decision=='certify':
            changed=service.certify(changed['id'],expected_revision=changed['state_revision'],version_id=changed['version_id'],
                idempotency_key='certify',context=authority.context('steward','space'))
    changed=service.get(item['id'],context=human)
    with pytest.raises(KnowledgeError) as denied:
        authority.intercept(binding,'legacy.doc_add',annotation(),'late-deposit')
    assert denied.value.code=='knowledge_revision_conflict'
    assert service.get(item['id'],context=human)==changed


@pytest.mark.parametrize('legacy',[False,True])
def test_two_different_keys_concurrently_create_one_version_or_candidate(system,legacy):
    authority,_,data,_=system
    item=historical(system)[-1] if legacy else seed(system)
    _,binding=open_review(system,item)
    def submit(index):return authority.intercept(binding,'legacy.doc_add',annotation(),'concurrent-'+str(index))[1]
    with ThreadPoolExecutor(max_workers=2) as pool:a,b=list(pool.map(submit,range(2)))
    assert (a['id'],a['version_id'])==(b['id'],b['version_id'])
    assert sum(bool(x.get('replayed')) for x in (a,b))==1
    with knowledge_scope(authority.context('alice','space')),data._connect() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==(2 if legacy else 1)
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0]==2
    with pytest.raises(KnowledgeError) as changed:
        authority.intercept(binding,'legacy.doc_add',annotation('A different second deposit.'),'different-key')
    assert changed.value.code=='idempotency_conflict'


@pytest.mark.parametrize('legacy',[False,True])
@pytest.mark.parametrize('deposited',[False,True])
def test_followup_keeps_initial_target_and_never_opens_a_second_object(system,legacy,deposited):
    authority,_,data,_=system
    item=historical(system)[-1] if legacy else seed(system)
    job,binding=open_review(system,item)
    first=authority.intercept(binding,'legacy.doc_add',annotation(),'first')[1] if deposited else None
    followup=following(system,job)
    invalid=annotation();invalid['category']='correction'
    with pytest.raises(KnowledgeError) as mismatch:
        authority.intercept(followup,'legacy.doc_add',invalid,'followup-invalid')
    assert mismatch.value.code=='knowledge_verification_category_mismatch'
    result=authority.intercept(followup,'legacy.doc_add',annotation(),'followup-valid')[1]
    assert bool(result.get('replayed'))==deposited
    if first:assert (result['id'],result['version_id'])==(first['id'],first['version_id'])
    assert (result['id']!=item['id'])==legacy
    with knowledge_scope(authority.context('alice','space')),data._connect() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==(2 if legacy else 1)


def test_followup_and_receipt_replay_cannot_override_a_later_human_decision(system):
    authority,_,_,_=system
    item=seed(system);job,binding=open_review(system,item)
    revised=authority.intercept(binding,'legacy.doc_add',annotation(),'first')[1]
    followup=following(system,job)
    authority.service('space').decide(item['id'],decision='accept',expected_revision=revised['state_revision'],
        version_id=revised['version_id'],idempotency_key='accept-revised',context=authority.context('alice','space'))
    for current in (binding,followup):
        with pytest.raises(KnowledgeError) as denied:
            authority.intercept(current,'legacy.doc_add',annotation(),'same-payload')
        assert denied.value.code=='knowledge_revision_conflict'


@pytest.mark.parametrize('followup',[False,True])
def test_active_review_blocks_a_second_review_of_its_new_head(system,followup):
    authority,store,_,_=system
    item=seed(system);job,binding=open_review(system,item)
    revised=authority.intercept(binding,'legacy.doc_add',annotation(),'first')[1]
    if followup:following(system,job)
    human=authority.context('alice','space')
    current=authority.service('space').get(item['id'],context=human)
    decorated=authority.decorate(current,human)
    assert not decorated['capabilities']['can_verify']
    service=ProductVerifications(authority.config,store,authority,lambda *_:{'provider':'codex','account_id':'personal',
        'selection':None,'admission_fingerprint':None,'dispatch_context':None})
    with pytest.raises(ProductError) as denied:
        service.create('space',item['id'],SimpleNamespace(user_id='alice'),{'version_id':revised['version_id'],
            'expected_revision':revised['state_revision'],'idempotency_key':'another-review'})
    assert denied.value.code=='knowledge_verification_in_progress'
    with store.read_db() as db:
        assert db.execute('SELECT count(*) FROM knowledge_verifications').fetchone()[0]==1


def test_old_or_tampered_task_snapshot_cannot_be_used_as_current_authority(system):
    authority,store,_,_=system
    item=seed(system);job,binding=open_review(system,item)
    with store.db() as db:
        payload=json.loads(db.execute('SELECT content FROM product_task_context WHERE task_id=?',
            (job['task']['id'],)).fetchone()[0])
        del payload['verification']['state_revision']
        db.execute('UPDATE product_task_context SET content=? WHERE task_id=?',(json.dumps(payload),job['task']['id']))
    with pytest.raises(KnowledgeError) as old:
        authority.intercept(binding,'legacy.doc_add',annotation(),'old')
    assert old.value.code=='knowledge_verification_refresh_required'
    payload['verification']['state_revision']=item['state_revision']+1
    with store.db() as db:
        db.execute('UPDATE product_task_context SET content=? WHERE task_id=?',(json.dumps(payload),job['task']['id']))
    with pytest.raises(ProductError) as tampered:
        authority.context('alice','space',job['session_id'],job['task']['id'],'model')
    assert tampered.value.code=='knowledge_verification_context_invalid'


def test_historical_incomplete_relation_can_be_enriched_without_rewriting_original(system):
    authority,store,data,_=system
    historical(system)  # Give the requester the actual review permission.
    with data._connect() as db:
        db.execute('INSERT INTO relations VALUES(?,?,?,?,?,?,?,?)',('old-temporal-pair',RESOURCE,RESOURCE,'join',
            json.dumps({'columns':['id','id'],'cardinality':'N:1','is_scd2':True}),'retained source','2026-01-01','old-pair'))
    operator=KnowledgeContext('company','space','operator',{'business'},{'knowledge.migrate'},caller='operator')
    report=KnowledgeService(data._connect).import_legacy(idempotency_key='incomplete-relation',context=operator)
    service=authority.service('space');human=authority.context('alice','space')
    # PostgreSQL also maintains the retained join_catalog projection. Its
    # canonical import coalesces both rows rather than emitting two objects.
    candidates=[service.get(row['id'],context=human) for row in report['items']]
    originals=[row for row in candidates if row['kind']=='relation' and row['scope']=={'source':RESOURCE,'target':RESOURCE}]
    assert len(originals)==1
    original=originals[0];identifier=original['id']
    assert 'source_role' not in original['content'] and original['legacy_review_required']
    snapshot=deepcopy(original);_,binding=open_review(system,original)
    result=authority.intercept(binding,'legacy.km_add',{'definition':relation()},'complete-reassessment')[1]
    assert result['id']!=original['id'] and result['kind']=='relation' and result['category']==original['category']
    assert result['scope']==original['scope'] and result['content']['source_role']=='source'
    assert result['acceptance_status']=='proposed' and result['certification_status']=='none'
    assert service.get(identifier,context=human)==snapshot


@pytest.mark.parametrize('access',['admin','without-consult','excluded-audience'])
def test_historical_loupe_is_only_offered_when_model_can_read_the_exact_parent(system,access):
    authority,store,_,_,item=historical(system)
    service=authority.service('space');human=authority.context('alice','space')
    if access=='excluded-audience':
        item=service.change_policy(item['id'],policy={'consult':['someone-else'],'exploit':[]},
            expected_revision=item['state_revision'],version_id=item['version_id'],
            idempotency_key='exclude-reviewer-from-model',context=human)
    if access=='without-consult':
        permissions=authority.admin.effective('alice','space')['permissions']-{'knowledge.consult'}
        with state_scope(service=True),store.db() as db:
            db.execute('UPDATE authz_profiles SET permissions=? WHERE id=?',
                (json.dumps(sorted(permissions)),'review-fixture'))
    human=authority.context('alice','space')
    visible=service.get(item['id'],context=human)
    assert visible['capabilities']['can_review']
    assert visible['capabilities']['can_verify']==(access=='admin')
    if access=='admin':
        job,_=open_review(system,visible)
        assert job['task']['status']=='queued'
    else:
        verifier=ProductVerifications(authority.config,store,authority,lambda *_:pytest.fail('Must refuse before provider admission'))
        with pytest.raises(ProductError) as denied:
            verifier.create('space',item['id'],SimpleNamespace(user_id='alice'),{'version_id':visible['version_id'],
                'expected_revision':visible['state_revision'],'idempotency_key':'unavailable-parent'})
        assert denied.value.code=='knowledge_verification_denied'
        with store.read_db() as db:
            assert db.execute('SELECT count(*) FROM knowledge_verifications').fetchone()[0]==0


def test_old_shared_review_refuses_bob_history_readmission_and_mcp_but_owner_continues(system):
    authority,store,data,_=system
    store.admin,store.knowledge_authority=authority.admin,authority
    item=seed(system);job,_=open_review(system,item)
    # Recreate a share persisted before the HTTP guard existed. This trusted
    # fixture SQL is deliberately unavailable to a client or a model.
    with state_scope(service=True),store.db() as db:
        db.execute('INSERT INTO collab_session_shares VALUES(?,?,?,?,?,?)',
            (job['session_id'],'bob','contributor',1,'active',store.clock()))
        db.execute("UPDATE tasks SET status='completed' WHERE id=?",(job['task']['id'],))
    workspace=authority.admin.workspace('space')
    admitted=store.revise(store.session(job['session_id'],'bob'),workspace,'bob-account',actor_user_id='bob')
    task,_=store.create_task(admitted,'A follow-up by another participant.','bob-followup',
        actor_user_id='bob',per_user=3,total=10)
    binding=store.binding(admitted['binding_id'])|{'task_id':task['id']}
    for purpose in ('history','exploit'):
        with pytest.raises(ProductError) as denied:
            authority.authorize_conversation(job['session_id'],'bob',purpose=purpose)
        assert denied.value.code=='knowledge_verification_private'
    with pytest.raises(ProductError) as denied:
        authority.context('bob','space',job['session_id'],task['id'],'model')
    assert denied.value.code=='knowledge_verification_private'
    with pytest.raises(ProductError) as denied:
        authority.intercept(binding,'legacy.doc_add',annotation(),'bob-free-proposal')
    assert denied.value.code=='knowledge_verification_private'
    assert authority.authorize_conversation(job['session_id'],'alice')['authorized']
    with store.db() as db:db.execute("UPDATE tasks SET status='completed' WHERE id=?",(task['id'],))
    own=store.revise(store.session(job['session_id'],'alice'),workspace,'personal',actor_user_id='alice')
    followup,_=store.create_task(own,'Continue the private review.','owner-followup',per_user=3,total=10)
    own_binding=store.binding(own['binding_id'])|{'task_id':followup['id']}
    revised=authority.intercept(own_binding,'legacy.doc_add',annotation(),'owner-deposit')[1]
    assert revised['id']==item['id'] and revised['category']=='warning'
    with knowledge_scope(authority.context('alice','space')),data._connect() as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1


def test_http_review_share_guard_blocks_new_and_maintained_shares_but_allows_removal(env):
    from test_collaboration_routes import managed,invite
    from backend_test import Providers,headers,session
    from harness.product.app import create_product_app
    config,auth,token=managed(env)
    app=create_product_app(config,authenticator=auth,provider_manager=Providers())
    with TestClient(app,base_url='https://testserver') as client:
        bob=invite(client,auth,token);alice=auth.authenticate(token()).user_id
        sid=session(client,token()).json()['id'];store=app.state.product_store
        current=store.session(sid,alice)
        task,_=store.create_task(current,'Private parent fixture.','private-review',per_user=3,total=10)
        with state_scope(service=True),store.db() as db:
            db.execute('INSERT INTO knowledge_verifications VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                ('private-review','main','private-original','private-version',alice,'review-key','trusted-fixture',
                 sid,task['id'],'queued',store.clock()))
        endpoint=f'/api/v1/sessions/{sid}'
        body={'user_id':bob,'role':'contributor','expected_revision':0}
        denied=client.post(endpoint+'/participants',headers=headers(token()),json=body)
        assert denied.status_code==403 and denied.json()['detail']['code']=='knowledge_verification_private'
        with state_scope(service=True),store.db() as db:
            db.execute('INSERT INTO collab_session_shares VALUES(?,?,?,?,?,?)',(sid,bob,'contributor',1,'active',store.clock()))
        maintained=client.put(endpoint+'/participants/'+bob,headers=headers(token()),
            json={'role':'contributor','expected_revision':1,'active':True})
        assert maintained.status_code==403
        for suffix in ('/history','/events'):
            result=client.get(endpoint+suffix,headers=headers(token('bob')))
            assert result.status_code==403 and 'private-original' not in result.text and 'private-version' not in result.text
        readmit=client.post(endpoint+'/readmit',headers=headers(token('bob')),json={'account_id':'personal'})
        assert readmit.status_code==403 and readmit.json()['detail']['code']=='knowledge_verification_private'
        removed=client.delete(endpoint+'/participants/'+bob+'?expected_revision=1',headers=headers(token()))
        assert removed.status_code==200,removed.text
        assert client.get(endpoint+'/history',headers=headers(token())).status_code==200
        # The same injected port preserves ordinary contributor collaboration.
        regular=session(client,token()).json()['id']
        normal=client.post(f'/api/v1/sessions/{regular}/participants',headers=headers(token()),json=body)
        assert normal.status_code==200,normal.text
        assert client.get(f'/api/v1/sessions/{regular}/history',headers=headers(token('bob'))).status_code==200


def test_private_review_owner_reads_do_not_add_a_shared_marker_lookup(system,monkeypatch):
    authority,_,_,_=system
    item=seed(system);job,_=open_review(system,item)
    monkeypatch.setattr(authority,'_guard_shared_review',lambda *_:pytest.fail('Private owner reads do not inspect shared markers'))
    assert authority.authorize_conversation(job['session_id'],'alice')['authorized']
