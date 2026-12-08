"""Source values in exports and joins are data, never implicit Excel formulas."""

import csv
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys

import openpyxl
import pytest


CLI = Path(__file__).resolve().parents[1] / "src/harness/files/cli.py"


def invoke(*arguments):
    process = subprocess.run(
        [sys.executable, str(CLI), *map(str, arguments)],
        capture_output=True, text=True, timeout=30,
    )
    result = json.loads(process.stdout)
    assert process.returncode == 0 and result["ok"], result
    return result


@pytest.mark.parametrize("text", [
    '=HYPERLINK("https://example.invalid","supplier")',
    "=1+1", "#N/A", "=cmd|' /C harmless'!A0",
])
def test_export_preserves_exact_source_strings_as_literals(tmp_path, text):
    source, target = tmp_path / "rows.json", tmp_path / "export.xlsx"
    source.write_text(json.dumps({"headers": ["=column", "number"], "rows": [[text, 12.5]]}))
    invoke("export", target, "--data-file", source, "--format", "xlsx", "--sheet", "Data")
    book = openpyxl.load_workbook(target, data_only=False)
    try:
        assert book["Data"]["A1"].value == "=column"
        assert book["Data"]["A1"].data_type == "s"
        assert book["Data"]["A2"].value == text
        assert book["Data"]["A2"].data_type == "s"
        assert book["Data"]["B2"].value == 12.5
        assert book["Data"]["B2"].data_type == "n"
    finally:
        book.close()


def test_join_does_not_promote_formula_like_supplier_values(tmp_path):
    left, right, target = tmp_path / "orders.csv", tmp_path / "suppliers.csv", tmp_path / "joined.xlsx"
    left.write_text("supplier_id,amount\n001,12.50\n")
    text = '=HYPERLINK("https://example.invalid","supplier")'
    with right.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["supplier_id", "supplier"])
        writer.writerow(["001", text])
    original = left.read_bytes(), right.read_bytes()
    invoke("join", left, "--right", right, "--output", target,
           "--left-key", "supplier_id", "--right-key", "supplier_id")
    book = openpyxl.load_workbook(target, data_only=False)
    try:
        cell = next(cell for row in book.active for cell in row if cell.value == text)
        assert cell.data_type == "s"
        assert (left.read_bytes(), right.read_bytes()) == original
    finally:
        book.close()


def test_export_keeps_existing_explicit_formulas_on_other_sheets(tmp_path):
    source, target = tmp_path / "rows.json", tmp_path / "export.xlsx"
    book = openpyxl.Workbook()
    book.active.title = "Existing"
    book.active["A1"] = "=SUM(1,2)"
    book.save(target)
    book.close()
    source.write_text(json.dumps({"headers": ["supplier"], "rows": [["=1+1"]]}))
    invoke("export", target, "--data-file", source, "--format", "xlsx", "--sheet", "New", "--overwrite")
    book = openpyxl.load_workbook(target, data_only=False)
    try:
        assert book["Existing"]["A1"].value == "=SUM(1,2)"
        assert book["Existing"]["A1"].data_type == "f"
        assert book["New"]["A2"].value == "=1+1"
        assert book["New"]["A2"].data_type == "s"
    finally:
        book.close()


@pytest.mark.parametrize("value", [
    9007199254740993, -9007199254740993, 1234567890123456789,
    10 ** 23, -(10 ** 23),
])
def test_export_preserves_large_integer_and_reports_only_conversion_metadata(tmp_path, value):
    source, target = tmp_path / "rows.json", tmp_path / "export.xlsx"
    source.write_text(json.dumps({"headers": ["id", "amount"], "rows": [[value, 12.5], [value, 1.25]]}))
    result = invoke("export", target, "--data-file", source, "--format", "xlsx", "--sheet", "Data")
    book = openpyxl.load_workbook(target, data_only=False)
    try:
        assert book["Data"]["A2"].value == str(value)
        assert book["Data"]["A2"].data_type == "s"
        assert book["Data"]["B2"].value == 12.5
    finally:
        book.close()
    receipt = result["meta"]["value_serialization"]
    assert receipt == {
        "policy": "lossless-literals-v1", "numeric_values_stored_as_text": 2,
        "columns": [{"column": 1, "section": "data", "source_type": "integer",
                     "reason": "excel_precision_limit", "count": 2}],
    }
    assert str(value) not in json.dumps(receipt)


