"""Column references coalesce by exact physical identity, never by resemblance."""
from copy import deepcopy
import hashlib

import pytest

from harness.connectors.composite import CompositeConnector,write_bundle
from harness.graph import Edge,GraphSnapshot,Node,Provenance


T='2026-01-01T00:00:00Z'
DATASET='data://warehouse/mart/invoices'
COLUMN='column://warehouse/mart/invoices/amount'


def composed(tmp_path,changes=None,*,reverse=False):
    records=[]
    for name,props,method in (
            ('observed',{'dataset':DATASET,'name':'amount','type':'numeric(20,6)','nullable':True},'observed'),
            ('reference',{'dataset':DATASET,'external_reference':True,'physical_schema_verified':False},'declared')):
        column={'id':COLUMN,'kind':'column','name':'amount','namespace':'mart','properties':props,
            'provenance':Provenance('fixture:'+name,method=method).to_dict()}
        if name=='reference' and changes:
            column.update(deepcopy(changes))
        dataset=Node(DATASET,'dataset','invoices','mart',properties={},provenance=Provenance('fixture:'+name,method=method))
        node=Node.from_dict(column)
        edge=Edge('urn:contains:'+name,DATASET,COLUMN,'contains',provenance=Provenance('fixture:'+name,method=method))
        path=tmp_path/(name+'.json')
        path.write_text(GraphSnapshot('etl',name,T,(dataset,node),(edge,)).canonical_json())
        records.append({'id':name,'settings':{'driver':'snapshot'},'artifacts':{'location':path}})
    if reverse:
        records.reverse()
    bundle=tmp_path/'bundle.json';write_bundle(bundle,records,observed_at=T)
    return CompositeConnector('etl',bundle).discover()


@pytest.mark.parametrize('reverse',[False,True])
def test_declared_column_reference_retains_the_same_observed_physical_column(tmp_path,reverse):
    snapshot=composed(tmp_path,reverse=reverse)
    column=next(node for node in snapshot.nodes if node.id==COLUMN)
    assert column.kind=='column' and column.properties['dataset']==DATASET
    assert column.properties['type']=='numeric(20,6)' and column.properties['nullable'] is True
    assert 'external_reference' not in column.properties
    observations=column.to_dict()['properties']['component_observations']
    assert {item['provenance']['method'] for item in observations}=={'observed','declared'}
    assert len([node for node in snapshot.nodes if node.id==COLUMN])==1
    assert len([edge for edge in snapshot.edges if edge.target==COLUMN])==2


@pytest.mark.parametrize('changes',[
    {'name':'Amount'}, {'namespace':'other'},
    {'properties':{'dataset':'data://other/mart/invoices','external_reference':True}},
    {'properties':{'external_reference':True}},
])
def test_same_column_uri_with_a_different_identity_or_parent_is_rejected(tmp_path,changes):
    with pytest.raises(ValueError,match='conflicting entity identities'):
        composed(tmp_path,changes)


@pytest.mark.parametrize('reverse',[False,True])
def test_contradictory_column_types_are_retained_as_conflicts_not_chosen(tmp_path,reverse):
    snapshot=composed(tmp_path,{'properties':{'dataset':DATASET,'type':'text'}},reverse=reverse)
    column=next(node for node in snapshot.nodes if node.id==COLUMN)
    assert 'type' not in column.properties
    assert 'type' in column.properties['declaration_conflicts']
    observations=column.to_dict()['properties']['component_observations']
    assert {item['properties']['type'] for item in observations}=={'text','numeric(20,6)'}


def test_producer_local_operation_cannot_replace_a_shared_column_identity(tmp_path):
    snapshot=composed(tmp_path,{'kind':'operation'})
    column=next(node for node in snapshot.nodes if node.id==COLUMN)
    assert column.kind=='column' and column.properties['type']=='numeric(20,6)'
    operation=next(node for node in snapshot.nodes if node.kind=='operation')
    assert operation.id!=COLUMN and '/components/reference/' in operation.id


