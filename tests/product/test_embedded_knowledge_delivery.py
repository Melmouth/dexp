"""Shared delivery rechecks metadata even when the tool is a source measurement."""
import asyncio
from copy import deepcopy
import json

import pytest

from harness.core import Capability, Registry, Result, Runtime, Store
from harness.knowledge import knowledge_scope
from harness.product.knowledge_delivery import project_delivery
from harness.product.projection import RuntimeProjection
from harness.product.presentation_history import PresentationHistory
from harness.product.store import ProductError
from harness.transports.approval import MCPActionGate
from mcp_result_helpers import restore_result
from test_join_methodology_mcp import decode, mcp_app  # noqa: F401
from test_tool_methodology import annotation, base_system, context, observed, system  # noqa: F401


PRIVATE = 'PRIVATE EXISTING RELATION CONDITION'


@pytest.mark.parametrize('share_timing',['after_enrichment','after_presentation'])
def test_validate_join_shared_after_measurement_does_not_deliver_private_comparison(mcp_app, observed, tmp_path_factory, share_timing):
    from mcp.shared.memory import create_connected_server_and_client_session
    app = mcp_app
    authority, store, _, binding, ctx, report = observed
    definition = deepcopy(report['definition'])
    definition.update(name=PRIVATE, description=PRIVATE)
    item = authority.service('space').propose(kind='relation', content=definition, scope={},
        provenance={'ref': 'private-original'}, idempotency_key='private-original', context=ctx)
    current = deepcopy(report['definition'])
    current['cardinality'] = 'N:1'
    app.runtime.store.close()
    app.runtime.store=Store(tmp_path_factory.mktemp('private-comparison-presentation')/'runtime.db')
    # This runs after the real handler/enrichment, before MCPActionGate delivers.
    def share_after_measurement(event):
        if event['payload'].get('capability') == 'legacy.validate_join':
            store.share_session(binding['session_id'], 'alice', 'bob', 'reader')
    if share_timing=='after_enrichment':app.runtime.subscribe('call.completed', share_after_measurement)
    store.knowledge_authority=authority
    app.runtime.subscribe('*',RuntimeProjection(store,app.runtime,binding))
    async def scenario():
        async with create_connected_server_and_client_session(app.server) as client:
            received=await client.call_tool('validate_join', {'definition': current})
            initial=decode(received)
            assert initial['ok'] and initial['data']['capitalization']['eligible']
            measured=await restore_result(client,received)
            assert measured['ok'] and measured['data']['status'] == 'valid'
            assert measured['data']['measurements']['source_matches']['rows'] == report['measurements']['source_matches']['rows']
            assert measured['data']['definition'] == current
            if share_timing=='after_enrichment':assert PRIVATE not in json.dumps(measured)
            left = measured['data']['capitalization']['comparison']['similar']
            right = measured['methodology']['capitalization']['relation']['comparison']['similar']
            assert left[0]['id'] == right[0]['id'] == item['id']
            assert left[0]['scope']['source'] == current['source']
            assert left[0]['exploitable'] is False
            if share_timing=='after_enrichment':assert 'definition' not in left[0] and 'summary' not in right[0]
            assert measured['data']['capitalization']['assistance']['next_action']['arguments'].keys() == {'assistance_id'}
            if share_timing=='after_presentation':store.share_session(binding['session_id'],'alice','bob','reader')
    asyncio.run(scenario())
    raw = app.runtime.store._connection.execute("SELECT result FROM calls WHERE capability='legacy.validate_join'").fetchone()[0]
    assert PRIVATE in raw, 'internal measured receipt remains complete and immutable'
    with store.read_db() as db:
        events=db.execute("SELECT payload FROM events WHERE type='tool.completed'").fetchall()
    assert events and PRIVATE not in json.dumps([row[0] for row in events])
    history=PresentationHistory(store).page(binding['session_id'],'bob')
    assert PRIVATE not in json.dumps(history), 'a later share cannot expose old private comparison details'
    stream=PresentationHistory(store).stream_events(binding['session_id'],actor_id='bob')
    assert PRIVATE not in json.dumps(stream)


def test_presentation_authority_failure_after_measurement_emits_only_typed_failure(mcp_app, observed, tmp_path_factory, monkeypatch):
    from mcp.shared.memory import create_connected_server_and_client_session
    app=mcp_app
    authority,store,_,binding,ctx,report=observed
    definition=deepcopy(report['definition']);definition.update(name=PRIVATE,description=PRIVATE)
    authority.service('space').propose(kind='relation',content=definition,scope={},provenance={'ref':'private'},
        idempotency_key='private',context=ctx)
    current=deepcopy(report['definition']);current['cardinality']='N:1'
    app.runtime.store.close();app.runtime.store=Store(tmp_path_factory.mktemp('revoked-presentation')/'runtime.db')
    original=authority.context;denied=False
    def context(*args,**kwargs):
        if denied:raise ProductError('conversation_execute_denied','Cette conversation ne peut plus être exécutée.',403)
        return original(*args,**kwargs)
    monkeypatch.setattr(authority,'context',context)
    def revoke(event):
        nonlocal denied
        if event['payload'].get('capability')=='legacy.validate_join':denied=True
    app.runtime.subscribe('call.completed',revoke)
    store.knowledge_authority=authority
    app.runtime.subscribe('*',RuntimeProjection(store,app.runtime,binding))
    async def scenario():
        async with create_connected_server_and_client_session(app.server) as client:
            result=decode(await client.call_tool('validate_join',{'definition':current}))
            assert not result['ok'] and PRIVATE not in json.dumps(result)
    asyncio.run(scenario())
    with store.read_db() as db:
        events=[json.loads(row[0]) for row in db.execute("SELECT payload FROM events WHERE type='tool.failed'")]
    assert events and events[-1]['error_code']=='conversation_execute_denied'
    assert PRIVATE not in json.dumps(events)
    assert PRIVATE in app.runtime.store._connection.execute("SELECT result FROM calls WHERE capability='legacy.validate_join'").fetchone()[0]


