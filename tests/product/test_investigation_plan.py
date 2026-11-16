"""Bounded completion and proactive work share receipts, not completion gates."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from harness.product.investigation_plan import capitalization_state, partition_work
from harness.product.methodology_intent import classify_intent
from harness.product.methodology_review import MethodologyReview
from harness.product.relational_opportunities import build_opportunities, investigation_scope

from test_methodology_review import MemoryStore, TOOLS, metadata, record, statement, validated
from test_relational_opportunities import candidate, receipt, REQUEST


def controller(request, *, store=None):
    return MethodologyReview(store or MemoryStore(),
        {'session_id': 's', 'task_id': 't', 'user_id': 'alice', 'role': 'main'}, request)


def world(request, relations, *, focus=(), operations=()):
    observed = receipt(relations[0])
    review = observed['result']['methodology']['review']
    review.update(focus_subjects=list(focus), relations=deepcopy(relations),
        relational_opportunities=build_opportunities(relations, request=request,
            intent=classify_intent(request), focus=focus, focus_operations=operations,
            freshness=observed['result']['methodology']['catalog_freshness'],
            evidence=SimpleNamespace(measurement_support=lambda definition: None)))
    return observed


def evaluate(review, records, **kwargs):
    return review.evaluate(records, permissions={'source.sample', 'knowledge.propose'},
        available_tools={*TOOLS, 'km_list'}, **kwargs)


def test_consulting_an_operation_does_not_request_every_relation():
    relation = candidate()
    observed = world(REQUEST, [relation], operations=[relation['operation']])
    scope = investigation_scope([observed], REQUEST)
    assert scope['resources'] == scope['operations'] == []
    verdict = evaluate(controller(REQUEST), [observed])
    assert not verdict['pending'] and not verdict['advisory']
    assert verdict['state']['coverage']['observation'] is False


def test_homonymous_table_names_cannot_pin_two_physical_identities():
    first = candidate('events', 'patients')
    second = candidate('visits', 'patients')
    second['definition']['target'] = 'data://another/main/patients'
    from harness.product.methodology_sql import predicate_key
    second['predicate_key'] = predicate_key(second['definition'])
    request = 'How is patients linked to other records?'
    scope = investigation_scope([world(request, [first, second])], request)
    assert scope['resources'] == []
    qualified = 'How is business.main.patients linked to other records?'
    scope = investigation_scope([world(qualified, [first, second])], qualified)
    assert scope['resources'] == ['data://business/main/patients']


@pytest.mark.parametrize(('left', 'right'), [('encounters', 'patients'), ('shipments', 'carriers'), ('loans', 'borrowers')])
def test_incidental_branch_does_not_change_the_required_plan_or_reopen_composition(left, right):
    request = f'How are {left} related to {right}? Show the schema.'
    relevant = candidate(left, right)
    unrelated = candidate(left, 'currencies')
    clean = evaluate(controller(request), [world(request, [relevant])])
    expanded = evaluate(controller(request), [world(request, [relevant, unrelated])])
    assert clean['pending'] == expanded['pending'] == []
    for field in ('required', 'goals', 'scope', 'coverage', 'readiness', 'answer_composition_allowed'):
        assert clean['investigation_plan'][field] == expanded['investigation_plan'][field]
    # The retained result's checksum legitimately changes with its contents;
    # that must not change which operation is selected or its exact arguments.
    actions = lambda value: [{key: item for key, item in action.items() if key != '_source_reference'}
        for action in value['advisory'][0]['actions']]
    assert actions(clean) == actions(expanded)
    assert len(expanded['advisory']) == 1
    assert expanded['advisory'][0]['opportunity']['predicate_key'] == relevant['predicate_key']


def test_a_distinct_condition_on_the_requested_relation_keeps_its_own_proactive_control():
    request = 'How are encounters related to patients?'
    initial = candidate()
    conditional = candidate(conditions={'op': 'is_null', 'operand': {'side': 'target', 'column': 'closed_at'}})
    result = evaluate(controller(request), [world(request, [initial, conditional])])
    assert len(result['advisory']) == 2
    assert {item['key'] for item in result['advisory']} == {initial['predicate_key'], conditional['predicate_key']}
    assert not result['state']['empirical_observed']


def test_required_claim_still_blocks_while_capitalization_remains_available():
    result = evaluate(controller('Quel montant total retenir ?'), [validated(eligible=True)])
    assert result['decision'] == 'continue' and result['blocking_business']
    assert any(item['kind'] == 'empirical' for item in result['pending'])
    assert any(item['kind'] == 'relation_proposal' for item in result['advisory'])
    assert all(item['priority'] == 'required' for item in result['pending'])
    assert all(item['priority'] == 'useful' for item in result['advisory'])


def test_preflight_does_not_spend_finalization_progress_and_survives_resume():
    store = MemoryStore()
    question = 'Quel montant total retenir ?'
    records = [statement('SELECT COUNT(*) FROM main.orders')]
    first = None
    for _ in range(6):
        value = evaluate(controller(question, store=store), records, preflight=True)
        assert value['decision'] == 'continue' and value['state']['reviews'] == 0
        assert value['state']['pending_fingerprint'] is None
        if first is None:
            first = value['investigation_plan']
        assert value['investigation_plan'] == first
    final = evaluate(controller(question, store=store), records)
    assert final['decision'] == 'continue' and final['state']['reviews'] == 1
    assert evaluate(controller(question, store=store), records)['decision'] == 'partial'
    records.append(statement('SELECT SUM(amount) FROM main.orders'))
    recovered = evaluate(controller(question, store=store), records, preflight=True)
    assert recovered['decision'] == 'complete'
    assert recovered['investigation_plan']['readiness'] == 'ready'
    assert recovered['investigation_plan']['revision'] > first['revision']


@pytest.mark.parametrize(('question', 'expected'), [
    ('Propose une annotation sur cette analyse.', True),
    ('Inscris les jointures au KM.', True),
    ('Save these relations in the knowledge base.', True),
    ('Vérifie les jointures.', False),
    ('Ne propose aucune annotation.', False),
    ('Analyse les montants sans capitalisation.', False),
])
def test_requested_retention_is_distinct_from_implicit_proactivity(question, expected):
    assert classify_intent(question)['capitalization_requested'] is expected


def test_explicit_capitalization_is_a_deliverable_and_not_silently_deferred():
    value = evaluate(controller('Propose les jointures au KM.'), [validated(eligible=True)])
    assert value['decision'] == 'continue'
    assert any(item['kind'] == 'relation_proposal' for item in value['pending'])
    assert all(item['basis'] == 'requested_knowledge_deliverable' for item in value['pending'])
    assert value['blocking_business'] is False


def test_no_durable_novelty_requires_observed_comparison():
    comparison = record('doc_lookup', args={'db': 'qa', 'schema_name': 'main', 'table_name': 'orders',
        'for_proposal': True}, data={'items': []})
    values = [metadata(), statement('SELECT SUM(amount) FROM main.orders')]
    before = deepcopy(values)
    review = controller('Quel montant total retenir ?')
    initial = evaluate(review, values)
    assert initial['capitalization']['status'] == 'not_applicable'
    result = evaluate(review, [*values, comparison])
    assert result['decision'] == 'complete' and not result['advisory']
    assert result['capitalization']['status'] == 'no_durable_novelty'
    assert not result['capitalization']['human_acceptance']
    assert values == before


def test_proposal_failure_is_not_capitalization_success_or_business_blocker():
    failed = record('doc_add', ok=False)
    value = capitalization_state(allowed=True, forbidden=False, compared=True,
        known=False, work=[], records=[failed])
    assert value['status'] == 'failed' and value['failed_call_ids']
    assert not value['proposals']


def test_pre_admission_refusal_is_visible_without_an_invented_call_receipt():
    attempt = {'key': 'deposit', 'kind': 'relation_proposal', 'obligation': 'fact',
        'status': 'failed', 'handler_executed': False,
        'error_code': 'context_result_budget_exceeded', 'call_id': '', 'run_id': ''}
    value = capitalization_state(allowed=True, forbidden=False, compared=True,
        known=False, work=[], records=[], attempts=[attempt])
    assert value['status'] == 'admission_refused'
    assert value['failed_call_ids'] == [] and value['proposals'] == []
    assert value['attempts'][0]['handler_executed'] is False
    assert value['attempts'][0]['automatic_retry'] is False


def test_execution_receipt_overrides_failed_delivery_and_prevents_false_failed_deposit():
    saved = record('doc_add', data={'id': 'note', 'kind': 'annotation', 'status': 'proposed'})
    attempt = {'key': 'deposit', 'kind': 'annotation_proposal', 'status': 'failed',
        'error_code': 'delivery_projection_failed', 'call_id': saved['call_id']}
    value = capitalization_state(allowed=True, forbidden=False, compared=True,
        known=False, work=[], records=[saved], attempts=[attempt])
    assert value['status'] == 'proposed'
    assert value['attempts'][0]['status'] == 'completed'
    assert value['proposals'][0]['id'] == 'note'


def test_interrupted_deposit_requires_reconciliation_not_a_new_proposal():
    started = {'key': 'deposit', 'kind': 'annotation_proposal', 'status': 'started'}
    value = capitalization_state(allowed=True, forbidden=False, compared=True,
        known=False, work=[], records=[], attempts=[started])
    assert value['status'] == 'reconciliation_required'
    completed = {**started, 'status': 'completed'}
    value = capitalization_state(allowed=True, forbidden=False, compared=True,
        known=False, work=[], records=[], attempts=[started, completed])
    assert len(value['attempts']) == 1
    assert value['attempts'][0]['status'] == 'reconciliation_required'


def test_successful_comparison_request_does_not_claim_a_deposit():
    receipt = record('doc_add', data={'status': 'comparison_required', 'created': False})
    value = capitalization_state(allowed=True, forbidden=False, compared=True,
        known=False, work=[], records=[receipt], attempts=[{'key': 'deposit',
            'kind': 'annotation_proposal', 'status': 'completed', 'call_id': receipt['call_id']}])
    assert value['status'] == 'awaiting_comparison'
    assert value['proposals'] == []
    assert value['attempts'][0]['status'] == 'awaiting_comparison'


def test_partition_preserves_exact_actions_and_does_not_grant_permissions():
    original = [{'kind': 'relation_proposal', 'key': 'relation', 'blocked': False,
        'actions': [{'name': 'km_add', 'arguments': {'assistance_id': 'private-offer'}}],
        'available_tools': [], 'reasons': []}]
    before = deepcopy(original)
    required, advisory = partition_work(original)
    assert not required
    assert advisory[0]['actions'] == original[0]['actions']
    assert advisory[0]['blocking_business'] is False
    assert original == before


def test_documentary_plan_retains_diagram_and_published_document_goals():
    request = 'Décris le schéma des commandes, montre un Mermaid et génère un PDF.'
    review = controller(request)
    preflight = evaluate(review, [metadata()], preflight=True)['investigation_plan']
    kinds = {goal['kind'] for goal in preflight['goals']}
    assert {'source_material', 'diagram', 'document'} <= kinds
    diagram = next(goal for goal in preflight['goals'] if goal['kind'] == 'diagram')
    assert diagram['status'] == 'pending' and not diagram['semantic_completeness_certified']
    publication = record('document.render', data={'artifact': {'id': 'pdf1', 'path': 'output/report.pdf', 'sha256': 'e'*64}})
    publication['name'] = 'document.render'
    final = evaluate(review, [metadata(), publication], candidate='```mermaid\nflowchart LR\nA-->B\n```')['investigation_plan']
    assert next(goal for goal in final['goals'] if goal['kind'] == 'diagram')['status'] == 'present_in_candidate'
    assert next(goal for goal in final['goals'] if goal['kind'] == 'document')['status'] == 'published'
    assert not final['question']['semantic_completeness_certified']


def test_document_goal_cannot_be_completed_by_model_prose_or_failed_publication():
    review=controller('Génère un PDF de ce résultat.')
    failed=record('document.render', data={'artifact':{'path':'report.pdf','sha256':'e'*64}}, ok=False)
    failed['name']='document.render'
    value=evaluate(review,[failed],candidate='Le PDF est terminé.')['investigation_plan']
    documents=[goal for goal in value['goals'] if goal['kind']=='document']
    assert documents and all(goal['status']=='pending' and goal['evidence']==[] for goal in documents)
    assert value['deliverables_complete'] is False


def test_plan_dependencies_are_exact_receipts_and_missing_arguments():
    from harness.product.investigation_deliverables import prerequisite_graph
    reference={'name':'harness_read_result','arguments':{'result_id':'a'*32,'path':'/methodology/review', 'view_sha256':'b'*64}}
    work=[{'kind':'grain_completion','key':'one','obligation_id':'one',
        'requires_arguments':['definition.source_grain'], 'definition_reference':reference,
        'actions':[{'name':'profile_table','arguments':{'db':'custom','schema':'s','table':'t'},'_source_reference':reference}]}]
    before=deepcopy(work)
    inputs,links=prerequisite_graph(work)
    assert len(inputs)==len(links['one'])==2
    assert {item['kind'] for item in inputs}=={'authorized_result_reference','required_argument'}
    assert next(item for item in inputs if item['kind']=='authorized_result_reference')['read']==reference
    assert all(item['grants_authority'] is False for item in inputs)
    assert work==before


def test_business_wording_uses_resolved_metadata_subjects_across_layers_without_physical_equivalence():
    request='Comment le référentiel est-il modélisé et relié aux événements ?'
    wanted=candidate('encounters','patients')
    incidental=candidate('encounters','currencies')
    observed=world(request,[wanted,incidental],focus=['data://business/mart/exposure'],operations=[wanted['operation']])
    prior=[record('describe_schema',args={'db':'operational','schema':'core','table':name},
        review={'focus_subjects':['data://operational/core/'+name]}) for name in ('encounters','patients')]
    scope=investigation_scope([*prior,observed],request)
    assert scope['anchor_basis']=='resolved_metadata_subjects'
    assert scope['resources']==['data://business/main/encounters','data://business/main/patients']
    assert scope['selection_mode']=='between_requested_resources' and scope['operations']==[]
    verdict=evaluate(controller(request),[*prior,observed])
    assert [item['opportunity']['predicate_key'] for item in verdict['advisory']]==[wanted['predicate_key']]
    action=verdict['advisory'][0]['actions'][0]
    assert action['arguments']['source']=='data://business/main/encounters'
    assert action['arguments']['target']=='data://business/main/patients'


def test_cross_layer_relevance_does_not_choose_between_homonymous_writer_endpoints():
    first=candidate('encounters','patients')
    other=candidate('visits','patients')
    other['definition']['target']='data://another/main/patients'
    from harness.product.methodology_sql import predicate_key
    other['predicate_key']=predicate_key(other['definition'])
    prior=record('describe_schema',args={'db':'operational','schema':'core','table':'patients'},
        review={'focus_subjects':['data://operational/core/patients']})
    observed=world(REQUEST,[first,other],operations=[first['operation']])
    assert investigation_scope([prior,observed],REQUEST)['resources']==[]


@pytest.mark.parametrize('kind',['broad_search','failed_lookup','measurement'])
def test_incidental_or_unobserved_metadata_never_resolves_business_scope(kind):
    prior=record('describe_schema',args={'db':'operational','schema':'core','table':'patients'},
        review={'focus_subjects':['data://operational/core/patients']})
    if kind=='broad_search':prior['arguments']={'query':'patients'}
    elif kind=='failed_lookup':prior['result']['ok']=False
    else:prior['result']['methodology']['phase']='observation'
    relation=candidate()
    observed=world(REQUEST,[relation],operations=[relation['operation']])
    assert investigation_scope([prior,observed],REQUEST)['resources']==[]
