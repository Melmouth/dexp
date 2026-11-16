"""Public choices come from actual validators, not just mirrored MCP schemas."""

from tools.compatibility_baseline import baseline_path
import ast
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import pytest

from harness.app import create_app
from harness.compat import LegacyBridge
from harness.compat.contracts import FINITE_CHOICES, SUGGESTED_CHOICES, extract_manifest, input_schema
from harness.config import Config
from harness.core.registry import ValidationError, check_schema, validate

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {item['name']: item for item in LegacyBridge.manifest()}
REFERENCE = baseline_path('scripts/data_analysis')


def constant(path, name):
    """Read source constants without importing initialization or external clients."""
    node = next(node for node in ast.parse(path.read_text()).body
                if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name
                                                        for target in node.targets))
    value = node.value.args[0] if isinstance(node.value, ast.Call) else node.value
    return ast.literal_eval(value)


@pytest.mark.parametrize('variant', ['reference','current'])
def test_declared_choices_match_reference_and_current_storage_validators(variant):
    paths = ({name:REFERENCE/(name+'.py') for name in ('annotation_store','knowledge_manager','preprod','cost_registry')}
        if variant=='reference' else {
            'annotation_store':ROOT/'src/harness/knowledge/annotation_store.py',
            'knowledge_manager':ROOT/'src/harness/knowledge/join_store.py',
            'preprod':ROOT/'src/harness/access.py',
            'cost_registry':ROOT/'src/harness/telemetry/cost_registry.py'})
    for field,name in [('scope','VALID_SCOPES'),('category','VALID_CATEGORIES'),('source','VALID_SOURCES')]:
        assert set(FINITE_CHOICES[('doc_add',field)])==constant(paths['annotation_store'],name)
    assert set(FINITE_CHOICES[('km_add','cardinality')])==constant(paths['knowledge_manager'],'_VALID_CARDINALITIES')
    assert FINITE_CHOICES[('preprod_activate','confirm')]==(constant(paths['preprod'],'ACTIVATION_PASSPHRASE'),)
    for tool in ('cost_lookup','cost_set_price','cost_set_rse_factor'):
        assert SUGGESTED_CHOICES[(tool,'platform')]==constant(paths['cost_registry'],'PLATFORMS')


def comparisons(path, function, variable, operation):
    node = next(node for node in ast.walk(ast.parse(path.read_text()))
                if isinstance(node, ast.FunctionDef) and node.name == function)
    values = []
    for item in ast.walk(node):
        if (isinstance(item, ast.Compare) and ast.unparse(item.left) == variable
                and len(item.ops) == 1 and isinstance(item.ops[0], operation)):
            value = ast.literal_eval(item.comparators[0])
            values.extend(value if isinstance(value, tuple) else [value])
    return set(values)


def test_other_finite_choices_match_executable_validation_branches():
    from harness.analysis.settings_tools import configure
    calls=[]
    class Settings:
        def __getattr__(self,name):return lambda *args:calls.append(name)
    for scope in FINITE_CHOICES[('quality_set_threshold','scope')]:
        configure(Settings(),'quality_set_threshold',{'scope':scope,'schema_name':'main',
            'table_name':'orders','column_name':'amount','reason':'2','value':1})
    assert len(calls)==len(FINITE_CHOICES[('quality_set_threshold','scope')])
    with pytest.raises(ValueError):configure(Settings(),'quality_set_threshold',{'scope':'invented'})
    cli=ROOT/'src/harness/files/commands.py'
    assert set(FINITE_CHOICES[('file_join','how')])==comparisons(cli,'cmd_join','args.how',ast.NotIn)
    for name,field in [('etl_impact','direction'),('etl_trace_data','mode')]:
        assert set(FINITE_CHOICES[(name,field)])==comparisons(ROOT/'src/harness/compat/canonical.py',name,field,ast.NotIn)


def test_documented_nested_choices_match_original_file_operations():
    description = input_schema(TOOLS['file_write'])['properties']['ops_json']['description']
    for cli in (baseline_path('scripts/data_files_cli.py'),
                ROOT / 'src/harness/files/tabular.py'):
        for operation in comparisons(cli, 'apply_op', 'kind', ast.Eq):
            assert operation in description
        for field in ('order', 'keep', 'func'):
            for value in comparisons(cli, 'apply_op', field, ast.NotIn):
                assert value in description
        for operator in constant(cli, '_FILTER_OPERATORS'):
            assert operator in description
    from harness.reporting.style import THEMES
    assert THEMES == constant(baseline_path('scripts/report_style.py'), 'THEMES')
    for theme in THEMES:
        assert theme in description


