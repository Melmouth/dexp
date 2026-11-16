"""A measured column-pair precursor is distinct from arbitrary relation roles."""
from copy import deepcopy

import pytest

from harness.product.methodology_review import MethodologyReview
from harness.relations.models import validate_definition
from harness.relations.observations import predicate_key

from test_methodology_review import MemoryStore, ORDERS, SUPPLIERS, TOOLS, record, statement


def _bind_definition(control, definition):
    definition = validate_definition(definition)
    control['result']['data']['definition'] = deepcopy(definition)
    relation = control['result']['methodology']['review']['relations'][0]
    relation.update(definition=deepcopy(definition), predicate_key=predicate_key(definition))
    if 'definition' in control['arguments']:
        control['arguments']['definition'] = deepcopy(definition)


def _controls():
    definition = validate_definition({'schema_version': 1, 'name': 'Declared column relation',
        'source': ORDERS, 'target': SUPPLIERS,
        'keys': [{'source': 'supplier_id', 'target': 'supplier_id'}],
        'provenance': {'method': 'declared', 'ref': 'legacy.validate_join:column_pair'}})
    matches = {'source_matches': {'rows': 3, 'unmatched_rows': 0, 'single_match_rows': 3,
        'multi_match_rows': 0, 'joined_rows': 3, 'max_matches': 1},
        'target_matches': {'rows': 2, 'unmatched_rows': 0, 'single_match_rows': 1,
            'multi_match_rows': 1, 'joined_rows': 3, 'max_matches': 2}}
    missing = [{'code': 'grain_not_declared', 'side': side} for side in ('source', 'target')]
    data = {'definition': definition, 'status': 'incomplete', 'measurements': matches,
        'schema_fingerprint': 'schema-one', 'scope': 'all_visible_rows_in_execution_snapshot',
        'source_state': {'catalog_fingerprint': 'catalog-one', 'execution_domain': 'domain-one',
            'read_snapshot': 'read-one', 'scope': 'visible_rows', 'isolation': 'repeatable_read',
            'temporal_normalization': {ORDERS: 'UTC', SUPPLIERS: 'UTC'}},
        'structural_validity': {'status': 'incomplete'}, 'incomplete_checks': missing, 'violations': []}
    first = record('validate_join', phase='observation', data=data, call='1' * 32,
        args={'db': 'qa', 'source_schema': 'main', 'source_table': 'orders', 'source_column': 'supplier_id',
            'target_schema': 'main', 'target_table': 'suppliers', 'target_column': 'supplier_id'},
        review={'relations': [{'definition': definition, 'status': 'unresolved',
            'predicate_key': predicate_key(definition)}]})
    first['result']['methodology']['catalog_freshness'] = {
        'state': 'verified', 'source_scope_complete': True, 'sources_used': ['qa'],
        'sources': [{'source': 'qa', 'state': 'verified', 'observations': [{'connector': 'qa',
            'snapshot_id': 'catalog-snapshot-one', 'content_version': 'version-one', 'state': 'verified'}]}]}
    second = deepcopy(first)
    second.update(call_id='2' * 32, arguments={'definition': {}})
    second['result']['call_id'] = second['call_id']
    second['result']['data'].update(status='valid', incomplete_checks=[],
        structural_validity={'status': 'valid'})
    second['result']['data']['source_state']['read_snapshot'] = 'read-two'
    for side in ('source', 'target'):
        second['result']['data']['measurements'][side + '_grain'] = {
            'duplicate_groups': 0, 'duplicate_rows': 0, 'null_grain_rows': 0}
    second['result']['methodology']['review']['relations'][0]['status'] = 'validated'
    _bind_definition(second, {**definition, 'name': 'Orders to suppliers',
        'provenance': {'method': 'declared', 'ref': 'observed columns'},
        'source_role': 'order', 'target_role': 'supplier',
        'source_grain': ['order_id'], 'target_grain': ['supplier_id'], 'cardinality': 'N:1'})
    return first, second


def _review(controls, *, permissions=(), controller=None, **binding):
    controller = controller or MethodologyReview(MemoryStore(),
        {'session_id': 'session', 'task_id': 'task', 'user_id': 'alice', **binding}, 'Vérifie cette jointure.')
    return controller.evaluate(list(controls), available_tools=TOOLS, permissions=permissions)


