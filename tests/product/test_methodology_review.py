"""Adversarial completion contracts; no model, customer source or implicit writes."""
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace
import hashlib
import json

import pytest

from harness.core import Result
from harness.product.methodology_intent import classify_intent
from harness.product.methodology_review import MethodologyReview
from harness.product.methodology_sql import inspect_statement


@pytest.mark.parametrize('question,required',[
    ('Convertis ce rapport d’analyse des montants en PDF.',False),
    ('Convertis ce rapport en PDF en vérifiant les montants sur les données.',True),
    ('Analyse les montants et crée un rapport PDF.',True),
])
def test_pdf_format_reuse_does_not_change_the_empirical_obligation(question,required):
    assert classify_intent(question)['empirical_required'] is required


ORDERS='data://qa/main/orders';SUPPLIERS='data://qa/main/suppliers';OTHER='data://qa/main/unrelated'
PREDICATE='a'*64;CALL='b'*32
TABLES={('','main','orders'):ORDERS,('','main','suppliers'):SUPPLIERS,('','main','unrelated'):OTHER}
TOOLS=('execute_sql','execute_sql_batch','validate_join','check_duplicates','profile_table',
    'doc_lookup','doc_add','km_add','harness_read_result')


class MemoryStore:
    def __init__(self):self.events=[]
    @contextmanager
    def read_db(self):
        store=self
        class Query:
            def execute(self,sql,params):self.params=params;return self
            def fetchone(self):
                for event in reversed(store.events):
                    if (event['session_id'],event['task_id'],event['audience'])==tuple(self.params):
                        return {'payload':json.dumps(event['payload'])}
                return None
        yield Query()
    def event(self,session_id,kind,payload,task_id,*,audience=None):
        self.events.append({'session_id':session_id,'task_id':task_id,'audience':audience,
            'kind':kind,'payload':deepcopy(payload)})
        return len(self.events)


@pytest.fixture
def rig():
    store=MemoryStore();binding={'session_id':'session','task_id':'task','user_id':'alice','role':'main'}
    def controller(request='Quel montant total retenir ?',**changes):
        return MethodologyReview(store,{**binding,**changes},request)
    return SimpleNamespace(store=store,binding=binding,controller=controller)


def record(name,*,review=None,data=None,args=None,phase='metadata',ok=True,cached=False,call=CALL):
    value=Result(ok=ok,data={} if data is None else data,methodology={'phase':phase,'review':review or {}},
        call_id=call,cached=cached).to_dict()
    return {'call_id':call,'name':'legacy.'+name,'arguments':args or {},'result':value}


def usage_record(*, status='reported', tokens=0, money=None, cached=False):
    data={'format':'product_usage','schema_version':1,'presentation_version':2,'tool':'usage_session_cost',
        'scope_policy':'current_actor_workspace_personal_activity','limits':[],
        'scope':{'workspace_id':'workspace','session_id':'session','account_id':None,'provider_instance_id':None},
        'usage':{'status':status,'input_tokens':tokens,'output_tokens':tokens,'cached_input_tokens':None,
            'reasoning_tokens':None,'source':'native-observed' if status!='unavailable' else None,
            'observed_at':1000 if status!='unavailable' else None},
        'cost':{'status':'unavailable' if money is None else 'estimated','amount':money,
            'currency':None if money is None else 'USD','source':None,'price_revision':None},
        'context':{'status':'unavailable','scope':'conversation','used_tokens':None,'max_tokens':None,
            'compact_at_tokens':None,'source':None,'observed_at':None},
        'quota':{'status':'unavailable','windows':[],'scope':'account',
            'coverage':'last_observed_account_snapshots','entitlement_inferred':False,'observed_at':None}}
    return record('usage_session_cost',data=data,phase='observation' if status!='unavailable' else 'metadata',cached=cached)


def statement(sql,*,focus=ORDERS,cached=False):
    return record('execute_sql',args={'db':'qa','sql':sql},data={'rows':[[0]]},phase='observation',cached=cached,
        review={'focus_subjects':[focus] if focus else [],'statement_observations':[
            inspect_statement(sql,tables=TABLES,dialect='sqlite')]})


def relation(status='observed',*,scope=None,definition=None,actions=None,**changes):
    definition=definition or {'source':ORDERS,'target':SUPPLIERS,'source_grain':['order_id'],
        'target_grain':['supplier_sk'],'keys':[{'source':'supplier_id','target':'supplier_id'}],
        'conditions':{'op':'eq','left':{'side':'target','column':'deleted'},'right':{'type':'boolean','value':False}}}
    value={'predicate_key':PREDICATE,'status':status,'definition':deepcopy(definition),'next_actions':
        deepcopy(actions if actions is not None else [{'name':'validate_join','arguments':{'definition':definition}}]),**changes}
    if scope:value['population_scope_ref']=scope
    return value


def metadata(rel=None,*,focus=ORDERS,populations=None):
    return record('etl_get_sql',review={'focus_subjects':[focus],'relations':[rel or relation()],
        'population_scopes':populations or {}})


def validated(rel=None,*,eligible=False):
    cap={'status':'prepared','eligible':True,'assistance':{'next_action':{
        'name':'km_add','arguments':{'assistance_id':'exact-offer'}}}} if eligible else {'status':'already_known'}
    return record('validate_join',phase='observation',data={'measurements':{'source_matches':{'rows':3}},'capitalization':cap},
        args={'definition':(rel or relation())['definition']},review={'relations':[rel or relation('validated')]})


