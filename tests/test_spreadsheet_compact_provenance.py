"""Compact dependency storage preserves the public analytical contract."""
from copy import deepcopy
from decimal import Decimal
import json
import subprocess
import sys

import pytest

from harness.spreadsheets import DEFAULT_LIMITS, SpreadsheetError, _table_executor
from harness.spreadsheets.provenance import (
    PackedOrigins, ProvenanceLimitError, SourceCellRow, compact_unique,
)
from harness.spreadsheets.tabular import (
    CellOrigin, ColumnOrigin, FormulaValue, RowOrigin, TabularError, apply_operations,
)


@pytest.mark.parametrize('kind', ['cell', 'row', 'column'])
def test_packed_origins_preserve_every_coordinate_and_first_occurrence_order(kind):
    if kind == 'cell':
        values = [CellOrigin('source' + str(row % 2), row, column)
                  for row in (3, 1, 5, 0, 2, 4) for column in ('amount', 'id')]
    elif kind == 'row':
        values = [RowOrigin('source' + str(row % 2), row) for row in (3, 1, 5, 0, 2, 4)]
    else:
        values = [ColumnOrigin('source' + str(row % 2), 'field' + str(row)) for row in (3, 1, 5, 0, 2, 4)]
    expected = tuple(values)
    result = compact_unique(iter([*values[:3], values[0], *values[3:], values[-1]]), maximum=len(values))
    assert isinstance(result, PackedOrigins)
    assert result == expected and expected == result
    assert list(result) == values
    assert result[-1] == expected[-1] and result[1:5:2] == expected[1:5:2]
    with pytest.raises(IndexError):
        result[len(result)]
    with pytest.raises(ProvenanceLimitError):
        compact_unique(iter(values), maximum=len(values) - 1)


def test_public_expansion_keeps_typed_values_and_original_dataclass_shape():
    result = apply_operations(['amount', 'formula'], [[Decimal('1.2300'), FormulaValue('=1+2')]], [], source='fixture')
    exported = result.as_dict()
    assert exported['rows'] == [[Decimal('1.2300'), {'expression': '=1+2'}]]
    assert exported['row_origins'] == [({'source': 'fixture', 'row': 0},)]
    assert exported['cell_origins'] == [[
        ({'source': 'fixture', 'row': 0, 'column': 'amount'},),
        ({'source': 'fixture', 'row': 0, 'column': 'formula'},),
    ]]
    exported['rows'][0][0] = 999
    assert result.rows[0][0] == Decimal('1.2300')


def test_projection_after_derived_columns_keeps_complete_origins_without_aliasing():
    rows = [[2, 3], [4, 5]]
    original = deepcopy(rows)
    result = apply_operations(['a', 'b'], rows, [
        {'op': 'derive_column', 'name': 'sum', 'expression': {'op': 'add', 'args': [{'column': 'a'}, {'column': 'b'}]}},
        {'op': 'reorder_columns', 'columns': ['sum', 'b', 'a']},
        {'op': 'derive_column', 'name': 'twice', 'expression': {'op': 'multiply', 'args': [{'column': 'sum'}, 2]}},
        {'op': 'select_columns', 'columns': ['twice', 'a']},
    ], source='fixture')
    assert result.rows == [[10, 2], [18, 4]] and rows == original
    for row in range(2):
        assert result.cell_origins[row][0] == (CellOrigin('fixture', row, 'a'), CellOrigin('fixture', row, 'b'))
        assert result.cell_origins[row][1] == (CellOrigin('fixture', row, 'a'),)


def test_compaction_does_not_reduce_the_logical_provenance_budget():
    rows = [[index, index + 1] for index in range(100)]
    one_count = {'op': 'aggregate_rows', 'group_by': [], 'aggregations': [{'function': 'count', 'as': 'n'}]}
    # 200 cell refs + 100 row refs + 2 column refs, even for a one-cell result.
    result = apply_operations(['a', 'b'], rows, [one_count], limits={'max_provenance_refs': 302})
    assert result.rows == [[100]]
    assert len(result.cell_origins[0][0]) == 200
    assert len(result.row_origins[0]) == 100
    assert result.cell_origins[0][0][0] == CellOrigin('input', 0, 'a')
    assert result.cell_origins[0][0][-1] == CellOrigin('input', 99, 'b')
    with pytest.raises(TabularError) as rejected:
        apply_operations(['a', 'b'], rows, [{
            **one_count, 'aggregations': [{'function': 'count', 'as': 'n'}, {'function': 'count', 'as': 'again'}],
        }], limits={'max_provenance_refs': 302})
    assert rejected.value.code == 'spreadsheet_limit_exceeded'


@pytest.mark.parametrize('semantics', ['legacy-v1', 'typed-v1'])
def test_compatibility_edits_after_typed_cast_preserve_original_cell_identity(semantics):
    rows = [['first', '2.50'], ['second', '1.25'], ['third', '7.50']]
    before = deepcopy(rows)
    result = _table_executor(['id', 'amount'], rows, [
        {'op': 'cast_columns', 'casts': [{'column': 'amount', 'type': 'decimal'}]},
        {'op': 'rename_column', 'from': 'amount', 'to': 'value'},
        {'op': 'set_cell', 'row': 1, 'column': 'value', 'value': Decimal('3.75')},
        {'op': 'sort_rows', 'by': [{'column': 'value', 'order': 'desc'}]},
        {'op': 'select_columns', 'columns': ['value', 'id']},
    ], source='fixture', limits=DEFAULT_LIMITS, semantics=semantics)
    assert rows == before
    assert result.rows == [[Decimal('7.50'), 'third'], [Decimal('3.75'), 'second'], [Decimal('2.50'), 'first']]
    assert result.cell_origins[0][0] == (CellOrigin('fixture', 2, 'amount'),)
    assert result.cell_origins[1][0] == ()
    assert result.cell_origins[1][1] == (CellOrigin('fixture', 1, 'id'),)
    assert result.report['explicitly_typed_columns'] == ['value']