def test_same_bundle_replays_stably_but_a_new_interpretation_keeps_immutable_history(tmp_path,monkeypatch):
    import harness.connectors.composite as composite
    from harness.connectors.snapshot import MetadataSnapshotConnector
    from harness.data import DataService
    composed(tmp_path)
    bundle=tmp_path/'bundle.json';original_bytes=bundle.read_bytes()
    connector=CompositeConnector('etl',bundle)
    first=connector.discover()
    assert connector.discover().snapshot_id==first.snapshot_id
    # Model the raw-byte identity emitted by a previously installed parser.
    legacy_id='composite-'+hashlib.sha256(original_bytes).hexdigest()
    legacy=GraphSnapshot('etl',legacy_id,T,first.nodes,first.edges,complete=first.complete)
    service=DataService(tmp_path/'catalog',connectors=[connector])
    service.ingest(legacy.to_dict())
    with pytest.raises(ValueError,match='strictly newer'):
        service.ingest(first.to_dict())
    receipt=service.refresh('etl')
    assert receipt['materialization']['revision']==3
    discover=MetadataSnapshotConnector.discover
    def upgraded(self):
        value=discover(self)
        nodes=[]
        for node in value.nodes:
            record=node.to_dict()
            if node.kind=='dataset':record['properties']['newly_observed_binding']='literal-column'
            nodes.append(Node.from_dict(record))
        return GraphSnapshot(value.connector,value.snapshot_id,value.observed_at,tuple(nodes),value.edges,complete=value.complete)
    monkeypatch.setattr(MetadataSnapshotConnector,'discover',upgraded)
    # A reviewed parser release supplies a new trusted revision; JSON cannot.
    monkeypatch.setattr(composite,'MATERIALIZATION_REVISION',4)
    changed=connector.discover()
    assert changed.snapshot_id not in {legacy_id,first.snapshot_id}
    assert connector.discover().snapshot_id==changed.snapshot_id
    assert changed.observed_at==first.observed_at
    assert bundle.read_bytes()==original_bytes
    assert service.refresh('etl')['materialization']['revision']==4
    assert service.refresh('etl')['replayed'] is True
    with service._connect() as db:
        snapshots={row[0] for row in db.execute('SELECT snapshot_id FROM graph_snapshots')}
    assert {legacy_id,first.snapshot_id,changed.snapshot_id}<=snapshots
    assert service.graph_store.get_snapshot('etl',legacy_id).canonical_json()==legacy.canonical_json()
    assert service.graph_store.get_snapshot('etl',first.snapshot_id).canonical_json()==first.canonical_json()


def test_revision_change_without_graph_change_requires_trusted_refresh_and_keeps_source_clock(tmp_path,monkeypatch):
    import harness.connectors.composite as composite
    from harness.connectors.contracts import MaterializationContract
    from harness.data import DataService
    composed(tmp_path)
    bundle=tmp_path/'bundle.json';original=bundle.read_bytes()
    connector=CompositeConnector('etl',bundle)
    discover=connector.discover
    current=discover()
    # Exact v2 identity formula from the released parser, before the revision
    # participates in identity. Its original receipt is produced by a collector.
    import json
    graph=json.dumps({'complete':current.complete,
        'nodes':[node.to_dict() for node in sorted(current.nodes,key=lambda node:node.id)],
        'edges':[edge.to_dict() for edge in sorted(current.edges,key=lambda edge:edge.id)]},
        ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    artifact=hashlib.sha256(original).hexdigest()
    previous_id='composite-'+hashlib.sha256(hashlib.sha256(original).digest()+hashlib.sha256(graph).digest()).hexdigest()
    previous=GraphSnapshot('etl',previous_id,current.observed_at,current.nodes,current.edges,complete=current.complete)
    def old_collector():
        connector.materialization_contract=MaterializationContract('etl',artifact,2,previous_id,'composite-'+artifact)
        return previous
    monkeypatch.setattr(connector,'discover',old_collector)
    service=DataService(tmp_path/'catalog',connectors=[connector]);service.refresh('etl')
    monkeypatch.setattr(connector,'discover',discover)
    updated=connector.discover()
    assert updated.nodes==previous.nodes and updated.edges==previous.edges
    assert updated.snapshot_id!=previous.snapshot_id and updated.observed_at==previous.observed_at
    with pytest.raises(ValueError,match='strictly newer'):service.ingest(updated.to_dict())
    assert service.refresh('etl')['materialization']['revision']==composite.MATERIALIZATION_REVISION
    assert service.refresh('etl')['replayed'] is True
    assert service.graph_store.get_snapshot('etl',previous_id).canonical_json()==previous.canonical_json()
    assert bundle.read_bytes()==original
    captured=connector.with_artifacts({'location':tmp_path/'capture.json'})
    assert captured.identity_contract==connector.identity_contract