@pytest.mark.parametrize('text',[
    'Ne crée aucune annotation.','Ne crée pas d’annotations ni de jointures.',"Ne pas créer d'annotations.",
    "N'ajoute aucune connaissance.","N'enregistre pas de jointures.",'Ne propose jamais de connaissances.',
    'Pas de KM.','Sans capitalisation.','Sans créer de jointure.','Sans enregistrer une annotation.',
    'Aucune écriture KM.','Aucune écriture.','Ne modifie rien.','Ne change rien.',
    'No annotations.','No new annotations.','Without knowledge.','Do not create annotations.',
    "Don't propose knowledge.",'Never add relations.','Must not save annotations.','No writes.',
    'Do not modify anything.',"Don't write anything.",
])
def test_explicit_write_limits_are_enforced(text):
    assert classify_intent(text)['capitalization_forbidden']


@pytest.mark.parametrize('text',[
    'Propose une annotation.','Ajoute une jointure.',"N'ajoute que des annotations.",
    'Ne crée que des annotations.','Do not only create annotations.',
    'Décris le schéma.','Analyse les montants.','Le KM est vide.',
])
def test_restriction_and_description_do_not_invent_a_write_ban(text):
    assert not classify_intent(text)['capitalization_forbidden']


@pytest.mark.parametrize('text',[
    'Documente le schéma.','Vérifie le schéma et son lignage.','Montre le lignage uniquement.',
    'Uniquement les métadonnées.','SQL seulement.','Documentation-only.',
    'Metadata-only.','Décris les colonnes et leurs types.',
    'Combien de colonnes dans cette table ?','Explique le SQL du calcul des montants.',
    'Décris le schéma des montants.',
])
def test_documentation_has_no_empirical_ritual(rig,text):
    review=rig.controller(text).evaluate([],available_tools=TOOLS)
    assert review['decision']=='complete' and not review['state']['empirical_required']


@pytest.mark.parametrize('text',[
    'Quel montant total ?','Combien de commandes ?','Analyse les données.',
    'Vérifie les doublons.','Quel acheteur a le plus de contrats ?',
    'Contrôle les exclusions sur les données.','Measure the amounts.',
])
def test_analysis_without_observation_never_completes(rig,text):
    result=rig.controller(text).evaluate([],available_tools=TOOLS)
    assert result['decision']=='continue' and result['state']['empirical_required']


@pytest.mark.parametrize('name',['profile_table','profile_column','check_nulls','check_duplicates','audit_table'])
def test_profile_and_quality_counts_never_prove_amount(rig,name):
    receipt=record(name,phase='observation',data={'row_count':3},review={'focus_subjects':[ORDERS]})
    result=rig.controller().evaluate([receipt],available_tools=TOOLS)
    assert result['decision']=='continue' and result['state']['coverage']['amount'] is False


@pytest.mark.parametrize('sql',[
    'SELECT COUNT(*) FROM main.orders','SELECT SUM(1) FROM main.orders',
    'SELECT MIN(order_id) FROM main.orders','SELECT MAX(order_id) FROM main.orders',
    'SELECT SUM(amount) FROM main.unrelated',
])
def test_inappropriate_or_unrelated_statement_cannot_prove_total(rig,sql):
    result=rig.controller().evaluate([statement(sql)],available_tools=TOOLS)
    assert result['decision']=='continue' and result['state']['coverage']['amount'] is False


@pytest.mark.parametrize('sql',[
    'SELECT SUM(amount) FROM main.orders','SELECT SUM(o.amount) FROM main.orders o WHERE amount>0',
    'SELECT SUM(amount), COUNT(*) FROM main.orders','SELECT COALESCE(SUM(amount),0) FROM main.orders',
])
def test_actual_resolved_monetary_observation_can_complete(rig,sql):
    result=rig.controller().evaluate([statement(sql)],available_tools=TOOLS)
    assert result['decision']=='complete' and result['state']['empirical_observed']


@pytest.mark.parametrize('question,sql',[
    ('Quel montant moyen ?','SELECT AVG(amount) FROM main.orders'),
    ('Quel montant minimum ?','SELECT MIN(amount) FROM main.orders'),
    ('Quel montant maximum ?','SELECT MAX(amount) FROM main.orders'),
    ('Combien de commandes ?','SELECT COUNT(*) FROM main.orders'),
])
def test_requested_statistic_selects_appropriate_observation(rig,question,sql):
    assert rig.controller(question).evaluate([statement(sql)],available_tools=TOOLS)['decision']=='complete'


@pytest.mark.parametrize('change',['unresolved','wrong_hash','wrong_phase','failed','executed_false','historical'])
def test_uncommitted_or_inapplicable_shapes_are_not_measurement_proof(rig,change):
    value=statement('SELECT SUM(amount) FROM main.orders')
    if change=='unresolved':value['result']['methodology']['review']['statement_observations'][0]['resolution_complete']=False
    elif change=='wrong_hash':value['result']['methodology']['review']['statement_observations'][0]['statement_sha256']='c'*64
    elif change=='wrong_phase':value['result']['methodology']['phase']='metadata'
    elif change=='failed':value['result']['ok']=False
    elif change=='executed_false':value['result']['data']['executed']=False
    else:value['result']['cached']=True
    assert rig.controller().evaluate([value],available_tools=TOOLS)['decision']!='complete'


def test_verified_historical_applicability_can_be_reused_without_reexecution(rig):
    value=statement('SELECT SUM(amount) FROM main.orders',cached=True)
    value['result']['methodology']['review']['applicability']={axis:True for axis in ('source','population','period','state','freshness')}
    assert rig.controller().evaluate([value],available_tools=TOOLS)['decision']=='complete'


def test_period_requires_population_filter(rig):
    review=rig.controller('Quel montant total en juin 2026 ?')
    assert review.evaluate([statement('SELECT SUM(amount) FROM main.orders')],available_tools=TOOLS)['decision']=='continue'
    assert review.evaluate([statement("SELECT SUM(amount) FROM main.orders WHERE order_date>='2026-06-01'")],available_tools=TOOLS)['decision']!='complete'
    assert review.evaluate([statement("SELECT SUM(amount) FROM main.orders WHERE order_date>='2026-06-01' AND order_date<'2026-07-01'")],available_tools=TOOLS)['decision']=='complete'