def test_native_batch_constructs_one_engine_and_retains_each_operation_report(monkeypatch):
    from harness.spreadsheets import tabular
    original = tabular._Engine.__init__
    creations = []
    def counted(self, *args, **kwargs):
        creations.append(1)
        original(self, *args, **kwargs)
    monkeypatch.setattr(tabular._Engine, '__init__', counted)
    operations = [
        {'op': 'cast_columns', 'casts': [{'column': 'amount', 'type': 'decimal'}]},
        {'op': 'filter_rows', 'predicate': {'column': 'amount', 'operator': 'not_null'}},
        {'op': 'sort_rows', 'by': [{'column': 'amount', 'order': 'asc'}]},
        {'op': 'aggregate_rows', 'group_by': [], 'aggregations': [{'column': 'amount', 'function': 'sum', 'as': 'total'}]},
    ]
    result = _table_executor(['amount'], [['1.25'], ['2.75']], operations,
                             source='fixture', limits=DEFAULT_LIMITS, semantics='typed-v1')
    assert creations == [1]
    assert result.rows == [[Decimal('4.00')]]
    assert [item['op'] for item in result.report['operations']] == [item['op'] for item in operations]
    assert result.cell_origins[0][0] == (CellOrigin('fixture', 0, 'amount'), CellOrigin('fixture', 1, 'amount'))


def test_error_still_locates_the_original_operation_and_leaves_input_untouched():
    rows = [['valid', '1'], ['invalid', 'not a number']]
    before = deepcopy(rows)
    with pytest.raises(SpreadsheetError) as failure:
        _table_executor(['id', 'amount'], rows, [
            {'op': 'trim_cells', 'columns': ['amount']},
            {'op': 'cast_columns', 'casts': [{'column': 'amount', 'type': 'decimal'}]},
            {'op': 'filter_rows', 'predicate': {'column': 'id', 'operator': 'eq', 'value': 'valid'}},
        ], source='fixture', limits=DEFAULT_LIMITS, semantics='typed-v1')
    assert failure.value.code == 'invalid_cast' and failure.value.operation_index == 1
    assert rows == before


def test_native_resume_validates_compatibility_values_before_filtering_them_out():
    with pytest.raises(SpreadsheetError) as failure:
        _table_executor(['id', 'value'], [['keep', 1], ['remove', 2]], [
            {'op': 'set_cell', 'row': 1, 'column': 'value', 'value': float('inf')},
            {'op': 'filter_rows', 'predicate': {'column': 'id', 'operator': 'eq', 'value': 'keep'}},
        ], source='fixture', limits=DEFAULT_LIMITS, semantics='typed-v1')
    assert failure.value.code == 'invalid_table' and failure.value.operation_index == 1


def test_source_identity_cells_share_the_column_map_but_expand_independently():
    result = apply_operations(['a', 'b'], [[1, 2], [3, 4]], [])
    first, second = result.cell_origins
    assert isinstance(first, SourceCellRow) and first.columns is second.columns
    assert first == [(CellOrigin('input', 0, 'a'),), (CellOrigin('input', 0, 'b'),)]
    assert second == [(CellOrigin('input', 1, 'a'),), (CellOrigin('input', 1, 'b'),)]


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux address-space qualification')
def test_large_native_compatibility_and_mixed_batches_keep_a_compact_memory_envelope():
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    if any(limit != resource.RLIM_INFINITY and limit < 128 * 1024 * 1024 for limit in (soft, hard)):
        pytest.skip('The inherited process budget is below the qualification envelope')
    script = '''
import json, resource
from decimal import Decimal
from harness.spreadsheets import _table_executor, DEFAULT_LIMITS
resource.setrlimit(resource.RLIMIT_AS, (128 * 1024 * 1024, 128 * 1024 * 1024))
headers = ['group', *['value' + str(i) for i in range(21)]]
rows = [[str(i % 7), *['1.25'] * 21] for i in range(19531)]
cast = {'op': 'cast_columns', 'casts': [{'column': 'value' + str(i), 'type': 'decimal'} for i in range(4)]}
aggregate = {'op': 'aggregate_rows', 'group_by': ['group'], 'aggregations': [
    {'column': 'value0', 'function': 'sum', 'as': 'total'}, {'function': 'count', 'as': 'n'}]}
cases = [
    ('typed-v1', [cast, aggregate]),
    ('legacy-v1', [{'op': 'filter_rows', 'predicate': {'column': 'group', 'operator': 'ne', 'value': 'absent'}},
                   {'op': 'select_columns', 'columns': ['group', 'value0']}]),
    ('legacy-v1', [cast, {'op': 'rename_column', 'from': 'value3', 'to': 'renamed'}, aggregate]),
]
for semantics, operations in cases:
    result = _table_executor(headers, rows, operations, source='fixture', limits=DEFAULT_LIMITS, semantics=semantics)
    assert rows[0][1] == '1.25'
    if operations[-1]['op'] == 'aggregate_rows':
        assert sum(row[1] for row in result.rows) == Decimal('24413.75')
        assert sum(row[2] for row in result.rows) == 19531
        assert sum(len(row[2]) for row in result.cell_origins) == 19531 * 22
    else:
        assert len(result.rows) == 19531
        assert result.cell_origins[-1][1][0].row == 19530
    del result
print(json.dumps({'cases': len(cases), 'input_cells': 19531 * 22}))
'''
    process = subprocess.run([sys.executable, '-I', '-c', script], capture_output=True, text=True, timeout=45)
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == {'cases': 3, 'input_cells': 429682}
