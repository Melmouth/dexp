"""Canonical output contracts reject format-only success and accept real adapters."""
from copy import deepcopy

import pytest

from harness.compat.canonical import CanonicalCompatibility
from harness.compat.metadata import CanonicalMetadata
from harness.core.registry import ValidationError, check_schema, validate
from harness.data import DataService
from harness.results.canonical_contracts import canonical_schema

from test_canonical_compat import FLOW, OPERATION, RAW, TARGET, ingest, snapshot
from test_catalog_orchestration import prepared
from test_relations_public import executable_plan, public  # noqa: F401 - real isolated fixture


GRAPH_CASES = [
    ('etl_lineage', {'table': TARGET}),
    ('etl_impact', {'table': RAW}),
    ('etl_search', {'query': 'normalize'}),
    ('etl_inspect_flow', {'process_group': FLOW}),
    ('etl_flow_status', {}),
    ('etl_get_sql', {'table': TARGET}),
    ('etl_inspect_processor', {'processor_id': OPERATION}),
    ('etl_search_sql', {'pattern': 'active'}),
    ('etl_trace_column', {'table': TARGET, 'column': 'id'}),
    ('etl_trace_data', {'table': TARGET, 'mode': 'summary'}),
    ('etl_trace_data', {'table': TARGET, 'mode': 'detail', 'column': 'id'}),
    ('etl_snapshot_info', {}),
]


@pytest.fixture(scope='module')
def graph_adapter(tmp_path_factory):
    service = DataService(tmp_path_factory.mktemp('canonical-output') / 'catalog')
    ingest(service, snapshot())
    return CanonicalCompatibility(service)


@pytest.mark.parametrize('name,arguments', GRAPH_CASES)
def test_graph_contracts_cover_real_observations_and_reject_format_only(name, arguments, graph_adapter):
    schema = canonical_schema(name)
    check_schema(schema)
    with pytest.raises(ValidationError):
        validate({'format': 'canonical_graph', 'schema_version': 1, 'tool': name}, schema)
    result = graph_adapter.call(name, arguments)
    assert result.ok, result.to_dict()
    validate(result.data, schema)
    malformed = deepcopy(result.data)
    for key in ('table', 'query', 'flow', 'flows', 'operation', 'pattern', 'snapshots'):
        if key in malformed:
            del malformed[key]
            break
    with pytest.raises(ValidationError):
        validate(malformed, schema)


def test_pinned_expression_page_obeys_the_same_processor_contract(graph_adapter):
    detail = graph_adapter.call('etl_inspect_processor', {'processor_id': OPERATION})
    expression = detail.data['expressions'][0]
    page = graph_adapter.call('etl_inspect_processor', {'processor_id': OPERATION,
        'sql_selection': {'connector': expression['connector'], 'snapshot_id': expression['snapshot_id'],
            'expression_index': expression['expression_index'], 'expected_sha256': expression['sha256']}})
    assert page.ok, page.to_dict()
    assert page.data['expression_page'] is True
    validate(page.data, canonical_schema('etl_inspect_processor'))


@pytest.mark.parametrize('name,arguments', [
    ('describe_schema', {'schema': 'mart'}),
    ('describe_schema', {'schema': 'mart', 'table': 'suppliers'}),
    ('find_columns', {'pattern': '%id%'}),
    ('find_columns', {'pattern': 'no_such_column'}),
])
def test_metadata_contracts_preserve_empty_results_and_targeted_details(name, arguments, graph_adapter):
    result = CanonicalMetadata(graph_adapter.service).call(name, arguments)
    assert result.ok, result.to_dict()
    schema = canonical_schema(name)
    check_schema(schema)
    validate(result.data, schema)
    with pytest.raises(ValidationError):
        validate({'format': 'canonical_metadata', 'schema_version': 1, 'tool': name}, schema)


def test_refresh_contract_describes_a_real_atomic_publication_not_a_graph_marker(tmp_path):
    _, _, runtime = prepared(tmp_path)
    try:
        result = runtime.call('catalog.refresh', {}, idempotency_key='schema-qualification')
        assert result.ok, result.to_dict()
        validate(result.data, canonical_schema('etl_refresh_snapshot'))
        with pytest.raises(ValidationError):
            validate({'format': 'canonical_graph', 'tool': 'etl_refresh_snapshot'},
                     canonical_schema('etl_refresh_snapshot'))
    finally:
        runtime.store.close()


def test_relation_contracts_cover_registration_validation_execution_lookup_and_retirement(public):
    runtime, _, _, definition = public
    saved = runtime.call('legacy.km_add', {'definition': definition}, idempotency_key='relation-register')
    assert saved.ok, saved.to_dict()
    validate(saved.data, canonical_schema('km_add'))
    record = saved.data
    reference = {'relation_id': record['id'], 'revision': record['revision']}
    cases = [
        ('validate_join', reference),
        ('km_healthcheck', reference),
        ('km_lookup', reference),
        ('km_health_report', reference),
        ('km_list', {'format': 'versioned'}),
        ('km_find_path', {'source': definition['source'], 'target': definition['target']}),
        ('execute_sql', {'plan': executable_plan(definition, record)}),
    ]
    for name, arguments in cases:
        schema = canonical_schema(name)
        check_schema(schema)
        with pytest.raises(ValidationError):
            validate({'format': 'versioned_relation'}, schema)
        result = runtime.call('legacy.' + name, arguments,
            idempotency_key='qualify-' + name if name == 'km_healthcheck' else None)
        assert result.ok, (name, result.to_dict())
        validate(result.data, schema)
        if name == 'validate_join':
            corrupted = deepcopy(result.data)
            corrupted['ok'] = not corrupted['ok']
            with pytest.raises(ValidationError):
                validate(corrupted, schema)
    retired = runtime.call('legacy.km_delete', reference, idempotency_key='relation-retire')
    assert retired.ok, retired.to_dict()
    validate(retired.data, canonical_schema('km_delete'))


def test_unknown_extension_is_not_assigned_a_builtin_schema():
    assert canonical_schema('trusted_plugin.inspect') is None
