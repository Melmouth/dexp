"""Explicit artifact keys remain unmeasured, scoped hypotheses on exact datasets."""
from copy import deepcopy
import json

import pytest

from harness.connectors import DbtConnector
from harness.connectors.identity import source_identity
from harness.data import DataService
from test_dbt_connector import manifest, MAPPINGS


def fixture(tmp_path, *, primary=None, constraints=None, tests=()):
    value=manifest()
    model=value['nodes']['model.example.orders']
    model['columns']={'tenant':{'name':'tenant'},'identifier':{'name':'identifier'}}
    model['primary_key']=primary or []
    model['constraints']=constraints or []
    for index, changes in enumerate(tests):
        identifier='test.example.contract_'+str(index)
        value['nodes'][identifier]={
            'unique_id':identifier,'resource_type':'test','name':'arbitrary_test_'+str(index),
            'config':{},'depends_on':{'nodes':[model['unique_id']]},'attached_node':model['unique_id'],
            'test_metadata':{'name':'unique','namespace':None,'kwargs':{'column_name':'identifier'}},
            'column_name':'identifier',**deepcopy(changes)}
    path=tmp_path/'manifest.json'
    path.write_text(json.dumps(value))
    return DbtConnector('etl',path,mappings=MAPPINGS),value


def declared(snapshot):
    return next(node.to_dict()['properties']['declared_schema'] for node in snapshot.nodes
                if node.id=='data://analytics/mart/orders')


def test_primary_composite_unique_and_not_null_keep_exact_declaration_authorities(tmp_path):
    connector,value=fixture(tmp_path,primary=['tenant','identifier'],constraints=[
        {'type':'unique','columns':['identifier','tenant']},
        {'type':'check','expression':'NEVER_EXPORT_EXPRESSION'}],tests=[
        {'test_metadata':{'name':'not_null','namespace':None,'kwargs':{'column_name':'identifier'}}}])
    value['nodes']['model.example.orders']['columns']['tenant']['constraints']=[{'type':'not_null'}]
    connector.path.write_text(json.dumps(value))
    snapshot=connector.discover();schema=declared(snapshot)
    assert [(item['kind'],item['columns']) for item in schema['key_hypotheses']]==[
        ('primary_key',['tenant','identifier']),('unique',['identifier','tenant'])]
    assert {tuple(item['columns']) for item in schema['not_null_hypotheses']}=={('tenant',),('identifier',)}
    assert schema['unsupported_constraint_count']==1
    assert 'NEVER_EXPORT_EXPRESSION' not in snapshot.canonical_json()
    for item in schema['key_hypotheses']+schema['not_null_hypotheses']:
        assert item['authority']=='declared' and item['status']=='hypothesis'
        assert item['measured'] is False and item['physical_schema_verified'] is False
        assert item['business_grain_established'] is False
        assert item['provenance']['ref'].startswith('dbt:sha256:')
        assert item['provenance']['observed_at']==snapshot.observed_at
    assert connector.discover().canonical_json()==snapshot.canonical_json()
    service=DataService(tmp_path/'state',connectors=[connector]);service.refresh('etl')
    metadata=service.investigate('data://analytics/mart/orders',measure='never')['metadata']
    assert metadata['schema_status']=='unknown'
    assert 'columns' not in metadata['properties']
    assert metadata['properties']['declared_schema']['key_hypotheses']==schema['key_hypotheses']


@pytest.mark.parametrize('test,expected',[
    ({},('dataset_rows',False)),
    ({'config':{'where':'identifier IS NOT NULL'}},('filtered_test',True)),
    ({'attached_node':'model.example.stage'},None),
    ({'depends_on':{'nodes':['model.example.orders','model.example.stage']}},None),
    ({'test_metadata':{'name':'unique','namespace':'custom','kwargs':{'column_name':'identifier'}}},None),
    ({'test_metadata':{'name':'unique','namespace':None,'kwargs':{'column_name':'different'}}},None),
])
def test_generic_tests_use_exact_bindings_and_filtered_checks_never_imply_a_full_grain(tmp_path,test,expected):
    connector,_=fixture(tmp_path,tests=[test]);schema=declared(connector.discover())
    if expected is None:
        assert not schema.get('key_hypotheses')
    else:
        key=schema['key_hypotheses'][0]
        assert (key['scope'],key['requires_scope_review'])==expected
        assert key['columns']==['identifier'] and key['measured'] is False