def test_all_72_contracts_preserve_names_types_requiredness_and_defaults():
    original = extract_manifest(REFERENCE / 'server.py')
    # The historical example author is a display label; every tool contract and
    # every other description byte must still match the reference.
    write = next(item for item in original if item['name'] == 'file_write')
    historical_author = '"author":"Harnais HLK"'
    assert historical_author in write['description']
    write['description'] = write['description'].replace(historical_author, '"author":"Data Explorer"')
    assert len(original) == 72 and LegacyBridge.manifest() == original
    before = deepcopy(TOOLS)
    for name, tool in TOOLS.items():
        schema = input_schema(tool)
        check_schema(schema)
        expected = {arg['name'] for arg in tool['arguments']}
        if name in {'check_scd2_consistency','audit_table'}:
            expected.add('db')
        if name == 'file_write':
            expected.add('semantics')
            semantics = schema['properties']['semantics']
            assert semantics['type'] == 'string'
            assert semantics['enum'] == ['legacy-v1', 'typed-v1']
            assert semantics['default'] == 'legacy-v1'
            assert 'semantics' not in schema['required']
        assert set(schema['properties']) == expected
        assert schema['required'] == [arg['name'] for arg in tool['arguments'] if 'default' not in arg]
        for arg in tool['arguments']:
            specification = schema['properties'][arg['name']]
            if 'default' in arg:
                assert specification['default'] == arg['default']
                validate(arg['default'], specification)
    assert TOOLS == before
    assert all(name in TOOLS and field in input_schema(TOOLS[name])['properties']
               for name, field in FINITE_CHOICES | SUGGESTED_CHOICES)


@pytest.mark.parametrize('tool,field', FINITE_CHOICES)
def test_finite_choices_accept_all_actual_values_and_refuse_invented_values(tool, field):
    spec = input_schema(TOOLS[tool])['properties'][field]
    for choice in FINITE_CHOICES[(tool, field)]:
        validate(choice, spec)
    with pytest.raises(ValidationError):
        validate('invented_backend_value', spec)


def test_flexible_fields_and_dynamic_sources_are_not_narrowed_to_historical_values():
    for (name, field), choices in SUGGESTED_CHOICES.items():
        spec = input_schema(TOOLS[name])['properties'][field]
        assert 'enum' not in spec and spec['examples'] == list(choices)
        validate('Custom or normalized value', spec)
    for tool in TOOLS.values():
        for field, spec in input_schema(tool)['properties'].items():
            if field in ('db', 'source_db', 'target_db'):
                assert 'enum' not in spec
                validate('application_reporting_custom', spec)
    nested = input_schema(TOOLS['doc_search_batch'])['properties']['queries']['items']['anyOf'][1]
    assert nested['properties']['category']['enum'] == list(FINITE_CHOICES[('doc_search', 'category')])


def test_nested_file_vocabulary_is_visible_without_changing_the_json_string_contract():
    spec = input_schema(TOOLS['file_write'])['properties']['ops_json']
    assert spec['type'] == 'string' and 'enum' not in spec
    for word in ('set_cell', 'filter_rows', 'aggregate_rows', 'add_chart', 'add_conditional_format',
                 'eq|neq|gt|gte|lt|lte|contains|in|is_empty|is_not_empty', 'asc|desc',
                 'first|last', 'sum|avg|min|max|count', 'bar|line|pie', 'color_scale',
                 'greater_than', 'less_than', 'equal', 'data_bar'):
        assert word in spec['description']
    validate('[{"op":"set_cell","row":0,"column":"amount","value":12}]', spec)


@pytest.fixture
def installed_runtime(tmp_path):
    database = tmp_path / 'business.sqlite3'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER PRIMARY KEY, name TEXT)')
    config = Config(tmp_path, tmp_path / 'state', grants=('read', 'legacy', 'legacy.write', 'data.write'),
                    # Historical finite-choice parity; action consent has separate required-policy protocol tests.
                    authorization={'mode': 'trusted'},
                    sources={'business': {'driver': 'sqlite', 'location': str(database)}}, compatibility=True)
    runtime = create_app(config)
    assert runtime.call('catalog.refresh', {}, idempotency_key='initial-metadata').ok
    yield runtime, config.state / 'data/catalog.sqlite3'
    runtime.store.close()


def mcp_client(runtime):
    pytest.importorskip('mcp')
    from starlette.testclient import TestClient
    from harness.transports.mcp import make_server
    server = make_server(runtime, transport='streamable-http', token='choice-contract-local-test-token-123456789')
    return TestClient(server.streamable_http_app(), base_url='http://127.0.0.1:8000')


def rpc(client, method, parameters):
    from mcp_protocol import initialize, rpc_result
    headers = {'Accept': 'application/json, text/event-stream',
               'Authorization': 'Bearer choice-contract-local-test-token-123456789'}
    initialize(client, headers)
    response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': parameters},
                           headers=headers)
    assert response.status_code == 200, response.text
    return rpc_result(response)


def call(client, tool, arguments):
    result = rpc(client, 'tools/call', {'name': tool, 'arguments': arguments})
    value=result.get('structuredContent') or json.loads(result['content'][0]['text'])
    assert result.get('isError') is not value['ok'], 'MCP success cannot disguise a business rejection'
    return value