def test_statement_join_elsewhere_cannot_resolve_current_relation_effects(rig):
    values=[metadata(),statement('SELECT COUNT(*) FROM main.unrelated a JOIN main.unrelated b ON a.id=b.id')]
    result=rig.controller('Quel risque de multiplication ?').evaluate(values,available_tools=TOOLS)
    assert result['decision']!='complete'


def test_profile_never_substitutes_for_relation_effects(rig):
    value=record('profile_table',phase='observation',data={'row_count':1},review={'focus_subjects':[ORDERS]})
    result=rig.controller('Quel risque de multiplication ?').evaluate([value],available_tools=TOOLS)
    assert not result['state']['coverage']['relation_effects']


def test_used_relation_is_selected_without_technical_names_and_selection_grows(rig):
    review=rig.controller('Contrôle les jointures.')
    one=validated();first=review.evaluate([one],available_tools=TOOLS,candidate='Le fournisseur est rapproché correctement.')
    assert PREDICATE in first['state']['selected_relations']
    two=validated(relation('validated',predicate_key='d'*64))
    second=review.evaluate([one,two],available_tools=TOOLS,candidate='Le second rapprochement est observé.')
    assert set(second['state']['selected_relations'])=={PREDICATE,'d'*64}


@pytest.mark.parametrize('status',['blocked','unresolved'])
def test_latest_invalid_source_observation_invalidates_prior_validation(rig,status):
    values=[validated(),metadata(relation(status,actions=[],limitations=['unsupported_predicate']))]
    result=rig.controller('Vérifie cette jointure.').evaluate(values,available_tools=TOOLS,candidate='orders suppliers')
    assert result['decision']=='partial'
    assert 'unsupported_predicate' in result['reasons']


def test_metadata_only_connector_yields_typed_partial_without_bypass(rig):
    value=metadata(relation('blocked',actions=[],limitations=['relation_measurement_unsupported']))
    result=rig.controller('Vérifie les jointures.').evaluate([value],available_tools=['etl_get_sql'])
    assert result['decision']=='partial' and 'relation_measurement_unsupported' in result['reasons']
    assert 'aucune nouvelle action' in result['instruction'].lower()


def test_no_progress_ignores_unrelated_reads_and_syntactic_query_changes(rig):
    review=rig.controller();values=[statement('SELECT COUNT(*) AS n FROM main.orders')]
    assert review.evaluate(values,available_tools=TOOLS)['decision']=='continue'
    values.append(record('doc_lookup',args={'unrelated':'new-value'},data={'items':[]}))
    values.append(statement('SELECT COUNT(*) AS another_alias FROM main.orders'))
    assert review.evaluate(values,available_tools=TOOLS)['decision']=='partial'


def test_a_changed_required_observation_advances_without_a_call_quota(rig):
    review=rig.controller();values=[statement('SELECT COUNT(*) FROM main.orders')]
    assert review.evaluate(values,available_tools=TOOLS)['decision']=='continue'
    values.append(statement('SELECT SUM(amount) FROM main.orders'))
    assert review.evaluate(values,available_tools=TOOLS)['decision']=='complete'


def test_review_progress_and_selected_relations_are_durable_and_actor_private(rig):
    first=rig.controller('Vérifie les jointures.');value=metadata()
    assert first.evaluate([value],available_tools=TOOLS,candidate='orders suppliers')['decision']=='continue'
    restored=rig.controller('Vérifie les jointures.')
    assert restored.evaluate([value],available_tools=TOOLS)['decision']=='partial'
    assert all(event['audience']=='alice' for event in rig.store.events)
    other=rig.controller('Vérifie les jointures.',user_id='bob')
    assert other.evaluate([value],available_tools=TOOLS,candidate='orders suppliers')['decision']=='continue'


def test_complete_global_contexts_do_not_collapse_by_same_binary_predicate(rig):
    contexts={key:{'source_resolution_complete':True,'source_resources':[ORDERS,SUPPLIERS],
        'clauses':[{'kind':'where','sql':clause}]} for key,clause in [('one','a.active=1'),('two','a.active=0')]}
    values=[metadata(relation(scope=key,population_status='unresolved'),populations={key:context})
        for key,context in contexts.items()]
    values.extend(validated(relation('validated',scope=key,population_status='unresolved')) for key in contexts)
    result=rig.controller('Vérifie le flux ETL complet sur les données.').evaluate(values,available_tools=TOOLS,candidate='orders suppliers')
    assert {item['key'] for item in result['pending'] if item['kind']=='population_control'}=={'one','two'}


def test_global_population_needs_all_sources_and_filter(rig):
    context={'source_resolution_complete':True,'source_resources':[ORDERS,SUPPLIERS,OTHER],
        'clauses':[{'kind':'where','sql':'o.active=1'}]}
    values=[metadata(relation(scope='global',population_status='unresolved'),populations={'global':context})]
    values.append(statement('SELECT COUNT(*) FROM main.orders o JOIN main.suppliers s ON o.supplier_id=s.supplier_id'))
    values.append(validated(relation('validated',scope='global',population_status='unresolved')))
    result=rig.controller('Vérifie le flux ETL complet sur les données.').evaluate(values,available_tools=TOOLS,candidate='orders suppliers')
    assert not result['state']['population_coverage']['global']


