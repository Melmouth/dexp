"""Contracts guard the real composition and durable runtime, not only rendering."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from harness.core import Capability, Registry, Runtime
from harness.core.registry import ValidationError, check_schema
from harness.results import output_schema_for, tool_result_schema, validate_tool_result


def receipt():
    return {'format': 'tool_result', 'schema_version': 1, 'tool': 'execute_sql',
        'family': 'query', 'status': 'completed', 'data': {},
        'blocks': [{'index': 0, 'label': 'amount', 'status': 'completed',
            'columns': ['id', 'amount', 'amount'],
            'column_types': ['str', 'Decimal', 'null'],
            'rows': [['9007199254740993', '1234567890123456789.012300', None]],
            'total': 1, 'truncated': False}],
        'meta': {'executed': True, 'coverage': {'truncated': False},
                 'claim_availability': {}, 'limitations': [], 'scope': {}}}


def test_every_advertised_product_tool_has_an_executable_output_contract(tmp_path):
    from harness.app import create_app
    from harness.config import Config
    from harness.product.capability_pipeline import ProductCapabilityComposer
    from harness.product.document_outputs import render_contract
    from harness.product.industrial_permissions import USER
    from harness.product.knowledge_capabilities import discovery
    from harness.transports.controls import install_controls, CONTROL_NAMES
    from harness.transports.tool_names import public_capabilities

    runtime = create_app(Config(tmp_path, tmp_path / 'state', compatibility=True))
    try:
        composer = ProductCapabilityComposer({}, SimpleNamespace(), None, None, '', lambda *args: None)
        capabilities = [composer.build(runtime.registry.get(d['name'])).capability
                        for d in runtime.registry.describe()]
        descriptors = public_capabilities(discovery(capabilities, USER))
        descriptors.extend(public_capabilities([render_contract(None).describe()]))
        install_controls(runtime)
        descriptors.extend(runtime.registry.get(name).describe() for name in CONTROL_NAMES.values())
        assert len(descriptors) == 77
        for descriptor in descriptors:
            assert descriptor.get('output_schema'), descriptor['name']
            check_schema(descriptor['output_schema'])
        assert {d['name'] for d in descriptors}.isdisjoint(
            {'legacy.doc_confirm', 'legacy.doc_delete', 'legacy.km_delete'})
    finally:
        runtime.store.close()


def test_precise_values_duplicate_labels_and_null_keep_their_positions():
    value = receipt()
    before = deepcopy(value)
    assert validate_tool_result(value, 'execute_sql') is value
    assert value == before


@pytest.mark.parametrize('change', [
    lambda value: value.update(schema_version=True),
    lambda value: value.update(tool='search_columns'),
    lambda value: value.update(family='search'),
    lambda value: value['blocks'][0]['rows'][0].pop(),
    lambda value: value['blocks'][0].update(column_types=[]),
    lambda value: value['blocks'][0].update(total=0),
    lambda value: value['blocks'].append(deepcopy(value['blocks'][0])),
    lambda value: value['blocks'][0].update(status='failed'),
    lambda value: value.update(meta={}),
    lambda value: value['meta'].update(errors=[{'code': 'query_failed', 'message': 'failed'}]),
    lambda value: value.update(blocks=[]),
])
def test_invalid_calculation_receipts_are_rejected(change):
    value = receipt()
    change(value)
    with pytest.raises(ValidationError):
        validate_tool_result(value, 'execute_sql')


def test_invalid_write_output_is_retained_and_never_reexecuted():
    effects = []
    registry = Registry()
    def write(arguments, context):
        effects.append('committed')
        return {'format': 'legacy_text', 'text': 'This must not be accepted as a structured result.'}
    registry.register(Capability('fixture.write', 'fixture', write, read_only=False,
        permission='write', output_schema=tool_result_schema('quality_set_threshold')))
    runtime = Runtime(registry, grants=('write',))
    try:
        first = runtime.call('fixture.write', {}, idempotency_key='same-write')
        assert not first.ok and first.error.code == 'invalid_output_contract'
        assert first.data is None
        again = runtime.call('fixture.write', {}, idempotency_key='same-write')
        assert not again.ok and effects == ['committed']
        journal=runtime.store.get_call(first.call_id)['result']
        assert journal['data'] is None
        assert journal['backend_diagnostic']['data']['format'] == 'legacy_text'
    finally:
        runtime.store.close()


def test_unknown_plugin_contract_remains_explicit_instead_of_guessing_by_name():
    assert output_schema_for('client.extension') is None


def test_legacy_text_is_not_an_allowed_new_success_contract():
    from harness.core.registry import validate
    from harness.compat import LegacyBridge
    for tool in LegacyBridge.manifest():
        schema = output_schema_for('legacy.' + tool['name'], product=True)
        with pytest.raises(ValidationError):
            validate({'format': 'legacy_text', 'tool': tool['name'], 'text': 'opaque'}, schema)


@pytest.mark.parametrize(('name', 'fields'), [
    ('legacy.file_read', {'path': 'x', 'sha256': 'a' * 64}),
    ('repository.read', {'path': 'x', 'sha256': 'a' * 64}),
    ('legacy.km_lookup', {'items': [], 'total': 0}),
])
def test_opaque_text_cannot_impersonate_a_document_or_knowledge_record(name, fields):
    from harness.core.registry import validate
    with pytest.raises(ValidationError):
        validate({'format': 'legacy_text', 'text': 'opaque', **fields},
                 output_schema_for(name, product=True))


def comparison_receipt():
    return {'outcome': 'comparison_required', 'status': 'comparison_required',
        'created': False, 'kind': 'relation',
        'candidates': [{'id': 'known', 'version_id': 'version', 'kind': 'relation',
            'status': 'proposed', 'scope': {'resource': 'data://source/main/events'},
            'category': 'relation', 'usage': 'duplicate_prevention_only',
            'business_acceptance': False, 'exploitable': False, 'human_review_required': True,
            'definition': {'schema_version': 1}, 'title': 'Existing definition', 'summary': 'Compare first.'}],
        'compared_versions': [{'id': 'known', 'version_id': 'version'}],
        'requires_arguments': ['novelty_reason', 'compared_versions'],
        'human_decisions_unchanged': True, 'similarity_is_equivalence': False}


@pytest.mark.parametrize('name', ['legacy.doc_add', 'legacy.km_add', 'data.annotate', 'data.relate'])
def test_comparison_is_a_typed_non_creating_governance_result(name):
    from harness.core.registry import validate
    value = comparison_receipt()
    validate(value, output_schema_for(name, product=True))


@pytest.mark.parametrize('change', [
    lambda value: value.update(created=True),
    lambda value: value.update(human_decisions_unchanged=False),
    lambda value: value.update(similarity_is_equivalence=True),
    lambda value: value.update(candidates=[]),
    lambda value: value.update(compared_versions=[]),
    lambda value: value.update(requires_arguments=[]),
    lambda value: value['candidates'][0].update(exploitable=True),
    lambda value: value['candidates'][0].update(business_acceptance=True),
    lambda value: value['candidates'][0].pop('version_id'),
    lambda value: value.update(id='pretend-created', version_id='pretend-version', created=True),
    lambda value: (value.pop('outcome'), value.update(id='pretend-created', version_id='pretend-version')),
])
def test_comparison_cannot_claim_creation_or_approval(change):
    from harness.core.registry import validate
    value = comparison_receipt()
    change(value)
    with pytest.raises(ValidationError):
        validate(value, output_schema_for('legacy.km_add', product=True))


def retention_receipt():
    return {'schema_version': 1, 'kind': 'capitalization_decision',
        'outcome': 'retained_existing', 'status': 'retained_existing',
        'decision_id': 'a' * 64, 'assistance_id': 'assistance', 'validation_call_id': 'validation',
        'definition_revision': 'b' * 64, 'definition': {'schema_version': 1},
        'retained': {'id': 'known', 'version_id': 'current', 'status': 'proposed'},
        'retained_definition': {'schema_version': 1},
        'differences': [{'field': 'source_role', 'candidate': 'source', 'retained': 'invoice'}],
        'reason': 'No additional reusable rule; retain the existing private proposal.',
        'created': False, 'new_version': False, 'equivalence_established': False,
        'business_acceptance': False, 'exploitable': False, 'human_decisions_unchanged': True,
        'scope': 'capitalization_only_no_new_business_proof'}


@pytest.mark.parametrize('name', ['legacy.km_add', 'data.relate'])
def test_retaining_a_neighbour_is_a_separate_non_creating_capitalization_decision(name):
    from harness.core.registry import validate
    value = retention_receipt()
    validate(value, output_schema_for(name, product=True))
    validate({**value, 'replayed': True}, output_schema_for(name, product=True))


@pytest.mark.parametrize('change', [
    lambda v: v.update(kind='relation'),
    lambda v: v.update(outcome='proposal_recorded'),
    lambda v: v.update(status='proposed'),
    lambda v: v.update(created=True),
    lambda v: v.update(new_version=True),
    lambda v: v.update(equivalence_established=True),
    lambda v: v.update(exploitable=True),
    lambda v: v.update(business_acceptance=True),
    lambda v: v.update(human_decisions_unchanged=False),
    lambda v: v.update(created=0),
    lambda v: v.update(schema_version=True),
    lambda v: v.update(scope='business_equivalence'),
    lambda v: v.update(id='pretend-new', version_id='pretend-version'),
    lambda v: (v.pop('outcome'), v.update(id='pretend-new', version_id='pretend-version', status='proposed')),
    lambda v: v.update(knowledge_dependencies=[{'id': 'known', 'version_id': 'current'}]),
    lambda v: v['retained'].pop('version_id'),
    lambda v: v.update(reason=''),
    lambda v: v.update(reason='x' * 801),
    lambda v: v.update(decision_id='short'),
    lambda v: v.update(replayed='true'),
    lambda v: v['differences'][0].update(field='conditions'),
    lambda v: v['differences'][0].update(semantic_equivalence=True),
])
def test_retention_cannot_claim_business_equivalence_or_a_new_or_exploitable_version(change):
    from harness.core.registry import validate
    value = retention_receipt()
    change(value)
    with pytest.raises(ValidationError):
        validate(value, output_schema_for('legacy.km_add', product=True))


@pytest.mark.parametrize('name', ['legacy.doc_add', 'data.annotate', 'knowledge.propose'])
def test_relation_retention_is_not_accepted_by_unimplemented_proposal_ports(name):
    from harness.core.registry import validate
    with pytest.raises(ValidationError):
        validate(retention_receipt(), output_schema_for(name, product=True))
