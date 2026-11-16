"""Provider-neutral signal conservation and exploitation, without source I/O."""
from copy import deepcopy
from dataclasses import replace
import hashlib

import pytest

from harness.compat.canonical import CanonicalCompatibility
from harness.data import DataService
from harness.graph import Edge, GraphSnapshot, Node, Provenance
from harness.graph.signals import SIGNAL_KEY, validate_expressions, validate_signal


P = Provenance('fixture:generic-flow', method='observed')
WHEN = '2026-01-01T00:00:00Z'
FLOW = 'etl://workflow/pipelines/root'
CHILD = 'etl://workflow/pipelines/child'
READ = 'etl://workflow/operations/read'
LOOKUP = 'etl://workflow/operations/lookup'
PASS = 'etl://workflow/operations/pass'
WRITE = 'etl://workflow/operations/write'
TRIGGER = 'etl://workflow/operations/trigger'
RAW = 'data://warehouse/bronze/source'
SECOND = 'data://warehouse/bronze/lookup'
TARGET = 'data://warehouse/silver/target'


def signal(kind='transform', *, state='running', counts=False, origin='live'):
    value = {'version': 1, 'operation': {'kind': kind, 'implementation': 'GenericTransform',
        'enabled': True, 'validation': {'status': 'valid', 'messages': []}},
        'configuration': [{'name': 'Table Name', 'value': 'silver.target', 'kind': 'literal', 'status': 'observed'},
                          {'name': 'Password', 'value': None, 'kind': 'literal', 'status': 'redacted'}],
        'execution': {'state': state, 'origin': origin, 'observed_at': WHEN, 'metrics': []},
        'coverage': {'complete': True, 'omitted': [], 'unsupported': []}}
    if counts:
        value['execution']['metrics'] = [{'name': name+'_count', 'value': count, 'unit': 'count',
            'scope': 'descendants'} for name,count in [('running',4),('stopped',1),('disabled',2)]]
    return value


def expressions(*texts):
    return [{'language': 'sql', 'expression': text,
             'expression_sha256': hashlib.sha256(text.encode()).hexdigest(),
             'name': 'source SQL '+str(n), 'source_ref': 'fixture:property-'+str(n)}
            for n,text in enumerate(texts)]


def observation(connector='workflow'):
    nodes = [Node(RAW,'dataset','source','bronze',{'columns':[{'name':'id'}]},P),
             Node(SECOND,'dataset','lookup','bronze',{},P),
             Node(TARGET,'dataset','target','silver',{'columns':[{'name':'id'}]},P),
             Node(FLOW,'pipeline','Root',properties={SIGNAL_KEY:signal(counts=True)},provenance=P),
             Node(CHILD,'pipeline','Child',properties={SIGNAL_KEY:signal(counts=True)},provenance=P)]
    for identity,name,kind,sql in [
        (READ,'Reader','sql_read',('SELECT id FROM bronze.source','SELECT marker FROM bronze.source')),
        (LOOKUP,'Lookup','sql_read',('SELECT id FROM bronze.lookup',)),
        (PASS,'Pass-through','transform',()),(WRITE,'Writer','record_write',()),
        (TRIGGER,'Trigger','sql_read',('SELECT forbidden_source FROM external_trigger',))]:
        properties={SIGNAL_KEY:signal(kind),'external_id':name+'-native'}
        if sql:properties['expressions']=expressions(*sql)
        nodes.append(Node(identity,'operation',name,properties=properties,provenance=P))
    relations=[(FLOW,CHILD,'contains',{}),(CHILD,READ,'contains',{}),(CHILD,LOOKUP,'contains',{}),
        (CHILD,PASS,'contains',{}),(CHILD,WRITE,'contains',{}),(CHILD,TRIGGER,'contains',{}),
        (RAW,READ,'reads',{}),(SECOND,LOOKUP,'reads',{}),(WRITE,TARGET,'writes',{}),
        (READ,PASS,'lineage',{'data_transfer':True,'relationships':['success'],'name':'approved records'}),
        (LOOKUP,PASS,'lineage',{'data_transfer':True,'relationships':['success']}),
        (PASS,WRITE,'control',{'data_transfer':True,'relationships':['success'],SIGNAL_KEY:{'version':1}}),
        (TRIGGER,WRITE,'control',{'data_transfer':False,'relationships':['scheduled'],SIGNAL_KEY:{'version':1}})]
    edges=[Edge('urn:signal-edge:'+str(n),a,b,kind,properties,P) for n,(a,b,kind,properties) in enumerate(relations)]
    return GraphSnapshot(connector,connector+'-revision',WHEN,tuple(nodes),tuple(edges))