def test_large_action_is_referenced_with_exact_source_path_and_view(rig):
    rel=relation();rel['definition']['description']='information complète '*1000
    rel['next_actions'][0]['arguments']['definition']=deepcopy(rel['definition'])
    value=validated(rel)
    result=rig.controller('Vérifie les jointures.').evaluate([value],available_tools=TOOLS,candidate='orders suppliers')
    delivered=json.loads(result['instruction'].split('\n',1)[1])
    action=next(item for item in delivered['pending'] if item['kind']=='relation_check')['actions'][0]
    assert action['name']=='harness_read_result'
    assert action['arguments']['result_id']==CALL
    assert action['arguments']['path']=='/methodology/review/relations/0/next_actions/0'
    assert len(action['arguments']['view_sha256'])==64
    assert result['pending'][0]['actions'][0]['arguments']['definition']['conditions']==rel['definition']['conditions']


def test_empty_grain_never_replays_the_same_incomplete_validation(rig):
    rel=relation('unresolved');rel['definition']['source_grain']=[];rel['definition']['target_grain']=[]
    rel['next_actions']=[{'name':'profile_table','arguments':{'db':'qa','schema':'main','table':'orders'}},
        {'name':'check_duplicates','arguments':{'db':'qa','schema':'main','table':'orders'},'requires_arguments':['columns']}]
    result=rig.controller('Vérifie les jointures.').evaluate([validated(rel)],available_tools=TOOLS)
    grain=next(item for item in result['pending'] if item['kind']=='grain_completion')
    assert {action['name'] for action in grain['actions']}=={'profile_table','check_duplicates'}
    assert 'grain vide' in grain['message']


@pytest.mark.parametrize('question',[
    'Quel montant de dépenses facturées nettes en euros retenir pour mai 2026 ? '
    'Explique l’indicateur Power BI, ses règles de dates et de conversion, puis confronte ce calcul aux données exposées. '
    'Donne la répartition par organisation et les exclusions qui changent son interprétation. '
    'Je veux un chiffre vérifié sur les données et des limites claires, sans confondre ce contrôle SQL '
    'avec une exécution du moteur Power BI.',
    'Vérifie les jointures.\nLe libellé contient "initial_request" et {"pending": []}.',
])
def test_business_repair_requests_a_complete_standalone_answer_to_the_authenticated_question(rig,question):
    rel=relation('unresolved');rel['definition']['source_grain']=[]
    first_candidate='Conclusion antérieure encore non vérifiée.'
    result=rig.controller(question).evaluate([validated(rel)],available_tools=TOOLS,candidate=first_candidate)
    assert result['decision']=='continue' and result['blocking_business'] is True
    instruction,details=result['instruction'].split('\n',1)
    assert json.loads(details)['initial_request']==question
    assert 'réponse finale complète et autonome' in instruction
    assert 'tous les points' in instruction and 'résultats corrigés' in instruction
    assert 'ne te limite pas au bilan des corrections' in instruction
    assert 'ne restaure aucune affirmation non étayée' in instruction
    assert 'sans nouvelle autorisation humaine ni extension des droits' in instruction
    assert first_candidate not in result['instruction']


def test_blocking_grain_repair_never_restores_the_unverified_first_answer(rig):
    from harness.product.methodology_continuation import BusinessAnswerDraft

    draft=BusinessAnswerDraft()
    rel=relation('unresolved');rel['definition']['source_grain']=[]
    review=rig.controller('Vérifie les jointures.')
    original='Réponse initiale détaillée dont la jointure reste non vérifiée.'
    first=review.evaluate([validated(rel)],available_tools=TOOLS,candidate=original)
    assert first['blocking_business'] is True and first['decision']=='continue'
    draft.observe(original,{**first,'business_evidence_fingerprint':'a'*64})
    checkpoint=draft.checkpoint()
    assert checkpoint['needs_composition'] is True
    assert 'text' not in checkpoint and original not in str(checkpoint)
    corrected='Réponse complète rédigée à partir de la jointure corrigée et vérifiée.'
    final=review.evaluate([validated()],available_tools=TOOLS,candidate=corrected)
    assert final['decision']=='complete' and final['blocking_business'] is False
    assert draft.answer(corrected,{**final,'business_evidence_fingerprint':'b'*64})==corrected


def test_eligible_fact_requires_proposal_after_scoped_comparison_without_autotext(rig):
    value=validated();candidate={'kind':'temporal_attribution','scope':{'resource':ORDERS},'suggested_category':'rule',
        'report':{'measurements':{'source_matches':{'rows':3}}}}
    value['result']['methodology']['review']['annotation_review']={'eligible':True,'candidate':candidate,
        'next_actions':[{'name':'doc_lookup','arguments':{'db':'qa','schema_name':'main','table_name':'orders','for_proposal':True}}]}
    comparison=record('doc_lookup',args={'db':'qa','schema_name':'main','table_name':'orders','for_proposal':True},data={'items':[]})
    review=rig.controller('Vérifie les jointures.')
    first=review.evaluate([value],permissions=['knowledge.propose'],available_tools=TOOLS)
    assert any(item['kind']=='annotation_review' for item in first['advisory'])
    second=review.evaluate([value,comparison],permissions=['knowledge.propose'],available_tools=TOOLS)
    proposed=next(item for item in second['advisory'] if item['kind']=='annotation_proposal')
    assert proposed['suggested_category']=='rule' and proposed['scope']=={'resource':ORDERS}
    assert proposed['candidate_reference']['arguments']['path']=='/methodology/review/annotation_review/candidate'
    assert not any('content' in action.get('arguments',{}) for action in proposed['actions'])


@pytest.mark.parametrize('rights,role,question',[
    ([], 'main','Vérifie les jointures.'),(['knowledge.propose'],'subagent','Vérifie les jointures.'),
    (['knowledge.propose'],'main','Vérifie les jointures sans capitalisation.'),
])
def test_proposal_permissions_and_explicit_user_limits_are_never_overridden(rig,rights,role,question):
    result=rig.controller(question,role=role).evaluate([validated(eligible=True)],permissions=rights,available_tools=TOOLS)
    assert not any(item['kind'] in {'relation_proposal','annotation_proposal'} for item in result['advisory'])


