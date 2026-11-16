"""A known execution UUID cannot cross a private conversation or request."""
from types import SimpleNamespace

import pytest

from harness.product.store import ProductError, ProductStore


def session_task(store,user='alice'):
    session=store.create_session(user,SimpleNamespace(id='main',profile='business',policy_version='1'),
                                 'codex','personal','Private')
    task,_=store.create_task(session,'Question','one',per_user=20,total=20)
    binding=store.binding(task['binding_id'])|{'task_id':task['id']}
    return session,task,binding


def test_known_uuid_does_not_grant_access_to_other_conversation_or_namespace(tmp_path):
    store=ProductStore(tmp_path)
    try:
        _,_,original=session_task(store)
        _,_,foreign=session_task(store,'bob')
        _,_,same_user_other=session_task(store)
        run='a'*32
        store.bind_runtime_run('workspace-scope',run,original)
        assert store.authorize_runtime_run('workspace-scope',run,original)['actor_user_id']=='alice'
        for binding in (foreign,same_user_other):
            with pytest.raises(ProductError):store.authorize_runtime_run('workspace-scope',run,binding)
        with pytest.raises(ProductError):store.authorize_runtime_run('other-workspace',run,original)
    finally:store.close()


def test_new_request_can_assess_own_history_but_cannot_append_to_old_execution(tmp_path):
    store=ProductStore(tmp_path)
    try:
        session,old,original=session_task(store)
        run='b'*32
        store.bind_runtime_run('scope',run,original)
        store.task_state(old['id'],'completed')
        later,_=store.create_task(session,'Nouvelle demande','two',per_user=20,total=20)
        binding=store.binding(later['binding_id'])|{'task_id':later['id']}
        assert store.authorize_runtime_run('scope',run,binding)['task_id']==old['id']
        with pytest.raises(ProductError):store.authorize_runtime_run('scope',run,binding,for_execution=True)
    finally:store.close()


def test_shared_history_evidence_follows_current_share_and_never_borrows_author_execution(tmp_path):
    store=ProductStore(tmp_path)
    try:
        store.ensure_workspace('main','tenant','alice',sources=('source',))
        store.set_member('main','alice','bob','analyst',sources=('source',))
        session,old,original=session_task(store)
        store.bind_runtime_run('scope','c'*32,original)
        store.task_state(old['id'],'completed')
        share=store.share_session(session['id'],'alice','bob','contributor')
        session=store.session(session['id'],'bob')
        session=store.revise(session,SimpleNamespace(id='main',profile='business',policy_version='1'),
                             'bobs-account',actor_user_id='bob')
        task,_=store.create_task(session,'Vérifier historique','two',actor_user_id='bob',per_user=20,total=20)
        binding=store.binding(task['binding_id'])|{'task_id':task['id']}
        assert store.authorize_runtime_run('scope','c'*32,binding)['actor_user_id']=='alice'
        with pytest.raises(ProductError):store.authorize_runtime_run('scope','c'*32,binding,for_execution=True)
        store.share_session(session['id'],'alice','bob','contributor',expected_revision=share['revision'],active=False)
        with pytest.raises(ProductError):store.authorize_runtime_run('scope','c'*32,binding)
    finally:store.close()