@pytest.mark.parametrize('certified', [False, True])
def test_cached_source_result_rechecks_embedded_dependencies_without_scanning_business_rows(system, certified):
    authority, store, _, binding = system
    ctx = context(authority, binding)
    service = authority.service('space')
    item = annotation(service, ctx)
    item = service.decide(item['id'], decision='accept', expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key='accept', context=authority.context('alice', 'space'))
    if certified:
        item = service.certify(item['id'], expected_revision=item['state_revision'],
            idempotency_key='certify', context=authority.context('steward', 'space'))
    with knowledge_scope(ctx):
        used = service.get(item['id'], purpose='exploit', context=ctx)
    business_rows = [[{'capitalization': {'comparison': {'summary': 'BUSINESS ROW VALUE'}},
                      'knowledge_dependencies': [{'id': 'business-not-km', 'version_id': 'business-version'}]}]]
    invocations = []
    registry = Registry()
    registry.register(Capability('data.query', 'Fixture source result', lambda args, execution:
        invocations.append(1) or Result(data={'columns': ['json_value'], 'rows': business_rows,
                                             'knowledge_dependencies': [used['dependency']]}), cache_ttl=60))
    runtime = Runtime(registry)
    runtime.delivery_projection = lambda name, args, value: project_delivery(authority, binding, name, args, value)
    gate = MCPActionGate(runtime, transport='stdio')
    async def scenario():
        first = await gate.execute('data.query', {}, None)
        assert first.ok and first.data['rows'] == business_rows
        store.share_session(binding['session_id'], 'alice', 'bob', 'reader')
        second = await gate.execute('data.query', {}, None)
        if certified:
            assert second.ok and second.cached
            assert second.data['rows'] == business_rows
            assert len(second.data['knowledge_dependencies']) == 1
        else:
            assert not second.ok and second.error.code == 'knowledge_not_found'
            assert second.data is None
    asyncio.run(scenario())
    assert invocations == [1]
    runtime.store.close()


@pytest.mark.parametrize('completion_named',[False,True])
def test_legacy_reader_payload_is_hidden_from_history_content_and_sse_across_page_boundary(system,completion_named):
    _,store,_,binding=system
    session_id=binding['session_id'];task_id=binding['task_id'];activity='historical-reader-activity'
    start=store.event(session_id,'tool.started',{'activity_id':activity,'name':'harness_read_result',
        'label':PRIVATE,'status':'running','arguments':{'path':'/'+PRIVATE}},task_id)
    store.event(session_id,'assistant.message',{'message_id':'separate-message','channel':'final','text':'Message public.'},task_id)
    old={'activity_id':activity,'status':'completed','origin':'runtime','authority':'runtime',
        'details':{'arguments':{'path':'/'+PRIVATE},'result':{'ok':True,'data':{
            'returned':1,'selection_size':1,'complete':True,'source_reexecuted':False,
            'content':{'comparison':PRIVATE},'children':[{'path':'/'+PRIVATE}],
            'result_id':'a'*32,'view_sha256':'b'*64}}}}
    if completion_named:old['name']='harness_read_result'
    store.event(session_id,'tool.completed',old,task_id)
    history=PresentationHistory(store)
    # The first page's activity is older than its intervening message; the
    # completion therefore also has to be safe without its start in this SSE.
    assert PRIVATE not in json.dumps(history.page(session_id,'alice',limit=1))
    store.share_session(session_id,'alice','bob','reader')
    first=history.page(session_id,'bob',limit=1)
    assert first['next_cursor']
    pages=[first];cursor=first['next_cursor'];seen=set()
    while cursor:
        assert cursor not in seen
        seen.add(cursor)
        page=history.page(session_id,'bob',cursor=cursor,limit=1)
        pages.append(page);cursor=page['next_cursor']
    assert PRIVATE not in json.dumps(pages)
    reader=next(item for page in pages for item in page['items'] if item.get('name')=='harness_read_result')
    assert reader['details']['arguments']=={}
    assert reader['details']['result']['data']=={'kind':'stored_result_read','returned':1,
        'selection_size':1,'complete':True,'source_reexecuted':False}
    assert PRIVATE not in history.content(session_id,'bob',reader['id'])['text']
    stream=history.stream_events(session_id,after=start,actor_id='bob')
    assert PRIVATE not in json.dumps(stream)
    completion=next(event for event in stream if event['type']=='tool.completed')
    assert completion['payload']['details']['arguments']=={}
    with store.read_db() as db:
        raw=db.execute("SELECT payload FROM events WHERE session_id=? AND type='tool.completed'",(session_id,)).fetchone()[0]
    assert PRIVATE in raw,'historical input remains immutable; only its presentation is sanitized'