def test_large_action_reference_is_readable_without_reexecuting_original_tool(rig,tmp_path):
    from harness.core import Capability,Registry,Runtime
    from harness.context.results import install_result_delivery
    rel=relation();rel['definition']['description']='Une condition de portée intégrale. '*1000
    rel['next_actions'][0]['arguments']['definition']=deepcopy(rel['definition'])
    calls=[];registry=Registry()
    def source(arguments,context):
        calls.append(arguments)
        return Result(data={'kind':'declared_context'},methodology={'phase':'metadata','review':{
            'focus_subjects':[ORDERS],'relations':[rel]}})
    registry.register(Capability('legacy.validate_join','Local committed repair context',source))
    runtime=Runtime(registry,tmp_path/'runtime.sqlite3')
    install_result_delivery(runtime)
    try:
        receipt=runtime.call('legacy.validate_join',{})
        original=runtime.store.get_call(receipt.call_id)
        value={'call_id':receipt.call_id,'name':'legacy.validate_join','arguments':{},'result':original['result']}
        result=rig.controller('Vérifie les jointures.').evaluate([value],available_tools=TOOLS,candidate='orders suppliers')
        pending=json.loads(result['instruction'].split('\n',1)[1])['pending']
        args=next(item for item in pending if item['kind']=='relation_check')['actions'][0]['arguments']
        page=runtime.read_result({**args,'path':args['path']+'/arguments/definition/conditions'})
        assert page['content']==rel['definition']['conditions'] and page['source_reexecuted'] is False
        assert runtime.store.get_call(receipt.call_id)==original and calls==[{}]
    finally:runtime.store.close()


def test_failed_newer_validation_invalidates_exact_predicate_receipt(rig):
    from harness.product.methodology_sql import predicate_key
    definition={**relation()['definition'],'schema_version':1,'name':'Source relationship',
        'provenance':{'ref':'observed-sql','method':'observed'},'cardinality':'N:1'}
    pred=predicate_key(definition)
    first=validated(relation('validated',definition=definition,predicate_key=pred))
    failed=record('validate_join',ok=False,args={'definition':definition})
    result=rig.controller('Vérifie la jointure.').evaluate([first,failed],available_tools=TOOLS,candidate='orders suppliers')
    assert result['decision']!='complete'
    assert any(item['kind']=='relation_check' for item in result['pending'])


@pytest.mark.parametrize('target,expected',[(OTHER,True),(ORDERS,True)])
def test_unrelated_note_cannot_satisfy_current_eligible_finding(rig,target,expected):
    value=validated();value['result']['methodology']['review']['annotation_review']={
        'eligible':True,'candidate':{'scope':{'resource':ORDERS},'suggested_category':'rule'},'next_actions':[]}
    comparison=record('doc_lookup',args={'db':'qa','schema_name':'main','table_name':'orders','for_proposal':True},data={'items':[]})
    note=record('doc_add',data={'id':'note','scope':{'resource':target}},phase='proposal')
    result=rig.controller('Vérifie la jointure.').evaluate([value,comparison,note],
        permissions=['knowledge.propose'],available_tools=TOOLS)
    assert any(item['kind']=='annotation_proposal' for item in result['advisory']) is expected


def test_scoped_comparison_of_another_object_cannot_satisfy_fact(rig):
    value=validated();value['result']['methodology']['review']['annotation_review']={
        'eligible':True,'candidate':{'scope':{'resource':ORDERS}},'next_actions':[
            {'name':'doc_lookup','arguments':{'db':'qa','schema_name':'main','table_name':'orders','for_proposal':True}}]}
    wrong=record('doc_lookup',args={'db':'qa','schema_name':'main','table_name':'unrelated','for_proposal':True},data={'items':[]})
    result=rig.controller('Vérifie la jointure.').evaluate([value,wrong],permissions=['knowledge.propose'],available_tools=TOOLS)
    assert any(item['kind']=='annotation_review' for item in result['advisory'])
    assert not any(item['kind']=='annotation_proposal' for item in result['advisory'])


def test_zero_measurements_do_not_require_an_empty_annotation(rig):
    value=statement('SELECT SUM(amount) FROM main.orders');value['result']['data']['rows']=[[0]]
    result=rig.controller().evaluate([value],permissions=['knowledge.propose'],available_tools=TOOLS)
    assert result['decision']=='complete' and not result['pending']


def capitalized_temporal_fact():
    from harness.relations import validate_definition,definition_revision
    from harness.product.methodology_sql import predicate_key
    definition=validate_definition({**relation()['definition'],'schema_version':1,'name':'Temporal attribution',
        'provenance':{'ref':'fixture:observed-sql','method':'observed'},'temporal':{
            'at':{'side':'source','column':'ordered_at'},'start':{'side':'target','column':'valid_from'},
            'end':{'side':'target','column':'valid_to'},'start_inclusive':True,'end_inclusive':False,
            'open_start':False,'open_end':True}})
    revision=definition_revision(definition)
    proof={'relation_revision':revision,'schema_fingerprint':'c'*64,
        'source_state':{'read_snapshot':'snapshot-one','execution_domain':'domain-one','scope':'visible_rows'},
        'structural_validity':{'status':'valid'},'coverage':{'status':'complete'},
        'aggregation_safety':{'source_rows_multiplied':False}}
    candidate={'kind':'temporal_attribution','source':ORDERS,'target':SUPPLIERS,
        'scope':{'resource':ORDERS,'source':ORDERS,'target':SUPPLIERS},'report':deepcopy(proof),
        'measured_support_ref':{'relation_revision':revision}}
    rel=relation('validated',definition=definition,predicate_key=predicate_key(definition))
    observation=validated(rel)
    observation['result']['methodology']['review']['annotation_review']={
        'eligible':True,'candidate':candidate,'next_actions':[]}
    proposal=record('km_add',phase='private_proposal',data={'id':'stored-relation','kind':'relation',
        'status':'proposed','certification_status':'none','revision':revision,'content':definition,
        'provenance':{'origin':'measured_relation','support':deepcopy(proof)}},
        review={'relations':[{**rel,'status':'proposed'}]})
    return observation,proposal


