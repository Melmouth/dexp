"""A rejected tool call can repair all reported paths without losing other inputs."""
from copy import deepcopy
import json

import pytest

from harness.compat.relationships import extended_schema
from harness.core import Capability, Registry, Runtime, StoreError
from harness.core.registry import ValidationError, validate


POLICY = 'repair_reported_paths_preserve_other_arguments'


def closed(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required),
        'additionalProperties': False}


def rejection(arguments, schema):
    with pytest.raises(ValidationError) as caught:
        validate(arguments, schema)
    assert caught.value.details['repair_policy'] == POLICY
    return caught.value


def test_relation_reports_bad_key_and_missing_provenance_together_before_execution():
    seen = []
    schema = extended_schema('validate_join', closed({'db': {'type': 'string'}}, ('db',)))
    arguments = {'definition': {'schema_version': 1, 'name': 'Purchases by supplier',
        'source': 'data://client/main/orders', 'target': 'data://client/main/suppliers',
        'keys': [{'source': 99, 'target': 'id'}], 'source_grain': ['id'], 'target_grain': ['id'],
        'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'active'},
            'right': {'type': 'boolean', 'value': True}}, 'provenance': {'method': 'declared'}}}
    original = deepcopy(arguments)
    registry = Registry()
    registry.register(Capability('validate_join', 'Measure a declared relation',
        lambda args, ctx: seen.append(args), input_schema=schema))
    runtime = Runtime(registry)
    try:
        result = runtime.call('validate_join', arguments)
        assert not result.ok and result.error.code == 'invalid_arguments'
        assert result.error.message == '$.definition.keys[0].source: expected string'
        paths = {(item['path'], item['code']) for item in result.error.details['issues']}
        assert ('$.definition.keys[0].source', 'type') in paths
        assert ('$.definition.provenance.ref', 'required') in paths
        assert result.error.details['repair_policy'] == POLICY
        assert seen == [] and arguments == original
        assert not any(item['path'].endswith(('conditions', 'source_grain', 'target_grain'))
            for item in result.error.details['issues'])
    finally:
        runtime.store.close()


def test_independent_missing_and_wrong_fields_are_reported_without_rejected_values():
    schema = closed({'name': {'type': 'string', 'minLength': 5},
        'mode': {'type': 'string', 'enum': ['safe']},
        'count': {'type': 'integer', 'minimum': 1, 'maximum': 4},
        'keys': {'type': 'array', 'minItems': 1, 'items': closed(
            {'source': {'type': 'string'}, 'target': {'type': 'string'}}, ('source', 'target'))},
        'missing': {'type': 'string'}}, ('name', 'mode', 'count', 'keys', 'missing'))
    error = rejection({'name': '', 'mode': 'PRIVATEVALUE', 'count': 9,
        'keys': [{'source': False}], 'OTHERPRIVATEKEY': 'PRIVATEVALUE'}, schema)
    issues = {(item['path'], item['code']) for item in error.details['issues']}
    assert issues == {('$.missing', 'required'), ('$.name', 'string_length'), ('$.mode', 'enum'),
        ('$.count', 'number_bounds'), ('$.keys[0].target', 'required'), ('$.keys[0].source', 'type'),
        ('$[property]', 'unknown_property')}
    assert 'PRIVATEVALUE' not in json.dumps(error.details)
    assert 'OTHERPRIVATEKEY' not in json.dumps(error.details)
    assert error.details['issues_truncated'] is False


@pytest.mark.parametrize('bounds,value', [
    ({'minimum': 1, 'maximum': 8}, 50),
    ({'minimum': 1}, -999),
    ({'maximum': 8}, 999),
    ({'minimum': 0.25, 'maximum': 0.75}, 0.99),
])
def test_numeric_repair_reports_public_bounds_without_rejected_argument(bounds, value):
    error = rejection({'limit': value}, closed({'limit': {'type': 'number', **bounds}}))
    assert str(error) == '$.limit: number outside bounds'
    assert error.details['issues'] == [{'path': '$.limit', 'code': 'number_bounds', **bounds}]
    assert 'value' not in error.details['issues'][0]


@pytest.mark.parametrize('value', [True, '8', float('inf')])
def test_numeric_repair_bounds_do_not_relax_type_or_finite_constraints(value):
    error = rejection({'limit': value}, closed({'limit': {'type': 'integer', 'minimum': 1, 'maximum': 8}}))
    issue = error.details['issues'][0]
    assert issue['path'] == '$.limit' and issue['code'] == 'type'
    assert 'minimum' not in issue and 'maximum' not in issue


@pytest.mark.parametrize('key', ['SECRETALPHA', 'api-key=SECRETALPHA'])
def test_unknown_property_keys_and_values_never_enter_public_diagnostics(key):
    error = rejection({key: 'PRIVATEVALUE'}, closed({}))
    assert str(error) == '$.[unknown_property]: unknown property'
    encoded = str(error) + json.dumps(error.details)
    assert 'SECRETALPHA' not in encoded and 'PRIVATEVALUE' not in encoded
    assert error.details['issues'] == [{'path': '$[property]', 'code': 'unknown_property', 'property_index': 0}]


