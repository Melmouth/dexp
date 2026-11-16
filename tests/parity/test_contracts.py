"""Exhaustive signature/policy comparison against the retained source export.

These tests prove transport contracts and policy gates, not live service parity.
"""

from tools.compatibility_baseline import baseline_path
import ast
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

import pytest

from harness.compat import LegacyBridge
from harness.compat.contracts import annotation_schema, extract_manifest, input_schema
from harness.core import Registry, Result, Runtime
from harness.core.registry import ValidationError, validate


ROOT = Path(__file__).resolve().parents[2]
REFERENCE_PATH = baseline_path('scripts/data_analysis/server.py')
REFERENCE_TREE = ast.parse(REFERENCE_PATH.read_text())
REFERENCE = {n.name: n for n in REFERENCE_TREE.body if isinstance(n, ast.FunctionDef)
             and any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                     and isinstance(d.func.value, ast.Name) and d.func.value.id == 'mcp'
                     and d.func.attr == 'tool' for d in n.decorator_list)}
TOOLS = {tool['name']: tool for tool in LegacyBridge.manifest()}

# Reviewed effects: changes to user knowledge/configuration/files/session gates,
# plus explicit cache refresh commands. Incidental derived-cache/trace writes
# made by observation tools do not change the observed business resources.
MUTATIONS = {
    'km_add', 'km_delete', 'km_healthcheck', 'doc_add', 'doc_delete',
    'quality_set_spof', 'quality_set_threshold', 'cost_set_price', 'cost_set_rse_factor',
    'cost_set_carbon_intensity', 'usage_refresh_cache', 'file_write', 'file_join',
    'export_query_to_file', 'etl_refresh_snapshot', 'preprod_activate', 'preprod_deactivate',
}
APPROVALS = {'doc_confirm'}


def sample(name):
    tool = TOOLS[name]
    examples = {'str': 'example', 'int': 1, 'float': 0.5, 'bool': False, 'list': ['example']}
    arguments = {a['name']: deepcopy(examples[a['type']]) for a in tool['arguments'] if 'default' not in a}
    # Concrete values accepted by the original validators; an arbitrary string
    # is not a valid fixture for a documented closed vocabulary.
    arguments.update({
        'doc_add': {'scope': 'table', 'category': 'rule'},
        'km_add': {'cardinality': 'N:1'},
        'quality_set_threshold': {'scope': 'completeness'},
        'preprod_activate': {'confirm': 'HERE BE DRAGONS'},
    }.get(name, {}))
    if name == 'execute_sql_batch':
        arguments['queries'] = [{'sql': 'SELECT 1'}]
    return arguments


class RecordingBridge(LegacyBridge):
    """Input/permission transport double; real output contracts are tested separately.

    No historical implementation, connector, or renderer executes in this
    fixture. Its recorded request has an explicit fixture output schema rather
    than impersonating the production backend's calculation result.
    """
    def __init__(self, workspace):
        super().__init__(workspace)
        self.requests = []

    def register(self, registry):
        backend = Registry()
        super().register(backend)
        recorded_request = {'type': 'object', 'properties': {
            'tool': {'type': 'string'}, 'arguments': {'type': 'object'}},
            'required': ['tool', 'arguments']}
        for descriptor in backend.describe():
            capability = backend.get(descriptor['name'])
            registry.register(replace(capability, output_schema=recorded_request,
                handler=lambda args,context,name=descriptor['name'].removeprefix('legacy.'):
                    self._invoke(name,args,run_id=context.run_id,call_id=context.call_id)))

    def _invoke(self, name, arguments, **context):
        self.requests.append((name, deepcopy(arguments), context))
        return Result(data={'tool': name, 'arguments': arguments})


def test_manifest_covers_every_original_tool_and_resolves_named_defaults():
    assert len(REFERENCE) == len(TOOLS) == 72
    assert set(REFERENCE) == set(TOOLS)
    expected = extract_manifest(REFERENCE_PATH)
    # The reviewed rebrand changes only this author's name in an example.
    # All signatures, defaults and every other description byte remain exact.
    file_write = next(tool for tool in expected if tool['name'] == 'file_write')
    old_author = '"author":"Harnais HLK"'
    assert file_write['description'].count(old_author) == 1
    file_write['description'] = file_write['description'].replace(
        old_author, '"author":"Data Explorer"')
    assert LegacyBridge.manifest() == expected
    export = input_schema(TOOLS['export_query_to_file'])
    assert export['properties']['max_rows']['default'] == 50_000
    assert 'max_rows' not in export['required']
    validate({'sql': 'SELECT 1', 'path': 'output.csv'}, export)