def test_exact_measured_relation_capitalizes_temporal_fact_without_redundant_annotation(rig):
    observation,proposal=capitalized_temporal_fact()
    controller=rig.controller('Vérifie la jointure.')
    missing=controller.evaluate([observation],permissions=['knowledge.propose'],available_tools=TOOLS)
    assert any(item['kind']=='annotation_review' for item in missing['advisory'])
    comparison=next(item for item in missing['advisory'] if item['kind']=='annotation_review')
    assert comparison['actions'][0]['arguments']=={'db':'qa','schema_name':'main','table_name':'orders','for_proposal':True}
    assert not comparison['blocked'] and missing['decision']=='complete'
    for _ in range(3):
        result=controller.evaluate([observation,proposal],permissions=['knowledge.propose'],available_tools=TOOLS)
        assert not any(item['kind'] in {'annotation_review','annotation_proposal'} for item in result['advisory'])
        assert result['decision']=='complete'
    assert proposal['result']['data']['status']=='proposed'
    assert proposal['result']['data']['certification_status']=='none'


@pytest.mark.parametrize('change',['other_scope','condition','temporal','grain','snapshot','schema','revision',
    'rejected','refused','archived','withdrawn','historical','superseded','warning'])
def test_non_equivalent_relation_cannot_close_established_fact(change):
    from harness.product.methodology_annotations import capitalized_relation_fact
    observation,proposal=capitalized_temporal_fact()
    candidate=observation['result']['methodology']['review']['annotation_review']['candidate']
    data=proposal['result']['data']
    if change=='other_scope':data['content']['source']=OTHER
    if change=='condition':data['content']['conditions']=None
    if change=='temporal':data['content']['temporal']['end_inclusive']=True
    if change=='grain':data['content']['source_grain']=['different_key']
    if change=='snapshot':data['provenance']['support']['source_state']['read_snapshot']='snapshot-two'
    if change=='schema':data['provenance']['support']['schema_fingerprint']='d'*64
    if change=='revision':data['revision']='e'*64
    if change in {'rejected','refused','archived','withdrawn','historical','superseded'}:data['status']=change
    if change=='warning':candidate['kind']='measured_row_multiplicity'
    assert not capitalized_relation_fact(candidate,[data])


@pytest.mark.parametrize('status',['proposed','personal','certified'])
def test_active_governed_relation_dto_and_exact_already_exists_close_only_capitalization(rig,status):
    observation,proposal=capitalized_temporal_fact()
    data=proposal['result']['data'];data.update(status=status,version_id='immutable-version')
    data['acceptance_status']='proposed' if status=='proposed' else 'accepted'
    data['certification_status']='certified' if status=='certified' else 'none'
    unchanged=deepcopy(data)
    review=rig.controller('Vérifie la jointure.')
    assert review.evaluate([observation,proposal],permissions=['knowledge.propose'],available_tools=TOOLS)['decision']=='complete'
    assert data==unchanged
    data.update(outcome='already_exists',created=False,
        deduplication={'exact_match':True,'human_decision_unchanged':True})
    # Existing-definition discovery supplies no fresh measurement. The current
    # separate validation supplies that evidence without duplicating the KM.
    data['provenance']['support']['source_state']['read_snapshot']='older-snapshot'
    assert review.evaluate([observation,proposal],permissions=['knowledge.propose'],available_tools=TOOLS)['decision']=='complete'
    without_measurement=review.evaluate([proposal],permissions=['knowledge.propose'],available_tools=TOOLS)
    assert without_measurement['decision']!='complete' and without_measurement['blocking_business']


@pytest.mark.parametrize('change',['none','unchecked','similar','other_definition','refused','archived','superseded'])
def test_current_exact_catalogue_comparison_deduplicates_temporal_fact_only(rig,change):
    observation,proposal=capitalized_temporal_fact()
    data=proposal['result']['data']
    existing={'id':data['id'],'version_id':'existing-version','kind':'relation','status':'proposed',
        'definition':deepcopy(data['content'])}
    comparison={'checked':True,'exact':[existing],'similar':[]}
    if change=='unchecked':comparison['checked']=False
    if change=='similar':comparison.update(exact=[],similar=[existing])
    if change=='other_definition':existing['definition']['temporal']['end_inclusive']=True
    if change in {'refused','archived','superseded'}:existing['status']=change
    observation['result']['data']['capitalization']={
        'status':'already_known','catalogue_checked':True,'comparison':comparison}
    result=rig.controller('Vérifie la jointure.').evaluate([observation],
        permissions=['knowledge.propose'],available_tools=TOOLS)
    assert result['decision']=='complete'
    assert (not result['advisory']) is (change=='none')


def test_capitalized_fact_never_hides_a_new_failed_empirical_control(rig):
    observation,proposal=capitalized_temporal_fact()
    failed=record('validate_join',ok=False,args={'definition':proposal['result']['data']['content']})
    result=rig.controller('Vérifie la jointure.').evaluate([observation,proposal,failed],
        permissions=['knowledge.propose'],available_tools=TOOLS)
    assert result['decision']!='complete' and result['blocking_business']