class MetadataOnly:
    capabilities=frozenset({'discover'})
    def __init__(self,name):self.name=name
    def discover(self):pytest.fail('A stored signal read cannot contact its source')


def adapter(tmp_path, *, extra=None):
    service=DataService(tmp_path/'catalog',connectors=[MetadataOnly('workflow')])
    service.ingest(observation().to_dict())
    if extra:
        service.connector_registry.bind(MetadataOnly(extra.connector));service.ingest(extra.to_dict())
    return CanonicalCompatibility(service)


def read(adapter,name,**arguments):
    result=adapter.call(name,arguments)
    assert result.ok,result.to_dict()
    return result.data


def test_writer_recovers_all_upstream_sql_properties_without_inventing_sql_on_writer(tmp_path):
    a=adapter(tmp_path)
    result=read(a,'etl_get_sql',table=TARGET)
    assert {r['sql'] for r in result['expressions']}=={
        'SELECT id FROM bronze.source','SELECT marker FROM bronze.source','SELECT id FROM bronze.lookup'}
    assert {r['operation_id'] for r in result['expressions']}=={READ,LOOKUP}
    assert all(r['writer_operation_id']==WRITE for r in result['expressions'])
    assert not any('forbidden_source' in r['sql'] for r in result['expressions'])
    assert {n['id'] for n in result['writer_flows'][0]['operations']}=={WRITE,PASS,READ,LOOKUP}
    assert not result['truncated']
    writer=read(a,'etl_inspect_processor',processor_id='Writer-native')
    assert writer['expressions']==[]
    assert writer['operation']['id']==WRITE
    assert writer['signal_observations'][0]['signal']['configuration'][0]['value']=='silver.target'
    assert len(writer['dependencies'])==3  # write plus data transfer and trigger, separately typed


def test_search_uses_all_sql_fields_typed_configuration_and_connections(tmp_path):
    a=adapter(tmp_path)
    found=read(a,'etl_search_sql',pattern='marker',table=TARGET)
    assert [item['operation']['id'] for item in found['matches']]==[READ]
    assert len(found['matches'][0]['expressions'])==2
    assert read(a,'etl_search',query='GenericTransform')['matches']
    connections=read(a,'etl_search',query='approved records')['connections']
    assert len(connections)==1 and connections[0]['properties']['relationships']==['success']
    inspected=read(a,'etl_inspect_flow',process_group=FLOW,max_depth=2)
    assert len(inspected['connections'])==4
    assert not inspected['connections_truncated']


def test_declared_transfers_preserve_branched_lineage_and_report_unsupported_semantics(tmp_path):
    sample=observation();nodes=[]
    for node in sample.nodes:
        if node.id==PASS:
            properties=node.to_dict()['properties']
            properties[SIGNAL_KEY]['coverage']={'complete':False,'unsupported':['An operation condition needs interpretation']}
            node=replace(node,properties=properties)
        nodes.append(node)
    service=DataService(tmp_path/'catalog',connectors=[MetadataOnly('workflow')])
    service.ingest(replace(sample,nodes=tuple(nodes)).to_dict())
    report=read(CanonicalCompatibility(service),'etl_lineage',table=TARGET)
    assert {node['id'] for node in report['upstream']['nodes']}=={RAW,SECOND,READ,LOOKUP,PASS,WRITE,TARGET}
    assert not report['truncated']
    assert report['upstream']['source_coverage']['status']=='incomplete'
    assert report['upstream']['source_coverage']['incomplete_resources']==[PASS]


