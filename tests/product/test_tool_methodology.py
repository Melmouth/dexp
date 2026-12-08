"""Real source controls prepare KM; only the governed write creates proposals."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

import pytest

from harness.core import Result
from harness.persistence.security import state_scope
from harness.knowledge import KnowledgeError, knowledge_scope
from harness.knowledge.adapters import intercept_model_call
from harness.knowledge.assistance import prepare
from harness.product.tool_methodology import enrich
from harness.product.knowledge_capabilities import proposal_contract, proposal_read_contract
from harness.core.registry import validate, ValidationError

from test_knowledge_authority import system as base_system  # noqa: F401


@pytest.fixture
def system(base_system):
    from harness.persistence import migration_context
    from harness.persistence.alembic.maintenance_0004 import install_catalog_schema
    authority,store,data,binding=base_system
    with migration_context(),state_scope(service=True),data._connect() as db:
        install_catalog_schema(db)
    return authority,store,data,binding


def context(authority, binding, **changes):
    return replace(authority.context('alice','space',binding['session_id'],binding['task_id'],'model'), **changes)


def annotation(service, ctx, key='first', content='Les avoirs réduisent le montant net.', **kwargs):
    return service.propose(kind='annotation',content=content,scope={'resource':'data://business/main/orders'},
        category='rule',provenance={'ref':'source'},idempotency_key=key,context=ctx,**kwargs)


@pytest.fixture
def observed(system):
    authority, store, data, binding = system
    with closing(sqlite3.connect(data.sources['business'].location)) as db, db:
        db.execute('INSERT INTO orders VALUES(1),(2)')
        db.execute('CREATE TABLE suppliers(id INTEGER PRIMARY KEY)')
        db.execute('INSERT INTO suppliers VALUES(1),(2)')
    data.refresh('business')
    definition={'schema_version':1,'name':'Fournisseur de la commande','source':'data://business/main/orders',
        'target':'data://business/main/suppliers','keys':[{'source':'id','target':'id'}],
        'source_grain':['id'],'target_grain':['id'],'cardinality':'1:1',
        'provenance':{'ref':'source-metadata','method':'observed'}}
    ctx=context(authority,binding)
    with knowledge_scope(ctx):
        report=data.relationships.validate(definition=definition)
    assert report['status']=='valid'
    return authority,store,data,binding,ctx,report


def test_completed_control_offers_exact_proposal_without_read_side_business_write(observed):
    authority,_,data,binding,ctx,report=observed
    measured=enrich(authority,binding,'legacy.validate_join',{'definition':report['definition']},
        Result(data=report),SimpleNamespace(call_id='observed-validation'))
    offer=measured.data['capitalization']['assistance']
    assert measured.methodology['proactive_proposals_allowed']
    assert measured.methodology['new_user_request_required'] is False
    assert measured.data['capitalization']['catalogue_checked'] is True
    assert offer['next_action']['arguments']=={'assistance_id':offer['assistance_id']}
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM knowledge_outbox WHERE topic='knowledge.proposed'").fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==1
    handled,item=authority.intercept(binding,'legacy.km_add',offer['next_action']['arguments'],'propose-measured')
    assert handled and item['kind']=='relation' and item['status']=='proposed'
    assert item['content']==report['definition']
    assert item['acceptance_status']=='proposed' and item['certification_status']=='none'
    assert item['provenance']['support']['measurements']==report['measurements']
    assert authority.service('space').list(purpose='exploit',context=ctx)['total']==0
    _,again=authority.intercept(binding,'legacy.km_add',offer['next_action']['arguments'],'different-native-call')
    assert again['id']==item['id'] and again['outcome']=='already_exists'
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM knowledge_outbox WHERE topic='knowledge.proposed'").fetchone()[0]==1


@pytest.mark.parametrize('change', ['actor','session','source','schema','definition'])
def test_prepared_control_cannot_change_authority_or_definition(observed,change):
    authority,_,data,binding,ctx,report=observed
    service=authority.service('space')
    offer=prepare(service,report,call_id='offered',context=ctx)
    target=ctx
    if change=='actor':
        # A raw domain authority still enforces actor partitioning.
        service.revalidate=None
        target=replace(ctx,actor_id='bob')
    elif change=='session':
        service.revalidate=None
        target=replace(ctx,session_id='another-conversation')
    elif change=='source':
        service.revalidate=None
        target=replace(ctx,sources=frozenset())
    elif change=='schema':
        with authority.service('space')._db(ctx) as db:
            db.execute("UPDATE resources SET columns_json='[]' WHERE id='data://business/main/orders'")
    elif change=='definition':
        changed=deepcopy(report['definition']);changed['cardinality']='N:1'
        with pytest.raises(KnowledgeError):
            service.propose(kind='relation',content=changed,scope={},provenance='forged',
                assistance_id=offer['assistance_id'],idempotency_key='forged',context=ctx)
        return
    with pytest.raises(KnowledgeError):
        service.propose_assisted(offer['assistance_id'],idempotency_key='invalid',context=target)
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==0


def test_incomplete_measurements_never_prepare_a_business_candidate(observed):
    authority,_,data,binding,ctx,report=observed
    definition=deepcopy(report['definition']);definition['target_grain']=[]
    with knowledge_scope(ctx):
        partial=data.relationships.validate(definition=definition)
    result=enrich(authority,binding,'legacy.validate_join',{'definition':definition},Result(data=partial),
        SimpleNamespace(call_id='partial'))
    assert result.data['capitalization']['status']=='ineligible'
    assert any(action.get('action')=='declare_grain' for action in result.methodology['next_actions'])
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==0


def test_no_permission_or_delegated_worker_gets_a_deposit_action(observed):
    authority,_,data,binding,ctx,report=observed
    result=enrich(authority,{**binding,'role':'subagent'},'legacy.validate_join',{},Result(data=report),
        SimpleNamespace(call_id='delegated'))
    assert result.data['capitalization']['status']=='not_authorized'
    assert not result.data['capitalization']['next_actions']
    assert result.methodology['capitalization_permission'] is False
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==0


def test_exact_duplicate_across_aliases_has_one_object_version_and_notification(system):
    authority,_,data,binding=system;ctx=context(authority,binding);service=authority.service('space')
    first=annotation(service,ctx)
    handled,duplicate=authority.intercept(binding,'data.annotate',{'resource':'data://business/main/orders',
        'text':'  Les avoirs réduisent le montant net.  ','kind':'rule','provenance':'other-proof',
        'title':'Autre présentation'},'second-call')
    assert handled and duplicate['id']==first['id'] and duplicate['outcome']=='already_exists'
    assert duplicate['deduplication']['human_decision_unchanged']
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM knowledge_outbox WHERE topic='knowledge.proposed'").fetchone()[0]==1


def test_near_duplicate_requires_current_comparison_before_committing(system):
    authority,_,data,binding=system;ctx=context(authority,binding);service=authority.service('space')
    first=annotation(service,ctx)
    contrasting='Les avoirs ne réduisent pas le montant net.'
    prepared=annotation(service,ctx,'comparison',contrasting)
    assert prepared['outcome']=='comparison_required' and prepared['created'] is False
    replay=annotation(service,ctx,'comparison',contrasting)
    assert replay['replayed'] and replay['outcome']=='comparison_required'
    assert prepared['compared_versions']==[{'id':first['id'],'version_id':first['version_id']}]
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM knowledge_outbox WHERE topic='knowledge.proposed'").fetchone()[0]==1
    distinct=annotation(service,ctx,'distinguished',contrasting,
        compared_versions=prepared['compared_versions'],novelty_reason='Ce constat contradictoire concerne le traitement des avoirs dans cette règle.')
    assert distinct['id']!=first['id'] and distinct['status']=='proposed'
    assert distinct['provenance']['novelty_reason']


def test_pending_discovery_never_authorizes_exploitation_or_reveals_other_private_drafts(system):
    authority,_,_,binding=system;ctx=context(authority,binding);service=authority.service('space')
    first=annotation(service,ctx)
    bob=replace(ctx,actor_id='bob');service.revalidate=None
    other=annotation(service,bob,'bob-private',content='OTHER PRIVATE BUSINESS CONCLUSION')
    handled,normal=intercept_model_call(service,'legacy.doc_lookup',{},context=ctx)
    assert handled and normal['total']==0
    _,discovery=intercept_model_call(service,'legacy.doc_lookup',{'for_proposal':True},context=ctx)
    assert {item['id'] for item in discovery['items']}=={first['id']}
    assert other['id'] not in json.dumps(discovery)
    assert discovery['items'][0]['exploitable'] is False
    _,shared=intercept_model_call(service,'legacy.doc_lookup',{'for_proposal':True},context=replace(ctx,shared=True))
    assert shared['items'] == [] and shared['total'] == 0
    _,hidden=intercept_model_call(service,'legacy.doc_search',{'query':'Les avoirs','for_proposal':True},context=replace(ctx,shared=True))
    assert hidden['items'] == []


def test_concurrent_duplicate_calls_cannot_race_past_the_canonical_comparison(system):
    authority,_,data,binding=system;ctx=context(authority,binding);service=authority.service('space')
    service.revalidate=None
    with ThreadPoolExecutor(max_workers=2) as executor:
        values=list(executor.map(lambda key:annotation(service,ctx,key),('one','two')))
    assert values[0]['id']==values[1]['id']
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1


def test_assistance_schema_disallows_definition_or_forged_evidence_in_reference_mode():
    from harness.core import Capability
    from harness.compat.relationships import extended_schema
    base={'type':'object','properties':{'source_table':{'type':'string'}},'required':['source_table'],
          'additionalProperties':False}
    capability=Capability('legacy.km_add','Join',lambda *_:None,input_schema=extended_schema('km_add',base),
        permission='legacy.write',read_only=False)
    schema=proposal_contract(capability).input_schema
    validate({'assistance_id':'opaque-server-reference'},schema)
    for additional in ({'definition':{}},{'evidence':{'claim':'forged'}},{'source_table':'orders'}):
        with pytest.raises(ValidationError):
            validate({'assistance_id':'opaque-server-reference',**additional},schema)
    read=proposal_read_contract(Capability('legacy.doc_lookup','Read',lambda *_:None,
        input_schema={'type':'object','properties':{},'additionalProperties':False}))
    validate({'for_proposal':True},read.input_schema)


def test_generic_result_envelope_keeps_old_shape_until_a_methodology_is_attached():
    legacy=Result(data=[1,2]);assert 'methodology' not in legacy.to_dict()
    current=replace(legacy,methodology={'schema_version':1,'phase':'observation'})
    assert Result.from_dict(current.to_dict()).data==[1,2]
    assert Result.from_dict(current.to_dict()).methodology['schema_version']==1


def test_expired_offer_recovers_committed_write_but_never_allows_a_new_write(observed, monkeypatch):
    from datetime import datetime, timedelta, timezone
    authority,_,data,_binding,ctx,report=observed
    service=authority.service('space')
    offer=prepare(service,report,call_id='expires-soon',context=ctx,ttl_seconds=1)
    first=service.propose_assisted(offer['assistance_id'],idempotency_key='committed',context=ctx)
    expired_at = datetime.fromisoformat(offer['expires_at']) + timedelta(seconds=1)
    class ExpiredClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return expired_at.astimezone(tz or timezone.utc)
    monkeypatch.setattr('harness.knowledge.assistance.datetime', ExpiredClock)
    replay=service.propose_assisted(offer['assistance_id'],idempotency_key='committed',context=ctx)
    assert replay['replayed'] and replay['id']==first['id']
    assert '_harness_assisted_receipt' not in json.dumps(replay)
    with pytest.raises(KnowledgeError):
        service.propose_assisted(offer['assistance_id'],idempotency_key='new-after-expiry',context=ctx)
    service.revalidate=None
    with pytest.raises(KnowledgeError):
        service.propose_assisted(offer['assistance_id'],idempotency_key='committed',context=replace(ctx,session_id='other'))
    with pytest.raises(KnowledgeError):
        service.propose_assisted(offer['assistance_id'],idempotency_key='committed',context=replace(ctx,sources=frozenset()))
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0]==1


def test_schema_change_between_measurement_and_preparation_never_adopts_new_catalog(observed):
    authority,_,data,_binding,ctx,report=observed
    with closing(sqlite3.connect(data.sources['business'].location)) as db, db:
        db.execute('ALTER TABLE orders ADD COLUMN changed TEXT')
    data.refresh('business')
    with pytest.raises(KnowledgeError,match='catalogue'):
        prepare(authority.service('space'),report,call_id='old-measurement',context=ctx)
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==0


def test_source_rebinding_rejects_prepared_measurement(observed):
    authority,_,_data,_binding,ctx,report=observed
    service=authority.service('space')
    offer=prepare(service,report,call_id='original-source',context=ctx)
    service.execution_domain_resolver=lambda _uri:'different-execution-domain'
    with pytest.raises(KnowledgeError):
        service.propose_assisted(offer['assistance_id'],idempotency_key='wrong-source',context=ctx)


def test_freshness_reports_only_used_sources_without_implying_live_data_freshness(observed):
    authority,_,_,binding,_,report=observed
    result=enrich(authority,binding,'legacy.execute_sql',{'db':'business'},Result(data={'executed':True}),
        SimpleNamespace(call_id='measured-query'))
    assert result.methodology['claims_supported']=='reported_measurements_only'
    freshness=result.methodology['catalog_freshness']
    assert freshness['sources_used']==['business'] and freshness['state']=='unknown'
    assert freshness['data_freshness']=='not_measured'
    metadata=enrich(authority,binding,'legacy.describe_schema',{'db':'business'},Result(data=[]),
        SimpleNamespace(call_id='metadata'))
    assert metadata.methodology['metadata_use']=='historical_or_unconfirmed_context'


def test_raw_sql_freshness_conservatively_covers_cross_schema_connection_aliases(observed):
    authority,_,data,binding,ctx,_=observed
    from harness.data import Source
    data.sources['other_schema']=Source('other_schema','sqlite',data.sources['business'].location,'other')
    authority.context=lambda *_args,**_kwargs:replace(ctx,sources=ctx.sources|{'other_schema'})
    result=enrich(authority,binding,'legacy.execute_sql',{'db':'business','sql':'SELECT 1'},Result(data={}),
        SimpleNamespace(call_id='cross-schema-query'))
    freshness=result.methodology['catalog_freshness']
    assert freshness['source_scope']=='connection_domain_conservative'
    assert freshness['sources_used']==['business','other_schema']
    assert freshness['state']=='unknown'


def test_unverifiable_raw_sql_domain_cannot_claim_current_metadata(observed,monkeypatch):
    authority,_,_,binding,_,_=observed
    monkeypatch.setattr('harness.product.sql_scope.connection_domain',lambda _source:None)
    result=enrich(authority,binding,'data.query',{'source':'business','sql':'SELECT 1'},Result(data={}),
        SimpleNamespace(call_id='domain-unknown'))
    freshness=result.methodology['catalog_freshness']
    assert freshness['state']=='unknown' and freshness['reason']=='sql_connection_domain_unconfirmed'


@pytest.mark.parametrize('mode,expected',[('auto',True),('never',False)])
def test_investigation_methodology_uses_actual_profile_not_the_requested_mode(observed,mode,expected):
    authority,_,data,binding,ctx,_=observed
    with knowledge_scope(ctx):
        report=data.investigate('data://business/main/orders',measure=mode)
    result=enrich(authority,binding,'data.investigate',{'resource':report['resource'],'measure':mode},
        Result(data=report),SimpleNamespace(call_id='investigate-'+mode))
    assert (result.methodology['phase']=='observation') is expected
    assert result.methodology['claims_supported']==('reported_measurements_only' if expected else
        'recorded_context_without_current_freshness_assurance')


def test_bounded_metadata_source_extraction_never_claims_complete_coverage(observed):
    authority,_,_,binding,_,_=observed
    result=enrich(authority,binding,'legacy.data_lineage',{'db':'business'},
        Result(data={'resources':['data://business/main/orders']*2049+['data://other/main/later']}),
        SimpleNamespace(call_id='large-graph'))
    proof=result.methodology['catalog_freshness']
    assert proof['source_scope_complete'] is False and proof['state']=='unknown'
    assert proof['reason']=='catalog_source_scope_truncated'