@pytest.mark.parametrize('columns', [['identifier','identifier'], ['identifier']*33, 'identifier'])
def test_invalid_key_groups_are_rejected_before_any_snapshot_is_published(tmp_path,columns):
    connector,_=fixture(tmp_path,primary=columns)
    if isinstance(columns,str):
        # An unsupported declaration shape remains explicit, not an inferred key.
        schema=declared(connector.discover())
        assert not schema.get('key_hypotheses') and schema['unsupported_constraint_count']==1
    else:
        with pytest.raises(ValueError):connector.discover()


def test_hypothesis_frontier_is_explicit_and_does_not_rewrite_input(tmp_path):
    connector,value=fixture(tmp_path,constraints=[{'type':'unique','columns':['identifier']} for _ in range(70)])
    before=deepcopy(value);schema=declared(connector.discover())
    assert len(schema['key_hypotheses'])==64 and schema['constraint_hypotheses_truncated'] is True
    assert json.loads(connector.path.read_text())==before


@pytest.mark.parametrize('column,declared_column',[
    ('lower(identifier)',False),('undeclared_identifier',False),('lower(identifier)',True)])
def test_unresolved_test_columns_require_scope_review_without_guessing_identifier_syntax(tmp_path,column,declared_column):
    connector,value=fixture(tmp_path,tests=[{'column_name':column,
        'test_metadata':{'name':'unique','namespace':None,'kwargs':{'column_name':column}}}])
    if declared_column:
        value['nodes']['model.example.orders']['columns'][column]={'name':column}
        connector.path.write_text(json.dumps(value))
    hypothesis=declared(connector.discover())['key_hypotheses'][0]
    assert hypothesis['columns']==[column]
    assert hypothesis['requires_scope_review'] is (not declared_column)
    if not declared_column:
        assert hypothesis['scope']=='unresolved_test_column'
        assert hypothesis['reason']=='test_column_not_declared'


def test_v2_to_v3_reinterpretation_is_collector_only_same_clock_and_preserves_history(tmp_path,monkeypatch):
    import harness.connectors.dbt as dbt
    import harness.connectors.dbt_keys as keys
    connector,_=fixture(tmp_path,primary=['identifier'])
    current_revision=dbt.MATERIALIZATION_REVISION
    extract=keys.declared_key_hypotheses
    monkeypatch.setattr(dbt,'MATERIALIZATION_REVISION',2)
    monkeypatch.setattr(keys,'declared_key_hypotheses',lambda *a,**k:{})
    service=DataService(tmp_path/'state',connectors=[connector])
    old=connector.discover();receipt=service.refresh('etl')
    assert receipt['materialization']['revision']==2
    old_identity=source_identity(connector)
    monkeypatch.setattr(dbt,'MATERIALIZATION_REVISION',current_revision)
    monkeypatch.setattr(keys,'declared_key_hypotheses',extract)
    new=connector.discover()
    assert old.snapshot_id!=new.snapshot_id and old.observed_at==new.observed_at
    with pytest.raises(ValueError,match='strictly newer'):service.ingest(new.to_dict())
    assert service.refresh('etl')['materialization']['revision']==current_revision
    assert service.refresh('etl')['replayed'] is True
    assert service.graph_store.get_snapshot('etl',old.snapshot_id).canonical_json()==old.canonical_json()
    assert service.graph_store.get_snapshot('etl',new.snapshot_id).canonical_json()==new.canonical_json()
    assert source_identity(connector)!=old_identity
    relocated=connector.with_artifacts({'location':tmp_path/'private-capture.json'})
    assert source_identity(relocated)==source_identity(connector)
