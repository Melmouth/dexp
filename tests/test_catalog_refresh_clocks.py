"""Observation, content publication and authority checks have distinct clocks."""
from dataclasses import replace
from contextlib import contextmanager
from datetime import datetime,timezone
import json
import pytest

from harness.connectors import MetadataSnapshotConnector
from harness.core import Registry,Runtime
from harness.data import DataService
from harness.data.orchestration import CatalogOrchestrator
from harness.graph import GraphSnapshot,Node,Provenance
from harness.product.config import CatalogRefreshPolicy

from test_catalog_orchestration import prepared


def test_unchanged_live_schema_revalidates_without_rewriting_content_or_observation(tmp_path):
    service,catalog,runtime=prepared(tmp_path)
    clock=[datetime.now(timezone.utc).timestamp()]
    catalog.clock=lambda:clock[0]
    first=runtime.call('catalog.refresh',{},idempotency_key='first')
    assert first.ok
    before=catalog.status()['source_clocks']
    with service._connect() as db:
        observations=list(db.execute('SELECT connector,snapshot_id,observed_at FROM graph_snapshots ORDER BY connector'))
        resources=list(db.execute('SELECT id,observed_at FROM resources ORDER BY id'))
    clock[0]+=600
    second=runtime.call('catalog.refresh',{},idempotency_key='recheck')
    assert second.ok
    after=catalog.status()['source_clocks']
    for old,new in zip(before,after,strict=True):
        assert new['content_version']==old['content_version']
        assert new['source_observed_at']==old['source_observed_at']
        assert new['published_at']==old['published_at']
        assert new['authoritative_checked_at']!=old['authoritative_checked_at']
        assert new['last_attempt_status']=='revalidated' and new['freshness']=='fresh'
    with service._connect() as db:
        assert list(db.execute('SELECT connector,snapshot_id,observed_at FROM graph_snapshots ORDER BY connector'))==observations
        assert list(db.execute('SELECT id,observed_at FROM resources ORDER BY id'))==resources
    clock[0]+=901
    assert all(row['freshness']=='stale' for row in catalog.status()['source_clocks'])