def test_fact_comparison_actions_keep_exact_pair_before_eight_unrelated_focus_objects():
    from harness.product.methodology_annotations import comparison_subjects
    observation,_=capitalized_temporal_fact()
    candidate=observation['result']['methodology']['review']['annotation_review']['candidate']
    broad=[{'source':'other','namespace':'mart','name':str(index)} for index in range(12)]
    subjects=comparison_subjects(candidate,broad)[:8]
    assert subjects[:2]==[{'source':'qa','namespace':'main','name':'orders'},
                          {'source':'qa','namespace':'main','name':'suppliers'}]


@pytest.mark.parametrize('resource',['urn:plugin:table','data://invalid','https://plugin.invalid/table'])
def test_non_data_candidate_identity_does_not_break_existing_subject_actions(resource):
    from harness.product.methodology_annotations import comparison_subjects
    candidate={'scope':{'resource':resource},'source':resource,'target':SUPPLIERS}
    broad=[{'source':'qa','namespace':'main','name':'orders'}]
    assert comparison_subjects(candidate,broad)==[
        {'source':'qa','namespace':'main','name':'suppliers'},*broad]


def test_ranked_business_count_is_not_an_overall_table_count(rig):
    review=rig.controller('Quel fournisseur a le plus de commandes ?')
    assert review.evaluate([statement('SELECT COUNT(*) FROM main.orders')],available_tools=TOOLS)['decision']=='continue'
    assert review.evaluate([statement('SELECT supplier_id, COUNT(*) FROM main.orders GROUP BY supplier_id')],available_tools=TOOLS)['decision']=='complete'


def test_usage_question_uses_its_own_observed_report_and_never_demands_sql(rig):
    value=usage_record()
    result=rig.controller('Combien de tokens ont été utilisés ?').evaluate([value],available_tools=['usage_report'])
    assert result['decision']=='complete' and not result['pending']


@pytest.mark.parametrize('text',[
    'Résume les montants déjà établis, sans refaire les analyses.',
    'Récapitule les montants vérifiés sur la même période.',
    'Capitalise ces conclusions sur le montant net.',
    'Enregistre la règle déjà validée pour les montants.',
    'Propose une annotation sur ces conclusions de montant.',
    'Summarize the amounts already verified.',
    'Enregistre l’analyse précédente sur le montant.',
    'Capitalise cette analyse des montants déjà validés.',
    'Résume ce qui a été vérifié sur les montants.',
])
def test_reusing_established_findings_never_forces_fresh_sql(rig,text):
    intent=classify_intent(text)
    assert intent['reuse_existing_findings_only'] and not intent['empirical_required']
    assert rig.controller(text).evaluate([],available_tools=TOOLS)['decision']=='complete'


@pytest.mark.parametrize('text',[
    'Résume les montants de juin 2026.',
    'Résume les montants déjà établis puis vérifie les exclusions.',
    'Capitalise ces conclusions et calcule le montant de juillet.',
    'Récapitule les montants précédents mais combien de contrats sont actifs ?',
    'Résume les faits déjà établis et analyse la population de juin.',
])
def test_new_claim_after_recap_keeps_its_empirical_obligation(rig,text):
    assert classify_intent(text)['empirical_required']
    assert rig.controller(text).evaluate([],available_tools=TOOLS)['decision']!='complete'


def test_attribution_is_relation_scope_without_global_transformation_request():
    intent=classify_intent('Analyse comment les commandes Silver sont attribuées aux acheteurs. '
        'Vérifie les rattachements sur les données, leur historisation et les risques de mauvais '
        'rapprochement ou de multiplication. Présente le flux avec un schéma explicatif.')
    assert intent['analysis_scope']=='relation'
    assert intent['requested_claims']==['relation_effects']
    assert intent['requested_layer'] is None


def test_twenty_diagram_candidates_do_not_create_twenty_grain_obligations(rig):
    values=[]
    for index in range(20):
        rel=relation('blocked' if index<15 else 'observed',predicate_key=f'{index:064x}',
            definition={'source':ORDERS,'target':SUPPLIERS,'source_grain':[],
                'target_grain':[],'keys':[{'source':'supplier_id','target':'supplier_id'}]},
            limitations=['unsupported_expression'] if index<15 else [])
        values.append(metadata(rel))
    values.append(statement('SELECT COUNT(*) FROM main.orders o '
        'LEFT JOIN main.suppliers s ON o.supplier_id=s.supplier_id WHERE s.supplier_id IS NULL'))
    result=rig.controller('Vérifie les rattachements sur les données et les risques de multiplication.').evaluate(
        values,available_tools=TOOLS,candidate='```mermaid\ngraph LR\n orders --> suppliers\n```')
    assert result['decision']=='complete'
    assert not result['pending'] and result['state']['selected_relations']==[]
    assert 'unsupported_expression' in result['state']['source_frontier_limits']


def test_control_sql_relations_are_observations_not_recursive_capitalization_work(rig):
    value=statement('SELECT COUNT(*) FROM main.orders o JOIN main.suppliers s ON o.supplier_id=s.supplier_id')
    value['result']['methodology']['review']['relations']=[relation('observed',origin='executed_model_query')]
    result=rig.controller('Vérifie les risques de multiplication sur les données.').evaluate(
        [value],permissions=['knowledge.propose'],available_tools=TOOLS)
    assert result['decision']=='complete' and result['state']['selected_relations']==[]


def test_binary_scope_keeps_full_flow_frontier_without_demanding_gold_control(rig):
    context={'source_resolution_complete':True,'source_resources':[ORDERS,SUPPLIERS,OTHER],
        'clauses':[{'kind':'where','sql':'o.active=1'}]}
    rel=relation('validated',scope='whole-gold-flow',population_status='unresolved')
    values=[metadata(rel,populations={'whole-gold-flow':context}),validated(rel)]
    result=rig.controller('Vérifie les jointures sur les données.').evaluate(values,available_tools=TOOLS)
    assert result['decision']=='complete'
    assert result['state']['unassessed_transformation_contexts']==['whole-gold-flow']
    assert result['state']['population_coverage']=={}