def test_export_precision_policy_preserves_decimal_scale_and_ordinary_numbers(tmp_path):
    from harness.files.io import _write_table_new

    target = tmp_path / "decimals.xlsx"
    exact = Decimal("1234567890123456789.012300")
    receipt = _write_table_new(target, "xlsx", ["exact", "normal", "count", "flag"],
                               [[exact, Decimal("12.25"), 100, True]], "Data")
    book = openpyxl.load_workbook(target, data_only=False)
    try:
        assert book["Data"]["A2"].value == str(exact)
        assert book["Data"]["A2"].data_type == "s"
        assert book["Data"]["B2"].value == 12.25
        assert book["Data"]["B2"].data_type == "n"
        assert book["Data"]["C2"].value == 100
        assert book["Data"]["D2"].value is True
    finally:
        book.close()
    assert receipt["columns"] == [{"column": 1, "section": "data", "source_type": "decimal",
                                    "reason": "excel_precision_limit", "count": 1}]


@pytest.mark.parametrize("value", [Decimal("1E+23"), Decimal("-100000000000000000000000.00")])
def test_export_preserves_large_decimal_integer_parts_with_trailing_zeroes(tmp_path, value):
    from harness.files.io import _write_table_new

    target = tmp_path / "large-decimal.xlsx"
    receipt = _write_table_new(target, "xlsx", ["value"], [[value]], "Data")
    book = openpyxl.load_workbook(target, data_only=False)
    try:
        assert book["Data"]["A2"].value == str(value)
        assert book["Data"]["A2"].data_type == "s"
    finally:
        book.close()
    assert receipt["numeric_values_stored_as_text"] == 1


def test_non_finite_export_refuses_publication_without_corrupting_existing_file(tmp_path):
    from harness.files.errors import CliError
    from harness.files.io import _write_table_new

    target = tmp_path / "kept.xlsx"
    _write_table_new(target, "xlsx", ["value"], [[1]], "Data")
    before = target.read_bytes()
    with pytest.raises(CliError, match="nombre non fini"):
        _write_table_new(target, "xlsx", ["value"], [[float("inf")]], "Data")
    assert target.read_bytes() == before


