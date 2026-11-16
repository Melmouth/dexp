"""Complete typed receipts and historical text share one authorized journal."""
from contextlib import contextmanager
from copy import deepcopy

from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Runtime, StoreError
from harness.results import tool_result_schema, validate_tool_result


def test_full_text_beyond_old_guard_is_recoverable_without_reexecuting(tmp_path):
    allowed, effects = [True], []
    original = {'format': 'tool_result', 'schema_version': 1, 'tool': 'execute_sql',
        'family': 'query', 'status': 'completed', 'data': {},
        'blocks': [{'index': 0, 'label': 'amount', 'status': 'completed',
            'columns': ['id', 'amount'], 'column_types': ['str', 'Decimal'],
            'rows': [['9007199254740993', '1234567890123456789.012300']],
            'total': 1, 'truncated': False}],
        'meta': {'executed': True, 'coverage': {'truncated': False},
            'claim_availability': {'schema_version': 1, 'claims': {'observation': True}},
            'limitations': [], 'scope': {}},
        'text': 'é' * 70_000 + 'EXACT_TAIL_BEYOND_FIFTY_THOUSAND'}

    @contextmanager
    def guard(arguments):
        if not allowed[0]:
            raise StoreError('permission_denied', 'Permission revoked')
        yield

    registry = Registry()
    registry.register(Capability('fixture.query', 'fixture',
        lambda a, c: effects.append(1) or deepcopy(original), execution_guard=guard,
        output_schema=tool_result_schema('execute_sql')))
    runtime = Runtime(registry, tmp_path / 'runtime.db')
    delivery = install_result_delivery(runtime)
    try:
        raw = runtime.call('fixture.query', {})
        assert raw.ok
        view = delivery.project('fixture.query', {}, raw)
        assert view.delivery['encoding'] == 'tool-result-structured-v1'
        assert view.delivery['structured_complete'] is True
        assert 'text' not in view.data
        validate_tool_result(view.data, 'execute_sql')
        assert view.data['blocks'] == original['blocks']
        arguments = {**view.delivery['read_arguments'], 'path': '/data/text', 'limit': 16384}
        parts, offset = [], 0
        while offset is not None:
            page = delivery.read({**arguments, 'offset': offset})
            parts.append(page['content'])
            offset = page['next_offset']
        assert ''.join(parts) == original['text']
        allowed[0] = False
        try:
            delivery.read(arguments)
        except StoreError as error:
            assert error.code == 'permission_denied'
        else:
            raise AssertionError('Revoked historical reads must not disclose retained text')
        assert effects == [1]
        assert runtime.store.get_call(raw.call_id)['result']['data'] == original
    finally:
        runtime.store.close()


def test_multiple_typed_blocks_remain_lists_in_a_complete_model_view(tmp_path):
    value = {'format': 'tool_result', 'schema_version': 1, 'tool': 'execute_sql_batch',
        'family': 'query', 'status': 'completed', 'data': {},
        'blocks': [{'index': index, 'label': f'query {index}', 'status': 'completed',
            'columns': ['n'], 'rows': [[index]], 'total': 1, 'truncated': False}
            for index in range(10)],
        'meta': {'executed': True, 'coverage': {}, 'claim_availability': {}, 'limitations': [], 'scope': {}},
        'text': 'Historical view\n' * 2000}
    registry = Registry()
    registry.register(Capability('fixture.batch', 'fixture', lambda a, c: deepcopy(value),
        output_schema=tool_result_schema('execute_sql_batch')))
    runtime = Runtime(registry, tmp_path / 'runtime.db')
    delivery = install_result_delivery(runtime)
    try:
        raw = runtime.call('fixture.batch', {})
        view = delivery.project('fixture.batch', {}, raw)
        assert isinstance(view.data['blocks'], list)
        assert view.data['blocks'] == value['blocks']
        assert view.delivery.get('table_paths', []) == []
        validate_tool_result(view.data, 'execute_sql_batch')
    finally:
        runtime.store.close()