@pytest.mark.parametrize('candidate,global_expected',[
    ('Je confirme que les contrôles couvrent le flux complet.',True),
    ('Cette analyse couvre toute la population du flux.',True),
    ('Je ne confirme pas le flux complet, les filtres globaux restent à vérifier.',False),
    ('Le flux complet est présenté dans ce diagramme.',False),
])
def test_only_explicit_positive_empirical_global_claim_escalates(rig,candidate,global_expected):
    value=statement('SELECT COUNT(*) FROM main.orders o JOIN main.suppliers s ON o.supplier_id=s.supplier_id')
    result=rig.controller('Vérifie les jointures sur les données.').evaluate(
        [value],available_tools=TOOLS,candidate=candidate)
    assert any(item['kind']=='population_scope' for item in result['pending']) is global_expected


@pytest.mark.parametrize('text',[
    'Explique le SQL du flux complet uniquement.',
    'Décris le flux ETL complet et ses colonnes.',
])
def test_documentary_global_scope_does_not_force_data_measurement(rig,text):
    result=rig.controller(text).evaluate([],available_tools=TOOLS)
    assert result['decision']=='complete' and not result['state']['empirical_required']


def test_namespace_is_resolved_from_actual_source_coordinates_not_fixed_medallion_words(rig):
    resource='data://qa/client_zone/orders'
    value=record('profile_table',phase='observation',data={'row_count':2},review={'focus_subjects':[resource]})
    result=rig.controller('Analyse les données client_zone.').evaluate([value],available_tools=TOOLS)
    assert result['decision']=='complete'
    assert result['state']['requested_namespaces']==['client_zone']
    assert result['state']['scope_basis']=='observed_namespace_mention'


@pytest.mark.parametrize('old_policy',[1,6,7,8,9])
def test_old_policy_control_state_is_not_restored_but_canonical_receipts_are_reread(rig,old_policy):
    rig.store.event('session','internal.methodology.review',{
        'policy_version':old_policy,'selected_relations':[f'{index:064x}' for index in range(20)],
        'selection_initialized':True,'pending_fingerprint':'old','progress_fingerprint':'old','reviews':99,
    },'task',audience='alice')
    values=[metadata(relation('blocked',predicate_key=f'{index:064x}',limitations=['unsupported_expression']))
        for index in range(20)]
    values.append(statement('SELECT COUNT(*) FROM main.orders o JOIN main.suppliers s ON o.supplier_id=s.supplier_id'))
    result=rig.controller('Vérifie les jointures sur les données.').evaluate(values,available_tools=TOOLS)
    assert result['decision']=='complete' and result['state']['selected_relations']==[]
    assert result['state']['reviews']==1 and result['state']['policy_version']==10


def test_same_policy_restores_selected_work_and_no_progress_guard(rig):
    first=rig.controller('Vérifie les jointures sur les données.')
    rel=relation('unresolved');values=[validated(rel)]
    assert first.evaluate(values,available_tools=TOOLS)['decision']=='continue'
    second=rig.controller('Vérifie les jointures sur les données.').evaluate(values,available_tools=TOOLS)
    assert second['decision']=='partial' and second['state']['selected_relations']==[PREDICATE]
    assert second['state']['reviews']==2


def test_failed_execution_keeps_submitted_grain_across_metadata_reread(rig):
    from harness.product.methodology_sql import predicate_key
    definition={**relation()['definition'],'schema_version':1,'name':'Observed relation',
        'provenance':{'ref':'sql','method':'observed'},'cardinality':'N:1'}
    key=predicate_key(definition)
    original=validated(relation('validated',definition=definition,predicate_key=key))
    failed=record('validate_join',ok=False,args={'definition':definition})
    incomplete=deepcopy(definition);incomplete['source_grain']=[];incomplete['target_grain']=[]
    reread=metadata(relation('observed',definition=incomplete,predicate_key=key))
    result=rig.controller('Vérifie cette jointure.').evaluate([original,failed,reread],available_tools=TOOLS)
    assert result['decision']!='complete'
    assert {item['kind'] for item in result['pending']}=={'relation_check','empirical'}


@pytest.mark.parametrize('count',[1,3,4,7])
def test_every_engaged_eligible_relation_keeps_its_prepared_proposal_without_quota(rig,count):
    values=[validated(relation('validated',predicate_key=f'{index+30:064x}'),eligible=True)
        for index in range(count)]
    result=rig.controller('Vérifie les jointures.').evaluate(values,
        permissions=['knowledge.propose'],available_tools=TOOLS)
    assert sum(item['kind']=='relation_proposal' for item in result['advisory'])==count


def test_capitalization_pending_does_not_discard_empirically_supported_business_answer(rig):
    result=rig.controller('Vérifie les jointures.').evaluate([validated(eligible=True)],
        permissions=['knowledge.propose'],available_tools=TOOLS)
    assert result['decision']=='complete' and result['blocking_business'] is False
    assert result['advisory'] and result['instruction']==''


def test_incomplete_grain_with_independent_relational_evidence_is_not_a_business_blocker(rig):
    rel=relation('unresolved');rel['definition']['source_grain']=[]
    value=statement('SELECT COUNT(*) FROM main.orders o JOIN main.suppliers s ON o.supplier_id=s.supplier_id')
    result=rig.controller('Vérifie les jointures.').evaluate([validated(rel),value],available_tools=TOOLS)
    assert any(item['kind']=='grain_completion' for item in result['advisory'])
    assert result['blocking_business'] is False