def test_source_operation_cycles_and_missing_counts_remain_bounded_and_explicit(tmp_path):
    sample=observation();nodes=[]
    for node in sample.nodes:
        if node.id==FLOW:
            props=node.to_dict()['properties'];props[SIGNAL_KEY]['execution']['metrics'].pop()
            node=replace(node,properties=props)
        nodes.append(node)
    cycle=Edge('urn:cycle',PASS,READ,'lineage',{'data_transfer':True},P)
    service=DataService(tmp_path/'catalog',connectors=[MetadataOnly('workflow')])
    service.ingest(replace(sample,nodes=tuple(nodes),edges=(*sample.edges,cycle)).to_dict())
    a=CanonicalCompatibility(service)
    result=read(a,'etl_get_sql',table=TARGET)
    assert len(result['expressions'])==3 and not result['truncated']
    status=read(a,'etl_flow_status')
    root=next(flow for flow in status['flows'] if flow['flow']['id']==FLOW)
    assert root['runtime_state_counts']['counts']=={'running':4,'stopped':1,'disabled':None}
    assert root['runtime_state_counts']['status']=='partial'


def test_fresh_origin_in_persisted_signal_never_claims_a_live_read(tmp_path):
    stored=adapter(tmp_path)
    result=read(stored,'etl_inspect_processor',processor_id=READ)
    assert result['reported_runtime_state']=='running' and not result['is_live']
    assert result['execution_observations'][0]['observation_origin']=='live'
    fresh=CanonicalCompatibility(stored.service,fresh_snapshots={('workflow','workflow-revision')})
    assert read(fresh,'etl_inspect_processor',processor_id=READ)['is_live']
    status=read(fresh,'etl_flow_status')
    assert status['is_live']
    root=next(f for f in status['flows'] if f['flow']['id']==FLOW)
    assert root['runtime_state_counts']['counts']=={'running':4,'stopped':1,'disabled':2}
    assert root['runtime_state_counts']['scope']=='reported_descendants'
    assert 'must not be added' in status['aggregation_scope']
    assert root['is_root_flow']
    assert not next(f for f in status['flows'] if f['flow']['id']==CHILD)['is_root_flow']


def test_independent_conflicting_signals_and_recursive_counts_are_not_overwritten(tmp_path):
    second=observation('independent')
    changed=[]
    for node in second.nodes:
        if node.id in {FLOW,WRITE}:
            props=node.to_dict()['properties'];props[SIGNAL_KEY]['configuration'][0]['value']='different.table'
            props[SIGNAL_KEY]['execution']['state']='stopped'
            if node.id==FLOW:props[SIGNAL_KEY]['execution']['metrics'][0]['value']=9
            node=replace(node,properties=props)
        changed.append(node)
    a=adapter(tmp_path,extra=replace(second,nodes=tuple(changed)))
    result=read(a,'etl_inspect_processor',processor_id=WRITE)
    assert f'properties.{SIGNAL_KEY}' in result['operation']['conflicting_fields']
    assert {v['signal']['configuration'][0]['value'] for v in result['signal_observations']}=={
        'silver.target','different.table'}
    assert result['reported_runtime_state']=='conflicting'
    status=read(a,'etl_flow_status')
    root=next(f for f in status['flows'] if f['flow']['id']==FLOW)
    assert root['runtime_state_counts']['status']=='conflicting'
    assert root['runtime_state_counts']['counts'] is None


def test_alias_name_collision_is_ambiguous_instead_of_choosing_an_observer(tmp_path):
    a=adapter(tmp_path)
    original=observation('independent')
    nodes=tuple(replace(n,name='Writer-native') if n.id==READ else n for n in original.nodes)
    a.service.connector_registry.bind(MetadataOnly('independent'))
    a.service.ingest(replace(original,nodes=nodes).to_dict())
    result=a.call('etl_inspect_processor',{'processor_id':'Writer-native'})
    assert not result.ok and result.error.code=='ambiguous_resource'
    assert {n['id'] for n in result.error.details['candidates']}=={READ,WRITE}


@pytest.mark.parametrize('opaque_signal', ['abc', {'business': 'opaque', 'version': 73}])
def test_untyped_legacy_expression_property_is_not_reinterpreted_as_signal(tmp_path,opaque_signal):
    sample=observation()
    nodes=[]
    for n in sample.nodes:
        if n.id==READ:
            n=replace(n,properties={'language':'sql','expression':'SELECT legacy FROM bronze.source',
                                    'signal':opaque_signal,
                                    'expressions':'opaque application property'})
        nodes.append(n)
    service=DataService(tmp_path/'catalog',connectors=[MetadataOnly('workflow')])
    service.ingest(replace(sample,nodes=tuple(nodes)).to_dict())
    result=read(CanonicalCompatibility(service),'etl_get_sql',table=TARGET)
    assert any(x['sql']=='SELECT legacy FROM bronze.source' for x in result['expressions'])
    operation=read(CanonicalCompatibility(service),'etl_inspect_processor',processor_id=READ)
    assert operation['signal_observations']==[]
    assert service.graph_store.get_node(READ)['properties']['signal']==opaque_signal