def test_legacy_edit_keeps_existing_formulas_but_new_source_values_stay_literal(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "edited.xlsx"
    book = openpyxl.Workbook()
    book.active.append(["existing", "supplier", "id"])
    book.active.append(["=SUM(1,2)", "ordinary", 1])
    book.save(source)
    book.close()
    before = source.read_bytes()
    text = '=HYPERLINK("https://example.invalid","supplier")'
    result = invoke("write", source, "--output", target, "--ops", json.dumps([
        {"op": "set_cell", "row": 0, "column": "supplier", "value": text},
        {"op": "set_cell", "row": 0, "column": "id", "value": 9007199254740993},
    ]))
    book = openpyxl.load_workbook(target, data_only=False)
    try:
        assert book.active["A2"].value == "=SUM(1,2)"
        assert book.active["A2"].data_type == "f"
        assert book.active["B2"].value == text
        assert book.active["B2"].data_type == "s"
        assert book.active["C2"].value == "9007199254740993"
        assert book.active["C2"].data_type == "s"
    finally:
        book.close()
    assert result["meta"]["semantics"] == "legacy-v1"
    assert result["meta"]["value_serialization"]["numeric_values_stored_as_text"] == 1
    assert source.read_bytes() == before


def test_literal_append_keeps_types_and_exact_position_after_existing_and_empty_rows(tmp_path):
    from harness.files.io import _append_literal_row, _SourceFormula

    book = openpyxl.Workbook()
    sheet = book.active
    sheet['A7'] = 'Existing row'
    sheet['B7'] = '=SUM(1,2)'
    conversions = {}
    exact = Decimal('1234567890123456789.012300')
    _append_literal_row(sheet, [], conversions)
    _append_literal_row(sheet, ['=1+1', '#N/A', exact, Decimal('12.25'),
        date(2026, 1, 2), datetime(2026, 1, 3, 14, 5), True, 42,
        _SourceFormula('=SUM(1,2)')], conversions)
    assert sheet['A7'].value == 'Existing row' and sheet['B7'].data_type == 'f'
    assert sheet['A8'].value is None
    assert sheet['A9'].value == '=1+1' and sheet['A9'].data_type == 's'
    assert sheet['B9'].value == '#N/A' and sheet['B9'].data_type == 's'
    assert sheet['C9'].value == str(exact) and sheet['C9'].data_type == 's'
    assert sheet['D9'].value == Decimal('12.25') and sheet['D9'].data_type == 'n'
    assert sheet['E9'].value == date(2026, 1, 2) and sheet['E9'].data_type == 'd'
    assert sheet['F9'].value == datetime(2026, 1, 3, 14, 5) and sheet['F9'].data_type == 'd'
    assert sheet['G9'].value is True and sheet['G9'].data_type == 'b'
    assert sheet['H9'].value == 42 and sheet['H9'].data_type == 'n'
    assert sheet['I9'].value == '=SUM(1,2)' and sheet['I9'].data_type == 'f'
    assert conversions == {(3, 'data', 'decimal'): 1}
    target = tmp_path / 'appended.xlsx'
    book.save(target)
    book.close()
    reopened = openpyxl.load_workbook(target, data_only=False)
    try:
        sheet = reopened.active
        assert sheet.max_row == 9
        assert sheet['A9'].value == '=1+1' and sheet['A9'].data_type == 's'
        assert sheet['C9'].value == str(exact) and sheet['C9'].data_type == 's'
        assert sheet['D9'].value == 12.25
        assert sheet['E9'].value == datetime(2026, 1, 2)
        assert sheet['F9'].value == datetime(2026, 1, 3, 14, 5)
        assert sheet['G9'].value is True and sheet['I9'].data_type == 'f'
    finally:
        reopened.close()


def test_bulk_literal_append_does_not_rescan_accumulated_cells():
    from harness.files.io import _append_literal_row

    class CellsWithoutIteration(dict):
        def __iter__(self):
            pytest.fail('Appending a row must not scan all preceding cells')

    book = openpyxl.Workbook()
    try:
        sheet = book.active
        sheet['A100'] = 'Existing row'
        sheet._cells = CellsWithoutIteration(sheet._cells)
        for index in range(2000):
            _append_literal_row(sheet, [index, '=literal', Decimal('12.25')], {})
        assert sheet.cell(2100, 1).value == 1999
        assert sheet.cell(2100, 2).value == '=literal'
        assert sheet.cell(2100, 2).data_type == 's'
        assert len(sheet._cells) == 6001
    finally:
        book.close()


def test_large_synthetic_export_runs_in_real_cli_under_512_mib(tmp_path, record_property):
    """Exercise the live-sized export, not a mocked writer or timing threshold."""
    import hashlib
    from time import perf_counter

    resource = pytest.importorskip('resource')
    ceiling = 512 * 1024 * 1024
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY and hard < ceiling:
        pytest.skip('The parent process cannot grant the 512 MiB qualification ceiling')

    def bounded_process():
        resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))

    row_count = 19531
    headers = ['id', 'supplier', 'literal', 'amount', 'large_identifier',
               *[f'field_{column}' for column in range(17)]]
    def row(index):
        return [index, f'Supplier {index % 97}', '=1+1', index + 0.25,
                9007199254740993 + index, *[f'value-{index}-{column}' for column in range(17)]]

    source, target = tmp_path / 'synthetic.json', tmp_path / 'synthetic.xlsx'
    source.write_text(json.dumps({'headers': headers, 'rows': [row(index) for index in range(row_count)]}))
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    start = perf_counter()
    process = subprocess.run([sys.executable, '-I', '-m', 'harness.files.cli', 'export', str(target),
        '--data-file', str(source), '--format', 'xlsx', '--sheet', 'Data'],
        cwd=tmp_path, env={'HARNESS_REPO_ROOT': str(tmp_path)}, preexec_fn=bounded_process,
        capture_output=True, text=True, timeout=90)
    duration = perf_counter() - start
    record_property('export_seconds', round(duration, 4))
    print(f'Synthetic CLI export: {row_count} rows x 22 columns, '
          f'512 MiB address-space cap, {duration:.3f} seconds')
    result = json.loads(process.stdout)
    assert process.returncode == 0 and result['ok'], result
    assert result['command'] == 'export'
    assert result['meta']['rows_total'] == row_count
    assert result['meta']['columns_total'] == 22
    assert result['meta']['value_serialization']['numeric_values_stored_as_text'] == row_count
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    book = openpyxl.load_workbook(target, read_only=True, data_only=False)
    try:
        sheet = book['Data']
        assert (sheet.max_row, sheet.max_column) == (row_count + 1, 22)
        assert [cell.value for cell in next(sheet.iter_rows(max_row=1))] == headers
        total = 0
        for index, cells in enumerate(sheet.iter_rows(min_row=2)):
            expected = row(index)
            expected[4] = str(expected[4])
            assert [cell.value for cell in cells] == expected
            assert cells[2].data_type == 's' and cells[4].data_type == 's'
            assert cells[3].data_type == 'n'
            total += 1
        assert total == row_count
    finally:
        book.close()
