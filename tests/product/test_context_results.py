"""Progressive tool delivery must preserve the original and current authority."""
from copy import deepcopy

import pytest

from harness.core import Capability, Registry, Result, Runtime, StoreError
from harness.context import TokenCounter
from harness.context.results import install_result_delivery
from harness.core.store import digest


@pytest.fixture
def rig(tmp_path):
    registry = Registry()
    calls = []
    payload = {'coverage': {'complete': False, 'reason': 'unmatched historical keys'},
        'conditions': ['same organization', 'valid at order date', 'not deleted'],
        'rows': [{'id': i, 'name': 'Fournisseur ' + str(i), 'text': 'é漢字' * 80} for i in range(300)],
        'sql': 'SELECT fournisseur FROM facture\n' * 600}
    def handler(arguments, context):
        calls.append(arguments)
        return deepcopy(payload)
    registry.register(Capability('example.read', 'Read source', handler))
    runtime = Runtime(registry, tmp_path / 'journal.sqlite3', grants={'read'})
    raw = runtime.call('example.read', {})
    assert raw.ok
    delivery = install_result_delivery(runtime)
    yield runtime, delivery, raw, payload, calls
    runtime.store.close()


def test_small_receipts_are_unchanged(rig):
    _, delivery, _, _, _ = rig
    result = Result(data={'answer': 42})
    assert delivery.project('example.read', {}, result) is result
    assert 'delivery' not in result.to_dict()


def test_giant_result_is_bounded_but_full_journal_is_unchanged(rig):
    runtime, delivery, raw, payload, calls = rig
    before = runtime.store.get_call(raw.call_id)
    projected = delivery.project('example.read', {}, raw)
    assert projected.ok
    assert projected.delivery['complete'] is False
    assert projected.delivery['result_id'] == raw.call_id
    assert projected.delivery['view_sha256'] == digest(raw.to_dict())
    assert TokenCounter().count(projected.to_dict()).value <= delivery._limit()
    assert raw.data == payload
    assert before == runtime.store.get_call(raw.call_id)
    assert calls == [{}]


def test_lossless_unicode_string_pages_and_full_rows_without_source_replay(rig):
    _, delivery, raw, payload, calls = rig
    def read_all(path, view_hash=None):
        parts, offset, assembled = [], 0, {}
        while offset is not None:
            page = delivery.read({'result_id': raw.call_id, 'path': path, 'offset': offset,
                'limit': 16384, **({'view_sha256': view_hash} if view_hash else {})})
            view_hash = page['view_sha256']
            kind = page['section']['kind']
            if page.get('content_deferred'):
                for child in page['children']:
                    item = read_all(child['path'], view_hash)
                    if kind == 'object':
                        key = child['path'].rsplit('/', 1)[1].replace('~1', '/').replace('~0', '~')
                        assembled[key] = item
                    else:
                        parts.append(item)
            elif kind == 'object':
                assembled.update(page['content'])
            elif kind in ('array', 'string'):
                parts.extend(page['content'])
            else:
                return page['content']
            assert page['next_offset'] is None or page['next_offset'] > offset
            offset = page['next_offset']
        return assembled if kind == 'object' else ''.join(parts) if kind == 'string' else parts
    for key in ('rows', 'sql'):
        assert read_all('/data/' + key) == payload[key]
    assert calls == [{}]


def test_nested_single_value_returns_address_instead_of_truncation(rig):
    _, delivery, raw, _, _ = rig
    page = delivery.read({'result_id': raw.call_id, 'path': '/data', 'fields': ['rows']})
    assert page['content_deferred'] is True
    assert page['content'] is None
    assert page['children'][0]['path'] == '/data/rows'
    assert not page['complete']


def test_revalidate_every_read_and_changed_view_is_not_mixed(rig):
    _, delivery, raw, _, _ = rig
    allowed = True
    private = True
    def authorize(row, result):
        if not allowed:
            raise StoreError('permission_denied', 'revoked')
        return result if private else Result(data={'redacted': True}, run_id=result.run_id, call_id=result.call_id)
    delivery.authorize_result = authorize
    first = delivery.read({'result_id': raw.call_id, 'path': '/data/conditions'})
    private = False
    with pytest.raises(StoreError, match='périmètre accessible') as error:
        delivery.read({'result_id': raw.call_id, 'view_sha256': first['view_sha256']})
    assert error.value.code == 'result_view_changed'
    allowed = False
    with pytest.raises(StoreError) as error:
        delivery.read({'result_id': raw.call_id})
    assert error.value.code == 'permission_denied'


