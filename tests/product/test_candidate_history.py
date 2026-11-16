"""Unreviewed native answers never become durable conversational messages."""
from harness.product.presentation_history import PresentationHistory, ProviderMessages
from test_frontend_history import ledger, all_pages  # noqa: F401


def emit(store, sid, identities, kind, **payload):
    value=identities.normalize(kind,payload)
    sequence=store.event(sid,kind,value,'task-1')
    identities.persisted(value,sequence)
    return value


def test_six_repair_answers_have_one_preview_and_only_one_canonical_final(ledger):
    store,sid=ledger;identities=ProviderMessages('task-1')
    emit(store,sid,identities,'assistant.message',message_id='welcome',channel='commentary',text='Bonjour')
    history=PresentationHistory(store)
    for index in range(6):
        native='native-'+str(index)
        emit(store,sid,identities,'assistant.candidate.delta',message_id=native,channel='final',text='Brouillon ')
        emit(store,sid,identities,'assistant.candidate.message',message_id=native,channel='final',text=f'Brouillon {index}')
        items=all_pages(history,sid)
        assert [item['text'] for item in items if item['kind']=='message']==['Bonjour']
        previews=[item for item in items if item.get('type')=='assistant.candidate.message']
        assert len(previews)==1 and previews[0]['payload']['text']==f'Brouillon {index}'
        assert history.model_messages(sid,'alice')['messages']==[]
        if index<5:
            emit(store,sid,identities,'assistant.candidate.discarded',message_id=native,channel='final')
    emit(store,sid,identities,'assistant.final',message_id='native-5',channel='final',text='Réponse confirmée')
    items=all_pages(history,sid)
    assert [item['text'] for item in items if item['kind']=='message']==['Bonjour','Réponse confirmée']
    assert not any(item.get('type')=='assistant.candidate.message' for item in items)
    assert history.model_messages(sid,'alice')['messages']==[{'role':'assistant','text':'Réponse confirmée'}]


def test_snapshot_reconnect_restores_current_candidate_without_future_rewrites(ledger):
    store,sid=ledger;identities=ProviderMessages('task-1');history=PresentationHistory(store)
    emit(store,sid,identities,'assistant.candidate.delta',message_id='one',channel='final',text='Premier')
    before=history.page(sid,'alice',limit=1)
    emit(store,sid,identities,'assistant.candidate.discarded',message_id='one',channel='final')
    emit(store,sid,identities,'assistant.candidate.message',message_id='two',channel='final',text='Deuxième')
    assert before['items'][0]['payload']['text']=='Premier'
    assert [item['payload']['text'] for item in history.page(sid,'alice')['items']
            if item.get('type')=='assistant.candidate.message']==['Deuxième']
    store.event(sid,'task.interrupted',{},'task-1')
    assert not any(item.get('type')=='assistant.candidate.message' for item in history.page(sid,'alice')['items'])


def test_tool_turn_text_is_genuine_commentary_without_a_remaining_preview(ledger):
    store,sid=ledger;identities=ProviderMessages('task-1')
    value=emit(store,sid,identities,'assistant.candidate.delta',message_id='native',channel='final',text='Je consulte')
    promoted=emit(store,sid,identities,'assistant.candidate.promoted',message_id='native',channel='commentary',text='Je consulte les sources.')
    assert promoted['candidate_id']==value['message_id']
    assert promoted['message_id']!=value['message_id']
    items=PresentationHistory(store).page(sid,'alice')['items']
    assert [item['text'] for item in items if item['kind']=='message']==['Je consulte les sources.']
    assert not any(item.get('type')=='assistant.candidate.message' for item in items)


def test_exact_operator_classification_changes_projection_not_immutable_source_events(ledger):
    store,sid=ledger;identities=ProviderMessages('task-1')
    good=emit(store,sid,identities,'assistant.message',message_id='welcome',channel='commentary',text='Bonjour')
    old=emit(store,sid,identities,'assistant.message',message_id='misclassified',channel='commentary',text='Ancien brouillon final')
    store.event(sid,'assistant.candidates.reclassified',{'message_ids':[old['message_id']], 'status':'unreviewed'},'task-1')
    history=PresentationHistory(store);items=history.page(sid,'alice')['items']
    assert [item['id'] for item in items if item['kind']=='message']==[good['message_id']]
    assert history.model_messages(sid,'alice')['messages']==[]
    with store.read_db() as db:
        assert db.execute("SELECT count(*) FROM events WHERE session_id=? AND type='assistant.message'",(sid,)).fetchone()[0]==2


def test_candidate_completion_does_not_block_a_distinct_accepted_final_identity():
    ids=ProviderMessages('task')
    candidate=ids.normalize('assistant.candidate.message',{'message_id':'native','channel':'final','text':'x'})
    assert not candidate.get('complete')
    late=ids.normalize('assistant.candidate.delta',{'message_id':'native','channel':'final','text':'late'})
    assert late['late_after_final'] is True
    final=ids.normalize('assistant.final',{'message_id':'native','channel':'final','text':'x'})
    assert final['complete'] is True and final['message_id']!=candidate['message_id']


def test_latest_preview_is_in_the_initial_page_after_many_repair_operations(ledger):
    store,sid=ledger;ids=ProviderMessages('task-1');history=PresentationHistory(store)
    emit(store,sid,ids,'assistant.candidate.message',message_id='first',channel='final',text='Ancien')
    emit(store,sid,ids,'assistant.candidate.discarded',message_id='first',channel='final')
    for number in range(120):
        store.event(sid,'tool.started',{'activity_id':str(number),'name':'describe_schema'},'task-1')
    emit(store,sid,ids,'assistant.candidate.delta',message_id='latest',channel='final',text='Courant')
    page=history.page(sid,'alice',limit=1)
    assert page['items'][0]['type']=='assistant.candidate.message'
    assert page['items'][0]['payload']['text']=='Courant'
