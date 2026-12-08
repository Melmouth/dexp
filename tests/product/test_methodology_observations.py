"""Real local catalogue → typed checks → measured proposal, with no read-side KM write."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
import json
import sqlite3
from types import SimpleNamespace

import pytest

from harness.connectors import sql as sql_connector
from harness.core import Capability, Registry, Result
from harness.graph import Edge, GraphSnapshot, Node, Provenance
from harness.knowledge import KnowledgeError,knowledge_scope
from harness.knowledge.assistance import prepare
from harness.product.methodology_sql import GENERIC_SCOPE_DESCRIPTION,inspect_statement,observe_joins,predicate_key,relation_key
from harness.product.tool_methodology import enrich

from test_tool_methodology import base_system, system  # noqa: F401


PURCHASE_SQL='''SELECT h.user_id,buyer.user_sk,buyer_org.organisation_sk
 FROM main.purchase_order_item l
 JOIN main.purchase_order h USING(purchase_order_id)
 JOIN main.d_user buyer ON buyer.user_id=h.user_id
 AND h.ordered_at>=buyer._record_start_date
 AND (buyer._record_end_date IS NULL OR h.ordered_at<buyer._record_end_date)
 AND NOT buyer.is_deleted
 JOIN main.d_organisation buyer_org ON buyer_org.organisation_sk=buyer.organisation_sk
 AND NOT buyer_org.is_deleted'''
RECEIPT_SQL='''SELECT l.goods_receipt_item_id,p.user_id
 FROM main.goods_receipt_item l
 JOIN main.f_purchase_order_item p USING(purchase_order_item_id)'''
NAMES=('purchase_order_item','purchase_order','d_user','d_organisation','goods_receipt_item','f_purchase_order_item')


@pytest.fixture
def buyer_system(system):
    authority,store,data,binding=system
    with sqlite3.connect(data.sources['business'].location) as db:
        db.executescript('''CREATE TABLE purchase_order(purchase_order_id INTEGER PRIMARY KEY,user_id INTEGER,ordered_at TIMESTAMP);
          CREATE TABLE purchase_order_item(purchase_order_item_id INTEGER PRIMARY KEY,purchase_order_id INTEGER);
          CREATE TABLE d_user(user_sk INTEGER PRIMARY KEY,user_id INTEGER,organisation_sk INTEGER,
            _record_start_date TIMESTAMP,_record_end_date TIMESTAMP,is_deleted BOOLEAN);
          CREATE TABLE d_organisation(organisation_sk INTEGER PRIMARY KEY,is_deleted BOOLEAN);
          CREATE TABLE goods_receipt_item(goods_receipt_item_id INTEGER PRIMARY KEY,purchase_order_item_id INTEGER);
          CREATE TABLE f_purchase_order_item(purchase_order_item_id INTEGER PRIMARY KEY,user_id INTEGER);
          INSERT INTO purchase_order VALUES(1,10,'2026-01-01');
          INSERT INTO purchase_order_item VALUES(11,1);
          INSERT INTO d_user VALUES(101,10,201,'2020-01-01',NULL,0);
          INSERT INTO d_organisation VALUES(201,0);
          INSERT INTO goods_receipt_item VALUES(21,11);
          INSERT INTO f_purchase_order_item VALUES(11,10);''')
    data.refresh('business')
    provenance=Provenance('local-catalogue-fixture',method='observed')
    nodes=[]
    for name in NAMES:
        uri='data://business/main/'+name
        _,_,_,row=data._resource(uri)
        nodes.append(Node(uri,'dataset',name,'main',{'columns':json.loads(row['columns_json'])},provenance))
    operations=[];edges=[]
    for label,sql,inputs,output in (
            ('purchases',PURCHASE_SQL,NAMES[:4],'f_purchase_order_item'),
            ('receipts',RECEIPT_SQL,('goods_receipt_item','f_purchase_order_item'),None)):
        uri='etl://business/operations/'+label;operations.append(uri)
        nodes.append(Node(uri,'operation',label,properties={'expression':sql,'language':'sql'},provenance=provenance))
        for item in inputs:
            edges.append(Edge('urn:reads:'+label+':'+item,'data://business/main/'+item,uri,'reads',provenance=provenance))
        if output:edges.append(Edge('urn:writes:'+label,uri,'data://business/main/'+output,'writes',provenance=provenance))
    # The parent fixture controls this clock for SQL snapshots too. Mixing it
    # with the host wall clock makes valid fixture updates fail after WSL sync.
    observed_at=sql_connector.utc_now()
    data.ingest(GraphSnapshot('business','methodology-fixture',observed_at,
        tuple(nodes),tuple(edges),complete=False).to_dict())
    registry=Registry()
    for name in ('validate_join','execute_sql','profile_table','check_duplicates','km_list','km_lookup','doc_lookup','doc_add','km_add','etl_get_sql','etl_inspect_processor'):
        registry.register(Capability('legacy.'+name,'Fixture existing MCP surface',lambda args,ctx:None,
            input_schema={'type':'object'},permission='legacy',read_only=name not in ('doc_add','km_add')))
    runtime=SimpleNamespace(data_service=data,registry=registry)
    authority.bridge.runtime=lambda workspace:runtime
    return authority,store,data,binding,operations


@pytest.mark.parametrize('clock_shift', [-120, 120])
def test_fixture_observations_share_one_clock_despite_host_adjustments(system, request, monkeypatch, clock_shift):
    host_datetime = datetime

    class AdjustedClock(host_datetime):
        @classmethod
        def now(cls, tz=None):
            return host_datetime.now(tz) + timedelta(seconds=clock_shift)

    # SQL's controlled sequence is already installed by system. Move the host
    # clock before constructing the dependent graph fixture, in either direction.
    monkeypatch.setattr(__name__ + '.datetime', AdjustedClock)
    _, _, data, _, _ = request.getfixturevalue('buyer_system')
    snapshot = data.graph_store.get_snapshot('business', 'methodology-fixture').to_dict()
    previous = snapshot['observed_at']
    snapshot['snapshot_id'] = 'subsequent-fixture-observation'
    snapshot['observed_at'] = sql_connector.utc_now()
    assert host_datetime.fromisoformat(snapshot['observed_at']) > host_datetime.fromisoformat(previous)
    data.ingest(snapshot)
    # A future-dated workaround would leave SQL unable to publish its next
    # observation. Both producers must keep using the same increasing sequence.
    data.refresh('business')


def review(buyer_system,request,*,name='legacy.etl_get_sql',arguments=None,changes=None):
    authority,_,_,binding,operations=buyer_system
    binding={**binding,'current_user_request':request,**(changes or {})}
    value=Result(data={'expressions':[{'operation_id':operation} for operation in operations]})
    result=enrich(authority,binding,name,arguments or {'table':'data://business/main/f_purchase_order_item'},
        value,SimpleNamespace(call_id='source-call',run_id='source-run'))
    return result.methodology['review']


def test_four_observed_buyer_relations_get_exact_controls_without_read_side_proposals(buyer_system):
    authority,_,_,binding,_=buyer_system
    observed=review(buyer_system,'Analyse comment sont attribués les achats et vérifie les exclusions.')
    assert observed['intent']['empirical_required']
    definitions=[item['definition'] for item in observed['relations'] if item['status']=='observed']
    assert len(definitions)==4
    temporal=next(item for item in definitions if item['target'].endswith('/d_user'))
    encoded=json.dumps(temporal)
    assert all(field in encoded for field in ('user_id','ordered_at','_record_start_date','_record_end_date','is_deleted'))
    assert '"value": false' in encoded and '"op": "gte"' in encoded and '"op": "lt"' in encoded
    assert temporal['source_grain']==['purchase_order_id'] and temporal['target_grain']==['user_sk']
    binary=[check for check in observed['empirical_checks'] if check['kind']=='relation_structure_coverage_multiplicity']
    assert len(binary)==4
    assert all(check['status']=='required' and check['next_action']['name']=='validate_join' for check in binary)
    assert observed['focus_subjects']==['data://business/main/f_purchase_order_item']
    assert all(action['arguments']['for_proposal'] for action in observed['annotation_review']['next_actions'])
    assert observed['source_call_id']=='source-call' and observed['runtime_run_id']=='source-run'
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==0


def test_same_transformation_documentation_does_not_require_empirical_queries(buyer_system):
    observed=review(buyer_system,'Décris uniquement le lignage et le schéma, sans interroger les données.')
    assert observed['intent']['kind']=='documentation'
    assert len(observed['relations'])==4
    assert observed['empirical_checks']==[]
    assert not any(action['name']=='validate_join' for action in observed['next_actions'])


def test_complete_relation_control_preserves_offer_and_returns_to_same_predicate(buyer_system):
    authority,_,data,binding,_=buyer_system
    first=review(buyer_system,'Vérifie les conditions d’attribution des achats.')
    candidate=next(item for item in first['relations'] if item['definition']['target'].endswith('/d_user'))
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(ctx):report=data.relationships.validate(definition=candidate['definition'])
    assert report['structural_validity']['status']=='valid'
    population=first['population_scopes'][candidate['population_scope_ref']]
    context={**population,'semantic_scope':candidate['semantic_scope'],
        'population_status':candidate['population_status'],'population_scope_ref':candidate['population_scope_ref']}
    binding={**binding,'methodology_relation_context':lambda identifier:context}
    enriched=enrich(authority,binding,'legacy.validate_join',{'definition':candidate['definition']},
        Result(data=report),SimpleNamespace(call_id='measured-control',run_id='run'))
    updated=enriched.methodology['review']['relations'][0]
    assert updated['predicate_key']==candidate['predicate_key']
    assert updated['id']==candidate['id'] and updated['status']=='validated'
    assert updated['next_actions'][0]['name']=='km_add'
    assert set(updated['next_actions'][0]['arguments'])=={'assistance_id'}
    fact=enriched.methodology['review']['annotation_review']
    assert fact['eligible'] and fact['status']=='reusable_finding'
    assert fact['candidate']['kind']=='temporal_attribution'
    assert fact['candidate']['suggested_category']=='rule'
    assert fact['candidate']['conditions']==candidate['definition']['conditions']
    assert fact['candidate']['report']['source_state']['transformation_context']==context
    assert fact['candidate']['measured_support_ref']['call_id']=='measured-control'
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==1


@pytest.mark.parametrize('status',['proposed','personal','certified'])
def test_real_governed_exact_relation_stays_capitalized_after_current_measurement(buyer_system,status):
    from harness.product.methodology_annotations import capitalized_relation_fact,catalogued_relation_fact
    authority,_,data,binding,_=buyer_system
    candidate=next(item['definition'] for item in review(buyer_system,'Vérifie les attributions.')['relations']
        if item.get('definition',{}).get('source')=='data://business/main/purchase_order'
        and item['definition'].get('target')=='data://business/main/d_user')
    candidate.update(source_grain=['purchase_order_id'],target_grain=['user_sk'])
    candidate['description']='Attribution temporelle mesurée entre commandes et versions utilisateur.'
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    service=authority.service('space')
    with knowledge_scope(ctx):
        report=data.relationships.validate(definition=candidate)
        offer=prepare(service,report,call_id='governed-relation',context=ctx)
        item=service.propose_assisted(offer['assistance_id'],idempotency_key='governed-first',context=ctx)
    if status in {'personal','certified'}:
        human=replace(ctx,caller='human')
        with knowledge_scope(human):
            item=service.decide(item['id'],decision='accept',expected_revision=item['state_revision'],
                version_id=item['version_id'],idempotency_key='governed-accept',context=human)
    if status=='certified':
        steward=replace(authority.context('steward','space'),caller='human')
        with knowledge_scope(steward):
            item=service.certify(item['id'],expected_revision=item['state_revision'],
                idempotency_key='governed-certify',context=steward)
    assert item['status']==status
    with knowledge_scope(ctx):
        current=data.relationships.validate(definition=candidate)
        result=enrich(authority,binding,'legacy.validate_join',{'definition':candidate},Result(data=current),
            SimpleNamespace(call_id='governed-current',run_id='run'))
        duplicate=service.propose_assisted(offer['assistance_id'],idempotency_key='governed-duplicate',context=ctx)
        replay=service.propose_assisted(offer['assistance_id'],idempotency_key='governed-duplicate',context=ctx)
    fact=result.methodology['review']['annotation_review']['candidate']
    capitalization=result.data['capitalization']
    assert capitalization['status']=='already_known'
    assert catalogued_relation_fact(fact,capitalization['comparison'])
    assert duplicate['outcome']=='already_exists' and duplicate['created'] is False
    assert replay['id']==item['id'] and replay['version_id']==item['version_id']
    assert duplicate['status']==status and duplicate['acceptance_status']==item['acceptance_status']
    assert duplicate['certification_status']==item['certification_status']
    assert capitalized_relation_fact(fact,[duplicate])
    with service._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1


@pytest.mark.parametrize('name',['legacy.search_columns','legacy.km_find_path'])
def test_existing_tools_also_expose_typed_subjects(buyer_system,name):
    observed=review(buyer_system,'Documente le schéma.',name=name,
        arguments={'source':'data://business/main/purchase_order','target':'data://business/main/d_user'})
    assert {subject['resource'] for subject in observed['observed_subjects']} >= {
        'data://business/main/purchase_order','data://business/main/d_user'}


def test_request_can_forbid_proposals_without_removing_read_controls(buyer_system):
    observed=review(buyer_system,'Analyse les attributions sans aucune écriture KM.',
        changes={'knowledge_proposals_forbidden_by_request':True})
    assert observed['annotation_review']['status']=='not_authorized'
    assert observed['annotation_review']['next_actions']==[]
    assert observed['empirical_checks']
    assert not any(action['name'] in ('km_add','doc_add') for action in observed['next_actions'])


def test_semantic_keys_preserve_predicates_but_ignore_provenance_changes(buyer_system):
    value=review(buyer_system,'Vérifie les attributions.')['relations'][0]['definition']
    other=deepcopy(value);other['name']='Another label';other['provenance']['ref']='another-read'
    assert relation_key(value)==relation_key(other)
    other['cardinality']='1:1'
    assert predicate_key(value)==predicate_key(other)
    assert relation_key(value)!=relation_key(other)
    other['keys']=[{'source':'different','target':'different'}]
    assert predicate_key(value)!=predicate_key(other)


@pytest.mark.parametrize('predicate',[
    'h.user_id=u.user_id AND ABS(h.user_id)=u.user_id',
    'h.user_id=u.user_id AND other.id=u.user_id',
    'h.user_id=u.user_id AND CURRENT_TIMESTAMP<u._record_end_date'])
def test_unsupported_condition_never_becomes_a_partial_column_pair(predicate):
    tables={('','main','purchase_order'):'data://business/main/purchase_order',
        ('','main','d_user'):'data://business/main/d_user'}
    observed,limits=observe_joins('SELECT * FROM main.purchase_order h JOIN main.d_user u ON '+predicate,
        tables=tables,columns={},dialect='sqlite',operation='op',provenance_ref='sql')
    assert not limits and len(observed)==1
    assert observed[0]['status']=='blocked' and observed[0]['definition'] is None


def test_ambiguous_using_is_blocked_and_representable_pair_filters_are_preserved():
    tables={('','main',name):'data://business/main/'+name for name in ('a','b','c')}
    columns={uri:{'id'} for uri in tables.values()}
    values,_=observe_joins('SELECT * FROM main.a a JOIN main.b b ON a.id=b.id JOIN main.c c USING(id)',
        tables=tables,columns=columns,dialect='sqlite',operation='op',provenance_ref='sql')
    assert values[0]['status']=='observed' and values[1]['status']=='blocked'
    values,_=observe_joins('SELECT * FROM main.a a JOIN main.b b ON a.id=b.id WHERE a.id>1',
        tables=tables,columns=columns,dialect='sqlite',operation='op',provenance_ref='sql')
    assert values[0]['definition']['conditions']['op']=='gt'
    assert values[0]['population_status']=='represented_in_binary_definition'
    assert values[0]['population_context']['clauses'][0]['kind']=='where'


def test_global_population_filters_are_preserved_without_claiming_binary_completeness():
    tables={('','main',name):'data://business/main/'+name for name in ('a','b','c')}
    columns={uri:{'id'} for uri in tables.values()}
    sql='SELECT * FROM main.a a JOIN main.b b ON a.id=b.id JOIN main.c c ON b.id=c.id WHERE a.id>1 AND ABS(c.id)=a.id'
    values,_=observe_joins(sql,tables=tables,columns=columns,dialect='sqlite',operation='op',provenance_ref='sql')
    assert values[0]['status']=='observed' and values[0]['predicate_complete']
    assert values[0]['definition']['conditions']['op']=='gt'
    assert values[0]['population_status']=='unresolved'
    assert values[0]['semantic_scope']=='binary_join_predicate_only'
    assert 'ABS(c.id)' in values[0]['population_context']['clauses'][0]['sql']
    assert values[0]['unresolved_population_predicates'][0]['foreign_roles']==['c']


def test_outer_join_where_filter_does_not_claim_on_measurement_proves_output_population():
    tables={('','main',name):'data://business/main/'+name for name in ('a','b')}
    values,_=observe_joins('SELECT * FROM main.a a LEFT JOIN main.b b ON a.id=b.id WHERE b.active=TRUE',
        tables=tables,columns={},dialect='sqlite',operation='op',provenance_ref='sql')
    assert values[0]['status']=='observed' and values[0]['definition']['conditions']['left']['column']=='active'
    assert values[0]['population_status']=='unresolved'
    assert values[0]['unresolved_population_predicates'][0]['reason']=='outer_join_population_not_represented_by_on'


def test_multiple_joins_have_a_composition_scope_even_without_where():
    tables={('','main',name):'data://business/main/'+name for name in ('a','b','c')}
    values,_=observe_joins('SELECT * FROM main.a a JOIN main.b b ON a.id=b.id JOIN main.c c ON b.id=c.id',
        tables=tables,columns={},dialect='sqlite',operation='op',provenance_ref='sql')
    assert len(values)==2 and all(item['status']=='observed' for item in values)
    assert all(item['population_status']=='unresolved' for item in values)
    assert len(values[0]['population_context']['joins'])==2
    assert values[0]['unresolved_population_predicates'][0]['reason']=='other_join_population_effects'


def test_same_binary_predicate_in_two_operations_retains_both_population_checks(buyer_system,monkeypatch):
    import harness.product.methodology_observations as module
    original=module.observe_joins
    def scoped(*args,**kwargs):
        values,limits=original(PURCHASE_SQL+' WHERE ABS(buyer_org.organisation_sk)>0',**kwargs)
        # Keep one identical binary predicate but two distinct operation scopes.
        selected=next(item for item in values if item['definition'] and item['target'].endswith('/d_user'))
        return [selected],limits
    monkeypatch.setattr(module,'observe_joins',scoped)
    observed=review(buyer_system,'Analyse comment les achats sont attribués.')
    assert len(observed['relations'])==2
    assert len({item['predicate_key'] for item in observed['relations']})==1
    assert len(observed['population_scopes'])==2
    assert len([check for check in observed['empirical_checks'] if check['kind']=='relation_structure_coverage_multiplicity'])==1
    assert len([check for check in observed['empirical_checks'] if check['kind']=='transformation_population_effects'])==2


def test_generic_relation_without_bound_population_context_is_not_offered_as_etl_knowledge(buyer_system):
    authority,_,data,binding,_=buyer_system
    candidate=review(buyer_system,'Vérifie les achats.')['relations'][0]['definition']
    candidate['description']=GENERIC_SCOPE_DESCRIPTION
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(ctx):report=data.relationships.validate(definition=candidate)
    assert report['structural_validity']['status']=='valid'
    measured=enrich(authority,binding,'legacy.validate_join',{'definition':candidate},Result(data=report),
        SimpleNamespace(call_id='unbound-scope',run_id='run'))
    assert measured.data['status']=='valid'
    assert measured.data['capitalization']['status']=='ineligible'
    assert measured.data['capitalization']['issue']['code']=='transformation_context_required'


@pytest.mark.parametrize('changed_schema',[False,True])
def test_assistance_and_knowledge_keep_every_population_source_fence(buyer_system,changed_schema):
    authority,_,data,binding,_=buyer_system
    service=authority.service('space')
    candidate=review(buyer_system,'Vérifie les achats.')['relations'][0]['definition']
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(ctx):report=data.relationships.validate(definition=candidate)
    dependency='data://restricted/main/contract_scope'
    # Domain fixture: declare a trusted adapter but do not open its source.
    # This also gives the assistance validator an explicit normalization port.
    from harness.connectors import SqlConnector
    from harness.data.sources import Source
    data.connector_registry.bind(SqlConnector(Source('restricted','sqlite',data.sources['business'].location)))
    with data._connect() as db:
        original=dict(db.execute('SELECT * FROM resources WHERE id=?',(candidate['source'],)).fetchone())
        original.update(id=dependency,source='restricted',name='contract_scope')
        fields=list(original)
        db.execute('INSERT INTO resources('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+')',
            [original[field] for field in fields])
    full=replace(ctx,sources=ctx.sources|{'restricted'})
    service.revalidate=None
    context={'schema_version':1,'semantic_scope':'binary_join_predicate_only',
        'population_status':'unresolved','source_resources':[candidate['source'],candidate['target'],dependency],
        'sources':['business','restricted'],'source_resolution_complete':True,
        'population_context':{'clauses':[{'kind':'where','sql':'restricted population constraint'}]}}
    report['source_state']['transformation_context']=context
    with knowledge_scope(full):offer=prepare(service,report,call_id='full-context',context=full)
    if changed_schema:
        with data._connect() as db:db.execute('UPDATE resources SET columns_json=? WHERE id=?',('[]',dependency))
        with knowledge_scope(full),pytest.raises(KnowledgeError) as error:
            service.propose_assisted(offer['assistance_id'],idempotency_key='changed-context',context=full)
        assert error.value.code=='knowledge_assistance_schema_changed'
        return
    with knowledge_scope(full):
        item=service.propose_assisted(offer['assistance_id'],idempotency_key='full-context-proposal',context=full)
    assert item['sources']==['business','restricted']
    assert item['provenance']['support']['source_state']['transformation_context']==context
    with knowledge_scope(ctx),pytest.raises(KnowledgeError):
        service.get(item['id'],context=ctx)
    human=replace(full,caller='human')
    with knowledge_scope(human):
        item=service.decide(item['id'],decision='accept',expected_revision=item['state_revision'],
            version_id=item['version_id'],idempotency_key='accept-context',context=human)
    with knowledge_scope(ctx),pytest.raises(KnowledgeError):
        service.get(item['id'],purpose='exploit',context=ctx)
    steward=replace(authority.context('steward','space'),sources=full.sources,caller='human')
    with knowledge_scope(steward):
        item=service.certify(item['id'],expected_revision=item['state_revision'],
            idempotency_key='certify-context',context=steward)
    bob=authority.context('bob','space')
    full_bob=replace(bob,sources=full.sources)
    with knowledge_scope(full_bob):assert service.get(item['id'],purpose='exploit',context=full_bob)['status']=='certified'
    with knowledge_scope(bob),pytest.raises(KnowledgeError):
        service.get(item['id'],purpose='exploit',context=bob)


def test_typical_review_does_not_open_a_source_connection(buyer_system,monkeypatch):
    from harness.data.sources import Source
    def forbidden(*args,**kwargs):raise AssertionError('metadata review must not open a data source')
    monkeypatch.setattr(Source,'connect',forbidden)
    assert review(buyer_system,'Analyse les attributions.')['empirical_checks']


def test_executed_user_count_has_one_subject_and_does_not_claim_join_coverage(buyer_system):
    authority,_,_,binding,_=buyer_system
    result=enrich(authority,{**binding,'current_user_request':'Combien d’utilisateurs actifs ?'},
        'legacy.execute_sql',{'db':'business','sql':'SELECT count(*) FROM main.d_user WHERE NOT is_deleted'},
        Result(data={'rows':[[1]]}),SimpleNamespace(call_id='counted',run_id='run'))
    observed=result.methodology['review']
    assert observed['statement_observations'][0]['subjects']==['data://business/main/d_user']
    assert observed['statement_observations'][0]['join_count']==0
    assert observed['statement_observations'][0]['aggregates']==['count']
    assert observed['relations']==[] and observed['empirical_checks']==[]


def test_executed_join_statement_reports_actual_tables_and_complete_shape():
    tables={('','main',name):'data://business/main/'+name for name in ('a','b')}
    observation=inspect_statement('SELECT sum(a.amount) FROM main.a a LEFT JOIN main.b b ON a.id=b.id WHERE b.id IS NULL',
        tables=tables,dialect='sqlite')
    assert observation['subjects']==sorted(tables.values())
    assert observation['join_count']==1 and observation['aggregates']==['sum']
    assert observation['has_null_test'] and observation['has_filter']
    assert observation['resolution_complete']


@pytest.mark.parametrize('change',[{'source_resolution_complete':False},{'sources':['forged']},
    {'schema_version':True},{'source_resources':['data://unknown/main/object']}])
def test_unknown_or_forged_transformation_dependencies_never_prepare_an_offer(buyer_system,change):
    authority,_,data,binding,_=buyer_system
    candidate=review(buyer_system,'Vérifie les achats.')['relations'][0]['definition']
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(ctx):report=data.relationships.validate(definition=candidate)
    context={'schema_version':1,'source_resources':[candidate['source'],candidate['target']],
        'sources':['business'],'source_resolution_complete':True}
    context.update(change)
    report['source_state']['transformation_context']=context
    with knowledge_scope(ctx),pytest.raises((KnowledgeError,ValueError)):
        prepare(authority.service('space'),report,call_id='invalid-transformation',context=ctx)
    with authority.service('space')._db(ctx) as db:
        assert db.execute('SELECT count(*) FROM knowledge_assistance').fetchone()[0]==0


def test_full_context_is_preserved_by_server_resolver_through_validation_and_km(buyer_system):
    authority,_,data,binding,_=buyer_system
    candidate=review(buyer_system,'Vérifie les achats.')['relations'][0]['definition']
    candidate['description']=GENERIC_SCOPE_DESCRIPTION
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(ctx):report=data.relationships.validate(definition=candidate)
    expected=predicate_key(candidate)
    scope={'schema_version':1,'semantic_scope':'binary_join_predicate_only','population_status':'unresolved',
        'population_scope_ref':'context','source_resources':[candidate['source'],candidate['target']],
        'sources':['business'],'source_resolution_complete':True,
        'population_context':{'clauses':[{'kind':'where','sql':'a complete observed population constraint'}]}}
    def resolve(identifier):
        assert identifier==expected
        return scope
    result=enrich(authority,{**binding,'methodology_relation_context':resolve},'legacy.validate_join',
        {'definition':candidate},Result(data=report),SimpleNamespace(call_id='resolved',run_id='run'))
    assert result.data['capitalization']['status']=='prepared'
    assert result.methodology['review']['relations'][0]['population_status']=='unresolved'
    offer=result.data['capitalization']['assistance']
    with knowledge_scope(ctx):
        proposal=authority.service('space').propose_assisted(offer['assistance_id'],
            idempotency_key='scope-preserved',context=ctx)
    assert proposal['summary']==GENERIC_SCOPE_DESCRIPTION
    assert proposal['provenance']['support']['source_state']['transformation_context']==scope


def test_large_existing_business_result_defers_whole_operations_without_truncating_data(buyer_system):
    from harness.product.methodology_limits import encoded_size
    authority,_,data,binding,operations=buyer_system
    runtime=authority.bridge.runtime(None);runtime.max_result_bytes=1_000_000
    runtime.max_stored_result_bytes=1_000_000
    snapshot=data.graph_store.get_snapshot('business','methodology-fixture').to_dict()
    snapshot['snapshot_id']='large-operation-context'
    snapshot['observed_at']=sql_connector.utc_now()
    literal='q'*35000
    for node in snapshot['nodes']:
        if node['id'].endswith('/operations/purchases'):
            node['properties']['expression']+=f" WHERE '{literal}'='{literal}'"
    data.ingest(snapshot)
    payload={'text':'x'*890_000,'expressions':[{'operation_id':operation} for operation in operations]}
    result=enrich(authority,{**binding,'current_user_request':'Analyse les exclusions du flux.'},
        'legacy.etl_get_sql',{'table':'data://business/main/d_user'},Result(data=payload),
        SimpleNamespace(call_id='large-source',run_id='run'))
    assert result.ok and result.data==payload
    assert encoded_size(result.to_dict())<=runtime.max_result_bytes
    observed=result.methodology['review']
    assert observed['deferred_count']>0
    assert any(item['reason']=='methodology_review_size_frontier' for item in observed['frontier'])
    for item in observed['frontier']:
        if item.get('operation'):
            assert item['next_action']['name']=='etl_inspect_processor'
            assert all(relation.get('operation')!=item['operation'] for relation in observed['relations'])


def test_near_ceiling_result_keeps_business_data_and_returns_explicit_deferred_header(buyer_system):
    from harness.product.methodology_limits import encoded_size
    authority,_,_,binding,operations=buyer_system
    runtime=authority.bridge.runtime(None)
    payload={'text':'x'*20000,'expressions':[{'operation_id':operation} for operation in operations]}
    runtime.max_result_bytes=encoded_size(Result(data=payload).to_dict())+4096
    result=enrich(authority,{**binding,'current_user_request':'Analyse les exclusions.'},
        'legacy.etl_get_sql',{'table':'data://business/main/d_user'},Result(data=payload),
        SimpleNamespace(call_id='near-ceiling',run_id='run'))
    assert result.data==payload and result.ok
    assert encoded_size(result.to_dict())<=runtime.max_result_bytes
    assert result.methodology['review']['status']=='deferred'
    assert result.methodology['review']['annotation_review']['eligible'] is False


def test_no_reusable_fact_from_metadata_counts_empty_or_incomplete_measurement():
    from harness.product.methodology_annotations import reusable_fact
    assert reusable_fact({'rows':[[3]]}) is None
    assert reusable_fact({'definition':{},'incomplete_checks':[{'code':'grain_not_declared'}]}) is None
    assert reusable_fact({'definition':{},'source_state':{'read_snapshot':'snapshot'},
        'measurements':{'source_matches':{'rows':0}},'relation_revision':'revision'}) is None


def test_dbt_like_missing_primary_keys_get_typed_grain_repairs_without_repeating_empty_validation(buyer_system):
    authority,_,data,binding,_=buyer_system
    with data._connect() as db:
        for name in ('purchase_order','d_user'):
            uri='data://business/main/'+name
            columns=json.loads(db.execute('SELECT columns_json FROM resources WHERE id=?',(uri,)).fetchone()[0])
            for column in columns:column['primary_key']=False
            db.execute('UPDATE resources SET columns_json=? WHERE id=?',(json.dumps(columns),uri))
    observed=review(buyer_system,'Analyse les attributions des achats.')
    candidate=next(item for item in observed['relations'] if item.get('target','').endswith('/d_user'))
    assert candidate['definition']['source_grain']==candidate['definition']['target_grain']==[]
    assert {part['side'] for part in candidate['grain_completion']}=={'source','target'}
    assert all(part['observed_columns'] for part in candidate['grain_completion'])
    assert all(action['name']!='validate_join' for action in candidate['next_actions'])
    assert candidate['completion_action']['requires_arguments']==['definition.source_grain','definition.target_grain']
    ctx=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with knowledge_scope(ctx):report=data.relationships.validate(definition=candidate['definition'])
    assert any(item['code']=='grain_not_declared' for item in report['incomplete_checks'])
    result=enrich(authority,binding,'legacy.validate_join',{'definition':candidate['definition']},Result(data=report),
        SimpleNamespace(call_id='grain-incomplete',run_id='run'))
    repair=result.methodology['review']['relations'][0]
    assert any(action['name']=='check_duplicates' and action['requires_arguments']==['columns']
        for action in repair['next_actions'])
    assert result.methodology['review']['annotation_review']['eligible'] is False


def test_executed_query_joins_are_candidates_without_claiming_source_transformation(buyer_system):
    authority,_,_,binding,_=buyer_system
    sql='SELECT l.purchase_order_item_id,h.user_id FROM main.purchase_order_item l JOIN main.purchase_order h USING(purchase_order_id)'
    result=enrich(authority,{**binding,'current_user_request':'Analyse ces commandes.'},'legacy.execute_sql',
        {'db':'business','sql':sql},Result(data={'rows':[[11,10]]}),SimpleNamespace(call_id='executed-join',run_id='run'))
    observed=result.methodology['review']
    assert len(observed['relations'])==1
    assert observed['relations'][0]['origin']=='executed_model_query'
    assert observed['relations'][0]['source_transformation_certified'] is False
    assert observed['relations'][0]['definition']['keys']==[{'source':'purchase_order_id','target':'purchase_order_id'}]
    assert not any(check['kind']=='transformation_population_effects' for check in observed['empirical_checks'])


def test_numeric_intervals_are_not_mislabelled_as_measured_temporal_attribution():
    from harness.product.methodology_annotations import reusable_fact
    definition={'source':'data://business/main/a','target':'data://business/main/b','keys':[{'source':'id','target':'id'}],
        'conditions':{'all':[{'op':'gte','left':{'side':'source','column':'amount'},'right':{'side':'target','column':'minimum'}},
            {'any':[{'op':'lt','left':{'side':'source','column':'amount'},'right':{'side':'target','column':'maximum'}},
                    {'op':'is_null','operand':{'side':'target','column':'maximum'}}]}]}}
    data={'definition':definition,'source_state':{'read_snapshot':'actual-snapshot'},'relation_revision':'version',
        'measurements':{'source_matches':{'rows':2,'joined_rows':2,'multi_match_rows':0}},
        'structural_validity':{'status':'valid'},'aggregation_safety':{'source_rows_multiplied':False}}
    schemas={definition['source']:{'columns':[{'name':'amount','type':'numeric'}]},
        definition['target']:{'columns':[{'name':'minimum','type':'numeric'},{'name':'maximum','type':'numeric'}]}}
    assert reusable_fact(data,schemas=schemas) is None


@pytest.mark.parametrize('sql,subjects,complete,joins,aggregates',[
    ('WITH c AS(SELECT a.id,a.amount FROM main.a a JOIN main.b b ON a.id=b.id) SELECT sum(amount) FROM c',
     ('a','b'),True,1,['sum']),
    ('WITH c AS(SELECT * FROM main.a) SELECT count(*) FROM c',('a',),True,0,['count']),
    ('WITH c AS(SELECT * FROM main.a) SELECT count(*) FROM main.c',('c',),True,0,['count']),
    ('WITH c AS(SELECT * FROM main.a) SELECT * FROM (WITH c AS(SELECT * FROM main.b) SELECT count(*) FROM c) nested',
     ('b',),True,0,['count']),
    ('WITH c AS(SELECT * FROM main.unknown) SELECT count(*) FROM c',(),False,0,['count']),
    ('WITH unused AS(SELECT sum(a.amount) FROM main.a a JOIN main.b b ON a.id=b.id) SELECT count(*) FROM main.c',
     ('c',),True,0,['count']),
])
def test_executed_statement_uses_reachable_sql_scopes_not_cte_names_or_unused_ctes(sql,subjects,complete,joins,aggregates):
    tables={('','main',name):'data://business/main/'+name for name in ('a','b','c')}
    observed=inspect_statement(sql,tables=tables,dialect='sqlite')
    assert observed['subjects']==['data://business/main/'+name for name in subjects]
    assert observed['resolution_complete'] is complete
    assert observed['join_count']==joins and observed['aggregates']==aggregates


@pytest.mark.parametrize('sql',['','-- comment only','/* comment only */'])
def test_empty_executed_statement_scope_is_explicitly_unavailable(sql):
    observed=inspect_statement(sql,tables={},dialect='sqlite')
    assert observed['resolution_complete'] is False and observed['subjects']==[]
