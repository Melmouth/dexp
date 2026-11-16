"""Relational initiative is useful work, never a source grant or data proof."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from harness.product.methodology_intent import classify_intent
from harness.product.methodology_sql import predicate_key, relation_key
from harness.product.relational_opportunities import (
    build_opportunities, current_catalogue, declared_grains, grain_hypothesis, relational_request, review_opportunities,
    trim_opportunities,
)

from test_methodology_review import MemoryStore, MethodologyReview, record
from test_methodology_observations import buyer_system, review  # noqa: F401
from test_tool_methodology import base_system, system  # noqa: F401


REQUEST = 'How is this model linked to its related records? Show the schema.'
TOOLS = {'km_list', 'validate_join', 'profile_table', 'check_duplicates', 'harness_read_result'}


def freshness(*, state='verified', age=0, version='v1'):
    checked = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
    return {'state': state, 'source_scope_complete': True, 'sources_used': ['business'],
            'sources': [{'source': 'business', 'state': state, 'observations': [{
                'connector': 'business', 'snapshot_id': version, 'content_version': version,
                'state': state, 'delivery_contract': 'live_observation',
                'authoritative_checked_at': checked, 'max_age_seconds': 900}]}]}


def candidate(source='encounters', target='patients', *, grains=True, conditions=None):
    definition = {'schema_version': 1, 'name': 'Observed relation',
                  'source': 'data://business/main/' + source, 'target': 'data://business/main/' + target,
                  'keys': [{'source': 'subject_id', 'target': 'id'}],
                  'source_grain': ['row_id'] if grains else [], 'target_grain': ['id'] if grains else [],
                  'source_role': 'event', 'target_role': 'entity', 'conditions': conditions,
                  'provenance': {'method': 'observed', 'ref': 'etl://business/observed-operation'}}
    actions = [{'name': 'km_list', 'arguments': {'format': 'versioned', 'source': definition['source'],
                'target': definition['target'], 'for_proposal': True}, 'purpose': 'compare_existing_relation'}]
    if grains:
        actions.append({'name': 'validate_join', 'arguments': {'definition': deepcopy(definition)},
                        'purpose': 'measure_complete_relation'})
    else:
        actions.append({'name': 'check_duplicates', 'arguments': {'db': 'business', 'table': source},
                        'requires_arguments': ['columns'], 'purpose': 'test_explicit_grain_candidate'})
    return {'id': relation_key(definition), 'predicate_key': predicate_key(definition),
            'definition': definition, 'predicate_complete': True, 'status': 'observed',
            'operation': 'etl://business/observed-operation', 'population_status': 'unresolved',
            'population_scope_ref': 'observed-population', 'semantic_scope': 'binary_join_predicate_only',
            'next_actions': actions}


def opportunities(relations=None, *, request=REQUEST, proof=None, reason=None):
    relations = relations or [candidate()]
    return build_opportunities(relations, request=request, intent=classify_intent(request),
        focus=[relations[0]['definition']['source']], freshness=proof or freshness(),
        evidence=SimpleNamespace(measurement_support=lambda definition: reason))


def receipt(rel=None, **changes):
    rel = rel or candidate()
    item = record('etl_get_sql', review={'focus_subjects': [rel['definition']['source']],
        'relations': [rel], 'relational_opportunities': opportunities([rel])})
    item['result']['methodology']['catalog_freshness'] = freshness()
    item.update(changes)
    return item


@pytest.mark.parametrize('question', [
    'Metadata-only: how are these records linked?',
    'Décris le schéma et les relations sans interroger les données.',
    'Décris les colonnes et leurs types.', 'Explain the SQL calculation.',
    'Résume ces conclusions déjà vérifiées.',
    'Montre les relations, sans SQL.', 'Explain the relations, no SQL.',
])
def test_dictionary_and_explicit_documentary_restrictions_do_not_create_an_empirical_ritual(question):
    assert not relational_request(question, classify_intent(question))
    assert opportunities(request=question)['status'] == 'not_applicable'


@pytest.mark.parametrize(('source', 'target'), [('encounters', 'patients'), ('sessions', 'accounts'), ('loans', 'borrowers')])
def test_real_relational_questions_offer_exact_predicate_in_multiple_domains(source, target):
    rel = candidate(source, target, conditions={'op': 'is_null', 'operand': {'side': 'target', 'column': 'closed_at'}})
    value = opportunities([rel])
    assert value['status'] == 'available' and not value['certifies_data'] and not value['automatic_execution']
    item = value['selected'][0]
    assert item['source'] == rel['definition']['source'] and item['target'] == rel['definition']['target']
    assert item['scope']['assurance'] == 'binary_predicate_only' and item['scope']['population_status'] == 'unresolved'
    assert item['feasibility']['ready'] and item['feasibility']['data_freshness'] == 'not_measured'
    assert item['next_actions'][1]['arguments']['definition'] == rel['definition']


@pytest.mark.parametrize('reason', [
    'source_measurement_not_authorized', 'relation_source_access_closed', 'relation_measurement_unsupported',
    'relation_execution_domains_differ', 'relation_endpoint_not_observed',
])
def test_unavailable_measurement_is_typed_and_never_advertises_activation_or_sql(reason):
    item = opportunities(reason=reason)['selected'][0]
    assert item['feasibility']['supported'] is False and item['feasibility']['reason'] == reason
    assert [action['name'] for action in item['next_actions']] == ['km_list']


@pytest.mark.parametrize('proof', [freshness(state='unknown'), freshness(state='stale'), freshness(age=901)])
def test_stale_unknown_and_expired_receipts_cannot_offer_measurement(proof):
    assert not current_catalogue(proof)
    item = opportunities(proof=proof)['selected'][0]
    assert item['feasibility']['reason'] == 'catalogue_not_current'
    assert [action['name'] for action in item['next_actions']] == ['km_list']


def test_unknown_grains_remain_hypotheses_not_inferred_from_names_or_join_keys():
    rel = candidate('some_sk', 'other_id', grains=False)
    item = opportunities([rel])['selected'][0]
    assert item['feasibility']['supported'] and not item['feasibility']['ready']
    assert item['feasibility']['missing_grains'] == ['source', 'target']
    assert item['feasibility']['reason'] == 'grain_hypothesis_required'
    assert all(action['name'] != 'validate_join' for action in item['next_actions'])


def test_declared_dbt_constraints_are_preserved_separately_from_observed_primary_keys():
    hypothesis = {'kind': 'unique', 'columns': ['row_id'], 'status': 'hypothesis', 'authority': 'declared',
                  'physical_schema_verified': False, 'measured': False, 'business_grain_established': False,
                  'provenance': {'ref': 'manifest:model.example.events:unique'}}
    row = {'columns': [{'name': 'row_id', 'primary_key': False}], 'metadata_json': json.dumps({
        'properties': {'declared_schema': {'key_hypotheses': [hypothesis]}}})}
    assert declared_grains(row) == [hypothesis] and row['columns'][0]['primary_key'] is False
    hypothesis['columns'] = ['nonexistent_id']
    row['metadata_json'] = json.dumps({'properties': {'declared_schema': {'key_hypotheses': [hypothesis]}}})
    assert declared_grains(row) == []


@pytest.mark.parametrize('case', ['valid', 'physical', 'duplicates', 'ambiguous', 'filtered', 'truncated',
                                  'missing_column', 'conflict', 'no_declaration'])
def test_only_unambiguous_explicit_grain_is_prepared_as_an_unmeasured_hypothesis(case):
    declaration = {'kind': 'unique', 'columns': ['row_id'], 'status': 'hypothesis', 'authority': 'declared',
                   'physical_schema_verified': False, 'measured': False,
                   'scope': 'dataset_rows', 'requires_scope_review': False}
    schema = {'key_hypotheses': [declaration]}
    row = {'columns': [{'name': 'row_id', 'primary_key': case == 'physical'}, {'name': 'other_id'}]}
    if case == 'duplicates': schema['key_hypotheses'].append(deepcopy(declaration))
    if case == 'ambiguous': schema['key_hypotheses'].append({**declaration, 'columns': ['other_id']})
    if case == 'filtered': declaration.update(scope='filtered_test', requires_scope_review=True)
    if case == 'truncated': schema['constraint_hypotheses_truncated'] = True
    if case == 'missing_column': declaration['columns'] = ['missing']
    if case == 'conflict': row['schema_conflict'] = True
    if case == 'no_declaration': schema['key_hypotheses'] = []
    row['metadata_json'] = json.dumps({'properties': {'declared_schema': schema}})
    observed = grain_hypothesis(row)
    if case not in {'valid', 'physical', 'duplicates'}:
        assert observed is None
    else:
        assert observed == {'columns': ['row_id'],
            'basis': 'observed_primary_key' if case == 'physical' else 'declared_key',
            'status': 'hypothesis', 'measured': False, 'business_grain_established': False}


def test_explicit_declared_keys_close_measurement_without_skipping_the_live_controls(buyer_system, monkeypatch):
    from harness.knowledge import knowledge_scope
    from harness.product import methodology_observations as module

    original = module.CatalogEvidence.__init__
    def use_declarations(self, *args, **kwargs):
        original(self, *args, **kwargs)
        for row in self.datasets.values():
            keys = [column['name'] for column in row['columns'] if column.get('primary_key') is True]
            for column in row['columns']: column['primary_key'] = False
            row['metadata_json'] = json.dumps({'properties': {'declared_schema': {'key_hypotheses': [{
                'columns': keys, 'kind': 'unique', 'authority': 'declared', 'status': 'hypothesis',
                'scope': 'dataset_rows', 'requires_scope_review': False,
                'physical_schema_verified': False, 'measured': False}]}}})
    monkeypatch.setattr(module.CatalogEvidence, '__init__', use_declarations)
    value = review(buyer_system, 'Vérifie les relations des commandes.')
    relation = next(item for item in value['relations'] if item['definition']['target'].endswith('/d_user'))
    action = next(item for item in relation['next_actions'] if item['name'] == 'validate_join')
    assert not action.get('requires_arguments')
    assert relation['grain_hypotheses']['source']['basis'] == 'declared_key'
    assert relation['grain_hypotheses']['target']['measured'] is False
    assert relation['definition']['source_grain'] == ['purchase_order_id']
    assert relation['definition']['target_grain'] == ['user_sk']
    assert relation['definition']['conditions'] == action['arguments']['definition']['conditions']
    authority, _, data, binding, _ = buyer_system
    context = authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model')
    with knowledge_scope(context): report = data.relationships.validate(**action['arguments'])
    assert report['structural_validity']['status'] == 'valid'
    assert report['coverage']['status'] == 'complete'


def test_exact_endpoint_comparison_precedes_measurement_and_proposed_knowledge_is_not_a_validation():
    item = receipt()
    def evaluate(records, **changes):
        return review_opportunities(records, request=REQUEST, intent=classify_intent(REQUEST),
            focus=item['result']['methodology']['review']['focus_subjects'], permissions={'source.sample'},
            available=TOOLS, resolved=set(), **changes)
    first = evaluate([item])[0]
    assert first['stage'] == 'compare_exact_endpoints' and first['next_actions'][0]['name'] == 'km_list'
    args = deepcopy(first['next_actions'][0]['arguments'])
    wrong = record('km_list', args={**args, 'target': 'data://business/main/other'}, data={'items': []})
    assert evaluate([item, wrong])[0]['stage'] == 'compare_exact_endpoints'
    compared = record('km_list', args=args, data={'items': [{'status': 'proposed'}]})
    next_item = evaluate([item, compared])[0]
    assert next_item['stage'] == 'investigate' and next_item['next_actions'][0]['name'] == 'validate_join'
    assert 'definition' in next_item['next_actions'][0]['arguments']


@pytest.mark.parametrize('change', ['permissions', 'cached', 'changed_version', 'expired'])
def test_current_context_is_required_when_reviewing_recorded_opportunities(change):
    item = receipt(); records = [item]; permissions = {'source.sample'}
    if change == 'permissions': permissions = set()
    elif change == 'cached': item['result']['cached'] = True
    elif change == 'expired': item['result']['methodology']['catalog_freshness'] = freshness(age=901)
    else:
        later = record('describe_schema')
        later['result']['methodology']['catalog_freshness'] = freshness(version='v2')
        records.append(later)
    assert review_opportunities(records, request=REQUEST, intent=classify_intent(REQUEST), focus=[],
        permissions=permissions, available=TOOLS, resolved=set()) == []


def test_fresh_code_producer_does_not_certify_a_different_endpoint_catalogue():
    rel = candidate()
    rel['definition']['target'] = 'data://other/main/patients'
    rel['predicate_key'] = predicate_key(rel['definition'])
    item = opportunities([rel])['selected'][0]
    assert item['feasibility']['reason'] == 'relation_catalogue_scope_unconfirmed'
    assert [action['name'] for action in item['next_actions']] == ['km_list']


def test_relevance_is_bounded_and_stable_without_changing_physical_identity():
    relations = [candidate('x', 'unrelated'), candidate('visits', 'patients'), candidate('z', 'other')]
    a = opportunities(relations)['candidates']
    from harness.product.relational_opportunities import select
    first = select(a, {'data://business/main/patients'}, REQUEST)
    second = select(list(reversed(a)), {'data://business/main/patients'}, REQUEST)
    assert first == second and len(first) == 2 and first[0]['target'].endswith('/patients')
    assert first[0]['target'] == 'data://business/main/patients'


def test_deferred_operations_remove_and_reindex_their_opportunity_references():
    relations = [candidate('x', 'y'), candidate('a', 'b')]
    value = {'relations': relations, 'relational_opportunities': opportunities(relations)}
    value['relations'] = relations[1:]
    trim_opportunities(value)
    retained = value['relational_opportunities']['candidates']
    assert len(retained) == 1 and retained[0]['relation_index'] == 0
    assert retained[0]['definition_ref'] == '/methodology/review/relations/0/definition'


def test_common_finalization_offers_exploration_without_certifying_or_permanently_blocking_documentation():
    store = MemoryStore()
    binding = {'session_id': 's', 'task_id': 't', 'user_id': 'a', 'role': 'main'}
    controller = MethodologyReview(store, binding, REQUEST)
    item = receipt()
    first = controller.evaluate([item], permissions={'source.sample'}, available_tools=TOOLS)
    assert first['decision'] == 'complete' and not first['blocking_business']
    assert first['advisory'][0]['kind'] == 'relational_exploration'
    assert first['state']['coverage']['observation'] is False
    second = controller.evaluate([item], permissions={'source.sample'}, available_tools=TOOLS)
    assert second['decision'] == 'complete' and second['advisory']
    assert not second['blocking_business']
    assert second['instruction']=='' and second['pending']==[]
    hydrated = MethodologyReview(store, binding, REQUEST)
    third = hydrated.evaluate([item], permissions={'source.sample'}, available_tools=TOOLS)
    assert third['decision'] == 'complete' and not third['state']['empirical_observed']


def test_real_catalogue_metadata_gives_grain_repair_opportunities_without_empirical_obligations(buyer_system, monkeypatch):
    import harness.product.tool_methodology as module
    monkeypatch.setattr(module, '_freshness', lambda *args, **kwargs: freshness())
    value = review(buyer_system, 'Comment ce modèle est-il relié aux commandes ? Montre son schéma.')
    assert value['intent']['empirical_required'] is False and value['empirical_checks'] == []
    assert value['relational_opportunities']['status'] == 'available'
    assert len(value['relational_opportunities']['selected']) <= 2
    assert any(action['name'] == 'validate_join' for action in value['next_actions'])


@pytest.mark.parametrize(('authorized', 'open_source', 'supported', 'expected'), [
    (True, True, True, None), (False, True, True, 'source_measurement_not_authorized'),
    (True, False, True, 'relation_source_access_closed'),
    (True, True, False, 'relation_measurement_unsupported'),
])
def test_observed_sql_to_common_review_without_a_database_or_inferred_grain(monkeypatch, authorized, open_source,
                                                                        supported, expected):
    from harness.core import Result
    from harness.product import methodology_observations as module

    original = module.CatalogEvidence
    context = SimpleNamespace(sources={'business'}, permissions={'source.sample'} if authorized else set())
    connector = SimpleNamespace(capabilities={'relation_session'} if supported else set(),
                                execution_domain='local-observed-domain', relation_dialect='sqlite')
    service = SimpleNamespace(sources={'business': object()},
        access_policy=SimpleNamespace(allowed=lambda source: open_source),
        connector_registry=SimpleNamespace(get=lambda source: connector))

    class Evidence:
        subjects = original.subjects
        explicit_subject = original.explicit_subject
        measurement_support = original.measurement_support
        def __init__(self, service, ctx, *args, **kwargs):
            self.service, self.ctx, self.limits = service, ctx, []
            names = {'encounters': ['row_id', 'subject_id'], 'patients': ['id', 'label']}
            self.datasets = {'data://business/main/' + name: {
                'id': 'data://business/main/' + name, 'source': 'business', 'namespace': 'main', 'name': name,
                'observed_at': '2026-01-01T00:00:00Z', 'columns': [
                    {'name': column, 'type': 'INTEGER', 'primary_key': False} for column in columns]}
                for name, columns in names.items()}
            self.related = set(self.datasets)
            self.tables = {('', 'main', row['name']): uri for uri, row in self.datasets.items()}
            self.columns = {uri: {col['name'] for col in row['columns']} for uri, row in self.datasets.items()}
            self.operations = {'etl://business/encounters': {
                'id': 'etl://business/encounters', 'snapshot_id': 'observed-snapshot',
                'expression': 'SELECT e.row_id,p.label FROM main.encounters e '
                              'JOIN main.patients p ON e.subject_id=p.id'}}
        def dialect(self, operation): return 'sqlite'

    monkeypatch.setattr(module, 'CatalogEvidence', Evidence)
    monkeypatch.setattr(module, '_tools', lambda runtime: TOOLS)
    authority = SimpleNamespace(config=SimpleNamespace(workspace=lambda identifier: identifier),
        bridge=SimpleNamespace(runtime=lambda workspace: SimpleNamespace(data_service=service)))
    result = module.build_review(authority, {'workspace_id': 'w', 'current_user_request': REQUEST},
        'legacy.etl_get_sql', {'table': 'data://business/main/encounters'},
        Result(data={}, methodology={'catalog_freshness': freshness()}), context,
        can_propose=False, measured=False, phase='metadata')
    assert len(result['relations']) == 1 and result['empirical_checks'] == []
    rel = result['relations'][0]
    assert rel['definition']['keys'] == [{'source': 'subject_id', 'target': 'id'}]
    assert rel['definition']['source_grain'] == rel['definition']['target_grain'] == []
    item = result['relational_opportunities']['selected'][0]
    assert item['feasibility']['reason'] == (expected or 'grain_hypothesis_required')
    assert item['feasibility']['supported'] is (expected is None)
    validate = [action for action in item['next_actions'] if action['name'] == 'validate_join']
    if expected is None:
        assert len(validate) == 1
        assert validate[0]['requires_arguments'] == ['definition.source_grain', 'definition.target_grain']
        assert validate[0]['arguments']['definition'] == rel['definition']
    else:
        assert validate == []
    if expected is None:
        assert any(action['name'] == 'check_duplicates' and action['requires_arguments'] == ['columns']
                   for action in item['next_actions'])
