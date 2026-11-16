"""Self-service logical deletion: no source, account, inference or KM mutation."""
from concurrent.futures import ThreadPoolExecutor
import threading

from fastapi.testclient import TestClient
import pytest

from backend_test import Providers,env,headers,session,signing
from harness.product.app import create_product_app
from harness.product.config import Workspace
from harness.product.store import ProductError,ProductStore


@pytest.fixture
def store(tmp_path):
    value=ProductStore(tmp_path)
    yield value
    value.close()


def new(store):
    return store.create_session('alice',Workspace('main'),'codex','personal','Achats')


def test_deleted_session_is_private_durable_and_idempotent_without_erasing_audit(store,tmp_path):
    s=new(store)
    task,_=store.create_task(s,'Question','message',per_user=4,total=4)
    store.task_state(task['id'],'completed')
    with pytest.raises(ProductError,match='not_found'):
        store.delete_session(s['id'],'bob')
    assert store.delete_session(s['id'],'alice')=={'id':s['id'],'status':'deleted','replayed':False}
    assert store.sessions('alice',['main'])==[]
    for action in [lambda:store.session(s['id'],'alice'),lambda:store.task(task['id'],'alice'),
                   lambda:store.create_task(s,'Question','message',per_user=4,total=4),
                   lambda:store.create_task(s,'Autre','fresh',per_user=4,total=4),
                   lambda:store.revise(s,Workspace('main'),'personal'),
                   lambda:store.rename_session(s['id'],'alice','Autre',0,'rename')]:
        with pytest.raises(ProductError,match='not_found'):
            action()
    with store.read_db() as db:
        assert db.execute('SELECT count(*) FROM tasks').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM bindings').fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM events WHERE type='session.deleted'").fetchone()[0]==1
    store.close()
    reopened=ProductStore(tmp_path)
    try:
        assert reopened.delete_session(s['id'],'alice')['replayed'] is True
        assert reopened.sessions('alice',['main'])==[]
        with pytest.raises(ProductError,match='not_found'):
            reopened.session(s['id'],'bob',include_deleted=True)
    finally:
        reopened.close()


@pytest.mark.parametrize('status',['queued','running','waiting','finalizing'])
def test_busy_session_cannot_be_deleted_or_implicitly_cancelled(store,status):
    s=new(store);task,_=store.create_task(s,'Question','first',per_user=4,total=4)
    store.task_state(task['id'],status)
    with pytest.raises(ProductError,match='session_busy'):
        store.delete_session(s['id'],'alice')
    assert store.task(task['id'],'alice')['status']==status
    assert store.session(s['id'],'alice')['status']=='active'


def test_active_parent_prevents_deleting_a_completed_child(store):
    s=new(store);parent,_=store.create_task(s,'Parent','first',per_user=4,total=4)
    child,_=store.delegate(parent,Workspace('main'),'Lecture','child',per_user=4,total=4)
    store.task_state(child['id'],'completed')
    with pytest.raises(ProductError,match='session_busy'):
        store.delete_session(child['session_id'],'alice')
    store.task_state(parent['id'],'completed')
    assert store.delete_session(child['session_id'],'alice')['status']=='deleted'


def test_delete_retracts_stale_pending_consent_and_rejects_late_decisions(store):
    s=new(store);task,_=store.create_task(s,'Question','first',per_user=4,total=4)
    decision=store.request_decision(s,task['id'],'confirmation',{'message':'Exact content'},60)
    # Simulate a stale confirmation left by an older version after task closure.
    with store.db() as db:
        db.execute("UPDATE tasks SET status='completed' WHERE id=?",(task['id'],))
    store.delete_session(s['id'],'alice')
    with store.read_db() as db:
        assert db.execute('SELECT status FROM decisions WHERE id=?',(decision['id'],)).fetchone()[0]=='superseded'
    for action in [lambda:store.decision(decision['id']),
                   lambda:store.decide(decision['id'],'alice',s['binding_id'],'accept',decision['fingerprint']),
                   lambda:store.request_decision(s,task['id'],'late',{},60)]:
        with pytest.raises(ProductError,match='not_found'):
            action()


def test_delete_and_enqueue_are_serialized(store):
    for n in range(5):
        s=new(store);barrier=threading.Barrier(2)
        def apply(operation):
            barrier.wait()
            try:
                if operation=='delete':store.delete_session(s['id'],'alice')
                else:store.create_task(s,'Question',f'message-{n}',per_user=100,total=100)
                return operation
            except ProductError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(apply,['delete','enqueue']))
        assert set(results) in ({'delete','not_found'},{'enqueue','session_busy'})


def test_delete_and_rename_cannot_resurrect_session(store):
    s=new(store);barrier=threading.Barrier(2)
    def apply(operation):
        barrier.wait()
        try:
            if operation=='delete':store.delete_session(s['id'],'alice')
            else:store.rename_session(s['id'],'alice','Nouveau nom',0,'rename')
            return operation
        except ProductError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(apply,['delete','rename']))
    assert 'delete' in results
    assert store.sessions('alice',['main'])==[]


