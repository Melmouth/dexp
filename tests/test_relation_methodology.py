"""Existing validate_join forms produce one measured definition and bounded next steps."""
from copy import deepcopy
import sqlite3
from harness.relations import validate_definition

from test_relations_public import public  # noqa: F401


def validate(runtime, args):
    result = runtime.call('legacy.validate_join', args)
    assert result.ok, result.to_dict()
    return result.data


def test_old_pair_and_complete_form_share_physical_measurements_and_explicit_missing_grains(public):
    runtime, service, _, _ = public
    pair = {'db': 'client', 'source_schema': 'main', 'source_table': 'orders', 'source_column': 'supplier',
        'target_schema': 'main', 'target_table': 'suppliers', 'target_column': 'supplier'}
    old = validate(runtime, pair)
    full = validate(runtime, {'definition': old['definition']})
    assert old['measurements'] == full['measurements']
    assert old['status'] == full['status'] == 'incomplete'
    assert old['definition']['provenance']['method'] == 'declared'
    assert old['definition']['conditions'] is None and old['definition']['temporal'] is None
    assert old['capitalization']['candidate'] is None and not old['capitalization']['catalogue_checked']
    grains = [action for action in old['methodology']['next_actions'] if action['action'] == 'declare_grain']
    assert {action['side'] for action in grains} == {'source', 'target'}
    assert all(action['observed_primary_key'] == ['id'] for action in grains)
    assert service.relationships.list()['total'] == 0


def test_old_pair_does_not_silently_filter_historical_scd_versions(public):
    runtime, service, _, _ = public
    with sqlite3.connect(service.sources['client'].location) as writer:
        writer.execute('ALTER TABLE suppliers ADD COLUMN _record_end_date TEXT')
        writer.execute("INSERT INTO suppliers VALUES(3,10,'C',0,'2020-01-01')")
    report = validate(runtime, {'db': 'client', 'source_schema': 'main', 'source_table': 'orders',
        'source_column': 'supplier', 'target_schema': 'main', 'target_table': 'suppliers', 'target_column': 'supplier'})
    assert report['measurements']['target_matches']['rows'] == 3
    assert report['measurements']['source_matches']['max_matches'] == 3
    assert report['definition']['temporal'] is None and report['definition']['conditions'] is None
    assert report['scope'] == 'all_visible_rows_in_execution_snapshot'


def test_valid_definition_returns_candidate_and_measured_proofs_without_writing_km(public):
    runtime, service, _, definition = public
    report = validate(runtime, {'definition': definition})
    assert report['status'] == 'valid' and report['methodology']['execution'] == 'completed'
    assert report['structural_validity']['status'] == 'valid'
    candidate = report['capitalization']['candidate']
    assert candidate['definition'] == report['definition']
    assert candidate['evidence']['source_state'] == report['source_state']
    assert candidate['evidence']['relation_revision'] == report['relation_revision']
    assert candidate['evidence']['business_approval'] is False
    action, = report['capitalization']['next_actions']
    assert action['name'] == 'km_add' and action['automatic'] is False
    assert action['arguments']['definition'] == report['definition']
    from harness.core.registry import validate as validate_arguments
    validate_arguments(action['arguments'], runtime.registry.get('legacy.km_add').input_schema)
    assert report['capitalization']['catalogue_checked'] is False
    assert service.relationships.list()['total'] == 0
    with service._connect() as db:
        assert db.execute('SELECT count(*) FROM relation_validations').fetchone()[0] == 0


def test_catalogue_identity_is_captured_before_measurement_and_preserved_in_candidate(public, monkeypatch):
    runtime, service, _, definition = public
    from harness.knowledge import assistance
    order = []
    def fingerprint(db, checked_definition):
        order.append('catalogue')
        assert checked_definition['keys'] == sorted(definition['keys'], key=lambda item: item['source'])
        return 'observed-catalogue-identity'
    original = service.relationships._measure
    def measure(*args, **kwargs):
        assert order == ['catalogue']
        assert kwargs['source_state']['catalog_fingerprint'] == 'observed-catalogue-identity'
        order.append('source')
        return original(*args, **kwargs)
    monkeypatch.setattr(assistance, 'catalog_fingerprint', fingerprint)
    monkeypatch.setattr(service.relationships, '_measure', measure)
    report = validate(runtime, {'definition': definition})
    assert order == ['catalogue', 'source']
    assert report['source_state']['catalog_fingerprint'] == 'observed-catalogue-identity'
    assert report['source_state']['execution_domain'] == service.connector_registry.get('client').execution_domain
    assert report['capitalization']['candidate']['evidence']['source_state'] == report['source_state']


def test_partial_coverage_keeps_invalid_legacy_status_but_can_describe_a_legitimate_left_join(public):
    runtime, service, _, definition = public
    with sqlite3.connect(service.sources['client'].location) as writer:
        writer.execute("INSERT INTO orders VALUES(3,99,'Z',50)")
    report = validate(runtime, {'definition': definition})
    assert report['status'] == 'invalid' and report['ok'] is False
    assert report['structural_validity']['status'] == 'valid'
    assert report['coverage']['status'] == 'partial' and report['coverage']['unmatched_source_rows'] == 1
    assert report['aggregation_safety']['left_join_preserves_source_rows'] is True
    assert report['aggregation_safety']['inner_join_loses_source_rows'] is True
    assert report['capitalization']['status'] == 'candidate'
    assert report['capitalization']['next_actions'][0]['supported_usage'] == 'left_join_with_partial_source_coverage'
    assert report['capitalization']['candidate']['evidence']['status'] == 'invalid'
    assert any(action['action'] == 'choose_join_usage' for action in report['methodology']['next_actions'])


def test_unsafe_fanout_never_becomes_a_candidate_despite_zero_orphans(public):
    runtime, service, _, definition = public
    value = deepcopy(definition)
    value['keys'] = [{'source': 'supplier', 'target': 'supplier'}]
    report = validate(runtime, {'definition': value})
    assert report['coverage']['status'] == 'complete'
    assert report['structural_validity']['status'] == 'invalid'
    assert report['aggregation_safety']['source_rows_multiplied'] is True
    assert report['capitalization']['candidate'] is None and report['capitalization']['next_actions'] == []
    assert service.relationships.list()['total'] == 0


def test_invalid_grain_error_returns_both_observed_schemas_and_keeps_entire_definition(public):
    runtime, _, _, definition = public
    value = deepcopy(definition)
    value['source_grain'] = ['wrong_grain']
    result = runtime.call('legacy.validate_join', {'definition': value})
    assert not result.ok and result.error.code == 'unknown_relation_column'
    hints = result.error.details
    assert {item['resource'] for item in hints['observed_schemas']} == {definition['source'], definition['target']}
    assert hints['submitted_definition']['keys'] == validate_definition(value)['keys']
    assert hints['submitted_definition']['conditions'] == value['conditions']
    assert hints['submitted_definition']['target_grain'] == ['id']
    assert hints['repair'] == 'correct_observed_column_preserve_complete_definition'