def test_complete_later_control_supersedes_only_the_server_column_pair_precursor():
    controls = _controls()
    original = deepcopy(controls)
    store = MemoryStore()
    binding = {'session_id': 'session', 'task_id': 'task', 'user_id': 'alice'}
    controller = MethodologyReview(store, binding, 'Vérifie cette jointure.')
    old_key, new_key = [c['result']['methodology']['review']['relations'][0]['predicate_key'] for c in controls]
    for _ in range(3):
        result = _review(controls, controller=controller)
        assert result['decision'] == 'complete'
        assert result['state']['selected_relations'] == sorted([old_key, new_key])
        assert result['state']['superseded_relation_controls'] == {old_key: {
            'completed_by': new_key, 'precursor_call_id': '1' * 32, 'completion_call_id': '2' * 32,
            'basis': 'measured_compatibility_column_pair_completed'}}
        controller = MethodologyReview(store, binding, 'Vérifie cette jointure.')
    assert controls == original and old_key != new_key


@pytest.mark.parametrize('change', ['source', 'target', 'direction', 'key', 'composite_key',
    'condition', 'temporal', 'source_grain', 'target_grain', 'unknown_cardinality'])
def test_completion_never_widens_a_different_predicate(change):
    first, second = _controls()
    definition = deepcopy(second['result']['data']['definition'])
    if change == 'source':definition['source'] = 'data://qa/main/other_orders'
    if change == 'target':definition['target'] = 'data://qa/main/other_suppliers'
    if change == 'direction':definition['source'], definition['target'] = definition['target'], definition['source']
    if change == 'key':definition['keys'][0]['target'] = 'other_supplier_id'
    if change == 'composite_key':definition['keys'].append({'source': 'organisation_id', 'target': 'organisation_id'})
    if change == 'condition':definition['conditions'] = {'op': 'eq', 'left': {'side': 'target', 'column': 'active'},
        'right': {'type': 'boolean', 'value': True}}
    if change == 'temporal':definition['temporal'] = {'at': {'side': 'source', 'column': 'ordered_at'},
        'start': {'side': 'target', 'column': 'valid_from'}, 'end': {'side': 'target', 'column': 'valid_to'}}
    if change in {'source_grain', 'target_grain'}:definition[change] = []
    if change == 'unknown_cardinality':definition['cardinality'] = 'unknown'
    _bind_definition(second, definition)
    result = _review([first, second])
    assert result['decision'] != 'complete' and not result['state']['superseded_relation_controls']
    assert any(item['kind'] == 'grain_completion' for item in result['pending'])


@pytest.mark.parametrize('change', ['explicit_definition', 'relation_id', 'custom_roles', 'partial_grain',
    'marker', 'submitted_coordinates', 'submitted_column', 'self_join', 'extra_incomplete_check'])
def test_only_the_exact_server_compatibility_precursor_is_eligible(change):
    first, second = _controls()
    definition = deepcopy(first['result']['data']['definition'])
    if change == 'explicit_definition':first['arguments']['definition'] = deepcopy(definition)
    if change == 'relation_id':first['arguments']['relation_id'] = 'another-relation'
    if change == 'custom_roles':definition.update(source_role='purchaser', target_role='approver')
    if change == 'partial_grain':definition['source_grain'] = ['order_id']
    if change == 'marker':definition['provenance']['ref'] = 'model-declared-predicate'
    if change == 'submitted_coordinates':first['arguments']['source_table'] = 'other_orders'
    if change == 'submitted_column':first['arguments']['target_column'] = 'other_supplier_id'
    if change == 'self_join':
        definition['target'] = ORDERS
        first['arguments']['target_table'] = 'orders'
        _bind_definition(second, {**second['result']['data']['definition'], 'target': ORDERS})
    if change == 'extra_incomplete_check':first['result']['data']['incomplete_checks'].append({'code': 'timeout'})
    _bind_definition(first, definition)
    result = _review([first, second])
    assert result['decision'] != 'complete' and not result['state']['superseded_relation_controls']


@pytest.mark.parametrize('change', ['schema', 'source_catalog', 'domain', 'isolation', 'timezone',
    'row_version', 'missing_snapshot', 'snapshot_missing_before', 'scope', 'source_matches', 'target_matches',
    'measurement_type', 'missing_measurements', 'catalog_version', 'catalog_snapshot', 'catalog_connector',
    'catalog_unverified', 'catalog_absent', 'catalog_scope', 'population_scope', 'population_context',
    'population_unresolved', 'not_measured', 'cached', 'replayed', 'failed', 'invalid', 'incomplete'])
