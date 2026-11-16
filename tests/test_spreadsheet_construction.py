"""Document construction plans initialize tables and fail without partial writes."""
from copy import deepcopy

import openpyxl
import pytest

from harness.spreadsheets import SpreadsheetError, execute_plan, plan_schema, validate_plan
from harness.spreadsheets.workbook import WorkbookError, transform_workbook


def source_book(tmp_path):
    path = tmp_path / 'source.xlsx'
    book = openpyxl.Workbook()
    book.active.title = 'Source'
    book.active.append(['identifier', 'amount'])
    book.active.append(['0001', '0.10'])
    book.save(path)
    book.close()
    return path


def test_discovered_construction_example_executes_exactly_without_source_changes(tmp_path):
    source = source_book(tmp_path)
    original = source.read_bytes()
    target = tmp_path / 'report.xlsx'
    plan = plan_schema()['examples'][0]
    validate_plan(plan)
    result = execute_plan(source, target, plan, semantics='typed-v1')
    assert result['serialized_verification'] == 'passed'
    book = openpyxl.load_workbook(target)
    try:
        assert list(book['Source'].values) == [('identifier', 'amount'), ('0001', '0.10')]
        assert list(book['Synthese'].values) == [
            ('Categorie', 'Montant', 'Seuil_depasse'), ('A', 0.1, False), ('B', 0.2, True)]
        assert book['Synthese'].column_dimensions['A'].width == 24
    finally:
        book.close()
    assert source.read_bytes() == original


def test_new_sheet_initialization_allows_strict_append_and_literal_formula_text(tmp_path):
    source = source_book(tmp_path)
    target = tmp_path / 'report.xlsx'
    execute_plan(source, target, [
        {'op': 'create_sheet', 'name': 'DQ', 'headers': ['Impact', 'Traitement'],
         'rows': [['=1+1', '']]},
        {'op': 'append_rows', 'sheet': 'DQ', 'tables': [
            {'headers': ['Traitement', 'Impact'], 'rows': [['Corriger', 'Valeur absente']]}]},
        {'op': 'set_column_width', 'sheet': 'DQ', 'columns': ['Impact', 'Traitement'], 'width': 60},
    ])
    book = openpyxl.load_workbook(target)
    try:
        assert list(book['DQ'].values) == [
            ('Impact', 'Traitement'), ('=1+1', ''), ('Valeur absente', 'Corriger')]
        assert book['DQ']['A2'].data_type == 's'
        assert book['DQ'].column_dimensions['A'].width == 60
        assert book['DQ'].column_dimensions['B'].width == 60
    finally:
        book.close()


def test_headers_without_rows_and_letter_named_header_are_unambiguous(tmp_path):
    target = tmp_path / 'report.xlsx'
    execute_plan(None, target, [
        {'op': 'create_sheet', 'name': 'DQ', 'headers': ['Impact', 'E']},
        {'op': 'set_column_width', 'sheet': 'DQ', 'columns': ['E'], 'width': 60},
    ])
    book = openpyxl.load_workbook(target)
    try:
        assert list(book['DQ'].values) == [('Impact', 'E')]
        assert book['DQ'].column_dimensions['B'].width == 60
        assert 'E' not in book['DQ'].column_dimensions
    finally:
        book.close()


@pytest.mark.parametrize('operation', [
    {'op': 'create_sheet', 'name': 'DQ', 'rows': [['A']]},
    {'op': 'create_sheet', 'name': 'DQ', 'headers': []},
    {'op': 'create_sheet', 'name': 'DQ', 'headers': ['A', 'A']},
    {'op': 'create_sheet', 'name': 'DQ', 'headers': ['A'], 'rows': [[{'script': 'run'}]]},
])
def test_initialization_schema_rejects_ambiguous_or_executable_input(operation):
    with pytest.raises(SpreadsheetError) as failure:
        validate_plan([operation])
    assert failure.value.code == 'invalid_spreadsheet_plan'


@pytest.mark.parametrize('operation', [
    {'op': 'create_sheet', 'name': 'DQ', 'headers': ['A'], 'rows': [[1, 2]]},
    {'op': 'create_sheet', 'name': 'DQ', 'headers': ['A'], 'rows': [['a\x00b']]},
    {'op': 'create_sheet', 'name': 'DQ', 'headers': ['A'], 'rows': [[1234567890123456]]},
])
def test_invalid_initial_data_preserves_source_and_previous_target(tmp_path, operation):
    source = source_book(tmp_path)
    original = source.read_bytes()
    target = tmp_path / 'report.xlsx'
    target.write_bytes(b'previous publication')
    with pytest.raises(SpreadsheetError):
        execute_plan(source, target, [operation])
    assert source.read_bytes() == original
    assert target.read_bytes() == b'previous publication'
    assert not list(tmp_path.glob('.workbook-*'))


