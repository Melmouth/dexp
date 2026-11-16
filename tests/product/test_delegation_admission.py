"""A one-slot provider must not enqueue an un-runnable child or alter its parent."""
from fastapi.testclient import TestClient

from harness.product.app import create_product_app
from backend_test import env, signing, Providers, headers, session  # noqa: F401


def test_one_worker_rejects_child_before_creating_any_session_or_task(env):
    config,auth,token=env
    providers=Providers();providers.maximum_workers=1
    app=create_product_app(config,authenticator=auth,provider_manager=providers)
    with TestClient(app,base_url='https://testserver') as client:
        credential=token()
        created=session(client,credential)
        assert created.status_code==201,created.text
        store=app.state.product_store
        sid=created.json()['id']
        with store.read_db() as db:
            parent_session=dict(db.execute('SELECT * FROM sessions WHERE id=?',(sid,)).fetchone())
        parent,_=store.create_task(parent_session,'Parent waiting for its readers','parent',per_user=4,total=8)
        with store.read_db() as db:
            before={table:db.execute('SELECT count(*) FROM '+table).fetchone()[0]
                    for table in ('sessions','tasks','delegations')}
        response=client.post('/api/v1/tasks/'+parent['id']+'/delegate',headers=headers(credential),
                             json={'text':'Read independently','idempotency_key':'child'})
        assert response.status_code==429,response.text
        assert response.json()['detail']['code']=='delegation_capacity'
        with store.read_db() as db:
            assert before=={table:db.execute('SELECT count(*) FROM '+table).fetchone()[0] for table in before}
        assert providers.calls==0
        assert store.task(parent['id'],parent['user_id'])['status']=='queued'