def test_http_delete_admission_and_all_existing_resource_routes(env):
    config,auth,token=env;providers=Providers()
    app=create_product_app(config,authenticator=auth,provider_manager=providers)
    with TestClient(app,base_url='https://testserver') as client:
        t=token();h=headers(t);sid=session(client,t).json()['id'];url=f'/api/v1/sessions/{sid}'
        assert client.delete(url).status_code==401
        assert client.delete(url,headers=headers(token('bob'))).status_code==404
        assert client.delete(url,headers=headers(token(groups=['other']))).status_code==403
        assert client.delete(url,headers={**h,'Origin':'https://evil.test'}).status_code==403
        # Use a persisted terminal task to avoid scheduling any model work.
        store=app.state.product_store
        s=store.session(sid,auth.authenticate(t).user_id)
        task,_=store.create_task(s,'Historique conservé','message',per_user=4,total=4)
        store.task_state(task['id'],'completed')
        result=client.delete(url,headers=h)
        assert result.status_code==200 and result.json()=={'id':sid,'status':'deleted','replayed':False}
        assert client.delete(url,headers=h).json()['replayed'] is True
        assert client.get('/api/v1/sessions',headers=h).json()['sessions']==[]
        for suffix in ['/events','/history','/history/items/any/content','/stream']:
            assert client.get(url+suffix,headers=h).status_code==404
        assert client.post(url+'/messages',headers=h,json={'text':'Historique conservé','idempotency_key':'message'}).status_code==404
        assert client.post(url+'/readmit',headers=h,json={'account_id':'personal'}).status_code==404
        assert client.post(url+'/title',headers=h,json={'title':'Nom','expected_revision':0,'idempotency_key':'rename'}).status_code==404
        assert client.get(f'/api/v1/usage?workspace_id=main&session_id={sid}',headers=h).status_code==404
        assert client.post(f"/api/v1/tasks/{task['id']}/cancel",headers=h).status_code==404
        assert client.post(f"/api/v1/tasks/{task['id']}/delegate",headers=h,json={'text':'Lire','idempotency_key':'delegate'}).status_code==404
        assert providers.calls==0


def test_delete_allowed_origin_cors_preflight(env):
    config,auth,_=env
    with TestClient(create_product_app(config,authenticator=auth,provider_manager=Providers()),base_url='https://testserver') as client:
        response=client.options('/api/v1/sessions/any',headers={'Origin':'https://testserver','Access-Control-Request-Method':'DELETE'})
        assert response.status_code==200
        assert 'DELETE' in response.headers['access-control-allow-methods']


def test_delegation_replay_cannot_reveal_deleted_child_or_parent(store):
    s=new(store);parent,_=store.create_task(s,'Parent','parent',per_user=4,total=4)
    child,_=store.delegate(parent,Workspace('main'),'Lecture','child',per_user=4,total=4)
    store.task_state(child['id'],'completed');store.task_state(parent['id'],'completed')
    store.delete_session(child['session_id'],'alice')
    with pytest.raises(ProductError,match='not_found'):
        store.delegate(parent,Workspace('main'),'Lecture','child',per_user=4,total=4)
    store.delete_session(s['id'],'alice')
    with pytest.raises(ProductError,match='not_found'):
        store.delegate(parent,Workspace('main'),'Autre','fresh',per_user=4,total=4)


def test_internal_delegated_reads_do_not_pollute_conversation_list(store):
    s=new(store);parent,_=store.create_task(s,'Parent','parent',per_user=4,total=4)
    child,_=store.delegate(parent,Workspace('main'),'Lecture','child',per_user=4,total=4)
    assert [item['id'] for item in store.sessions('alice',['main'])]==[s['id']]
    assert store.sessions('bob',['main'])==[]
    assert store.task(child['id'],'alice')['session_id']==child['session_id']
    store.task_state(child['id'],'completed');store.task_state(parent['id'],'completed')
    assert [item['id'] for item in store.sessions('alice',['main'])]==[s['id']]
    store.delete_session(s['id'],'alice')
    assert store.sessions('alice',['main'])==[]
    # Internal state remains available for retained audit, not list navigation.
    with store.read_db() as db:
        assert db.execute('SELECT count(*) FROM sessions').fetchone()[0]==2
        assert db.execute('SELECT count(*) FROM delegations').fetchone()[0]==1


def test_session_activity_metadata_is_canonical_and_scoped_per_conversation(store):
    first=new(store);second=new(store)
    assert first['busy'] is False and first['active_task_count']==0
    task,_=store.create_task(first,'En arrière-plan','first',per_user=4,total=4)
    view={item['id']:item for item in store.sessions('alice',['main'])}
    assert view[first['id']]['busy'] is True and view[first['id']]['active_task_count']==1
    assert view[second['id']]['busy'] is False and view[second['id']]['active_task_count']==0
    assert store.session(first['id'],'alice')['busy'] is True
    assert store.sessions('bob',['main'])==[]
    store.task_state(task['id'],'completed')
    finished=store.session(first['id'],'alice')
    assert finished['busy'] is False and finished['active_task_count']==0


def test_linked_graph_activity_metadata_matches_delete_guard(store):
    first=new(store);parent,_=store.create_task(first,'Parent','parent',per_user=4,total=4)
    child,_=store.delegate(parent,Workspace('main'),'Lecture','child',per_user=4,total=4)
    store.task_state(child['id'],'completed')
    hidden=store.session(child['session_id'],'alice')
    assert hidden['active_task_count']==0 and hidden['busy'] is True
    store.task_state(parent['id'],'completed')
    assert store.session(child['session_id'],'alice')['busy'] is False
