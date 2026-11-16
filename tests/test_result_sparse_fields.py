"""Sparse relation pages preserve absence and complete predicates at bounded cost."""
from copy import deepcopy

import pytest

from harness.context import ContextPolicy, TurnBudget
from harness.context.results import install_result_delivery
from harness.core import Capability, Failure, Registry, Result, Runtime, StoreError


@pytest.fixture
def retained():
    rows = [{'id': str(i), 'definition': {'keys': [{'source': 'user_id', 'target': 'id'}],
                'conditions': {'op': 'and', 'args': [{'op': 'eq', 'value': 'é漢字'}]}},
             'next_actions': []} for i in range(20)]
    rows[16] = {'status': 'blocked', 'next_actions': []}
    rows[18] = {'id': None, 'next_actions': []}
    registry, calls = Registry(), []
    registry.register(Capability('fixture.read', 'Read retained relations', lambda args, ctx:
        calls.append(1) or Result(methodology={'review': {'relations': rows}})))
    runtime = Runtime(registry)
    delivery = install_result_delivery(runtime, budget=TurnBudget(total=258400,
        policy=ContextPolicy(max_single_tool_tokens=16384, unknown_context_tool_tokens=16384)))
    result = runtime.call('fixture.read', {})
    before = deepcopy(runtime.store.get_call(result.call_id))
    yield delivery, result.call_id, rows
    assert calls == [1]
    assert runtime.store.get_call(result.call_id) == before
    runtime.store.close()


def read(delivery, identifier, **arguments):
    return delivery.read({'result_id': identifier, 'path': '/methodology/review/relations', **arguments})


def test_recorded_offset_16_sparse_relations_omit_absent_fields_and_report_absolute_indices(retained):
    delivery, identifier, rows = retained
    fields = ['id', 'definition', 'next_actions']
    page = read(delivery, identifier, offset=16, limit=3, fields=fields)
    assert page['returned'] == 3 and page['next_offset'] == 19
    assert page['content'] == [{'next_actions': []}, rows[17], {'id': None, 'next_actions': []}]
    assert page['content'][1]['definition'] == rows[17]['definition']
    assert page['missing_fields'] == [
        {'index': 16, 'fields': ['id', 'definition']}, {'index': 18, 'fields': ['definition']}]
    assert page['complete'] is False
    assert page['projection']['complete'] is False and page['projection']['preserves_absence']
    coverage = page['section']['field_coverage']
    assert coverage['available_fields'] == ['status', 'id', 'definition', 'next_actions']
    assert coverage['common_fields'] == ['next_actions']
    assert coverage['available_fields_complete'] and coverage['common_fields_complete']


def test_field_observed_elsewhere_is_a_valid_sparse_projection_of_this_page(retained):
    delivery, identifier, _ = retained
    page = read(delivery, identifier, offset=16, limit=1, fields=['definition'])
    assert page['content'] == [{}]
    assert page['missing_fields'] == [{'index': 16, 'fields': ['definition']}]
    assert page['next_offset'] == 17


def test_unknown_field_still_returns_a_typed_repair_instead_of_synthetic_nulls(retained):
    delivery, identifier, _ = retained
    with pytest.raises(StoreError) as caught:
        read(delivery, identifier, fields=['unobserved_field'])
    assert caught.value.code == 'result_field_unavailable'
    assert caught.value.details['repair_policy'] == 'select_observed_fields_or_read_without_projection'


def test_sparse_page_bounds_and_empty_final_page_remain_exact(retained):
    delivery, identifier, _ = retained
    page = read(delivery, identifier, offset=20, fields=['definition'])
    assert page['content'] == [] and page['returned'] == 0
    assert page['missing_fields'] == [] and page['next_offset'] is None
    assert page['complete'] is True and page['projection']['complete'] is False
    with pytest.raises(StoreError) as caught:
        read(delivery, identifier, offset=21, fields=['definition'])
    assert caught.value.code == 'invalid_result_page'


def test_nonobject_rows_require_an_explicit_unprojected_read():
    registry = Registry()
    registry.register(Capability('fixture.read', 'Read mixed values', lambda args, ctx:
        Result(data=[{'id': 1}, 'original scalar'])))
    runtime = Runtime(registry)
    delivery = install_result_delivery(runtime)
    original = runtime.call('fixture.read', {})
    try:
        with pytest.raises(StoreError) as caught:
            delivery.read({'result_id': original.call_id, 'path': '/data', 'fields': ['id']})
        assert caught.value.code == 'result_field_unavailable'
        assert caught.value.details['repair_policy'] == 'read_without_projection'
        page = delivery.read({'result_id': original.call_id, 'path': '/data'})
        assert page['content'] == [{'id': 1}, 'original scalar']
        assert page['section']['field_coverage']['common_fields'] == []
    finally:
        runtime.store.close()