@pytest.mark.parametrize('mutation',[
    lambda v:v.update(version=True),lambda v:v.update(version=2),lambda v:v.update(provider='opaque'),
    lambda v:v['execution'].update(state=[]),lambda v:v['execution'].update(origin='assumed'),
    lambda v:v['execution'].update(observed_at='2026-01-01'),
    lambda v:v['configuration'][1].update(value='NEVER_EXPOSE',status='observed'),
    lambda v:v['configuration'][0].update(value='postgresql://reader:NEVER_EXPOSE@host/db'),
    lambda v:v['configuration'][0].update(value='Bearer NEVER_EXPOSE'),
    lambda v:v['configuration'][0].update(value='https://service.invalid/path?access_token=NEVER_EXPOSE'),
    lambda v:v['configuration'][0].update(value='https://service.invalid/path?%74oken=NEVER_EXPOSE'),
    lambda v:v['configuration'][0].update(value='/path?token=NEVER_EXPOSE'),
    lambda v:v['configuration'][0].update(name='api.token',value='NEVER_EXPOSE'),
    lambda v:v['configuration'].append(deepcopy(v['configuration'][0])),
    lambda v:v['execution'].update(metrics=[{'name':'count','value':True,'unit':'count','scope':'self'}]),
    lambda v:v['execution'].update(metrics=[{'name':'count','value':-1,'unit':'count','scope':'self'}]),
    lambda v:v['execution'].update(metrics=[{'name':'count','value':float('nan'),'unit':'count','scope':'self'}]),
])
def test_signal_contract_rejects_collisions_secrets_and_unsupported_versions(mutation):
    value=signal();mutation(value)
    with pytest.raises(ValueError) as error:validate_signal(value)
    assert 'NEVER_EXPOSE' not in str(error.value)


def test_expressions_validate_integrity_and_keep_same_sql_under_distinct_source_fields():
    value=expressions('SELECT id FROM source','SELECT id FROM source')
    assert len(validate_expressions(value))==2
    bad=deepcopy(value);bad[0]['expression_sha256']='0'*64
    with pytest.raises(ValueError,match='does not match'):validate_expressions(bad)
    value[0]['role']='precondition';value[1]['role']='result'
    assert [x['role'] for x in validate_expressions(value)]==['precondition','result']


def test_multi_expression_bound_is_reported_instead_of_silent_omission(tmp_path):
    sample=observation();nodes=[]
    for node in sample.nodes:
        if node.id==READ:
            props=node.to_dict()['properties']
            props['expressions']=expressions(*(f'SELECT {n} AS value FROM bronze.source' for n in range(60)))
            props['expressions'][0]['role']='precondition'
            props['expressions'][1]['role']='result'
            node=replace(node,properties=props)
        nodes.append(node)
    service=DataService(tmp_path/'catalog',connectors=[MetadataOnly('workflow')])
    service.ingest(replace(sample,nodes=tuple(nodes)).to_dict())
    report=read(CanonicalCompatibility(service),'etl_inspect_processor',processor_id=READ)
    assert len(report['expressions'])==50 and report['truncated']
    assert report['expressions'][0]['expression_role']=='precondition'
    assert report['expressions'][1]['expression_role']=='result'


def test_noncredential_token_count_configuration_remains_usable():
    value=signal()
    value['configuration'].append({'name':'token_count','value':100,'kind':'literal','status':'observed'})
    assert validate_signal(value)['configuration'][-1]['value']==100


@pytest.mark.parametrize(('name','args'),[
    ('etl_lineage',{'table':TARGET,'max_depth':26}),
    ('etl_inspect_flow',{'process_group':FLOW,'max_depth':6}),
    ('etl_search',{'query':'  '}),('etl_trace_column',{'table':TARGET,'column':''}),
    ('etl_search_sql',{'pattern':'x'*4097}),
])
def test_request_semantics_are_validated_before_a_possible_connector_observation(name,args):
    with pytest.raises(ValueError):CanonicalCompatibility.validate_request(name,args)
