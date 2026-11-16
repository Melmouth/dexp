"""Source presentation is bounded without changing the complete runtime receipt."""
import json
from urllib.parse import quote

import pytest

from harness.connectors import MetadataSnapshotConnector
from harness.core import Capability,Registry,Runtime
from harness.data import DataService
from harness.graph import GraphSnapshot,Node,Provenance
from harness.knowledge import KnowledgeContext,knowledge_scope
from harness.product.config import Workspace
from harness.product.projection import RuntimeProjection
from harness.product.store import ProductStore,encode


def catalog(tmp_path,names,namespace='main',*,aliases=None):
    service=DataService(tmp_path/'catalog',connectors=[MetadataSnapshotConnector('fixture',tmp_path/'unused.json')])
    aliases=aliases or ['business']*len(names)
    nodes=[];resources=[]
    for alias,name in zip(aliases,names,strict=True):
        resource='data://'+alias+'/'+quote(namespace,safe='')+'/'+quote(name,safe='')
        nodes.append(Node(resource,'dataset',name,namespace,provenance=Provenance('fixture','observed')))
        resources.append(resource)
    service.ingest(GraphSnapshot('fixture','one','2026-11-09T00:00:00Z',tuple(nodes),()).to_dict())
    return service,resources


def projected(tmp_path,service,data):
    product=ProductStore(tmp_path/'product')
    session=product.create_session('alice',Workspace('main'),'codex','fixture','Test')
    registry=Registry();registry.register(Capability('data.graph','Metadata fixture',lambda a,c:data))
    runtime=Runtime(registry,tmp_path/'runtime.sqlite3')
    runtime.data_service=service
    projection=RuntimeProjection(product,runtime,{'session_id':session['id'],'task_id':'fixture-task',
        'workspace_id':'main','user_id':'alice'})
    runtime.subscribe('*',projection)
    try:
        result=runtime.call('data.graph',{})
        assert result.ok and result.data==data
        assert projection._receipt(result.call_id)['result']['data']==data
        assert not any(item['topic']=='subscriber.failed' for item in runtime.store.events(result.run_id))
        values=[event['payload'] for event in product.events(session['id']) if event['type']=='sources']
        assert len(values)==1
        assert len(encode(values[0]).encode())<=64*1024
        assert len(values[0]['sources'])<=100
        return values[0]
    finally:
        runtime.store.close();product.close()


def test_nested_199_long_resource_ids_persist_below_budget_and_keep_all_business_proof(tmp_path):
    service,resources=catalog(tmp_path,['t'*1900+str(i) for i in range(199)],namespace='n'*1900)
    data={'first':{'resources':resources[:99]},'second':{'resources':resources[99:]}}
    assert 700_000<len(encode(data).encode())<1_000_000
    result=projected(tmp_path,service,data)
    assert result['sources_truncated'] and result['sources_cap']==100
    assert result['sources_total_known'] is False and result['sources_total'] is None
    assert all(item['resource'] in resources for item in result['sources'])


def test_normal_100_sources_retain_exact_identity_labels_and_known_total(tmp_path):
    service,resources=catalog(tmp_path,['orders_'+str(i) for i in range(100)])
    result=projected(tmp_path,service,{'resources':resources})
    assert result['sources_truncated'] is False and result['sources_total_known'] is True
    assert result['sources_cap']==result['sources_total']==len(result['sources'])==100
    assert {item['resource'] for item in result['sources']}==set(resources)
    assert {item['label'] for item in result['sources']}=={'business.main.orders_'+str(i) for i in range(100)}


def test_unicode_source_labels_use_utf8_budget_without_cutting_resource_uris(tmp_path):
    names=['écriture_🙂_'+('é'*180)+str(i) for i in range(100)]
    service,resources=catalog(tmp_path,names)
    result=projected(tmp_path,service,{'resources':resources})
    assert result['sources_truncated'] and result['sources_total_known']
    assert result['sources_total']==100
    assert all(item['resource'] in resources for item in result['sources'])
    assert all(item['label'].startswith('business.main.écriture_🙂_') for item in result['sources'])
    assert all(item['label'].removeprefix('business.main.') in names for item in result['sources'])


def test_source_bounding_keeps_current_actor_source_filters(tmp_path):
    service,resources=catalog(tmp_path,['public','secret'],aliases=['allowed','private'])
    actor=KnowledgeContext('tenant','main','alice',frozenset({'allowed'}),frozenset({'knowledge.consult'}))
    with knowledge_scope(actor):result=projected(tmp_path,service,{'resources':resources})
    assert [item['resource'] for item in result['sources']]==resources[:1]
    assert result['sources_total_known'] and result['sources_total']==1
    assert 'private' not in json.dumps(result)