def test_real_named_mcp_rejects_invented_category_before_worker_with_actionable_error(installed_runtime, monkeypatch):
    runtime, catalog = installed_runtime

    def forbidden(*args, **kwargs):
        pytest.fail('An invalid categorical argument reached the compatibility worker')

    monkeypatch.setattr(LegacyBridge, '_invoke', forbidden)
    with mcp_client(runtime) as client:
        advertised = {tool['name']: tool for tool in rpc(client, 'tools/list', {})['tools']}
        assert advertised['doc_add']['inputSchema']['properties']['category']['enum'] == [
            'alias', 'correction', 'deprecation', 'rule', 'tip', 'warning']
        result = call(client, 'doc_add', {'scope': 'table', 'db': 'business', 'schema_name': 'main',
            'table_name': 'suppliers', 'category': 'business_rule', 'content': 'Never persist rejected content.',
            'runtime_context': {'idempotency_key': 'rejected-category'}})
    assert not result['ok'] and result['error']['code'] == 'invalid_arguments'
    assert '$.category' in result['error']['message'] and 'rule' in result['error']['message']
    assert 'business_rule' not in result['error']['message']
    with sqlite3.connect(catalog) as db:
        assert db.execute('SELECT count(*) FROM data_annotations').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM annotations').fetchone()[0] == 0


@pytest.mark.parametrize('name,field', FINITE_CHOICES)
def test_named_mcp_refuses_every_invalid_finite_choice_before_any_backend(installed_runtime, monkeypatch, name, field):
    from harness.compat.canonical import CanonicalCompatibility
    runtime, _ = installed_runtime

    def forbidden(*args, **kwargs):
        pytest.fail('An invalid finite choice reached a backend')

    monkeypatch.setattr(LegacyBridge, '_invoke', forbidden)
    monkeypatch.setattr(CanonicalCompatibility, 'call', forbidden)
    scalar = {'str': 'example', 'int': 1, 'float': 0.5, 'bool': False, 'list': ['example']}
    arguments = {arg['name']: scalar[arg['type']] for arg in TOOLS[name]['arguments'] if 'default' not in arg}
    for (tool, parameter), values in FINITE_CHOICES.items():
        if tool == name and parameter in arguments:
            arguments[parameter] = values[0]
    arguments[field] = 'invented-value'
    arguments['runtime_context'] = {'idempotency_key': 'invalid-finite-choice'}
    with mcp_client(runtime) as client:
        result = call(client, name, arguments)
    assert not result['ok'] and result['error']['code'] == 'invalid_arguments'
    assert '$.' + field in result['error']['message']
    for choice in FINITE_CHOICES[(name, field)]:
        assert choice in result['error']['message']
    assert 'invented-value' not in result['error']['message']


def test_all_six_valid_categories_persist_through_named_mcp_into_shared_km(installed_runtime):
    runtime, catalog = installed_runtime
    originals = {}
    with mcp_client(runtime) as client:
        for category in ('warning', 'rule', 'deprecation', 'alias', 'tip', 'correction'):
            content = f'Approved {category} statement; declared by user, not independently measured.'
            originals[category] = content
            arguments = {'scope': 'table', 'db': 'business', 'schema_name': 'main', 'table_name': 'suppliers',
                         'category': category, 'content': content,
                         'runtime_context': {'idempotency_key': 'approved-' + category}}
            first = call(client, 'doc_add', arguments)
            assert first['ok'] and not first['replayed'], first
            arguments['runtime_context']['run_id'] = first['run_id']
            replay = call(client, 'doc_add', arguments)
            assert replay['ok'] and replay['replayed']
        lookup = call(client, 'doc_lookup', {'db': 'business', 'schema_name': 'main', 'table_name': 'suppliers'})
        assert lookup['ok'], lookup
        # Inspect native annotations through the immutable result reader. The
        # historic rendering is available on demand rather than duplicated in
        # every model-facing result.
        records = call(client, 'harness_read_result', {'result_id': lookup['call_id'],
            'path': '/data/data/records', 'limit': 100})
        assert records['ok'], records
        assert records['data']['source_reexecuted'] is False
        annotations = [item for scope in records['data']['content'] for item in scope['annotations']]
        assert len(annotations) == 6
        assert {item['category']: item['content'] for item in annotations} == originals
        rendered = call(client, 'harness_read_result', {'result_id': lookup['call_id'],
            'path': '/data/text', 'limit': 16384})
        assert rendered['ok'], rendered
        assert rendered['data']['source_reexecuted'] is False
        assert rendered['data']['next_offset'] is None
        assert all(text in rendered['data']['content'] for text in originals.values())
    with sqlite3.connect(catalog) as db:
        rows = db.execute('SELECT category, content, source FROM data_annotations').fetchall()
        assert {row[0]: row[1] for row in rows} == originals
        assert len(rows) == 6 and {row[2] for row in rows} == {'user'}
        assert {row[0] for row in db.execute('SELECT text FROM annotations')} == set(originals.values())
        assert {row[0] for row in db.execute('SELECT status FROM annotations')} == {'proposed'}
