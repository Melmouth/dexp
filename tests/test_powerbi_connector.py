"""Semantic definitions are observed end to end; no engine or source needed."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from harness.compat.canonical import CanonicalCompatibility
from harness.connectors import default_registry
from harness.connectors.composite import CompositeConnector, write_bundle
from harness.connectors.dax import observe_references
from harness.connectors.powerbi import PowerBIConnector, export_project
from harness.data import DataService
from harness.data.sources import resource_id
from harness.graph import Node, Edge, GraphSnapshot, Provenance, SIGNAL_KEY
from harness.graph.signals import validate_signal


MAPPINGS = [{"database": "warehouse", "schema": "mart", "source": "warehouse"}]
T = "2026-01-01T00:00:00Z"


def model():
    return {"name": "Finance", "compatibilityLevel": 1600, "model": {"tables": [
        {"name": "Invoice Items", "columns": [{"name": "amount", "dataType": "decimal"}, {"name": "supplier_id"}],
         "measures": [{"name": "Net Amount", "expression": "SUM('Invoice Items'[amount])"},
                      {"name": "Double Amount", "expression": "[Net Amount] * 2", "kpi": {
                          "targetExpression": "100", "statusExpression": "IF([Double Amount] > 100, 1, -1)"}}],
         "partitions": [{"name": "Invoices", "source": {"type": "m", "expression":
             'let Source = PostgreSQL.Database("db.example", "warehouse"), Navigation = Source{[Schema="mart",Item="invoices"]}[Data] in Navigation'}}]},
        {"name": "Suppliers", "columns": [{"name": "id"}], "partitions": []}],
        "relationships": [{"name": "Invoices Suppliers", "fromTable": "Invoice Items", "fromColumn": "supplier_id",
                            "toTable": "Suppliers", "toColumn": "id", "isActive": False,
                            "crossFilteringBehavior": "bothDirections"}]}}


def connector(tmp_path, payload=None, include_code=True):
    path = tmp_path / "model.bim"
    path.write_text(json.dumps(payload if payload is not None else model()))
    return PowerBIConnector("etl", path, mappings=MAPPINGS, include_code=include_code)


def column_model(query=None, *, source_column='amount'):
    payload=model()
    table=payload['model']['tables'][0]
    table['columns']=[{'name':'Shown Amount','sourceColumn':source_column,'dataType':'decimal'}]
    table['measures']=[{'name':'Total','expression':"SUM('Invoice Items'[Shown Amount])"}]
    payload['model']['tables']=[table]
    payload['model']['relationships']=[]
    if query is not None:
        payload['model']['dataSources']=[{'name':'Warehouse','connectionDetails':{
            'protocol':'postgresql','address':{'database':'warehouse'}}}]
        table['partitions']=[{'name':'Invoices','source':{
            'type':'query','dataSource':'Warehouse','query':query}}]
    return payload


def column_trace(tmp_path,payload):
    service=DataService(tmp_path/'catalog',connectors=[connector(tmp_path,payload)])
    service.refresh('etl')
    result=CanonicalCompatibility(service).call('etl_trace_column',{
        'table':resource_id('etl','powerbi.Finance.tables','Invoice Items'),'column':'Shown Amount'})
    assert result.ok,result.to_dict()
    return result.data


@pytest.mark.parametrize('query,source_column,physical',[
    (None,'amount','column://warehouse/mart/invoices/amount'),
    ('SELECT amount FROM mart.invoices','amount','column://warehouse/mart/invoices/amount'),
    ('SELECT i.amount AS renamed FROM mart.invoices AS i','renamed','column://warehouse/mart/invoices/amount'),
    ('SELECT AMOUNT FROM MART.INVOICES','amount','column://warehouse/mart/invoices/amount'),
    ('SELECT * FROM mart.invoices','amount','column://warehouse/mart/invoices/amount'),
    ('SELECT i.* FROM mart.invoices i','amount','column://warehouse/mart/invoices/amount'),
    ('SELECT i."Amount €" AS "Displayed Value" FROM mart."Fact Items" i','Displayed Value',
     'column://warehouse/mart/Fact%20Items/Amount%20%E2%82%AC'),
    ("SELECT amount FROM mart.invoices WHERE posting_date >= DATE '2026-05-01' ORDER BY amount LIMIT 10",
     'amount','column://warehouse/mart/invoices/amount'),
])
def test_literal_partition_source_column_identity_and_rename_reach_the_physical_column(tmp_path,query,source_column,physical):
    report=column_trace(tmp_path,column_model(query,source_column=source_column))
    assert report['column_lineage_status']=='recorded'
    assert report['column_lineage_methods']==['declared']
    assert physical in {node['id'] for node in report['column_lineage']['nodes']}
    (edge,)=report['column_lineage']['edges']
    assert edge['properties']['derivation']=='identity_projection'
    assert edge['properties']['measurement_status']=='not_measured'
    config=edge['properties']['signal']['configuration'][0]['value']
    assert config['source_data_executed'] is False and config['physical_schema_verified'] is False
    assert edge['properties']['via_operations']


@pytest.mark.parametrize('query',[
    'SELECT amount*2 AS amount FROM mart.invoices',
    'SELECT CAST(amount AS numeric) AS amount FROM mart.invoices',
    'SELECT amount AS amount, supplier_id AS amount FROM mart.invoices',
    'SELECT * , amount AS amount FROM mart.invoices',
    'SELECT i.amount FROM mart.invoices i JOIN mart.suppliers s ON i.supplier_id=s.id',
    'SELECT i.amount FROM mart.invoices i JOIN mart.invoices j ON i.id=j.id',
    'SELECT amount FROM mart.invoices UNION ALL SELECT amount FROM mart.other',
    'WITH x AS (SELECT amount FROM mart.invoices) SELECT amount FROM x',
    'SELECT SUM(amount) AS amount FROM mart.invoices',
    'SELECT amount FROM mart.invoices GROUP BY amount',
    'SELECT wrong.amount FROM mart.invoices i',
    'SELECT amount FROM invoices',
    'SELECT amount AS "AMOUNT" FROM mart.invoices',
    'SELECT amount FROM mart.generate_series(1, 2)',
    'SELECT amount INTO mart.output FROM mart.invoices',
    'SELECT other.invoices.* FROM mart.invoices',
])
def test_calculated_ambiguous_or_unresolved_partition_queries_do_not_invent_column_identity(tmp_path,query):
    report=column_trace(tmp_path,column_model(query))
    assert report['column_observed']
    assert report['column_lineage_status']=='unavailable'
    assert report['column_lineage']['edges']==[]
    semantic=report['column_lineage']['nodes'][0]
    assert semantic['properties']['signal_summary']['coverage']['complete'] is False


@pytest.mark.parametrize('mutation',['missing_source','calculated','unknown_dialect','mixed_partition',
    'different_table','different_column','invalid_m_case','m_transform','m_escape'])
def test_source_column_requires_an_explicit_consistent_literal_binding_for_every_partition(tmp_path,mutation):
    payload=column_model('SELECT amount FROM mart.invoices')
    table=payload['model']['tables'][0]
    if mutation=='missing_source':table['columns'][0].pop('sourceColumn')
    if mutation=='calculated':table['columns'][0].update(type='calculated',expression='1')
    if mutation=='unknown_dialect':payload['model']['dataSources'][0]['connectionDetails'].pop('protocol')
    if mutation in {'mixed_partition','different_table','different_column'}:
        second=deepcopy(table['partitions'][0]);second['name']='Other'
        second['source']['query']={
            'mixed_partition':'SELECT amount * 2 AS amount FROM mart.invoices',
            'different_table':'SELECT amount FROM mart.other',
            'different_column':'SELECT tax AS amount FROM mart.invoices'}[mutation]
        table['partitions'].append(second)
    if mutation.startswith('m_') or mutation=='invalid_m_case':
        payload=column_model();source=payload['model']['tables'][0]['partitions'][0]['source']
        if mutation=='invalid_m_case':source['expression']=source['expression'].replace('in Navigation','in navigation')
        if mutation=='m_transform':source['expression']=source['expression'].replace('in Navigation',
            'in Table.TransformColumns(Navigation, {{"amount", each _ * 2}})')
        if mutation=='m_escape':source['expression']=source['expression'].replace('mart','ma#(0072)t')
    assert column_trace(tmp_path,payload)['column_lineage_status']=='unavailable'


def test_identical_source_partitions_preserve_each_condition_without_claiming_row_identity(tmp_path):
    payload=column_model("SELECT amount FROM mart.invoices WHERE posting_date < '2026-06-01'")
    table=payload['model']['tables'][0]
    second=deepcopy(table['partitions'][0]);second['name']='Later'
    second['source']['query']="SELECT amount FROM mart.invoices WHERE posting_date >= '2026-06-01'"
    table['partitions'].append(second)
    con=connector(tmp_path,payload)
    snapshot=con.discover()
    (lineage,)=tuple(edge for edge in snapshot.edges if edge.kind=='lineage')
    assert len(lineage.properties['via_operations'])==2
    parts=[node for node in snapshot.nodes if node.properties.get('resource_type')=='semantic_partition']
    assert len(parts)==2
    for part in parts:
        assert part.properties[SIGNAL_KEY]['configuration'][0]['value']['row_conditions']==('where',)
        assert part.properties['expressions'][0]['expression'] in {
            table['partitions'][0]['source']['query'],second['source']['query']}


def test_column_bindings_preserve_source_permissions_and_never_offer_a_query_capability(tmp_path):
    from harness.access import SourceAccessPolicy
    from harness.compat import LegacyBridge
    from harness.core import Registry,Runtime
    con=connector(tmp_path,column_model())
    gate=SourceAccessPolicy({'warehouse':'production'})
    service=DataService(tmp_path/'catalog',connectors=[con],access_policy=gate)
    assert not gate.allowed('warehouse')
    service.refresh('etl')
    registry=Registry();LegacyBridge(tmp_path/'public',data_service=service).register(registry)
    runtime=Runtime(registry,grants=())
    try:
        denied=runtime.call('legacy.etl_trace_column',{'table':'data://etl/powerbi.Finance.tables/Invoice%20Items',
                                                    'column':'Shown Amount'})
        assert not denied.ok and denied.error.code=='permission_denied'
        assert con.capabilities==frozenset({'discover'}) and not gate.allowed('warehouse')
        assert gate.active is False
    finally:runtime.store.close()


@pytest.mark.parametrize('physical_first',[False,True])
def test_powerbi_binding_composes_with_the_same_observed_physical_column_identity(tmp_path,physical_first):
    pbi=connector(tmp_path,column_model()).path
    physical='data://warehouse/mart/invoices';column='column://warehouse/mart/invoices/amount'
    provenance=Provenance('fixture:physical-catalogue','observed')
    observation=GraphSnapshot('etl','catalogue',T,(
        Node(physical,'dataset','invoices','mart',provenance=provenance),
        Node(column,'column','amount','mart',{'dataset':physical,'type':'numeric','nullable':False},provenance)),
        (Edge('urn:test:physical-column',physical,column,'contains',provenance=provenance),))
    source=tmp_path/'physical.json';source.write_text(observation.canonical_json())
    components=[{'id':'semantic','settings':{'driver':'powerbi','mappings':MAPPINGS},'artifacts':{'location':pbi}},
                {'id':'physical','settings':{'driver':'snapshot'},'artifacts':{'location':source}}]
    if physical_first:components.reverse()
    bundle=tmp_path/'bundle.json';write_bundle(bundle,components,observed_at=T)
    con=CompositeConnector('etl',bundle);snapshot=con.discover()
    merged=next(node for node in snapshot.nodes if node.id==column)
    assert merged.properties['dataset']==physical and merged.properties['type']=='numeric'
    assert len(merged.properties['component_observations'])==2
    assert {item['provenance']['method'] for item in merged.properties['component_observations']}=={'observed','declared'}
    assert not merged.properties.get('external_reference')
    service=DataService(tmp_path/'catalog',connectors=[con]);service.refresh('etl')
    value=CanonicalCompatibility(service).call('etl_trace_column',{
        'table':'data://etl/powerbi.Finance.tables/Invoice%20Items','column':'Shown Amount'})
    assert value.ok and value.data['column_lineage_status']=='recorded'
    (edge,)=value.data['column_lineage']['edges']
    assert edge['provenance']['method']=='declared'
    assert edge['properties']['via_operations'][0] in {node.id for node in snapshot.nodes if node.kind=='operation'}


def test_literal_binding_does_not_publish_partition_code_without_opt_in(tmp_path):
    query="SELECT amount AS renamed FROM mart.invoices WHERE private_flag='unpublished literal'"
    con=connector(tmp_path,column_model(query,source_column='renamed'),include_code=False)
    snapshot=con.discover()
    assert any(edge.kind=='lineage' for edge in snapshot.edges)
    assert 'unpublished literal' not in snapshot.canonical_json()
    assert all('expressions' not in node.properties for node in snapshot.nodes)


def test_measure_and_kpi_literal_column_references_read_the_bound_semantic_column(tmp_path):
    payload=column_model()
    payload['model']['tables'][0]['measures'][0]['kpi']={
        'statusExpression':"IF(SUM('Invoice Items'[Shown Amount]) > 0, 1, -1)"}
    snapshot=connector(tmp_path,payload).discover()
    semantic='column://etl/powerbi.Finance.tables/Invoice%20Items/Shown%20Amount'
    readers={edge.target for edge in snapshot.edges if edge.kind=='reads' and edge.source==semantic}
    assert {node.properties['resource_type'] for node in snapshot.nodes if node.id in readers}=={'measure','kpi'}


def test_query_partition_does_not_redirect_its_datasource_to_another_database(tmp_path):
    payload=column_model('SELECT amount FROM other.mart.invoices')
    source=connector(tmp_path,payload).path
    con=PowerBIConnector('etl',source,mappings=MAPPINGS+[
        {'database':'other','schema':'mart','source':'other'}])
    snapshot=con.discover()
    assert not any(edge.kind=='lineage' for edge in snapshot.edges)
    column=next(node for node in snapshot.nodes if node.kind=='column')
    assert 'cross_database_partition_column_binding_not_supported' in column.properties[SIGNAL_KEY]['coverage']['unsupported']


def test_native_tmsl_dax_kpi_and_relationships_keep_observed_authority(tmp_path):
    con = connector(tmp_path)
    snapshot = con.discover()
    operations = {node.name: node for node in snapshot.nodes if node.kind == "operation"}
    assert operations["Net Amount"].properties['expressions'][0]['language'] == 'dax'
    assert all(node.provenance.method == 'declared' for node in snapshot.nodes)
    assert operations['Net Amount'].properties[SIGNAL_KEY]['coverage']['complete']
    assert operations['Double Amount'].properties['dax_dependencies']['measures'] == (('Invoice Items', 'Net Amount'),)
    assert any(node.properties.get('resource_type') == 'kpi' for node in snapshot.nodes)
    relation = next(edge for edge in snapshot.edges if edge.kind == 'join')
    assert relation.properties['is_active'] is False
    assert relation.properties['cross_filtering_behavior'] == 'bothDirections'
    assert relation.properties['measurement_status'] == 'not_measured'
    assert 'data://warehouse/mart/invoices' in {node.id for node in snapshot.nodes}
    service = DataService(tmp_path/'state', connectors=[con])
    service.refresh('etl')
    service.refresh('etl')  # Collection timestamps cannot reuse an incompatible snapshot ID.
    bridge = CanonicalCompatibility(service)
    value = resource_id('etl', 'powerbi.Finance.values.Invoice Items', 'Double Amount')
    response = bridge.call('etl_get_sql', {'table': value})
    assert response.ok, response.to_dict()
    record = response.data['expressions'][0]
    assert record['code'] == '[Net Amount] * 2' and record['language'] == 'dax'
    assert record['sql'] == '' and record['source_sql_executed'] is False and record['source_code_executed'] is False
    assert response.data['scope_sql']['sql_presence'] == 'not_recorded_in_scope'
    assert response.data['scope_code']['languages'] == ['dax']
    assert bridge.call('etl_search_sql', {'pattern': 'Net Amount'}).data['matches'] == []
    lineage = bridge.call('etl_lineage', {'table': value})
    assert lineage.ok, lineage.to_dict()
    assert 'data://warehouse/mart/invoices' in json.dumps(lineage.data)
    flow=next(node.id for node in snapshot.nodes if node.kind=='pipeline')
    inspected=bridge.call('etl_inspect_flow',{'process_group':flow})
    assert inspected.ok,inspected.to_dict()
    relationship=inspected.data['relationships'][0]['properties']
    assert relationship['from_column']=='supplier_id' and relationship['to_column']=='id'
    assert relationship['is_active'] is False and relationship['cross_filtering_behavior']=='bothDirections'


@pytest.mark.parametrize('expression,columns,measures,tables,gaps', [
    ('SUM(\'Invoice Items\'[amount]) + [Net Amount] // [missing]\n + 1', [('Invoice Items','amount')], [('Invoice Items','Net Amount')], [], []),
    ('IF("[not a reference]" = "x", [Net Amount], 0) /* X[bad] */', [], [('Invoice Items','Net Amount')], [], []),
    ('COUNTROWS(\'Invoice Items\')', [], [], ['Invoice Items'], []),
    ('VAR X = [Net Amount] RETURN X * 2', [], [('Invoice Items','Net Amount')], [], []),
    ('SELECTEDMEASURE() + [Net Amount]', [], [('Invoice Items','Net Amount')], [], ['unsupported_function:SELECTEDMEASURE']),
    ('SUM(Unknown[amount])', [], [], [], ['unknown_table:Unknown']),
    ('[missing]', [], [], [], ['unknown_member:[missing]']),
    ('SUMX(\'Invoice Items\', [amount])', [], [], ['Invoice Items'], ['unqualified_column_context:amount']),
    ('"unterminated', [], [], [], ['Unterminated DAX quoted token']),
])
def test_literal_reference_observer(expression, columns, measures, tables, gaps):
    observed = observe_references(expression, tables={'Invoice Items':['amount']},
                                  measures={'Net Amount':'Invoice Items'}, home_table='Invoice Items')
    assert list(observed.columns) == columns
    assert list(observed.measures) == measures
    assert list(observed.tables) == tables
    assert list(observed.unsupported) == gaps


def test_cycles_and_dynamic_context_remain_explicit_gaps(tmp_path):
    payload = model()
    measures = payload['model']['tables'][0]['measures']
    measures[0]['expression'] = '[Double Amount]'
    measures[1]['expression'] = '[Net Amount] + SELECTEDMEASURE()'
    snapshot = connector(tmp_path, payload).discover()
    for node in snapshot.nodes:
        if node.name in {'Net Amount','Double Amount'} and node.kind == 'operation':
            assert 'cyclic_expression_dependency' in node.properties[SIGNAL_KEY]['coverage']['unsupported']
            assert not node.properties[SIGNAL_KEY]['coverage']['complete']


@pytest.mark.parametrize('mutation', ['table_case','column_case','global_measure','member_collision','bad_relationship'])
def test_model_identity_collisions_and_invalid_relationships_fail_closed(tmp_path, mutation):
    payload = model()
    table = payload['model']['tables'][0]
    if mutation == 'table_case': payload['model']['tables'].append({'name':'invoice ITEMS'})
    if mutation == 'column_case': table['columns'].append({'name':'AMOUNT'})
    if mutation == 'global_measure': payload['model']['tables'][1]['measures'] = [{'name':'NET amount','expression':'1'}]
    if mutation == 'member_collision': table['columns'].append({'name':'Net Amount'})
    if mutation == 'bad_relationship': payload['model']['relationships'][0]['toColumn'] = 'not_present'
    with pytest.raises(ValueError): connector(tmp_path, payload).discover()


def test_model_source_credentials_are_never_projected_and_code_is_opt_in(tmp_path):
    payload = model()
    payload['model']['dataSources'] = [{'name':'Private','connectionString':'Password=DO_NOT_EXPORT'}]
    payload['model']['roles'] = [{'name':'Private','members':[{'memberName':'DO_NOT_EXPORT'}]}]
    snapshot = connector(tmp_path, payload, include_code=False).discover()
    serialized = snapshot.canonical_json()
    assert 'DO_NOT_EXPORT' not in serialized
    assert all('expressions' not in node.properties for node in snapshot.nodes)
    payload['model']['tables'][0]['measures'][0]['expression'] = '"https://user:password@example.org"'
    with pytest.raises(ValueError, match='credential'): connector(tmp_path, payload).discover()


def test_factory_validation_and_resolution_do_not_read_source(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs): raise AssertionError('Source accessed during construction')
    monkeypatch.setattr(Path,'open', forbidden)
    monkeypatch.setattr(Path,'is_file', forbidden)
    registry = default_registry()
    for driver in ('powerbi','composite'):
        settings = {'driver':driver,'location':'missing'}
        con = registry.create('etl', settings, tmp_path)
        assert con.capabilities == frozenset({'discover'})
        resolved = registry.resolve_settings('etl',settings,tmp_path)
        assert resolved['location'] == str(tmp_path/'missing')


def test_identity_distinguishes_origins_and_survives_frozen_capture(tmp_path):
    from harness.connectors.identity import source_identity
    for cls in (PowerBIConnector,CompositeConnector):
        first=cls('etl',tmp_path/'one.json')
        second=cls('etl',tmp_path/'two.json')
        assert source_identity(first)!=source_identity(second)
        assert source_identity(first.with_artifacts({'location':tmp_path/'capture.json'}))==source_identity(first)


@pytest.mark.parametrize('template',['powerbi','composite'])
def test_operator_templates_initialize_only_metadata_without_inference(tmp_path,template):
    from harness.product.connector_templates import prepare_workspace
    from harness.product_admin import initialize_catalog
    source=connector(tmp_path).path
    if template=='composite':
        bundle=tmp_path/'bundle.json'
        write_bundle(bundle,[{'id':'semantic','settings':{'driver':'powerbi','mappings':MAPPINGS},
                              'artifacts':{'location':source}}],observed_at=T)
        source=bundle
    output=tmp_path/'workspace'
    result=prepare_workspace(template=template,source=source,source_name='etl',output=output,
                             mapping=[('warehouse','mart','warehouse')] if template=='powerbi' else ())
    assert result['models_called']==0 and not result['sources_collected']
    fragment=json.loads((output/'workspace.json').read_text())
    server=tmp_path/'server.json'
    server.write_text(json.dumps({'state':str(tmp_path/'product'),'issuer':'https://identity.example.invalid',
                                 'audience':'fixture','jwks_url':'https://identity.example.invalid/jwks',
                                 'workspaces':[fragment]}))
    report=initialize_catalog(server,'business',confirm_source_access=True)
    assert report['initialized'] and report['models_called']==0


def test_closed_pbip_export_excludes_cache_and_retains_native_tmsl(tmp_path):
    root = tmp_path/'project'
    folder = root/'Finance.SemanticModel'
    folder.mkdir(parents=True)
    (folder/'model.bim').write_text(json.dumps(model()))
    (folder/'definition.pbism').write_text('{"version":"1.0"}')
    (folder/'.pbi').mkdir()
    (folder/'.pbi'/'cache.abf').write_text('PRIVATE_CACHE')
    path = tmp_path/'semantic.json'
    export_project(root,path)
    assert 'PRIVATE_CACHE' not in path.read_text()
    con = PowerBIConnector('etl',path,mappings=MAPPINGS,include_code=True)
    assert any(node.name == 'Net Amount' for node in con.discover().nodes)


def test_tmdl_subset_exposes_dax_and_reports_unsupported_source(tmp_path):
    package = {'format':'powerbi-project-1','files':{'definition/tables/Sales.tmdl':
        "table Sales\n\tcolumn Amount\n\t\tdataType: decimal\n\tmeasure Total = SUM(Sales[Amount])\n\t\tformatString: #,0.00\n\tpartition Sales = m\n\t\tmode: import\n"}}
    path = tmp_path/'semantic.json'
    path.write_text(json.dumps(package))
    snapshot = PowerBIConnector('etl',path,include_code=True).discover()
    operation = next(node for node in snapshot.nodes if node.name == 'Total')
    assert operation.properties['expressions'][0]['expression'].strip() == 'SUM(Sales[Amount])'
    pipeline = next(node for node in snapshot.nodes if node.kind == 'pipeline')
    assert not pipeline.properties[SIGNAL_KEY]['coverage']['complete']


def test_dax_pagination_remains_pinned_to_language_and_original_hash(tmp_path):
    payload = model()
    text = "[Net Amount] + 1 /*" + ' observed definition '*6000 + '*/'
    payload['model']['tables'][0]['measures'][1]['expression'] = text
    con = connector(tmp_path,payload)
    service = DataService(tmp_path/'state',connectors=[con])
    service.refresh('etl')
    bridge = CanonicalCompatibility(service)
    table = resource_id('etl','powerbi.Finance.values.Invoice Items','Double Amount')
    first = bridge.call('etl_get_sql',{'table':table}).data['expressions'][0]
    assert first['code_truncated'] and first['code_continuation']
    pieces=[first['code']]
    while first.get('code_continuation'):
        response=bridge.call('etl_inspect_processor',first['code_continuation']['arguments'])
        assert response.ok,response.to_dict()
        first=response.data['expressions'][0]
        assert first['language']=='dax' and first['sql']==''
        pieces.append(first['code'])
    assert ''.join(pieces)==text
    assert first['sha256']==hashlib.sha256(text.encode()).hexdigest()


def test_composite_links_actual_transfers_dbt_and_kpi_with_one_source(tmp_path):
    from test_dbt_connector import manifest
    native = model()
    pbi = connector(tmp_path,native).path
    dbt = manifest()
    dbt['nodes']['model.example.orders']['alias']='invoices'
    dbt_path=tmp_path/'manifest.json'
    dbt_path.write_text(json.dumps(dbt))
    raw='data://landing/raw/sales%20orders'
    bronze='data://bronze/bronze/raw_api_record'
    operation='etl://etl/operations/transfer'
    p=Provenance('fixture:recorded-transfer','observed')
    snapshot=GraphSnapshot('etl','transfer-v1',T,(
        Node(raw,'dataset','sales orders','raw',provenance=p),
        Node(bronze,'dataset','raw_api_record','bronze',provenance=p),
        Node(operation,'operation','Copy source records',provenance=p)),(
        Edge('urn:transfer:reads',bronze,operation,'reads',provenance=p),
        Edge('urn:transfer:writes',operation,raw,'writes',provenance=p)))
    transfers=tmp_path/'transfers.json'
    transfers.write_text(snapshot.canonical_json())
    bundle=tmp_path/'bundle.json'
    from test_dbt_connector import MAPPINGS as DBT_MAPPINGS
    mappings=deepcopy(DBT_MAPPINGS)
    mappings[1]['source']='warehouse'
    write_bundle(bundle,[
        {'id':'dbt','settings':{'driver':'dbt','mappings':mappings,'include_sql':True},'artifacts':{'location':dbt_path}},
        {'id':'transfers','settings':{'driver':'snapshot'},'artifacts':{'location':transfers}},
        {'id':'semantic','settings':{'driver':'powerbi','mappings':MAPPINGS,'include_code':True},'artifacts':{'location':pbi}},
    ],observed_at=T)
    con=CompositeConnector('etl',bundle)
    first,replay=con.discover(),con.discover()
    assert first.canonical_json()==replay.canonical_json()
    assert len({n.id for n in first.nodes})==len(first.nodes)
    service=DataService(tmp_path/'state',connectors=[con])
    service.refresh('etl')
    service.refresh('etl')
    bridge=CanonicalCompatibility(service)
    target=resource_id('etl','powerbi.Finance.values.Invoice Items','Double Amount')
    lineage=bridge.call('etl_lineage',{'table':target,'max_depth':12})
    assert lineage.ok,lineage.to_dict()
    assert bronze in json.dumps(lineage.data)
    assert service.connector_registry.get('etl') is con


@pytest.mark.parametrize('mutation',['checksum','outside_path','recursive','live','duplicate'])
def test_composite_rejects_escape_tamper_and_non_artifact_capabilities(tmp_path,mutation):
    pbi=connector(tmp_path).path
    path=tmp_path/'bundle.json'
    write_bundle(path,[{'id':'semantic','settings':{'driver':'powerbi','mappings':MAPPINGS},'artifacts':{'location':pbi}}],observed_at=T)
    bundle=json.loads(path.read_text())
    member=bundle['components'][0]
    if mutation=='checksum':member['artifacts']['location']['sha256']='0'*64
    if mutation=='outside_path':member['settings']['location']='/private/file'
    if mutation=='recursive':member['settings']={'driver':'composite'}
    if mutation=='live':member['settings']={'driver':'sqlite'}
    if mutation=='duplicate':bundle['components'].append(deepcopy(member))
    path.write_text(json.dumps(bundle))
    with pytest.raises(ValueError):CompositeConnector('etl',path).discover()


def test_generic_execution_history_is_bounded_validated_and_visible_in_flow_status(tmp_path):
    history=[{'run_id':f'job-{i}','state':'completed','started_at':T,'finished_at':T,
              'metrics':[{'name':'rows_transferred','value':i,'unit':'rows','scope':'self'}]} for i in range(20)]
    signal={'version':1,'execution':{'state':'completed','observed_at':T,'origin':'artifact','history':history}}
    assert len(validate_signal(signal)['execution']['history'])==20
    from test_canonical_compat import snapshot, ingest, FLOW
    observation=snapshot()
    from dataclasses import replace
    observation=replace(observation,nodes=tuple(replace(node,properties={SIGNAL_KEY:signal}) if node.id==FLOW else node
                                                for node in observation.nodes))
    service=DataService(tmp_path/'state')
    ingest(service,observation)
    bridge=CanonicalCompatibility(service)
    result=bridge.call('etl_inspect_flow',{'process_group':FLOW})
    assert result.ok,result.to_dict()
    assert len(result.data['execution']['execution_observations'][0]['history'])==20
    bad=deepcopy(signal)
    bad['execution']['history']*=7
    with pytest.raises(ValueError):validate_signal(bad)
    bad=deepcopy(signal)
    bad['execution']['history'][1]['run_id']='job-0'
    with pytest.raises(ValueError):validate_signal(bad)


def test_closed_delivery_captures_all_components_before_origin_changes(tmp_path):
    from datetime import datetime,timedelta,timezone
    from types import SimpleNamespace
    from harness.data.file_delivery import frozen_delivery
    original=connector(tmp_path).path
    bundle=tmp_path/'metadata.bundle.json'
    write_bundle(bundle,[{'id':'semantic','settings':{'driver':'powerbi','mappings':MAPPINGS,'include_code':True},
                          'artifacts':{'location':original}}],observed_at=T)
    now=datetime.now(timezone.utc)
    receipt=tmp_path/'metadata.receipt.json'
    receipt.write_text(json.dumps({'schema_version':1,'head_checked_at':now.isoformat(),
                                  'expires_at':(now+timedelta(seconds=60)).isoformat(),
                                  'artifacts':{bundle.name:hashlib.sha256(bundle.read_bytes()).hexdigest()}}))
    policy=SimpleNamespace(delivery_location=bundle,delivery_run_results=None,delivery_receipt=receipt,max_age_seconds=60)
    con=CompositeConnector('etl',bundle)
    expected=con.discover().canonical_json()
    with frozen_delivery(con,policy) as (frozen,attestation):
        bundle.write_text('{}')
        original.write_text('{}')
        assert frozen.discover().canonical_json()==expected
        assert attestation['artifacts']
    with pytest.raises(ValueError,match='receipt'): 
        with frozen_delivery(con,policy):pass


def test_composition_survives_duplicate_project_ids_and_exposes_declaration_conflicts(tmp_path):
    p=Provenance('fixture:declared','declared')
    dataset='data://warehouse/mart/invoices'
    operation='etl://etl/operations/same-id'
    components=[]
    for i in range(2):
        snapshot=GraphSnapshot('etl',str(i),T,(
            Node(dataset,'dataset','invoices','mart',{'columns':[{'name':'amount','type':'decimal' if i==0 else 'string'}]},p),
            Node(operation,'operation','Same native ID',properties={
                'language':'sql','expression':operation,
                'expression_sha256':hashlib.sha256(operation.encode()).hexdigest()},provenance=p)),
            (Edge('urn:shared:edge',operation,dataset,'writes',provenance=p),))
        path=tmp_path/f'producer-{i}.json'
        path.write_text(snapshot.canonical_json())
        components.append({'id':f'component-{i}','settings':{'driver':'snapshot'},'artifacts':{'location':path}})
    bundle=tmp_path/'bundle.json'
    write_bundle(bundle,components,observed_at=T)
    con=CompositeConnector('etl',bundle)
    snapshot=con.discover()
    assert len([node for node in snapshot.nodes if node.kind=='operation'])==2
    assert all(node.properties['expression']==operation for node in snapshot.nodes if node.kind=='operation')
    merged=next(node for node in snapshot.nodes if node.kind=='dataset')
    assert merged.properties['declaration_conflicts']==('columns',)
    assert 'columns' not in merged.properties
    assert len(merged.properties['component_observations'])==2
    service=DataService(tmp_path/'state',connectors=[con])
    service.refresh('etl')
    result=CanonicalCompatibility(service).call('etl_get_sql',{'table':dataset})
    assert result.ok,result.to_dict()
    assert result.data['table']['properties']['declaration_conflicts']==['columns']


def test_standard_library_environment_export_assembles_authentic_inputs(tmp_path):
    import importlib.util
    spec=importlib.util.spec_from_file_location('metadata_export',Path('DEMO/environment/semantic/export_metadata.py'))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from test_dbt_connector import manifest
    dbt=manifest()
    for record in list(dbt['nodes'].values())+list(dbt['sources'].values()):
        record['database']='silver'
        record['schema']='silver'
    dbt_path=tmp_path/'manifest.json'
    dbt_path.write_text(json.dumps(dbt))
    transfers=tmp_path/'transfers.json'
    transfers.write_text(GraphSnapshot('etl','transfer',T,(),()).canonical_json())
    output=tmp_path/'metadata.bundle.json'
    result=module.export_metadata(silver_manifest=dbt_path,gold_manifest=dbt_path,transfers=transfers,
                                  output=output,observed_at=T)
    assert result['components']==4 and Path(result['receipt']).is_file()
    snapshot=CompositeConnector('etl',output).discover()
    assert any(node.name=='Invoiced Net EUR' for node in snapshot.nodes)
    assert all('DO_NOT_EXPORT' not in node.to_dict()['properties'] for node in snapshot.nodes)


def test_composition_refuses_non_admitted_factory_before_any_constructor_or_validator_io(tmp_path):
    from harness.connectors import ConnectorRegistry
    calls=[]
    def forbidden_factory(*args):
        calls.append('constructor read a source secret')
        raise AssertionError('Factory must not be invoked')
    def forbidden_validator(*args):
        calls.append('validator read a source secret')
        raise AssertionError('Validator must not be invoked')
    registry=ConnectorRegistry()
    registry.register('custom_live',forbidden_factory,validate_settings=forbidden_validator)
    payload=tmp_path/'native.json';payload.write_text('{}')
    bundle=tmp_path/'bundle.json'
    write_bundle(bundle,[{'id':'unsafe','settings':{'driver':'custom_live'},'artifacts':{'location':payload}}],observed_at=T)
    with pytest.raises(ValueError,match='not admitted'):
        CompositeConnector('etl',bundle,registry=registry).discover()
    assert calls==[]


def test_composite_column_lineage_scopes_via_operations_without_changing_literal_observations(tmp_path):
    native='etl://etl/operations/same-copy-id'
    source='data://warehouse/raw/shared'
    source_column='column://warehouse/raw/shared/id'
    shared=Provenance('fixture:source-column','observed')
    components=[]
    for identity in ('a','b'):
        target='data://warehouse/mart/'+identity
        column='column://warehouse/mart/'+identity+'/id'
        p=Provenance(native,'observed')
        nodes=(Node(source,'dataset','shared','raw',provenance=shared),
               Node(source_column,'column','id','raw',{'dataset':source,'type':'integer'},shared),
               Node(target,'dataset',identity,'mart',provenance=p),
               Node(column,'column','id','mart',{'dataset':target,'type':'integer'},p),
               Node(native,'operation','Identity copy',properties={'language':'sql','expression':native},provenance=p))
        edges=(Edge('urn:test:source-column',source,source_column,'contains',provenance=shared),
               Edge('urn:test:target-column',target,column,'contains',provenance=p),
               Edge('urn:test:reads',source,native,'reads',provenance=p),
               Edge('urn:test:writes',native,target,'writes',provenance=p),
               Edge('urn:test:column-copy',source_column,column,'lineage',{
                   'via_operations':[native],'derivation':'identity_copy','expression':native},p))
        artifact=tmp_path/(identity+'.json')
        artifact.write_text(GraphSnapshot('etl',identity,T,nodes,edges).canonical_json())
        components.append({'id':identity,'settings':{'driver':'snapshot'},'artifacts':{'location':artifact}})
    bundle=tmp_path/'bundle.json';write_bundle(bundle,components,observed_at=T)
    con=CompositeConnector('etl',bundle);snapshot=con.discover()
    operations={node.id:node for node in snapshot.nodes if node.kind=='operation'}
    assert len(operations)==2
    for edge in snapshot.edges:
        if 'via_operations' not in edge.properties:continue
        (operation,)=edge.properties['via_operations']
        assert operation in operations and operation!=native
        identity=edge.target.split('/')[-2]
        assert operation.startswith('etl://etl/components/'+identity+'/')
        assert edge.properties['expression']==native and edge.provenance.ref==native
        assert operations[operation].properties['expression']==native
    service=DataService(tmp_path/'catalog',connectors=[con]);service.refresh('etl')
    result=CanonicalCompatibility(service).call('etl_trace_column',{'table':'data://warehouse/mart/a','column':'id'})
    assert result.ok,result.to_dict()
    assert result.data['column_lineage']['edges'][0]['properties']['via_operations'][0] in operations
