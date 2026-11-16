"""Independent workbook recipes for scope, precision, formula and style regressions."""

from datetime import datetime
import hashlib

import openpyxl
import pytest

from harness.spreadsheets import SpreadsheetError, execute_plan
from harness.spreadsheets.workbook import WorkbookError, _selection


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, rows, customize=None):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Data"
    for row in rows:
        sheet.append(row)
    if customize:
        customize(book, sheet)
    book.save(path)
    book.close()


def test_column_expansion_cannot_overwrite_unselected_values_or_formats(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "out.xlsx"

    def decorate(_book, sheet):
        sheet["C2"] = "Métier hors périmètre"
        sheet["C2"].font = openpyxl.styles.Font(bold=True)

    save(source, [["id", "v"], ["001", 1], ["002", 2]], decorate)
    original = digest(source)
    target.write_bytes(b"previous destination must survive")
    with pytest.raises(SpreadsheetError) as caught:
        execute_plan(
            source,
            target,
            [{"op": "derive_column", "source_range": "A1:B3", "name": "constant", "expression": 3}],
        )
    assert caught.value.code == "table_expansion_conflict"
    assert digest(source) == original
    assert target.read_bytes() == b"previous destination must survive"


def test_row_expansion_cannot_overwrite_a_cell_below_the_selected_table(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "out.xlsx"
    save(source, [["id", "v"], ["001", 1], ["total utilisateur", 999]])
    original = digest(source)
    with pytest.raises(SpreadsheetError) as caught:
        execute_plan(
            source,
            target,
            [
                {
                    "op": "append_rows",
                    "source_range": "A1:B2",
                    "tables": [{"source": "added", "headers": ["id", "v"], "rows": [["002", 2]]}],
                }
            ],
        )
    assert caught.value.code == "table_expansion_conflict"
    assert digest(source) == original and not target.exists()


def test_huge_explicit_selection_is_refused_before_any_cell_materialization(monkeypatch):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["id", "amount"])
    sheet.append(["001", 1])

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Range bounds must be checked before reading or creating cells")

    monkeypatch.setattr(type(sheet), "cell", forbidden)
    monkeypatch.setattr(type(sheet), "iter_rows", forbidden)
    try:
        with pytest.raises(WorkbookError) as caught:
            _selection(sheet, {"source_range": "A1:XFD1048576"})
        assert caught.value.code in {
            "workbook_dimension_limit",
            "workbook_cell_limit",
            "invalid_table_selection",
        }
    finally:
        book.close()


def test_formula_references_follow_reordered_columns_and_other_sheets(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "out.xlsx"

    def decorate(book, sheet):
        sheet["B2"].number_format = '#,##0.00 "€"'
        sheet["A2"].comment = openpyxl.comments.Comment("Identifiant conservé comme texte", "Métier")
        notes = book.create_sheet("Notes")
        notes.append(["Texte utilisateur"])
        notes["A2"] = "='Data'!B2+1"

    save(source, [["id", "value", "double"], ["001", 12.5, "=B2*2"]], decorate)
    original = digest(source)
    execute_plan(source, target, [{"op": "reorder_columns", "columns": ["value", "id", "double"]}])
    book = openpyxl.load_workbook(target, data_only=False)
    try:
        sheet = book["Data"]
        assert list(sheet.values) == [("value", "id", "double"), (12.5, "001", "=A2*2")]
        assert sheet["A2"].number_format == '#,##0.00 "€"'
        assert sheet["B2"].data_type == "s" and sheet["B2"].comment.text == "Identifiant conservé comme texte"
        assert book["Notes"]["A1"].value == "Texte utilisateur"
        assert book["Notes"]["A2"].value == "='Data'!A2+1"
    finally:
        book.close()
    assert digest(source) == original


def test_reordered_dimensions_are_copied_from_originals_without_cascading_overwrites(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "out.xlsx"

    def decorate(_book, sheet):
        sheet.row_dimensions[2].height = 20
        sheet.row_dimensions[3].height = 40
        sheet.column_dimensions["A"].width = 11
        sheet.column_dimensions["B"].width = 22

    save(source, [["id", "v"], ["001", 1], ["002", 2]], decorate)
    execute_plan(
        source,
        target,
        [
            {"op": "sort_rows", "by": [{"column": "id", "order": "desc"}], "nulls": "last"},
            {"op": "reorder_columns", "columns": ["v", "id"]},
        ],
    )
    book = openpyxl.load_workbook(target)
    try:
        sheet = book["Data"]
        assert list(sheet.values) == [("v", "id"), (2, "002"), (1, "001")]
        assert [sheet.row_dimensions[r].height for r in (2, 3)] == [40, 20]
        assert [sheet.column_dimensions[c].width for c in ("A", "B")] == [22, 11]
    finally:
        book.close()


def test_explicit_range_keeps_foreign_cells_dates_and_unrelated_sheet_content(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "out.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet["A1"] = "Rapport utilisateur"
    for coordinate, value in {
        "B3": "id",
        "C3": "amount",
        "B4": "001",
        "C4": 12.5,
        "B5": "01",
        "C5": 3,
    }.items():
        sheet[coordinate] = value
    sheet["F4"] = datetime(2026, 2, 15)
    sheet["F4"].number_format = "dd/mm/yyyy"
    notes = book.create_sheet("Notes")
    notes.append(["À conserver", "Hors de la table"])
    book.save(source)
    book.close()
    execute_plan(
        source, target, [{"op": "reorder_columns", "source_range": "B3:C5", "columns": ["amount", "id"]}]
    )
    book = openpyxl.load_workbook(target)
    try:
        sheet = book["Data"]
        assert sheet["A1"].value == "Rapport utilisateur"
        assert [sheet["B4"].value, sheet["C4"].value, sheet["C5"].value] == [12.5, "001", "01"]
        assert sheet["C4"].data_type == "s" and sheet["C5"].data_type == "s"
        assert sheet["F4"].value == datetime(2026, 2, 15)
        assert sheet["F4"].number_format == "dd/mm/yyyy"
        assert list(book["Notes"].values) == [("À conserver", "Hors de la table")]
    finally:
        book.close()


def test_setting_literal_text_in_a_previous_formula_cell_never_promotes_it_to_a_formula(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "out.xlsx"
    save(source, [["value"], ["=1+1"]])
    literal = '=WEBSERVICE("https://example.invalid/no-request-is-made")'
    execute_plan(
        source,
        target,
        [
            {"op": "set_cell", "row": 0, "column": "value", "value": literal},
            {"op": "freeze_panes", "cell": "A2"},
        ],
    )
    book = openpyxl.load_workbook(target, data_only=False)
    try:
        assert book["Data"]["A2"].value == literal
        assert book["Data"]["A2"].data_type == "s"
    finally:
        book.close()


def test_derived_column_is_not_a_false_column_move_or_formula_dependency(tmp_path):
    source, target = tmp_path / "source.csv", tmp_path / "out.xlsx"
    source.write_text("id,amount\n001,1.20\n002,2.30\n", encoding="utf-8")
    execute_plan(
        source,
        target,
        [
            {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
            {
                "op": "derive_column",
                "name": "double",
                "expression": {"op": "multiply", "args": [{"column": "amount"}, 2]},
            },
        ],
    )
    book = openpyxl.load_workbook(target)
    try:
        assert list(book.active.values) == [("id", "amount", "double"), ("001", 1.2, 2.4), ("002", 2.3, 4.6)]
    finally:
        book.close()


def test_high_precision_excel_values_are_refused_atomically_or_explicitly_kept_as_text(tmp_path):
    source, target = tmp_path / "source.csv", tmp_path / "out.xlsx"
    amount = "123456789012345678901234567890.01"
    source.write_text("id,amount\n001," + amount + "\n", encoding="utf-8")
    original = digest(source)
    target.write_bytes(b"previous export")
    cast = {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]}
    with pytest.raises(SpreadsheetError) as caught:
        execute_plan(source, target, [cast])
    assert caught.value.code in {"excel_precision_limit", "workbook_serialization_mismatch"}
    assert target.read_bytes() == b"previous export" and digest(source) == original
    execute_plan(
        source, target, [cast, {"op": "cast_columns", "casts": [{"column": "amount", "type": "str"}]}]
    )
    book = openpyxl.load_workbook(target)
    try:
        assert book.active["A2"].value == "001" and book.active["A2"].data_type == "s"
        assert book.active["B2"].value == amount and book.active["B2"].data_type == "s"
    finally:
        book.close()


def test_formula_without_calculated_cache_never_becomes_a_measured_numeric_value(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "out.xlsx"
    save(source, [["amount"], ["=1+1"]])
    original = digest(source)
    with pytest.raises(SpreadsheetError) as caught:
        execute_plan(
            source,
            target,
            [
                {
                    "op": "derive_column",
                    "name": "double",
                    "expression": {"op": "multiply", "args": [{"column": "amount"}, 2]},
                }
            ],
        )
    assert caught.value.code == "uncalculated_formula"
    assert not target.exists() and digest(source) == original