def test_initialization_enforces_total_cells_before_creating_new_cells(tmp_path, monkeypatch):
    from openpyxl.worksheet.worksheet import Worksheet

    target = tmp_path / 'report.xlsx'
    original = Worksheet.cell
    created = []

    def track(self, *args, **kwargs):
        created.append((self.title, args))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Worksheet, 'cell', track)
    with pytest.raises(SpreadsheetError) as failure:
        execute_plan(None, target, [
            {'op': 'create_sheet', 'name': 'DQ', 'headers': ['A', 'B'], 'rows': [[1, 2]]},
        ], limits={'max_cells': 3})
    assert failure.value.code == 'workbook_cell_limit'
    assert not any(name == 'DQ' for name, _ in created)
    assert not target.exists()


def test_decimal_failure_identifies_exact_operation_inside_batch_and_keeps_output(tmp_path):
    source = source_book(tmp_path)
    original = source.read_bytes()
    target = tmp_path / 'report.xlsx'
    target.write_bytes(b'previous publication')
    plan = deepcopy(plan_schema()['examples'][0])
    plan[2]['expression']['condition']['value'] = 0.15
    with pytest.raises(SpreadsheetError) as failure:
        execute_plan(source, target, plan, semantics='typed-v1')
    assert failure.value.code == 'incompatible_types'
    assert 'Opération 3 (derive_column)' in failure.value.message
    assert 'Synthese' in failure.value.message
    assert 'typed_value' in failure.value.message
    assert source.read_bytes() == original
    assert target.read_bytes() == b'previous publication'


def test_workbook_without_adapter_also_locates_batch_failure(tmp_path):
    target = tmp_path / 'report.xlsx'
    plan = deepcopy(plan_schema()['examples'][0])
    plan[2]['expression']['condition']['value'] = 0.15
    with pytest.raises(WorkbookError) as failure:
        transform_workbook(None, target, plan)
    assert failure.value.code == 'incompatible_types'
    assert 'Opération 3 (derive_column)' in failure.value.message
    assert not target.exists()


def test_column_letter_error_reports_expected_names_and_does_not_publish(tmp_path):
    target = tmp_path / 'report.xlsx'
    with pytest.raises(SpreadsheetError) as failure:
        execute_plan(None, target, [
            {'op': 'create_sheet', 'name': 'DQ', 'headers': ['Impact', 'Traitement'], 'rows': [['x', 'y']]},
            {'op': 'set_column_width', 'sheet': 'DQ', 'columns': ['E', 'F'], 'width': 60},
        ])
    assert failure.value.code == 'unknown_column'
    assert 'Opération 2 (set_column_width)' in failure.value.message
    assert all(value in failure.value.message for value in ('DQ', 'Impact', 'Traitement', 'lettres Excel'))
    assert not target.exists()


def test_strict_append_does_not_infer_headers_on_an_empty_sheet(tmp_path):
    with pytest.raises(SpreadsheetError) as failure:
        execute_plan(None, tmp_path / 'report.xlsx', [
            {'op': 'create_sheet', 'name': 'DQ'},
            {'op': 'append_rows', 'sheet': 'DQ', 'tables': [{'headers': ['Impact'], 'rows': [['x']]}]},
        ])
    assert failure.value.code == 'schema_mismatch'
    assert 'create_sheet with headers and rows' in failure.value.message


def test_later_failure_is_atomic_after_successful_table_initialization(tmp_path):
    source = source_book(tmp_path)
    original = source.read_bytes()
    target = tmp_path / 'report.xlsx'
    target.write_bytes(b'previous publication')
    with pytest.raises(SpreadsheetError) as failure:
        execute_plan(source, target, [
            {'op': 'create_sheet', 'name': 'DQ', 'headers': ['Impact'], 'rows': [['x']]},
            {'op': 'format_cells', 'sheet': 'DQ', 'range': 'A2', 'wrap': True},
            {'op': 'append_rows', 'sheet': 'DQ', 'tables': [{'headers': ['Other'], 'rows': [['y']]}]},
        ])
    assert failure.value.code == 'schema_mismatch'
    assert 'Opération 3 (append_rows)' in failure.value.message
    assert source.read_bytes() == original
    assert target.read_bytes() == b'previous publication'


def test_context_does_not_attribute_a_whole_batch_conflict_to_one_operation(tmp_path):
    source = source_book(tmp_path)
    book = openpyxl.load_workbook(source)
    book.active['C1'] = 'Outside'
    book.active['C2'] = 'Preserve'
    book.save(source)
    book.close()
    with pytest.raises(SpreadsheetError) as failure:
        execute_plan(source, tmp_path / 'report.xlsx', [
            {'op': 'cast_columns', 'source_range': 'A1:B2', 'casts': [{'column': 'amount', 'type': 'decimal'}]},
            {'op': 'derive_column', 'source_range': 'A1:B2', 'name': 'new', 'expression': 1},
        ])
    assert failure.value.code == 'table_expansion_conflict'
    assert 'Opérations 1 à 2' in failure.value.message