@pytest.mark.parametrize('ceiling,field_count', [(4096, 8), (16384, 32)])
def test_missing_field_metadata_participates_in_bounded_pagination(ceiling, field_count):
    field_names = ['champ_é漢字_' + str(i) for i in range(field_count)]
    rows = [{field: i for i, field in enumerate(field_names)}] + [{} for _ in range(100)]
    registry = Registry()
    registry.register(Capability('fixture.read', 'Read sparse rows', lambda args, ctx: Result(data=rows)))
    runtime = Runtime(registry)
    delivery = install_result_delivery(runtime, budget=TurnBudget(total=258400,
        policy=ContextPolicy(max_single_tool_tokens=ceiling, unknown_context_tool_tokens=min(ceiling, 16384))))
    original = runtime.call('fixture.read', {})
    try:
        offset, observed = 1, []
        while offset is not None:
            page = delivery.read({'result_id': original.call_id, 'path': '/data',
                                  'offset': offset, 'limit': 200, 'fields': field_names})
            assert page['returned'] >= 1 and page['content'] == [{}] * page['returned']
            assert delivery._wire_count(Result(data=page).to_dict()).value <= ceiling - 768
            if page.get('missing_fields_encoding') == 'indices_into_fields':
                assert page['missing_fields_encoding'] == 'indices_into_fields'
                assert all(item['field_indices'] == list(range(field_count)) for item in page['missing_fields'])
            else:
                assert all(item['fields'] == field_names for item in page['missing_fields'])
            observed.extend(item['index'] for item in page['missing_fields'])
            offset = page['next_offset']
        assert observed == list(range(1, 101))
    finally:
        runtime.store.close()


def test_intrinsically_large_field_selection_guides_narrower_read_without_reexecuting_source():
    fields = ['column_' + str(i) + '_' + 'é漢字' * 120 for i in range(32)]
    registry, calls = Registry(), []
    registry.register(Capability('fixture.read', 'Read sparse rows', lambda args, ctx:
        calls.append(1) or Result(data=[{field: None for field in fields}, {}])))
    runtime = Runtime(registry)
    delivery = install_result_delivery(runtime, budget=TurnBudget(total=258400,
        policy=ContextPolicy(max_single_tool_tokens=4096, unknown_context_tool_tokens=4096)))
    original = runtime.call('fixture.read', {})
    try:
        with pytest.raises(StoreError) as caught:
            delivery.read({'result_id': original.call_id, 'path': '/data', 'offset': 1, 'fields': fields})
        assert caught.value.code == 'context_result_budget_exceeded'
        assert caught.value.details['repair_policy'] == 'narrow_fields_or_read_nested_path'
        assert calls == [1]
    finally:
        runtime.store.close()


def test_unknown_object_field_has_caller_known_repair_and_successful_descriptor_is_reauthorized():
    payload = {'expressions': [{'sql': 'SELECT observed_column'}], 'scope_sql': 'upstream',
               'sql_records_truncated': False, 'blob': 'é漢字' * 10000}
    registry, calls = Registry(), []
    registry.register(Capability('fixture.read', 'Read SQL signal', lambda args, ctx:
        calls.append(1) or Result(data=payload)))
    runtime = Runtime(registry)
    delivery = install_result_delivery(runtime)
    original = runtime.call('fixture.read', {})
    allowed = True

    def authorize(row, result):
        if not allowed:
            raise StoreError('permission_denied', 'Current source permission revoked')
        return result

    delivery.authorize_result = authorize
    try:
        projected = delivery.project('fixture.read', {}, original)
        descriptor = projected.delivery['sections'][0]
        assert 'expressions' in descriptor['available_fields']
        assert descriptor['field_paths']['expressions'] == '/data/expressions'
        with pytest.raises(StoreError) as caught:
            delivery.read({'result_id': original.call_id, 'path': '/data', 'fields': ['sql_records']})
        repair = caught.value.details['next_action']
        assert repair == {'name': 'harness_read_result', 'arguments': {
            'result_id': original.call_id, 'path': '/data', 'limit': 1}}
        failed = Result(ok=False, error=Failure(caught.value.code, str(caught.value), details=caught.value.details))
        assert 'expressions' not in str(failed.to_dict()) and 'scope_sql' not in str(failed.to_dict())
        page = delivery.read(repair['arguments'])
        assert page['section']['field_paths']['expressions'] == '/data/expressions'
        allowed = False
        # The failed invalid-input reply contains no freshly discovered fields.
        assert delivery.project('harness.read_result', {}, failed).ok is False
        # A successful descriptor cannot cross a permission revocation.
        with pytest.raises(StoreError) as denied:
            delivery.project('harness.read_result', {}, Result(data=page))
        assert denied.value.code == 'permission_denied'
        assert calls == [1]
    finally:
        runtime.store.close()
