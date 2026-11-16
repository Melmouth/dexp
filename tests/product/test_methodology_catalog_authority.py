"""Current metadata checks supplement historical evidence without source replay."""
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from harness.data.catalog_freshness import clock_freshness
from harness.product import methodology_catalog_authority as authority
from harness.product.runtime_bridge import MCPBroker
from harness.product.store import ProductError


NOW = datetime(2026, 11, 13, 10, tzinfo=timezone.utc).timestamp()


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def observation(*, checked=NOW-1000, snapshot='old', **changes):
    return {'connector': 'primary', 'state': 'verified', 'content_version': 'a'*64,
        'snapshot_id': snapshot, 'delivery_contract': 'live_observation',
        'authoritative_checked_at': stamp(checked), 'source_observed_at': stamp(checked-100),
        'max_age_seconds': 900, **changes}


def proof(observed=None, *, at=NOW-990):
    return {'schema_version': 1, 'state': 'verified', 'maintenance_enabled': True,
        'source_scope_complete': True, 'sources_used': ['source'], 'evaluated_at': stamp(at),
        'sources': [{'source': 'source', 'state': 'verified',
            'observations': [observed or observation()]}]}


def record(value=None):
    return {'call_id': 'b'*32, 'name': 'legacy.describe_schema', 'arguments': {},
        'result': {'ok': True, 'data': {}, 'methodology': {'catalog_freshness': value or proof()}}}


def certificate(monkeypatch, *, old=None, current=None, scope='c'*64, maintenance=True):
    old = old or record()
    current = current or proof(observation(checked=NOW-5, snapshot='new'), at=NOW)
    def read_local(service, **kwargs):
        assert kwargs['sources'] == ['source']
        return deepcopy(current)
    monkeypatch.setattr(authority, 'catalog_freshness', read_local)
    return authority.recheck_catalog_authority([old], object(), policies=(),
        maintenance_enabled=maintenance, scope_fingerprint=scope, clock=lambda: NOW)


def test_unchanged_current_metadata_can_certify_the_exact_expired_observation(monkeypatch):
    original = record(); before = deepcopy(original)
    checked = certificate(monkeypatch, old=original)
    old = original['result']['methodology']['catalog_freshness']['sources'][0]['observations'][0]
    assert clock_freshness(old, NOW)[0] == 'stale'
    assert checked.used_count == 0 and checked.receipt['confirmations'] == []
    assert checked(old, NOW, parent_proof=proof()) is True
    assert checked.used_count == 1
    assert original == before
    receipt = checked.receipt
    assert receipt['kind'] == 'metadata_current_authority_rechecked'
    assert receipt['source_reexecuted'] is False and receipt['new_measurement'] is False
    assert receipt['data_freshness'] == 'not_measured'
    assert receipt['historical_receipts_changed'] is False
    assert receipt['confirmations'][0]['previous_snapshot_id'] == 'old'
    assert receipt['confirmations'][0]['current_snapshot_id'] == 'new'
    receipt['confirmations'].clear()
    assert checked.receipt['confirmations']


def test_certificate_expires_itself_and_cannot_certify_an_arbitrary_observation(monkeypatch):
    checked = certificate(monkeypatch)
    old = observation()
    assert checked(old, NOW-1, parent_proof=proof()) is False
    assert checked(old, NOW+901, parent_proof=proof()) is False
    assert checked({**old, 'content_version': 'd'*64}, NOW, parent_proof=proof()) is False
    assert checked({**old, 'authoritative_checked_at': stamp(NOW+1)}, NOW, parent_proof=proof()) is False
    assert checked.used_count == 0
    assert checked(old, NOW, parent_proof=proof()) is True
    assert checked(old, NOW, parent_proof=proof()) is True
    assert checked.used_count == 1


@pytest.mark.parametrize('change', [
    {'state': 'unknown'}, {'state': 'stale'}, {'maintenance_enabled': False},
    {'source_scope_complete': False}, {'evaluated_at': stamp(NOW+1)},
])
def test_historical_parent_must_have_been_verified_and_complete(monkeypatch, change):
    value = proof(); value.update(change)
    assert certificate(monkeypatch, old=record(value)) is None