@pytest.mark.parametrize('name', sorted(REFERENCE))
def test_every_signature_and_default_matches_original_and_ported_source(name):
    original = REFERENCE[name]
    manifest = TOOLS[name]
    assert [a['name'] for a in manifest['arguments']] == [a.arg for a in original.args.args]
    assert [a['type'] for a in manifest['arguments']] == [ast.unparse(a.annotation) for a in original.args.args]
    default_nodes = dict(zip([a.arg for a in original.args.args][-len(original.args.defaults):], original.args.defaults)) if original.args.defaults else {}
    constants = {target.id: node.value for node in REFERENCE_TREE.body if isinstance(node, ast.Assign)
                 for target in node.targets if isinstance(target, ast.Name)}
    for argument in manifest['arguments']:
        assert ('default' in argument) == (argument['name'] in default_nodes)
        if argument['name'] in default_nodes:
            default = default_nodes[argument['name']]
            if isinstance(default, ast.Name):
                default = constants[default.id]
            assert argument['default'] == ast.literal_eval(default)


@pytest.mark.parametrize('name', sorted(REFERENCE))
def test_every_contract_accepts_required_inputs_and_rejects_wrong_types(name):
    schema = input_schema(TOOLS[name])
    arguments = sample(name)
    validate(arguments, schema)
    for argument in TOOLS[name]['arguments']:
        changed = dict(arguments)
        changed[argument['name']] = {'str': 1, 'int': True, 'float': True, 'bool': 'false', 'list': {}}[argument['type']]
        with pytest.raises(ValidationError):
            validate(changed, schema)
    for required in schema['required']:
        missing = dict(arguments)
        del missing[required]
        with pytest.raises(ValidationError):
            validate(missing, schema)
    with pytest.raises(ValidationError):
        validate({**arguments, 'unexpected_argument': 1}, schema)


@pytest.mark.parametrize('name', sorted(REFERENCE))
def test_every_tool_requires_its_reviewed_permission_and_mutations_are_idempotent(tmp_path, name):
    bridge = RecordingBridge(tmp_path)
    registry = Registry()
    bridge.register(registry)
    capability = registry.get('legacy.' + name)
    expected = 'legacy.approve' if name in APPROVALS else 'legacy.write' if name in MUTATIONS else 'legacy'
    assert capability.permission == expected
    assert capability.read_only == (expected == 'legacy')
    denied = Runtime(registry, grants=('read',)).call(capability.name, sample(name), idempotency_key='same')
    assert not denied.ok and denied.error.code == 'permission_denied'
    assert not bridge.requests
    allowed = Runtime(registry, grants=(expected,))
    if not capability.read_only:
        missing_key = allowed.call(capability.name, sample(name))
        assert not missing_key.ok and missing_key.error.code == 'idempotency_required'
        assert not bridge.requests
        first = allowed.call(capability.name, sample(name), idempotency_key='same')
        second = allowed.call(capability.name, sample(name), idempotency_key='same')
        assert first.ok and second.ok and second.replayed
        assert len(bridge.requests) == 1
    else:
        assert allowed.call(capability.name, sample(name)).ok
        assert len(bridge.requests) == 1
    assert bridge.requests[0][2]['run_id'] and bridge.requests[0][2]['call_id']


@pytest.mark.parametrize(('name', 'value'), [
    ('search_columns_batch', [None]), ('search_columns_batch', [1]),
    ('search_columns_batch', [{'query': 'test', 'limit': True}]),
    ('doc_search_batch', [{'query': 1}]), ('doc_search_batch', [{}]),
    ('execute_sql_batch', ['SELECT 1']), ('execute_sql_batch', [{'sql': 'SELECT 1', 'db': False}]),
    ('execute_sql_batch', []),
])
def test_invalid_nested_batches_are_rejected_before_execution(tmp_path, name, value):
    bridge = RecordingBridge(tmp_path)
    result = bridge.call(name, {'queries': value})
    assert not result.ok and result.error.code == 'invalid_arguments'
    assert not bridge.requests


