"""Exact monetary controls on derived sheets preserve the original workbook."""
from decimal import Decimal

import openpyxl
from openpyxl.formatting.rule import CellIsRule
import pytest

from harness.spreadsheets import SpreadsheetError, execute_plan


def test_decimal_predicate_and_values_copy_allow_aggregation_of_decorated_sheet(tmp_path):
    source, target = tmp_path/'source.xlsx', tmp_path/'result.xlsx'
    book = openpyxl.Workbook()
    book.active.title = 'Details'
    for row in [['group', 'amount'], ['A', 0.01], ['A', 0.02]]:
        book.active.append(row)
    book.active.conditional_formatting.add('B2:B3', CellIsRule(operator='greaterThan', formula=['0']))
    book.save(source)
    book.close()
    original = source.read_bytes()
    result = execute_plan(source, target, [
        {'op':'copy_sheet', 'name':'Summary', 'values_only':True},
        {'op':'cast_columns', 'casts':[{'column':'amount','type':'decimal'}]},
        {'op':'aggregate_rows', 'group_by':['group'], 'aggregations':[{'column':'amount','function':'sum','as':'total'}]},
        {'op':'derive_column', 'name':'over_threshold', 'expression':{'op':'if',
            'condition':{'column':'total','operator':'gt','value':{'typed_value':{'type':'decimal','value':'0.03'}}},
            'then':True,'else':False}},
    ], semantics='typed-v1')
    assert result['serialized_verification'] == 'passed'
    with target.open('rb') as stream:
        check = openpyxl.load_workbook(stream)
        try:
            assert Decimal(str(check['Summary']['B2'].value)) == Decimal('0.03')
            assert check['Summary']['C2'].value is False
            assert len(check['Details'].conditional_formatting) == 1
            assert len(check['Summary'].conditional_formatting) == 0
        finally:
            check.close()
    assert source.read_bytes() == original


def test_values_copy_refuses_to_present_formula_as_a_measured_value(tmp_path):
    source, target = tmp_path/'source.xlsx', tmp_path/'result.xlsx'
    book = openpyxl.Workbook()
    book.active.append(['amount'])
    book.active.append(['=1+1'])
    book.save(source)
    book.close()
    target.write_bytes(b'previous publication')
    with pytest.raises(SpreadsheetError) as error:
        execute_plan(source, target, [{'op':'copy_sheet','name':'Summary','values_only':True}])
    assert error.value.code == 'formula_value_required'
    assert target.read_bytes() == b'previous publication'


def test_values_copy_does_not_materialize_sparse_sheet_rectangle():
    from harness.spreadsheets.workbook import _copy_sheet
    book = openpyxl.Workbook()
    book.active['A1'] = 'identifier'
    book.active.cell(100000, 1024, 'far-away')
    clone = _copy_sheet(book, book.active, 'Sparse', values_only=True)
    assert len(clone._cells) == len(book.active._cells) == 2
    assert clone.cell(100000, 1024).value == 'far-away'
    book.close()


def test_values_copy_preserves_excel_error_distinct_from_literal_text(tmp_path):
    source, target = tmp_path/'source.xlsx', tmp_path/'result.xlsx'
    book = openpyxl.Workbook()
    book.active['A1'] = '#N/A'
    book.active['B1'] = '#N/A'
    book.active['B1'].data_type = 's'
    book.save(source)
    book.close()
    execute_plan(source, target, [{'op':'copy_sheet','name':'Copy','values_only':True}])
    check = openpyxl.load_workbook(target)
    try:
        assert check['Copy']['A1'].data_type == 'e'
        assert check['Copy']['B1'].data_type == 's'
    finally:
        check.close()