@pytest.mark.parametrize('field,value', [
    ('state', 'unknown'), ('state', 'stale'), ('content_version', ''),
    ('snapshot_id', ''), ('delivery_contract', 'snapshot_only'),
    ('authoritative_checked_at', stamp(NOW+1)),
])
def test_unconfirmed_old_observations_are_not_promoted(monkeypatch, field, value):
    assert certificate(monkeypatch, old=record(proof(observation(**{field:value})))) is None


@pytest.mark.parametrize('field,value', [
    ('content_version', 'd'*64), ('content_version', ''),
    ('max_age_seconds', 1000), ('delivery_contract', 'current_delivery'),
    ('state', 'unknown'), ('state', 'stale'),
    ('authoritative_checked_at', stamp(NOW+1)),
    ('authoritative_checked_at', stamp(NOW-901)),
])
def test_changed_or_unconfirmed_current_authority_is_not_a_refresh(monkeypatch, field, value):
    current = proof(observation(checked=NOW-5, snapshot='new', **{field:value}), at=NOW)
    assert certificate(monkeypatch, current=current) is None


@pytest.mark.parametrize('mode', ['extra', 'missing', 'renamed'])
def test_every_producer_must_match(monkeypatch, mode):
    current = proof(observation(checked=NOW-5, snapshot='new'), at=NOW)
    values = current['sources'][0]['observations']
    if mode == 'extra':values.append(observation(checked=NOW-5, connector='other'))
    if mode == 'missing':values.clear()
    if mode == 'renamed':values[0]['connector'] = 'other'
    assert certificate(monkeypatch, current=current) is None


def test_extra_current_source_is_not_silently_accepted(monkeypatch):
    current = proof(observation(checked=NOW-5), at=NOW)
    current['sources_used'].append('other')
    current['sources'].append({'source': 'other', 'state': 'verified',
        'observations': [observation(checked=NOW-5)]})
    assert certificate(monkeypatch, current=current) is None


@pytest.mark.parametrize('mode', ['reuse', 'cached', 'replayed'])
def test_old_unanchored_reuse_and_replay_are_not_recognized_as_current(monkeypatch, mode):
    old = record()
    if mode == 'reuse':old['reuse_context'] = {'authority':'prior-conversation'}
    else:old['result'][mode] = True
    assert certificate(monkeypatch, old=old) is None


def test_fresh_receipts_need_no_additional_catalog_read(monkeypatch):
    def forbidden(*args, **kwargs):raise AssertionError('unnecessary local read')
    monkeypatch.setattr(authority, 'catalog_freshness', forbidden)
    fresh = record(proof(observation(checked=NOW-5), at=NOW))
    assert authority.recheck_catalog_authority([fresh], object(), policies=(),
        maintenance_enabled=True, scope_fingerprint='c'*64, clock=lambda: NOW) is None


@dataclass(frozen=True)
class Policy:
    workspace_id: str = 'workspace'
    connector: str = 'primary'
    max_age_seconds: int = 900
    interval_seconds: int = 600


def broker_fixture():
    workspace = SimpleNamespace(id='workspace')
    policy = Policy()
    runtime = SimpleNamespace(data_service=object())
    bridge = SimpleNamespace(runtime_fingerprints={'workspace': 'c'*64},runtime=lambda _:runtime)
    broker = MCPBroker.__new__(MCPBroker)
    broker.config = SimpleNamespace(workspace=lambda _:workspace,
        catalog_refresh=SimpleNamespace(interval_seconds=60,policies=(policy,)))
    broker.bridge = bridge
    broker.store = SimpleNamespace(clock=lambda:NOW)
    broker._authorize_request = lambda _:None
    binding = {'user_id':'alice','workspace_id':'workspace','binding_id':'binding','task_id':'task'}
    broker.identities = {'token':{'key':broker._key(binding),
        'catalog_authority_scope':broker._catalog_authority_scope(workspace)}}
    return broker,binding,policy


def test_admission_scope_includes_refresh_policy_and_runtime_configuration():
    before = authority.catalog_authority_scope('c'*64,[Policy()],True)
    assert before != authority.catalog_authority_scope('d'*64,[Policy()],True)
    assert before != authority.catalog_authority_scope('c'*64,[replace(Policy(),interval_seconds=300)],True)
    assert before != authority.catalog_authority_scope('c'*64,[Policy()],False)


