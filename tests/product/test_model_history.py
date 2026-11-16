"""Model context is not silently reduced to the last page of tool events."""
from harness.product.config import Workspace
from harness.product.presentation_history import PresentationHistory
from harness.product.store import ProductStore


def test_model_history_survives_more_than_one_page_of_interleaved_tools(tmp_path):
    store=ProductStore(tmp_path)
    try:
        session=store.create_session('alice',Workspace('main'),'litellm','','Analyse')
        history=PresentationHistory(store)
        old,_=store.create_task(session,'Une question à conserver','one',per_user=3,total=3)
        for i in range(220):
            store.event(session['id'],'tool.started',{'activity_id':str(i),'name':'describe_schema'},old['id'])
            store.event(session['id'],'tool.completed',{'activity_id':str(i),'name':'describe_schema'},old['id'])
        store.event(session['id'],'assistant.message',{'message_id':'progress','channel':'commentary','text':'Progression'},old['id'])
        store.event(session['id'],'assistant.message',{'message_id':'final','channel':'final','text':'Conclusion vérifiée.'},old['id'])
        store.task_state(old['id'],'completed')
        current,_=store.create_task(session,'Et la suite ?','two',per_user=3,total=3)
        assembled=history.model_messages(session['id'],'alice',exclude_task=current['id'])
        assert assembled['coverage']=='complete'
        assert assembled['messages']==[
            {'role':'user','text':'Une question à conserver'},
            {'role':'assistant','text':'Conclusion vérifiée.'}]
    finally:store.close()