def _artifact(tmp_path):
    artifact=tmp_path/'snapshot.json'
    snapshot=GraphSnapshot('archive','first','2020-01-01T00:00:00+00:00',
        (Node('data://archive/main/orders','dataset','orders','main',provenance=Provenance('fixture','observed')),),())
    artifact.write_text(json.dumps(snapshot.to_dict()))
    service=DataService(tmp_path/'catalog',connectors=[MetadataSnapshotConnector('archive',artifact)])
    catalog=CatalogOrchestrator(service,{'archive':{'driver':'snapshot'}},clock=lambda:datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
    registry=Registry();catalog.register(registry)
    return service,catalog,Runtime(registry,grants=('read','data.write'))


def test_rereading_an_old_artifact_does_not_claim_current_authority(tmp_path):
    service,catalog,runtime=_artifact(tmp_path)
    assert runtime.call('catalog.refresh',{},idempotency_key='first').ok
    assert runtime.call('catalog.refresh',{},idempotency_key='again').ok
    clock=catalog.status()['source_clocks'][0]
    assert clock['delivery_contract']=='snapshot_only'
    assert datetime.fromisoformat(clock['source_observed_at'])==datetime(2020,1,1,tzinfo=timezone.utc)
    assert clock['authoritative_checked_at'] is None and clock['freshness']=='stale'
    with service._connect() as db:
        assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==1


def test_preexisting_unclocked_snapshot_is_revalidated_without_fabricating_a_publication(tmp_path):
    service,catalog,runtime=_artifact(tmp_path)
    service.refresh('archive')
    with service._connect() as db:
        observed,published=db.execute('SELECT observed_at,applied_at FROM graph_snapshots').fetchone()
    result=runtime.call('catalog.refresh',{},idempotency_key='adopt-clock')
    assert result.ok and result.data['published'] is False
    assert result.data['changed_sources']==[] and result.data['revalidated_sources']==['archive']
    clock=catalog.status()['source_clocks'][0]
    assert clock['published_at']==published and clock['source_observed_at']==observed
    assert clock['freshness']=='stale' and clock['authoritative_checked_at'] is None


def test_old_dbt_generated_at_remains_stale_when_manifest_is_reread(tmp_path):
    from test_dbt_connector import write_connector
    connector=write_connector(tmp_path)
    service=DataService(tmp_path/'catalog',connectors=[connector])
    catalog=CatalogOrchestrator(service,{'etl':{'driver':'dbt'}},
        clock=lambda:datetime(2026,11,1,tzinfo=timezone.utc).timestamp())
    registry=Registry();catalog.register(registry)
    runtime=Runtime(registry,grants=('read','data.write'))
    assert runtime.call('catalog.refresh',{},idempotency_key='read-manifest').ok
    assert runtime.call('catalog.refresh',{},idempotency_key='reread-manifest').ok
    state=catalog.status()['source_clocks'][0]
    assert state['source_observed_at'].startswith('2026-01-01T')
    assert state['freshness']=='stale' and state['authoritative_checked_at'] is None
    assert state['last_attempt_status']=='revalidated'


def test_artifact_requires_explicit_current_delivery_contract_and_rejects_live_claim(tmp_path):
    service,catalog,runtime=_artifact(tmp_path)
    registry=Registry()
    policy=CatalogRefreshPolicy('space','archive',delivery_contract='live_observation')
    from harness.core import Capability
    registry.register(Capability('catalog.refresh','Refresh',lambda args,ctx:catalog.refresh(ctx,
        sources=('archive',),policy=policy),read_only=False,permission='data.write',mutation_class='technical'))
    runner=Runtime(registry,grants=('data.write',))
    rejected=runner.call('catalog.refresh',{},idempotency_key='invalid-live')
    assert not rejected.ok and rejected.error.code=='catalog_publication_failed'
    with service._connect() as db:assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==0
    policy=replace(policy,delivery_contract='current_delivery',delivery_location=tmp_path/'snapshot.json')
    admitted=runner.call('catalog.refresh',{},idempotency_key='operator-delivery-contract')
    assert admitted.ok
    state=catalog.status()['source_clocks'][0]
    assert state['freshness']=='fresh' and state['delivery_contract']=='current_delivery'
    assert state['delivery_origin_verified'] is True
    assert state['limits'] and state['source_observed_at'].startswith('2020-')


def test_source_scoped_refresh_does_not_touch_other_observers(tmp_path):
    service,catalog,_=prepared(tmp_path)
    registry=Registry()
    from harness.core import Capability
    registry.register(Capability('catalog.refresh','Refresh',lambda args,ctx:catalog.refresh(ctx,sources=('one',)),
        read_only=False,permission='data.write',mutation_class='technical'))
    runtime=Runtime(registry,grants=('data.write',))
    result=runtime.call('catalog.refresh',{},idempotency_key='only-one')
    assert result.ok
    with service._connect() as db:
        assert [row[0] for row in db.execute('SELECT DISTINCT connector FROM graph_snapshots')]==['one']
    assert result.data['catalog']['status']=='partial'


@pytest.mark.parametrize('targeted',[False,True])
def test_admission_change_during_projection_rolls_back_global_refresh_but_preserves_explicit_scope(tmp_path,monkeypatch,targeted):
    service,_,_=prepared(tmp_path)
    service.access_policy.protected_sources={'two':'one'}
    catalog=CatalogOrchestrator(service,{'sources':['one','two']})
    project=service._project_graph
    def activate_after_projection(db,snapshot,receipt):
        project(db,snapshot,receipt)
        service.access_policy.activate('HERE BE DRAGONS')
    monkeypatch.setattr(service,'_project_graph',activate_after_projection)
    from harness.core import Capability
    registry=Registry()
    registry.register(Capability('catalog.refresh','Refresh',lambda args,ctx:catalog.refresh(ctx,
        sources=('one',) if targeted else None),read_only=False,permission='data.write',mutation_class='technical'))
    result=Runtime(registry,grants=('data.write',)).call('catalog.refresh',{},idempotency_key='scope-change')
    with service._connect() as db:
        snapshots=list(db.execute('SELECT connector FROM graph_snapshots'))
    if targeted:
        assert result.ok and result.data['catalog']['status']=='partial'
        assert [row[0] for row in snapshots]==['one']
    else:
        assert not result.ok and result.error.code=='catalog_publication_failed'
        assert result.data['published'] is False and snapshots==[]


def test_partial_refresh_cannot_admit_old_observations_under_a_changed_configuration(tmp_path):
    service,catalog,runtime=prepared(tmp_path)
    assert runtime.call('catalog.refresh',{},idempotency_key='old-configuration').ok
    changed=CatalogOrchestrator(service,{'different':'configuration'})
    from harness.core import Capability
    registry=Registry()
    registry.register(Capability('catalog.refresh','Refresh',lambda args,ctx:changed.refresh(ctx,sources=('one',)),
        read_only=False,permission='data.write',mutation_class='technical'))
    result=Runtime(registry,grants=('data.write',)).call('catalog.refresh',{},idempotency_key='one-only')
    assert result.ok and result.data['catalog']['status']=='partial'
    assert not result.data['catalog']['initialized']


def test_failure_after_catalog_commit_is_uncertain_and_next_generation_reconciles_before_discovery(tmp_path,monkeypatch):
    service,catalog,_=prepared(tmp_path)
    from harness.core import Capability
    job={'workspace_id':'space','connector':'one','generation':1,'previous_generation':0,
         'policy_hash':'fixture-policy','reconcile_required':False}
    fail_after_commit=[True]
    @contextmanager
    def guard():
        yield lambda:None
        if fail_after_commit[0]:raise ConnectionError('Product commit receipt lost')
    registry=Registry()
    registry.register(Capability('catalog.refresh','Refresh',lambda args,ctx:catalog.refresh(ctx,sources=('one',),
        publication_guard=guard,maintenance_receipt=job),read_only=False,permission='data.write',mutation_class='technical'))
    runner=Runtime(registry,grants=('data.write',))
    first=runner.call('catalog.refresh',{},idempotency_key='uncertain')
    assert not first.ok and first.error.code=='catalog_publication_outcome_uncertain'
    assert first.data['published'] is None and first.data['reconciliation_required'] is True
    with service._connect() as db:
        assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==1
        before=db.execute("SELECT value FROM catalog_runtime_state WHERE key='source-clock:one'").fetchone()[0]
    previous=json.loads(before)
    assert previous['maintenance_receipt']['generation']==1
    fail_after_commit[0]=False
    job.update(generation=2,previous_generation=1,reconcile_required=True)
    for producer in service.connector_registry:
        monkeypatch.setattr(producer,'discover',lambda:pytest.fail('Reconciliation must not contact a source'))
    second=runner.call('catalog.refresh',{},idempotency_key='reconcile')
    assert second.ok and second.data['reconciliation_only'] is True
    assert second.data['reconciled_generation']==1
    with service._connect() as db:
        assert db.execute('SELECT count(*) FROM graph_snapshots').fetchone()[0]==1
        after=json.loads(db.execute("SELECT value FROM catalog_runtime_state WHERE key='source-clock:one'").fetchone()[0])
    assert after['maintenance_receipt']['generation']==2
    for key in ('content_version','published_at','source_observed_at','authoritative_checked_at'):
        assert after[key]==previous[key]


def test_failure_before_catalog_commit_rolls_back_every_projection(tmp_path):
    service,catalog,_=prepared(tmp_path)
    from harness.core import Capability
    @contextmanager
    def guard():
        def failed_check():raise ConnectionError('Lost lease before commit')
        yield failed_check
    registry=Registry()
    registry.register(Capability('catalog.refresh','Refresh',lambda args,ctx:catalog.refresh(ctx,
        publication_guard=guard),read_only=False,permission='data.write',mutation_class='technical'))
    result=Runtime(registry,grants=('data.write',)).call('catalog.refresh',{},idempotency_key='before-commit')
    assert not result.ok and result.error.code=='catalog_publication_failed'
    assert result.data['published'] is False and result.data['reconciliation_required'] is False
    with service._connect() as db:
        for table in ('resources','graph_snapshots','graph_nodes','graph_edges'):
            assert db.execute('SELECT count(*) FROM '+table).fetchone()[0]==0