@pytest.mark.parametrize('path', ['/no-such-path', '/data/rows/01', '/data/rows/-1', '/data/rows/300', '/data/~3bad', 'data'])
def test_invalid_json_pointer_is_safe(rig, path):
    _, delivery, raw, _, _ = rig
    with pytest.raises(StoreError):
        delivery.read({'result_id': raw.call_id, 'path': path})


def test_select_only_relevant_columns(rig):
    _, delivery, raw, payload, calls = rig
    page = delivery.read({'result_id': raw.call_id, 'path': '/data/rows', 'fields': ['id', 'name'], 'limit': 3})
    assert page['content'] == [{'id': row['id'], 'name': row['name']} for row in payload['rows'][:3]]
    assert not page['complete'] and page['next_offset'] == 3
    assert calls == [{}]


def test_journal_hash_is_stable_across_reopen(rig):
    runtime, delivery, raw, _, _ = rig
    first = delivery.read({'result_id': raw.call_id, 'path': '/ok'})
    assert first['content'] is True and first['complete']
    assert first['journal_sha256'] == digest(runtime.store.get_call(raw.call_id)['result'])


def test_unknown_or_pending_reference_fails_without_execution(rig):
    _, delivery, _, _, calls = rig
    for identifier in ('a' * 32, '../journal', '', None):
        with pytest.raises(StoreError):
            delivery.read({'result_id': identifier})
    assert calls == [{}]


def test_delivery_replay_flags_do_not_invalidate_immutable_view_reference(rig):
    from dataclasses import replace
    _, delivery, raw, _, calls = rig
    replayed = replace(raw, replayed=True, warnings=['Current replay warning'])
    projected = delivery.project('example.read', {}, replayed)
    assert projected.delivery and projected.replayed
    page = delivery.read({**projected.delivery['read_arguments'], 'path': '/data/conditions'})
    assert page['content'] == raw.data['conditions']
    assert calls == [{}]


def test_reversible_table_encoding_keeps_every_field_and_row(tmp_path):
    rows = [{('long_business_column_name_' + str(j)): i+j for j in range(8)} for i in range(80)]
    registry = Registry()
    registry.register(Capability('example.table', 'Read table', lambda args, ctx: {'rows': rows}))
    runtime = Runtime(registry,tmp_path/'rows.sqlite3',grants={'read'})
    try:
        delivery = install_result_delivery(runtime)
        raw = runtime.call('example.table',{})
        compact = delivery.project('example.table',{},raw)
        assert compact.delivery['encoding'] == 'json-row-tables-v1'
        assert compact.delivery['complete'] is True
        assert compact.delivery['table_paths'] == ['/data/rows']
        table = compact.data['rows']
        rebuilt = [dict(zip(table['columns'], row,strict=True)) for row in table['rows']]
        assert rebuilt == rows
        assert delivery._wire_count(compact.to_dict()).value <= delivery._limit()
    finally:
        runtime.store.close()


def test_window_reservations_count_both_mcp_copies_and_do_not_clamp_exhaustion(rig):
    from harness.context import ContextPolicy, TurnBudget
    _, delivery, _, _, _ = rig
    budget = TurnBudget(total=65536,policy=ContextPolicy())
    delivery.budget = budget
    result = Result(data={'value': 'é' * 60})
    projected = delivery.project('example.read', {},result)
    expected = delivery._wire_count(projected.to_dict()).value
    assert budget.snapshot().used == expected
    assert expected > delivery._count(projected.to_dict()).value
    budget.observe(65536,total=65536)
    with pytest.raises(StoreError) as error:
        delivery.project('example.read', {}, result)
    assert error.value.code == 'context_result_budget_exceeded'
    assert not budget.snapshot().reserved