def test_source_versions_scopes_and_observations_must_remain_compatible(change):
    first, second = _controls()
    data = second['result']['data']
    freshness = second['result']['methodology']['catalog_freshness']
    relation = second['result']['methodology']['review']['relations'][0]
    if change == 'schema':data['schema_fingerprint'] = 'schema-two'
    if change == 'source_catalog':data['source_state']['catalog_fingerprint'] = 'catalog-two'
    if change == 'domain':data['source_state']['execution_domain'] = 'domain-two'
    if change == 'isolation':data['source_state']['isolation'] = 'read_committed'
    if change == 'timezone':data['source_state']['temporal_normalization'][ORDERS] = 'Europe/Paris'
    if change == 'row_version':data['source_state']['data_version'] = 'data-two'
    if change == 'missing_snapshot':data['source_state'].pop('read_snapshot')
    if change == 'snapshot_missing_before':first['result']['data']['source_state'].pop('read_snapshot')
    if change == 'scope':data['scope'] = 'limited_sample'
    if change in {'source_matches', 'target_matches'}:data['measurements'][change]['rows'] += 1
    if change == 'measurement_type':data['measurements']['source_matches']['rows'] = 3.0
    if change == 'missing_measurements':data.pop('measurements')
    if change in {'catalog_version', 'catalog_snapshot', 'catalog_connector'}:
        key = {'catalog_version': 'content_version', 'catalog_snapshot': 'snapshot_id',
            'catalog_connector': 'connector'}[change]
        freshness['sources'][0]['observations'][0][key] += '-changed'
    if change == 'catalog_unverified':freshness['state'] = 'unknown'
    if change == 'catalog_absent':second['result']['methodology'].pop('catalog_freshness')
    if change == 'catalog_scope':freshness['source_scope_complete'] = False
    if change == 'population_scope':relation['population_scope_ref'] = 'filtered-population'
    if change == 'population_context':relation['population_context'] = {'clauses': ['where']}
    if change == 'population_unresolved':relation['population_scope_unresolved'] = True
    if change == 'not_measured':second['result']['methodology']['phase'] = 'metadata'
    if change in {'cached', 'replayed'}:second['result'][change] = True
    if change == 'failed':second['result'].update(ok=False, error={'code': 'permission_denied'})
    if change == 'invalid':data.update(status='invalid', violations=[{'code': 'duplicate_grain'}])
    if change == 'incomplete':data.update(status='incomplete', incomplete_checks=[{'code': 'not_exhaustive'}])
    result = _review([first, second])
    assert result['decision'] != 'complete' and not result['state']['superseded_relation_controls']


@pytest.mark.parametrize('change', ['reverse_order', 'later_failure', 'later_incomplete',
    'later_column_pair_failure', 'ambiguous_completion', 'completion_not_authorized'])
def test_only_a_unique_later_current_valid_control_can_complete_the_precursor(change):
    first, second = _controls()
    controls = [first, second]
    if change == 'reverse_order':controls.reverse()
    if change == 'later_failure':controls.append(record('validate_join', ok=False,
        args=second['arguments'], data={'error': 'not_authorized'}, call='3' * 32))
    if change == 'later_column_pair_failure':controls.append(record('validate_join', ok=False,
        args=first['arguments'], data={'error': 'not_authorized'}, call='3' * 32))
    if change == 'later_incomplete':
        third = deepcopy(second)
        third['result']['data'].update(status='incomplete', incomplete_checks=[{'code': 'timeout'}])
        third['result']['methodology']['review']['relations'][0]['status'] = 'unresolved'
        controls.append(third)
    if change == 'ambiguous_completion':
        third = deepcopy(second)
        _bind_definition(third, {**second['result']['data']['definition'], 'source_role': 'other_order',
            'source_grain': ['another_business_key']})
        controls.append(third)
    if change == 'completion_not_authorized':controls = [first]
    result = _review(controls)
    assert result['decision'] != 'complete' and not result['state']['superseded_relation_controls']


def test_compatible_completion_still_requires_business_measurement_and_private_proposal():
    first, second = _controls()
    action = {'name': 'km_add', 'arguments': {'assistance_id': 'governed-offer'}}
    second['result']['data']['capitalization'] = {
        'status': 'prepared', 'eligible': True, 'assistance': {'next_action': action}}
    result = _review([first, second], permissions=['knowledge.propose'])
    assert not result['pending']
    assert [item['kind'] for item in result['advisory']] == ['relation_proposal']
    assert result['advisory'][0]['actions'][0]['arguments'] == action['arguments']
    assert result['state']['relation_proposed_or_known'] is False
    controller = MethodologyReview(MemoryStore(),
        {'session_id': 'session', 'task_id': 'task', 'user_id': 'alice'}, 'Quel montant total retenir ?')
    result = _review([first, second], controller=controller)
    assert result['state']['coverage']['amount'] is False and result['blocking_business'] is True
    result = _review([first, second, statement('SELECT SUM(amount) FROM main.orders')], controller=controller)
    assert result['decision'] == 'complete'
