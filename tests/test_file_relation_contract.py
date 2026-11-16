"""Complete join diagnostics cannot impersonate business or billing evidence."""
from copy import deepcopy

import pytest

from harness.compat.semantics import for_name
from harness.core.observations import claim_available, result_observation_view
from harness.product.analytical_contract import result_observation
from harness.results.file_relations import relationship_observation, relationship_unavailability
from harness.spreadsheets.joins import bind_key_values, measure_join


def receipt(*, empty=False):
    value = measure_join([] if empty else [['a'], ['a'], ['b'], [None], ['']],
                         [] if empty else [['a'], ['a'], ['c'], [None]], 0, 0,
                         left_key='id', right_key='ref', how='outer', output_rows=0 if empty else 9)
    sources = []
    for side, argument, digest in (('left', 'path', 'a' * 64), ('right', 'right', 'b' * 64)):
        source = {'argument': argument, 'path': 'output/' + side + '.csv', 'sha256': digest,
                  'resource': 'urn:harness:file:sha256:' + digest}
        sources.append(source)
        value[side].update(source=source, sheet=None, key_values={
            'assurance': 'stored_source_values_no_recalculation', 'formula_key_rows': 0,
            'cached_formula_key_rows': 0, 'unavailable_key_rows': 0})
    value['output'] = {'path': 'output/control.xlsx', 'sha256': 'c' * 64, 'sheet': 'Control'}
    return {'format': 'file_result', 'tool': 'file_join', 'command': 'join', 'data': {},
            'source_files': sources, 'publication': dict(value['output']),
            'meta': {'relationship_observation': value, 'rows_total': value['output_rows'], 'truncated': True}}


@pytest.mark.parametrize('empty', [False, True])
def test_complete_execution_and_preview_are_distinct_and_scope_is_not_a_business_guarantee(empty):
    value = receipt(empty=empty)
    before = deepcopy(value)
    observed = relationship_observation(value)
    assert observed and observed['population_complete']
    assert observed['business_correctness_certified'] is False
    view = result_observation_view(value)
    assert view['coverage']['truncated'] is False and view['coverage']['receipt_truncated'] is True
    assert claim_available(value, 'relation_effects') is True
    assert claim_available(value, 'observation') is True
    assert claim_available(value, 'count') is False and claim_available(value, 'amount') is False
    normalized = result_observation(for_name('file_join'), value)
    assert normalized['measured'] and normalized['subjects'] == [s['resource'] for s in value['source_files']]
    assert [m['kind'] for m in normalized['measures']] == ['relation_effects']
    assert normalized['measures'][0]['population_complete'] is True
    assert value == before


@pytest.mark.parametrize('change', [
    lambda v: v.update(tool='file_inspect'),
    lambda v: v.update(command='write'),
    lambda v: v['meta']['relationship_observation'].update(schema_version=True),
    lambda v: v['meta']['relationship_observation'].update(complete=False),
    lambda v: v['meta']['relationship_observation'].update(population_complete=False),
    lambda v: v['meta']['relationship_observation'].update(population_complete=None),
    lambda v: v['meta']['relationship_observation'].pop('population_complete'),
    lambda v: v['meta']['relationship_observation'].update(full_input_processed=False),
    lambda v: v['meta']['relationship_observation'].update(scope='entire_business_population'),
    lambda v: v['meta']['relationship_observation'].update(business_correctness_certified=True),
    lambda v: v['meta']['relationship_observation'].update(matched_pairs=0),
    lambda v: v['meta']['relationship_observation'].update(matched_pairs=100),
    lambda v: v['meta']['relationship_observation'].update(output_rows=True),
    lambda v: v['meta'].update(rows_total=1),
    lambda v: v['meta']['relationship_observation']['left'].update(duplicate_key_rows=0),
    lambda v: v['meta']['relationship_observation']['left'].update(null_key_rows=5),
    lambda v: v['meta']['relationship_observation']['left'].update(rows_multiplied=0),
    lambda v: v['meta']['relationship_observation']['left'].update(maximum_matches_per_row=1),
    lambda v: v['meta']['relationship_observation']['left'].update(key_types=[1]),
    lambda v: v['meta']['relationship_observation']['right'].update(key_types=['str', 'str']),
    lambda v: v['meta']['relationship_observation']['predicate'].update(comparison='assumed_equivalent'),
    lambda v: v['meta']['relationship_observation']['predicate'].update(null_keys='match'),
    lambda v: v['meta']['relationship_observation']['left']['source'].update(sha256='d' * 64),
    lambda v: v['publication'].update(sha256='d' * 64),
    lambda v: v.update(publication='unverified'),
    lambda v: v['source_files'].append(deepcopy(v['source_files'][0])),
])
def test_missing_or_inconsistent_join_facts_never_satisfy_a_relational_claim(change):
    value = receipt()
    change(value)
    assert relationship_observation(value) is None
    assert claim_available(value, 'relation_effects') is False
    assert result_observation(for_name('file_join'), value)['measured'] is False


def unavailable_receipt():
    value = receipt()
    bind_key_values(value['meta']['relationship_observation'],
        {'assurance': 'stored_cached_formula_values_no_recalculation', 'formula_key_rows': 1,
         'cached_formula_key_rows': 0, 'unavailable_key_rows': 1},
        {'assurance': 'stored_source_values_no_recalculation', 'formula_key_rows': 0,
         'cached_formula_key_rows': 0, 'unavailable_key_rows': 0})
    return value


def test_unavailable_stored_keys_explain_a_limit_without_restoring_any_measure():
    value = unavailable_receipt()
    original = deepcopy(value)
    negative = relationship_unavailability(value)
    assert negative and negative['measured'] is False and negative['matched_pairs'] is None
    assert negative['left']['null_key_rows'] is None
    assert relationship_observation(value) is None and claim_available(value, 'relation_effects') is False
    assert result_observation(for_name('file_join'), value)['measured'] is False
    assert value == original


def test_complete_flags_cannot_override_the_observed_absence_of_a_cached_key():
    value = unavailable_receipt()
    observation = value['meta']['relationship_observation']
    observation.update(complete=True, population_complete=True,
                       matched_pairs=observation['stored_value_matched_pairs'])
    observation['left'].update(observation['left']['stored_value_diagnostics'])
    assert relationship_observation(value) is None
    assert claim_available(value, 'relation_effects') is False


@pytest.mark.parametrize('change', [
    lambda v: v.update(tool='file_write'),
    lambda v: v['meta']['relationship_observation'].update(schema_version=True),
    lambda v: v['meta']['relationship_observation'].update(complete=True),
    lambda v: v['meta']['relationship_observation'].update(matched_pairs=0),
    lambda v: v['meta']['relationship_observation']['left'].update(null_key_rows=0),
    lambda v: v['meta']['relationship_observation']['left']['key_values'].update(unavailable_key_rows=0),
    lambda v: v['meta']['relationship_observation']['left']['key_values'].update(formula_key_rows=9),
    lambda v: v['meta']['relationship_observation']['left']['source'].update(sha256='d' * 64),
    lambda v: v['publication'].update(sha256='d' * 64),
])
def test_fabricated_unavailability_is_not_a_typed_disposition(change):
    value = unavailable_receipt()
    change(value)
    assert relationship_unavailability(value) is None
