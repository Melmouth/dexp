"""The review uses committed, currently authorized receipts, including real pages."""
import asyncio
from copy import deepcopy

import pytest

from harness.core import StoreError
from test_context_broker import rig, register_receipt  # noqa: F401
from test_knowledge_authority import system as governed_system  # noqa: F401


def test_review_snapshot_preserves_page_progress_without_counting_it_as_an_observation(rig):
    r = rig
    original = register_receipt(r.store, r.config, r.runtime, r.binding)
    async def scenario():
        try:
            await r.broker.prepare_model_context(r.binding)
            scoped = r.broker.identities[r.broker.bindings[r.broker._key(r.binding)]]['result_delivery'].runtime
            page = register_receipt(r.store, r.config, scoped, r.binding,
                capability='harness.read_result', arguments={'result_id': original.call_id, 'path': '/data'})
            snapshot = r.broker.methodology_snapshot(r.binding)
            assert {v['call_id'] for v in snapshot} == {original.call_id, page.call_id}
            reader = next(v for v in snapshot if v['call_id'] == page.call_id)
            assert reader['result']['methodology']['phase'] == 'journal_read'
            assert reader['result']['data']['result_id'] == original.call_id
            assert 'content' not in reader['result']['data']
            r.store.revoke('alice')
            with pytest.raises(StoreError): r.broker.methodology_snapshot(r.binding)
        finally: await r.broker.close()
    asyncio.run(scenario())


def test_relation_context_retains_all_committed_population_conditions_and_source_fences(rig, monkeypatch):
    from harness.product.runtime_bridge import MCPBroker
    r = rig; key = 'a' * 64
    contexts = []
    for index, source in enumerate(('silver', 'bronze')):
        population = {'source_resources': [f'data://{source}/{source}/table'], 'sources': [source],
            'source_resolution_complete': True, 'unresolved_source_count': 0,
            'where': f'condition_{index}', 'joins': [{'condition': f'join_{index}'}]}
        contexts.append({'result': {'methodology': {'review': {
            'relations': [{'predicate_key': key, 'population_scope_ref': str(index),
                'semantic_scope': 'binary_join_predicate_only', 'population_status': 'unresolved'}],
            'population_scopes': {str(index): population}}}}})
    before = deepcopy(contexts)
    monkeypatch.setattr(r.broker, 'methodology_snapshot', lambda _: contexts)
    value = MCPBroker.methodology_relation_context(r.broker, r.binding, key)
    assert value['population_status'] == 'unresolved'
    assert value['sources'] == ['bronze', 'silver']
    assert {p['where'] for p in value['population_contexts']} == {'condition_0', 'condition_1'}
    assert {p['joins'][0]['condition'] for p in value['population_contexts']} == {'join_0', 'join_1'}
    assert contexts == before
    assert MCPBroker.methodology_relation_context(r.broker, r.binding, 'untrusted') is None


@pytest.mark.parametrize('governed_system',['sqlite'],indirect=True)
def test_snapshot_read_evaluation_rejects_conversation_scope_changed_before_return(governed_system,tmp_path,monkeypatch):
    from harness.core import Capability,Registry,Runtime
    from harness.product.store import ProductError
    from test_context_broker import binding_context,create_broker
    authority,store,data,original=governed_system
    binding=binding_context(store,original)
    registry=Registry();registry.register(Capability('example.read','Observed fixture',lambda *_:{'value':'observed'}))
    runtime=Runtime(registry,tmp_path/'review-scope.db',grants=('read',));runtime.data_service=data
    broker=create_broker(store,authority.config,runtime,authority)
    # A real share is committed after the receipt read, before the evaluation
    # returns. Its old projection must not become an internal model instruction.
    def changed(_):
        store.share_session(binding['session_id'],'alice','bob','reader')
        return [{'result':{'private_observation':'must not return'}}]
    monkeypatch.setattr(broker,'_methodology_snapshot',changed)
    async def scenario():
        try:
            await broker.prepare_model_context(binding)
            with pytest.raises(ProductError) as error:
                await asyncio.to_thread(broker.methodology_snapshot,binding)
            assert error.value.code=='authorization_changed'
        finally:await broker.close()
    try:asyncio.run(scenario())
    finally:runtime.store.close()