@pytest.mark.parametrize(('name', 'value'), [
    ('search_columns_batch', ['x', {'query': 'y', 'schema': 'public', 'limit': 3}]),
    ('doc_search_batch', ['x', {'query': 'y', 'scope': 'table', 'limit': 1}]),
    ('execute_sql_batch', [{'sql': 'SELECT 1'}, {'sql': 'SELECT 2', 'db': 'warehouse', 'label': 'second'}]),
])
def test_supported_batch_forms_are_preserved(tmp_path, name, value):
    bridge = RecordingBridge(tmp_path)
    assert bridge.call(name, {'queries': value}).ok
    assert bridge.requests[0][1] == {'queries': value}


def test_public_bridge_cannot_bypass_write_permission_or_idempotence(tmp_path):
    bridge = RecordingBridge(tmp_path)
    assert bridge.call('km_delete', {'join_id': 1}).error.code == 'permission_denied'
    assert bridge.call('km_delete', {'join_id': 1}, grants=('legacy.write',)).error.code == 'idempotency_required'
    assert not bridge.requests
    assert bridge.call('km_delete', {'join_id': 1}, grants=('legacy.write',), idempotency_key='delete').ok
    recreated = RecordingBridge(tmp_path)
    replay = recreated.call('km_delete', {'join_id': 1}, grants=('legacy.write',), idempotency_key='delete')
    assert replay.ok and replay.replayed and not recreated.requests
    conflict = recreated.call('km_delete', {'join_id': 2}, grants=('legacy.write',), idempotency_key='delete')
    assert not conflict.ok and conflict.error.code == 'idempotency_conflict'


def test_preprod_gate_is_session_scoped_even_when_activation_receipt_is_replayed(tmp_path):
    pytest.importorskip('psycopg2')
    bridge = LegacyBridge(tmp_path)
    result = bridge.call('preprod_activate', {'confirm': 'HERE BE DRAGONS'},
                         grants=('legacy.write',), idempotency_key='activate')
    assert result.ok
    assert 'INACTIVE' not in bridge.call('preprod_status', {}).data['text']
    recreated = LegacyBridge(tmp_path)
    receipt = recreated.call('preprod_activate', {'confirm': 'HERE BE DRAGONS'},
                            grants=('legacy.write',), idempotency_key='activate')
    assert receipt.ok and receipt.replayed and any('inactive' in warning for warning in receipt.warnings)
    assert 'INACTIVE' in recreated.call('preprod_status', {}).data['text']


@pytest.mark.parametrize('payload', [[], {'ok': 1}, {'ok': True},
    {'ok': True, 'text': [], 'preprod_active': False},
    {'ok': True, 'text': 'ok', 'preprod_active': 'false'},
    {'ok': False, 'code': [], 'message': 'bad'},
])
def test_invalid_worker_protocol_is_never_reported_as_success(tmp_path, monkeypatch, payload):
    bridge=LegacyBridge(tmp_path)
    monkeypatch.setattr(bridge.auxiliary,'call',lambda *a,**kw:Result(data=payload))
    result=bridge.call('km_stats',{})
    assert not result.ok and result.error.code == 'invalid_output_contract'


def test_adapter_exception_cannot_be_hidden_by_an_uncommitted_success(tmp_path,monkeypatch):
    bridge=LegacyBridge(tmp_path)
    def unavailable(*args,**kwargs):
        raise RuntimeError('PRIVATE_NATIVE_ERROR')
    monkeypatch.setattr(bridge.auxiliary,'call',unavailable)
    result=bridge.call('km_stats',{})
    assert not result.ok and result.error.code=='execution_failed'
    assert 'PRIVATE_NATIVE_ERROR' not in json.dumps(result.to_dict())


def test_future_typed_annotations_do_not_silently_degrade_to_strings():
    schema = annotation_schema('list[dict[str, int | None]]')
    validate([{'count': 2, 'missing': None}], schema)
    with pytest.raises(ValidationError):
        validate([{'count': True}], schema)
    validate(None, annotation_schema('Optional[str]'))
    validate('x', annotation_schema('typing.Union[str, int]'))
    with pytest.raises(ValueError):
        annotation_schema('UnrecognizedType')


def test_static_manifest_extraction_never_evaluates_a_default(tmp_path):
    path = tmp_path / 'untrusted.py'
    path.write_text('@mcp.tool()\ndef tool(x: int = open("marker", "w")):\n    return x\n')
    with pytest.raises(ValueError):
        extract_manifest(path)
    assert not (tmp_path / 'marker').exists()
