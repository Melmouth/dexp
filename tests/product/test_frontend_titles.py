"""Title authority, durable CAS and notifications use no provider calls."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

import pytest

from harness.product.config import Workspace
from harness.product.conversation_titles import automatic_title,clean_title
from harness.product.store import ProductStore,ProductError


@pytest.fixture
def store(tmp_path):
    value=ProductStore(tmp_path)
    yield value
    value.close()


def new(store,title='Nouvelle conversation'):
    return store.create_session('alice',Workspace('main'),'codex','personal',title)


def test_first_accepted_message_titles_once_and_no_provider(store):
    s=new(store)
    assert (s['title_source'],s['title_revision'],s['title_status'])==('auto',0,'placeholder')
    task,created=store.create_task(s,'Quel fournisseur est le plus utilisé ?', 'first',per_user=4,total=4)
    assert created
    view=store.session(s['id'],'alice')
    assert view['title']=='Quel fournisseur est le plus utilisé ?'
    assert view['title_revision']==1
    store.task_state(task['id'],'completed')
    store.create_task(view,'Autre question', 'second',per_user=4,total=4)
    assert store.session(s['id'],'alice')['title_revision']==1


def test_explicit_title_and_native_candidate_cannot_override_manual(store):
    s=new(store,'Achats')
    assert s['title_source']=='manual'
    assert not store.accept_native_title(s['id'],'alice','Titre tardif',expected_revision=0,source_message_id='first')
    renamed=store.rename_session(s['id'],'alice','Contrats',0,'rename')
    assert renamed['title_source']=='manual' and renamed['title_revision']==1
    assert store.rename_session(s['id'],'alice','Contrats',0,'rename')==renamed
    with pytest.raises(ProductError,match='idempotency_conflict'):
        store.rename_session(s['id'],'alice','Autre',0,'rename')
    with pytest.raises(ProductError,match='title_revision_conflict'):
        store.rename_session(s['id'],'alice','Autre',0,'another')


def test_only_one_concurrent_rename_wins(store):
    s=new(store)
    def rename(i):
        try:
            return store.rename_session(s['id'],'alice',f'Nom {i}',0,str(i))['title']
        except ProductError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(rename,range(2)))
    assert results.count('title_revision_conflict')==1


def test_title_ownership_deleted_and_durable_retry(store,tmp_path):
    s=new(store)
    with pytest.raises(ProductError,match='not_found'):
        store.rename_session(s['id'],'bob','Vol',0,'key')
    result=store.rename_session(s['id'],'alice','Choix manuel',0,'key')
    store.close()
    recovered=ProductStore(tmp_path)
    try:
        assert recovered.rename_session(s['id'],'alice','Choix manuel',0,'key')==result
        with recovered.db() as db:
            db.execute("UPDATE sessions SET status='deleted' WHERE id=?",(s['id'],))
        assert not recovered.accept_native_title(s['id'],'alice','Tardif',expected_revision=1,source_message_id='x')
        with pytest.raises(ProductError,match='not_found'):
            recovered.rename_session(s['id'],'alice','Tardif',1,'late')
    finally:
        recovered.close()


@pytest.mark.parametrize('value',['',' \n ','\ud800'])
def test_invalid_titles(value):
    with pytest.raises(ProductError):
        clean_title(value)


def test_rename_rejects_invalid_unicode_before_hash_encoding(store):
    s=new(store)
    with pytest.raises(ProductError,match='invalid_title'):
        store.rename_session(s['id'],'alice','\ud800',0,'invalid')


def test_title_normalization_secret_redaction_and_unicode():
    assert clean_title('<b>Re\u0301sume\u0301</b>\x00\n achats')=='Résumé achats'
    assert 'sk-demo' not in automatic_title('Cherche le secret=sk-demo sur mes contrats')
    assert len(automatic_title('a '*300))<=80


def test_notifications_follow_commit_and_rollback_is_silent(store):
    seen=[]
    def listener(event):
        assert store.events(event['session_id'])[-1]['sequence']>=event['sequence']
        seen.append(event)
    stop=store.subscribe(listener)
    s=new(store)
    assert seen[-1]['type']=='session.created'
    before=len(seen)
    with pytest.raises(RuntimeError):
        with store.db() as db:
            store._event(db,s['id'],'discarded',{})
            raise RuntimeError('rollback')
    assert len(seen)==before
    stop()
    store.event(s['id'],'quiet',{})
    assert len(seen)==before


def test_additive_schema_retains_legacy_insert_shape(store):
    with store.db() as db:
        assert len(db.execute('PRAGMA table_info(sessions)').fetchall())==9
        assert len(db.execute('PRAGMA table_info(bindings)').fetchall())==5
        assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]=='1'


def test_stale_binding_cannot_enqueue_or_revise_a_previous_selection(store):
    s=new(store)
    store.revise(s,Workspace('main'),'personal')
    with pytest.raises(ProductError,match='session_revision_conflict'):
        store.create_task(s,'Ancien contexte','key',per_user=4,total=4)
    with pytest.raises(ProductError,match='session_revision_conflict'):
        store.revise(s,Workspace('main'),'personal')


def test_adopting_unknown_legacy_selection_requires_new_conversation_after_work(store):
    s=new(store)
    task,_=store.create_task(s,'Première question','key',per_user=4,total=4)
    store.task_state(task['id'],'completed')
    with pytest.raises(ProductError,match='selection_requires_new_conversation'):
        store.revise(s,Workspace('main'),'personal',selection={'driver_kind':'codex','model_id':'new'})


def test_legacy_readmission_preserves_native_context_without_inventing_model(store):
    session=new(store)
    task,_=store.create_task(session,'Historique existant','first',per_user=4,total=4)
    store.update_native_session(session['binding_id'],task['id'],'native-context',0)
    store.task_state(task['id'],'completed')
    revised=store.revise(session,Workspace('main'),'personal')
    assert store.native_session(revised['binding_id'])['native_session_id']=='native-context'
    assert revised['selection']['status']=='legacy_unknown'
    assert revised['context_continuity']['status']=='preserved'


def test_policy_change_marks_context_break_and_cannot_silently_continue(store):
    session=new(store)
    task,_=store.create_task(session,'Historique existant','first',per_user=4,total=4)
    store.update_native_session(session['binding_id'],task['id'],'native-context',0)
    store.task_state(task['id'],'completed')
    workspace=Workspace('main',policy_version='new-policy')
    revised=store.revise(session,workspace,'personal')
    assert revised['context_continuity']['requires_new_conversation'] is True
    assert store.native_session(revised['binding_id'])['native_session_id'] is None
    with pytest.raises(ProductError,match='native_context_not_resumed'):
        store.create_task(revised,'Reprendre sans contexte','second',per_user=4,total=4)
    again=store.revise(revised,workspace,'personal')
    assert again['context_continuity']['requires_new_conversation'] is True
    with pytest.raises(ProductError,match='native_context_not_resumed'):
        store.create_task(again,'Reprendre sans contexte','third',per_user=4,total=4)


def test_legacy_profile_change_requires_verified_new_context(store):
    session=store.create_session('alice',Workspace('main'),'codex','personal','Héritée','old-profile')
    task,_=store.create_task(session,'Historique existant','first',per_user=4,total=4)
    store.update_native_session(session['binding_id'],task['id'],'native-context',0)
    store.task_state(task['id'],'completed')
    revised=store.revise(session,Workspace('main'),'personal','new-profile')
    assert revised['context_continuity']['reason']=='legacy_native_profile_unverified'
    assert revised['context_continuity']['requires_new_conversation'] is True
    assert store.native_session(revised['binding_id'])['native_session_id'] is None


def test_codex_model_change_preserves_thread_and_old_turn_selection(store):
    first={'driver_kind':'codex','provider_instance_id':'native','model_id':'astra','model_options':{}}
    session=store.create_session('user',Workspace('main'),'codex','personal','Question',selection=first)
    task,_=store.create_task(session,'Contexte existant','first',per_user=4,total=4)
    store.update_native_session(session['binding_id'],task['id'],'same-native-thread',0)
    store.task_state(task['id'],'completed')
    second={**first,'model_id':'sol','model_options':{'reasoning_effort':'max'}}
    revised=store.revise(session,Workspace('main'),'personal',selection=second)
    assert store.binding(revised['binding_id'])['selection']==second
    assert store.native_session(revised['binding_id'])['native_session_id']=='same-native-thread'
    assert revised['context_continuity']['status']=='preserved'
    assert store.binding(task['binding_id'])['selection']==first
    next_task,_=store.create_task(revised,'Même conversation, autre modèle','second',per_user=4,total=4)
    assert next_task['session_id']==task['session_id']
    assert next_task['binding_id']==revised['binding_id']


@pytest.mark.parametrize('provider,instance',[('claude','native'),('codex','another-instance')])
def test_model_change_does_not_cross_unqualified_contexts(store,provider,instance):
    first={'driver_kind':provider,'provider_instance_id':'native','model_id':'before'}
    session=store.create_session('user',Workspace('main'),provider,'personal','Question',selection=first)
    task,_=store.create_task(session,'Contexte existant','first',per_user=4,total=4)
    store.task_state(task['id'],'completed')
    with pytest.raises(ProductError,match='selection_requires_new_conversation'):
        store.revise(session,Workspace('main'),'personal',selection={**first,'provider_instance_id':instance,'model_id':'after'})