@pytest.mark.parametrize('change', ['policy','configuration','binding','missing'])
def test_broker_never_rechecks_after_an_admission_scope_change(monkeypatch, change):
    broker,binding,policy = broker_fixture()
    if change == 'policy':broker.config.catalog_refresh.policies=(replace(policy,interval_seconds=300),)
    if change == 'configuration':broker.bridge.runtime_fingerprints['workspace']='d'*64
    if change == 'binding':binding['binding_id']='other'
    if change == 'missing':broker.identities.clear()
    def forbidden(*args,**kwargs):raise AssertionError('scope must be refused before catalogue read')
    monkeypatch.setattr(authority,'recheck_catalog_authority',forbidden)
    assert broker.methodology_catalog_authority(binding,[record()]) is None


def test_broker_fences_scope_again_after_local_catalog_read(monkeypatch):
    broker,binding,_ = broker_fixture()
    def changed(*args,**kwargs):
        broker.bridge.runtime_fingerprints['workspace']='d'*64
        return object()
    monkeypatch.setattr(authority,'recheck_catalog_authority',changed)
    with pytest.raises(ProductError,match='changé'):
        broker.methodology_catalog_authority(binding,[record()])


def test_broker_rechecks_authority_after_local_catalog_read(monkeypatch):
    broker,binding,_ = broker_fixture();calls=[]
    def authorize(_):
        calls.append(True)
        if len(calls)==2:raise ProductError('authorization_changed','revoked',403)
    broker._authorize_request=authorize
    monkeypatch.setattr(authority,'recheck_catalog_authority',lambda *a,**k:object())
    with pytest.raises(ProductError,match='revoked'):
        broker.methodology_catalog_authority(binding,[record()])


@pytest.mark.parametrize('change', [
    {'state':'unknown'}, {'state':'stale'}, {'source_scope_complete':False},
    {'evaluated_at':stamp(NOW+1)},
])
def test_identical_leaf_from_a_different_parent_never_borrows_its_certificate(monkeypatch, change):
    checked = certificate(monkeypatch)
    other = proof();other.update(change)
    assert checked(observation(),NOW,parent_proof=other) is False
    assert checked.used_count == 0
    assert checked(observation(),NOW,parent_proof=proof()) is True


def test_absent_parent_is_not_certifiable(monkeypatch):
    checked = certificate(monkeypatch)
    assert checked(observation(),NOW) is False
    assert checked.used_count == 0


@pytest.mark.parametrize('mode',['cached','replayed','reuse'])
def test_business_seal_keeps_unknown_reuse_historical_even_with_a_shared_leaf(monkeypatch, mode):
    from harness.product.methodology_continuation import business_evidence_fingerprint
    checked = certificate(monkeypatch)
    original = record();other = deepcopy(original);other['call_id']='d'*32
    if mode == 'reuse':other['reuse_context']={'authority':'prior-conversation'}
    else:other['result'][mode]=True
    permissions=('source.read',)
    before=business_evidence_fingerprint([original],{},permissions,clock=lambda:NOW-990)
    after=business_evidence_fingerprint([original],{},permissions,clock=lambda:NOW,authority_recheck=checked)
    assert before == after
    historical_before=business_evidence_fingerprint([other],{},permissions,clock=lambda:NOW-990)
    historical_after=business_evidence_fingerprint([other],{},permissions,clock=lambda:NOW,authority_recheck=checked)
    assert historical_before != historical_after
    # No data or permission change is hidden by the metadata-only certificate.
    changed=deepcopy(original);changed['result']['data']={'new_business_fact':1}
    assert after != business_evidence_fingerprint([changed],{},permissions,clock=lambda:NOW,authority_recheck=checked)
    assert after != business_evidence_fingerprint([original],{},('source.other',),clock=lambda:NOW,authority_recheck=checked)