def test_dynamic_map_key_is_hidden_even_when_its_value_schema_fails():
    error = rejection({'SECRETALPHA': 'PRIVATEVALUE'},
        {'type': 'object', 'additionalProperties': {'type': 'integer'}})
    assert str(error) == '$.[unknown_property]: expected integer'
    assert 'SECRETALPHA' not in json.dumps(error.details)
    assert 'PRIVATEVALUE' not in json.dumps(error.details)


def test_diagnostics_are_bounded_and_original_first_message_is_preserved():
    schema = closed({f'field_{index}': {'type': 'integer'} for index in range(80)},
        [f'field_{index}' for index in range(80)])
    error = rejection({}, schema)
    assert str(error) == '$.field_0: required'
    assert len(error.details['issues']) == 32 and error.details['issues_truncated'] is True
    assert error.details['issues'][-1]['path'] == '$.field_31'


def test_non_object_tool_arguments_still_have_a_safe_root_diagnostic():
    registry = Registry()
    registry.register(Capability('read', 'Read', lambda args, ctx: pytest.fail('invalid input executed')))
    runtime = Runtime(registry)
    try:
        result = runtime.call('read', ['PRIVATEVALUE'])
        assert result.error.code == 'invalid_arguments' and result.error.message == 'Arguments must be an object'
        assert result.error.details['issues'] == [{'path': '$', 'code': 'arguments_constraint'}]
        assert result.error.details['repair_policy'] == POLICY
        assert 'PRIVATEVALUE' not in json.dumps(result.to_dict())
    finally:
        runtime.store.close()


def test_mixed_closed_modes_remain_rejected_without_dropping_a_mode():
    schema = {'oneOf': [closed({'definition': closed({'keys': {'type': 'array'}})}, ('definition',)),
        closed({'relation_id': {'type': 'string'}, 'revision': {'type': 'string'}}, ('relation_id', 'revision'))]}
    value = {'definition': {'keys': []}, 'relation_id': 'relation', 'revision': 'revision'}
    original = deepcopy(value)
    error = rejection(value, schema)
    assert str(error) == '$: oneOf constraint failed'
    assert error.details['issues'] == [{'path': '$', 'code': 'one_of'}]
    assert value == original


def test_all_of_reports_both_required_fields_and_one_of_ambiguity_still_rejects():
    error = rejection({}, {'allOf': [closed({'left': {'type': 'string'}}, ('left',)),
        closed({'right': {'type': 'string'}}, ('right',))]})
    assert {(item['path'], item['code']) for item in error.details['issues']} == {
        ('$', 'all_of'), ('$.left', 'required'), ('$.right', 'required')}
    ambiguous = rejection(1, {'oneOf': [{'type': 'integer'}, {'type': 'number'}]})
    assert ambiguous.details['issues'] == [{'path': '$', 'code': 'one_of'}]


@pytest.mark.parametrize('value,schema', [
    (True, {'type': 'integer'}), (False, {'type': 'number'}),
    (float('inf'), {'type': 'number'}), ('x', {'enum': [1, 2]}),
    ([], {'type': 'array', 'minItems': 1}), (1, {'anyOf': [{'type': 'string'}, {'type': 'null'}]}),
])
def test_primitive_strict_rejections_remain_rejections(value, schema):
    assert rejection(value, schema).details['issues']


def test_prepare_action_validation_and_handler_store_error_preserve_details():
    schema = closed({'left': {'type': 'integer'}, 'right': {'type': 'integer'}}, ('left', 'right'))
    seen = []
    registry = Registry()
    registry.register(Capability('write', 'Prepare then write', lambda args, ctx: seen.append(args),
        input_schema=schema, permission='write', read_only=False,
        prepare_action=lambda args: {'left': 'PRIVATEVALUE'}))
    def fail(args, ctx):
        raise StoreError('measured_unavailable', 'Public diagnostic', details={'reason': 'fixture'})
    registry.register(Capability('read', 'Read', fail))
    runtime = Runtime(registry, grants=('read', 'write'))
    try:
        prepared = runtime.call('write', {'left': 1, 'right': 2}, idempotency_key='once')
        assert not prepared.ok and prepared.error.code == 'invalid_arguments'
        assert {(item['path'], item['code']) for item in prepared.error.details['issues']} == {
            ('$.right', 'required'), ('$.left', 'type')}
        assert seen == [] and 'PRIVATEVALUE' not in json.dumps(prepared.to_dict())
        read = runtime.call('read', {})
        assert read.error.code == 'measured_unavailable' and read.error.details == {'reason': 'fixture'}
        with pytest.raises(StoreError) as caught:
            runtime.authorization_request('write', {'left': False}, idempotency_key='invalid')
        assert len(caught.value.details['issues']) == 2
    finally:
        runtime.store.close()
