"""Real retained MCP schemas admit presentation without loosening relation DSLs."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import sqlite3

import pytest

from harness.app import create_app
from harness.config import Config
from harness.core.registry import ValidationError, check_schema, validate
from harness.knowledge import KnowledgeContext, KnowledgeService, install_schema
from harness.knowledge.adapters import intercept_model_call
from harness.persistence import migration_context
from harness.product.knowledge_capabilities import proposal_contract
from harness.relations import validate_definition
from harness.transports.tool_names import named_input_schema


DEFINITION = {
    'schema_version': 1, 'name': 'Fournisseur applicable à la facture',
    'source': 'data://business/main/invoices', 'target': 'data://business/main/suppliers',
    'keys': [{'source': 'supplier_id', 'target': 'id'}, {'source': 'organization_id', 'target': 'org'}],
    'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                   'right': {'type': 'boolean', 'value': False}},
    'temporal': {'at': {'side': 'source', 'column': 'posting_date'},
        'start': {'side': 'target', 'column': 'valid_from'},
        'end': {'side': 'target', 'column': 'valid_to'}},
    'cardinality': 'N:1', 'provenance': {'ref': 'fixture-contract', 'method': 'declared'},
}
PRESENTATION = {'title': 'Fournisseur de la facture',
    'evidence': {'controls': ['Clés, bornes et multiplicités contrôlées.'], 'rows': 38}}
SUMMARY = 'Chaque facture utilise le fournisseur de son organisation valable à sa date comptable.'
CASES = [
    ('data.annotate', {'resource': DEFINITION['source'], 'text': 'Les avoirs réduisent le montant net.',
        'kind': 'warning', 'provenance': 'fixture-control'}),
    ('legacy.doc_add', {'scope': 'column', 'db': 'business', 'schema_name': 'main',
        'table_name': 'invoices', 'column_name': 'net', 'content': 'Les avoirs réduisent le montant net.',
        'category': 'warning', 'source': 'auto'}),
    ('legacy.km_add', {'definition': DEFINITION}),
    ('legacy.km_add', {'source_db': 'business', 'source_schema': 'main', 'source_table': 'invoices',
        'source_column': 'supplier_id', 'target_db': 'business', 'target_schema': 'main',
        'target_table': 'suppliers', 'target_column': 'id', 'cardinality': 'N:1'}),
    ('data.relate', {'source': DEFINITION['source'], 'target': DEFINITION['target'], 'kind': 'join',
        'details': {'columns': ['supplier_id', 'id'], 'cardinality': 'N:1'}, 'provenance': 'fixture-control'}),
]
CONTEXT = KnowledgeContext('company', 'space', 'alice', {'business'},
    {'knowledge.propose', 'knowledge.consult', 'knowledge.accept', 'knowledge.exploit.personal'},
    session_id='session-fixture-0123456789', task_id='task-fixture-0123456789', caller='model')


@pytest.fixture
def registry(tmp_path):
    with migration_context():
        runtime = create_app(Config.load(workspace=tmp_path), legacy=True)
    try:
        yield runtime.registry
    finally:
        runtime.store.close()


@pytest.fixture
def service(tmp_path):
    @contextmanager
    def connect():
        with sqlite3.connect(tmp_path / 'knowledge.sqlite3') as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            yield db
    with connect() as db:
        install_schema(db)
    return KnowledgeService(connect)


def arguments(name, base):
    values = deepcopy(base) | deepcopy(PRESENTATION)
    if name in ('legacy.km_add', 'data.relate'):
        values['summary'] = SUMMARY
    return values


@pytest.mark.parametrize('name,base', CASES)
def test_real_business_and_named_mcp_schemas_accept_each_optional_field(registry, name, base):
    original = registry.get(name)
    before = deepcopy(original.input_schema)
    governed = proposal_contract(original)
    check_schema(governed.input_schema)
    named = named_input_schema(governed.input_schema)
    check_schema(named)
    assert original.input_schema == before
    assert governed.name == name and governed.permission == 'knowledge.propose'
    full = arguments(name, base)
    payloads = [deepcopy(base), full]
    payloads.extend(deepcopy(base) | {key: value} for key, value in full.items() if key not in base)
    for payload in payloads:
        validate(payload, governed.input_schema)
        validate(payload | {'runtime_context': {'idempotency_key': 'stable-retry'}}, named)
    for field in ('unrecognized', 'accepted', 'certified', 'action'):
        with pytest.raises(ValidationError):
            validate(full | {field: True}, governed.input_schema)
    if name == 'legacy.km_add':
        assert governed.input_schema['properties']['definition'] == before['properties']['definition']
        assert all(branch['additionalProperties'] is False for branch in governed.input_schema['oneOf'])
        assert all('action' not in branch['properties'] for branch in governed.input_schema['oneOf'])
        malformed = deepcopy(DEFINITION) | {'title': 'Presentation cannot enter the executable definition'}
        with pytest.raises(ValidationError):
            validate({'definition': malformed}, governed.input_schema)


@pytest.mark.parametrize('name,base', CASES)
def test_validated_alias_arguments_reach_governed_storage_without_human_decisions(registry, service, name, base):
    values = arguments(name, base)
    before = deepcopy(values)
    validate(values, proposal_contract(registry.get(name)).input_schema)
    handled, item = intercept_model_call(service, name, values,
        idempotency_key='presentation-deposit', context=CONTEXT)
    assert handled and values == before
    assert item['title'] == PRESENTATION['title']
    assert item['provenance']['support'] == PRESENTATION['evidence']
    assert item['status'] == item['acceptance_status'] == 'proposed'
    assert item['certification_status'] == 'none' and not item['capabilities']['can_exploit']
    if item['kind'] == 'annotation':
        assert item['category'] == 'warning'
        assert item['summary'] == item['content'] == values.get('text', values.get('content'))
        if name == 'legacy.doc_add':
            assert item['scope']['column'] == 'net'
    else:
        assert item['summary'] == SUMMARY
        if 'definition' in values:
            assert item['content'] == validate_definition(values['definition'])
    _, replay = intercept_model_call(service, name, values,
        idempotency_key='presentation-deposit', context=CONTEXT)
    assert replay['id'] == item['id'] and replay['version_id'] == item['version_id']
    assert service.list(view='personal_history', context=replace(CONTEXT, caller='human'))['total'] == 1


def test_full_relation_revision_retains_definitions_versions_and_updated_presentation(registry, service):
    values = arguments('legacy.km_add', {'definition': DEFINITION})
    schema = proposal_contract(registry.get('legacy.km_add')).input_schema
    validate(values, schema)
    _, initial = intercept_model_call(service, 'legacy.km_add', values,
        idempotency_key='initial', context=CONTEXT)
    revised_definition = deepcopy(DEFINITION)
    revised_definition['description'] = 'Les conditions composites et temporelles restent intégrales.'
    revised_args = values | {'definition': revised_definition, 'relation_id': initial['id'],
        'expected_revision': initial['revision'], 'title': 'Fournisseur à la date comptable'}
    validate(revised_args, schema)
    validate(revised_args | {'runtime_context': {'idempotency_key': 'revision'}}, named_input_schema(schema))
    _, revised = intercept_model_call(service, 'legacy.km_add', revised_args,
        idempotency_key='revision', context=CONTEXT)
    assert revised['id'] == initial['id'] and revised['version_id'] != initial['version_id']
    assert revised['content'] == validate_definition(revised_definition)
    assert revised['title'] == revised_args['title']
    history = service.history(initial['id'], context=replace(CONTEXT, caller='human'))['items']
    assert len(history) == 2
    assert history[0]['content'] == initial['content'] == validate_definition(DEFINITION)
    assert history[1]['content'] == revised['content']