def actor_scoped_catalog(tmp_path, monkeypatch):
    """Use the real source policy and catalogue reader, without any source IO."""
    import json
    import sqlite3
    from contextlib import contextmanager
    from harness.access import SourceAccessPolicy
    from harness.data.catalog_freshness import catalog_freshness, policy_identity
    # Undo helper-level catalogue stubs: exercise its real allowed() boundary.
    monkeypatch.setattr(authority,'catalog_freshness',catalog_freshness)
    broker,binding,policy = broker_fixture()
    access = SourceAccessPolicy();access.require_actor_scope()
    path = tmp_path/'metadata.sqlite3'
    current = {**observation(checked=NOW-5,snapshot='new'),
        'scope_sources':['source'],'configuration_version':'current-config',
        'published_snapshot_id':'new','maintenance_receipt':{'policy_hash':policy_identity(policy)}}
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE catalog_runtime_state(key TEXT PRIMARY KEY,value TEXT)')
        db.execute('INSERT INTO catalog_runtime_state VALUES(?,?)',('source-clock:primary',json.dumps(current)))
        db.execute('CREATE TABLE graph_snapshots(connector TEXT,snapshot_id TEXT,observed_at REAL,applied_at REAL)')
        db.execute('INSERT INTO graph_snapshots VALUES(?,?,?,?)',('primary','new',NOW-5,NOW-5))
    reads=[]
    @contextmanager
    def metadata_connection():
        reads.append(True)
        db=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)
        try:yield db
        finally:db.close()
    service=SimpleNamespace(access_policy=access,_catalog_configuration_version='current-config',
        _connect=metadata_connection)
    runtime=broker.bridge.runtime(None)
    runtime.data_service=service;runtime.source_access_policy=access
    return broker,binding,access,service,reads


def test_real_actor_required_catalogue_recheck_uses_projection_authority_scope(tmp_path, monkeypatch):
    from contextlib import contextmanager
    broker,binding,access,service,reads = actor_scoped_catalog(tmp_path,monkeypatch)
    assert access.allowed('primary') is False
    # The pre-fix call, outside authenticated actor scope, cannot validate heads.
    assert authority.recheck_catalog_authority([record()],service,policies=(Policy(),),
        maintenance_enabled=True,scope_fingerprint='c'*64,clock=lambda:NOW) is None
    actor_reads=[];events=[]
    store=SimpleNamespace(clock=lambda:NOW,collaboration_enabled=lambda _:False,
        authorize_session=lambda sid,uid,write:actor_reads.append(write) or {'workspace_id':'workspace',
            'requires_own_binding':False,'effective_sources':['primary','source']})
    @contextmanager
    def projection_scope():
        events.append('entered')
        with access.actor_scope(store=store,workspace_id='workspace',user_id='alice',
                sources=('primary','source'),expires_at=NOW+60,session_id='session',read_only=True):
            assert access.allowed('primary') is True
            yield
        events.append('exited')
    broker.identities['token']['runtime_projection']=SimpleNamespace(authority_scope=projection_scope)
    checked=broker.methodology_catalog_authority(binding,[record()])
    assert checked is not None and checked(observation(),NOW,parent_proof=proof()) is True
    assert events==['entered','exited']
    assert actor_reads and all(write is False for write in actor_reads)
    assert len(reads)==2  # direct pre-fix probe and scoped production path
    assert access.allowed('primary') is False  # no actor context leak


def test_actor_required_catalogue_without_projection_scope_stays_closed(tmp_path, monkeypatch):
    broker,binding,access,_,reads=actor_scoped_catalog(tmp_path,monkeypatch)
    assert access.actor_scoped and not access.allowed('primary')
    assert broker.methodology_catalog_authority(binding,[record()]) is None
    assert reads==[]


def test_projection_scope_does_not_grant_a_source_outside_actor_permissions(tmp_path, monkeypatch):
    from contextlib import contextmanager
    broker,binding,access,_,_=actor_scoped_catalog(tmp_path,monkeypatch)
    store=SimpleNamespace(clock=lambda:NOW,collaboration_enabled=lambda _:False)
    @contextmanager
    def restricted_scope():
        with access.actor_scope(store=store,workspace_id='workspace',user_id='alice',
                sources=('other',),expires_at=NOW+60,read_only=True):
            yield
    broker.identities['token']['runtime_projection']=SimpleNamespace(authority_scope=restricted_scope)
    assert broker.methodology_catalog_authority(binding,[record()]) is None
    assert not access.allowed('primary')
