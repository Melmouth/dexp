"""Adversarial integration of current actors, private tool receipts and verification jobs."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from test_knowledge_authority import system, proposal  # noqa: F401
from test_documents import documents  # noqa: F401
from harness.product.collaboration_routes import mount_collaboration_routes
from harness.product.presentation_history import PresentationHistory
from harness.product.projection import RuntimeProjection
from harness.product.store import ProductError
from harness.product.verification import ProductVerifications


def test_current_iam_share_permission_cannot_be_replaced_by_legacy_analyst_role(system):
    authority, store, _, _ = system
    admin=authority.admin
    alice=SimpleNamespace(user_id='alice')
    state=admin.state(alice)
    permissions=sorted(admin.effective('bob','space')['permissions']-{'conversation.share'})
    admin.mutate(alice,'profile','no-share',{'label':'Execute without sharing','permissions':permissions,
        'expected_revision':state['revision'],'idempotency_key':'profile-no-share'})
    state=admin.state(alice)
    admin.mutate(alice,'assignment','bob',{'workspace_id':'space','profile_ids':['no-share'],
        'sources':['business'],'connections':[],'active':True,
        'expected_revision':state['revision'],'idempotency_key':'assign-no-share'})
    assert 'conversation.execute' in admin.effective('bob','space')['permissions']
    assert 'conversation.share' not in admin.effective('bob','space')['permissions']
    workspace=authority.config.workspace('space')
    session=store.create_session('bob',workspace,'codex','personal','Restricted sharing')
    app=FastAPI()
    store.admin=admin
    mount_collaboration_routes(app,store,lambda:SimpleNamespace(user_id='bob'),
        lambda user, ws:store.effective_workspace(workspace,user))
    @app.exception_handler(ProductError)
    async def error(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({'code':exc.code},status_code=exc.status)
    with TestClient(app) as client:
        response=client.post(f'/api/v1/sessions/{session["id"]}/participants',json={
            'user_id':'viewer','role':'reader','expected_revision':0,'active':True})
    assert response.status_code==403,response.text
    assert store.session_shares(session['id'],'bob')==[]


def test_private_proposal_details_stay_private_in_stream_history_and_direct_content(system,monkeypatch):
    authority, store, data, binding=system
    store.share_session(binding['session_id'],'alice','bob','reader')
    item=proposal(authority,binding)
    projection=RuntimeProjection(store,SimpleNamespace(store=SimpleNamespace(path=data.path)),binding)
    result={'ok':True,'run_id':'a'*32,'call_id':'b'*32,'evidence_ids':['c'*32],'data':item}
    monkeypatch.setattr(projection,'_receipt',lambda _: {'id':'b'*32,'capability':'knowledge.propose',
        'arguments':{'content':'PRIVATE EFFECTIVE DATE RULE'},'result':result})
    event={'sequence':1,'run_id':'a'*32,'call_id':'b'*32,'payload':{'capability':'knowledge.propose'}}
    projection({**event,'topic':'call.started'})
    projection({**event,'sequence':2,'topic':'call.completed'})
    history=PresentationHistory(store)
    alice=history.page(binding['session_id'],'alice')
    bob=history.page(binding['session_id'],'bob')
    import json
    assert 'PRIVATE EFFECTIVE DATE RULE' in json.dumps(alice)
    assert 'PRIVATE EFFECTIVE DATE RULE' not in json.dumps(bob)
    assert not [i for i in bob['items'] if i['kind']=='activity']
    assert 'PRIVATE EFFECTIVE DATE RULE' not in json.dumps(history.stream_events(binding['session_id'],actor_id='bob'))
    own_activity=next(i for i in alice['items'] if i['kind']=='activity')
    with pytest.raises(ProductError) as denied:
        history.content(binding['session_id'],'bob',own_activity['id'])
    assert denied.value.status==404


def test_real_proposal_and_replay_hide_arguments_results_identifiers_and_operation_count(system):
    """Use real cache invalidation/events, not a fabricated completion payload."""
    import json
    from harness.core import Capability,Registry,Runtime
    from harness.persistence import migration_context,target_for
    from harness.persistence.security import state_scope
    authority,store,data,binding=system
    store.admin=authority.admin;store.knowledge_authority=authority
    store.share_session(binding['session_id'],'alice','bob','reader')
    runtime_path=data.path.parent.parent/'runtime.db'
    registry=Registry()
    arguments={'resource':'data://business/main/orders','text':'PRIVATE EFFECTIVE DATE RULE',
               'kind':'rule','provenance':'PRIVATE ARGUMENT PROVENANCE'}
    def propose(values,ctx):
        handled,value=authority.intercept(binding,'data.annotate',values,ctx.idempotency_key)
        assert handled
        ctx.record_evidence({'private_result':'PRIVATE RESULT EVIDENCE'})
        return value
    registry.register(Capability('data.annotate','Governed annotation',propose,
        permission='knowledge.propose',read_only=False,invalidates=('catalog',),mutation_class='technical'))
    with migration_context():runtime=Runtime(registry,runtime_path,grants=('knowledge.propose',))
    runtime.subscribe('*',RuntimeProjection(store,runtime,binding))
    try:
        result=runtime.call('data.annotate',arguments,idempotency_key='private-runtime-proposal')
        assert result.ok,result.to_dict()
        replay=runtime.call('data.annotate',arguments,idempotency_key='private-runtime-proposal')
        assert replay.ok and replay.replayed
        store.event(binding['session_id'],'assistant.message',
            {'message_id':'public-after-proposal','channel':'final','text':'Shared fact summary.'},binding['task_id'])
        history=PresentationHistory(store)
        # A peer may open the conversation first. Its RLS-filtered index must
        # not permanently skip private events still belonging to the requester.
        peer=history.page(binding['session_id'],'bob')
        owner=history.page(binding['session_id'],'alice')
        owner_tools=[item for item in owner['items'] if item['kind']=='activity']
        assert len(owner_tools)==2
        visible_operations=[item for item in peer['items'] if item['kind']=='activity'
                            and item.get('origin')=='runtime' and item.get('authority')=='runtime']
        assert len(visible_operations)==0
        peer_knowledge=authority.service('space').list(view='all',context=authority.context('bob','space'))
        assert peer_knowledge['total']==0 and peer_knowledge['items']==[]
        forbidden={'PRIVATE EFFECTIVE DATE RULE','PRIVATE ARGUMENT PROVENANCE','PRIVATE RESULT EVIDENCE',
                   result.run_id,result.call_id,*result.evidence_ids,result.data['id'],result.data['version_id']}
        assert forbidden&set(owner['internal_identifiers'])
        for value in (peer,history.stream_events(binding['session_id'],actor_id='bob')):
            serialized=json.dumps(value)
            assert not any(secret in serialized for secret in forbidden),serialized
        for item in owner_tools:
            assert 'PRIVATE EFFECTIVE DATE RULE' in json.dumps(history.content(binding['session_id'],'alice',item['id']))
            with pytest.raises(ProductError) as denied:history.content(binding['session_id'],'bob',item['id'])
            assert denied.value.status==404
        if store.is_postgres:
            with state_scope(actor_id='bob',workspace_id='space'),store.read_db() as db:
                raw=[dict(row) for row in db.execute('SELECT sequence,payload FROM events WHERE session_id=?',(binding['session_id'],))]
                indexed=[dict(row) for table in ('presentation_items','presentation_index')
                         for row in db.execute('SELECT * FROM '+table+' WHERE session_id=?',(binding['session_id'],))]
                assert not any(secret in json.dumps(raw)+json.dumps(indexed) for secret in forbidden)
    finally:
        runtime.store.close()
        target=target_for(runtime_path)
        if target is not None:
            import os,psycopg2
            from psycopg2 import sql
            with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db,db.cursor() as cursor:
                cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(target.schema)))


def test_verification_different_keys_share_one_active_task_and_keep_original(system):
    authority, store, _, binding=system
    item=proposal(authority,binding)
    admitted=lambda user,ws,item:{'provider':'codex','account_id':'personal','selection':None,
                                'admission_fingerprint':None,'dispatch_context':None}
    service=ProductVerifications(authority.config,store,authority,admitted)
    user=SimpleNamespace(user_id='alice')
    first=service.create('space',item['id'],user,{'version_id':item['version_id'],
        'expected_revision':item['state_revision'],'idempotency_key':'first'})
    second=service.create('space',item['id'],user,{'version_id':item['version_id'],
        'expected_revision':item['state_revision'],'idempotency_key':'different-key'})
    assert first['task']['id']==second['task']['id']
    assert first['session_id']==second['session_id'] and second['replayed']
    original=authority.service('space').get(item['id'],context=authority.context('alice','space'))
    assert original['status']=='proposed' and original['version_id']==item['version_id']
    assert authority.decorate(original,authority.context('alice','space'))['capabilities']['can_verify'] is False


@pytest.mark.parametrize('kind', ['md','pdf'])
def test_named_mcp_reads_original_md_pdf_with_locators_and_current_read_acl(documents,tmp_path,kind):
    import io
    from harness.core import Registry,Runtime
    from harness.product.documents import DocumentProcessor,parse_document
    repository,store,session,jobs,denied=documents
    if kind=='md':
        data=b'# Context\nBounded local fixture statement.'
    else:
        from reportlab.pdfgen.canvas import Canvas
        stream=io.BytesIO();canvas=Canvas(stream);canvas.drawString(40,700,'Bounded local fixture statement.');canvas.save();data=stream.getvalue()
    uploaded=repository.upload(session['id'],'alice','context.'+kind,data,'upload-'+kind)
    DocumentProcessor(repository,parser=parse_document).handle(jobs[0]['payload'])
    registry=Registry()
    for capability in repository.capabilities(session['id'],'alice').values():registry.register(capability)
    runtime=Runtime(registry,tmp_path/'read-runtime.sqlite3',grants=['read'])
    try:
        result=runtime.call('document.read',{'document_id':uploaded['id']})
        assert result.ok,result.to_dict()
        assert result.evidence_ids and all(segment['locator'] for segment in result.data['segments'])
        assert 'Bounded local fixture statement.' in str(result.data)
        handled,legacy=repository.intercept_file_call('legacy.file_read',{'path':uploaded['path']},session,'alice')
        assert handled and 'Bounded local fixture statement.' in str(legacy)
        denied.add(('alice','document.read'))
        assert not runtime.call('document.read',{'document_id':uploaded['id']}).ok
        with pytest.raises(ProductError):repository.intercept_file_call('legacy.file_read',{'path':uploaded['path']},session,'alice')
    finally:runtime.store.close()


def test_real_iam_revocation_during_extraction_prevents_segment_publication(system,tmp_path):
    from harness.product.artifacts import ArtifactRepository,FileObjects
    from harness.product.documents import DocumentRepository,DocumentProcessor,parse_document,install_schema
    from harness.persistence import migration_context
    authority,store,_,_=system
    workspace=authority.config.workspace('space')
    session=store.create_session('bob',workspace,'codex','personal','Upload under current IAM')
    with migration_context(),store.db() as db:install_schema(db)
    jobs=[]
    def create_job(**values):jobs.append(values['payload']);return {'task_id':'extract-fixture','status':'queued'}
    def authorize(actor,workspace_id,permission,**_):return authority.admin.require(actor.user_id,workspace_id,permission)
    repository=DocumentRepository(authority.config,store,ArtifactRepository(store,FileObjects(tmp_path/'objects')),
        create_job=create_job,authorize_action=authorize)
    uploaded=repository.upload(session['id'],'bob','context.md',b'# Context\nPrivate content must not be published after revocation.','upload')
    def revoke(data,kind):
        admin=authority.admin;alice=SimpleNamespace(user_id='alice');state=admin.state(alice)
        permissions=sorted(admin.effective('bob','space')['permissions']-{'document.extract'})
        admin.mutate(alice,'profile','no-extract',{'label':'No extraction','permissions':permissions,
            'expected_revision':state['revision'],'idempotency_key':'no-extract-profile'})
        state=admin.state(alice)
        admin.mutate(alice,'assignment','bob',{'workspace_id':'space','profile_ids':['no-extract'],
            'sources':['business'],'connections':[],'active':True,
            'expected_revision':state['revision'],'idempotency_key':'no-extract-assignment'})
        return parse_document(data,kind)
    with pytest.raises(ProductError) as denied:
        DocumentProcessor(repository,parser=revoke).handle(jobs[0])
    assert denied.value.status==403
    with store.read_db() as db:
        assert db.execute('SELECT count(*) FROM document_segments WHERE document_id=?',(uploaded['id'],)).fetchone()[0]==0
    with pytest.raises(ProductError):repository.prepare_message(session['id'],'bob',[uploaded['id']])


def test_known_document_urls_obey_revoked_conversation_knowledge_access(system,tmp_path):
    from harness.product.artifacts import ArtifactRepository,FileObjects
    from harness.product.document_routes import mount_document_routes
    from test_knowledge_authority import accepted
    authority,store,_,binding=system
    store.admin=authority.admin;store.knowledge_authority=authority
    item=accepted(authority,proposal(authority,binding))
    context=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    authority.record_dependencies(binding,authority.service('space').get(item['id'],purpose='exploit',context=context))
    item=authority.service('space').certify(item['id'],expected_revision=item['state_revision'],
        idempotency_key='certify-document-access',context=authority.context('steward','space'))
    store.share_session(binding['session_id'],'alice','bob','reader')
    def owned(sid,user,*_,**__):
        authority.authorize_conversation(sid,user)
        return store.session(sid,user.user_id)
    def authorize(user,ws,permission,**_):return authority.admin.require(user.user_id,ws,permission)
    app=FastAPI()
    @app.exception_handler(ProductError)
    async def error(request,exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({'code':exc.code},status_code=exc.status)
    documents=mount_document_routes(app,authority.config,store,ArtifactRepository(store,FileObjects(tmp_path/'objects')),
        lambda:SimpleNamespace(user_id='bob'),owned,create_job=lambda **_: {'task_id':'upload-extraction','status':'queued'},
        authorize_action=authorize)
    uploaded=documents.upload(binding['session_id'],'alice','derived.md',b'KB-derived document','upload-derived')
    with TestClient(app) as client:
        assert client.get('/api/v1/documents/'+uploaded['id']+'/content').status_code==200
        authority.service('space').change_policy(item['id'],policy={'consult':['alice'],'exploit':['alice']},
            expected_revision=item['state_revision'],idempotency_key='revoke-document-reader',context=authority.context('steward','space'))
        with pytest.raises(ProductError):authority.authorize_conversation(binding['session_id'],'bob')
        responses={suffix:client.get('/api/v1/documents/'+uploaded['id']+suffix) for suffix in ('','/content','/extraction')}
        assert all(response.status_code in (403,404) for response in responses.values()),{
            suffix:response.status_code for suffix,response in responses.items()}
