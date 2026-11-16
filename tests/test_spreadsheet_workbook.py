"""Real serialized XLSX checks for declarative, non-destructive workbook plans."""

from copy import copy
from decimal import Decimal
import hashlib
from pathlib import Path
import zipfile

import pytest
import openpyxl
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo

from harness.spreadsheets import SpreadsheetError, execute_plan
from harness.spreadsheets.workbook import WorkbookError, inspect_workbook, transform_workbook


def workbook(tmp_path, rows, name="Données"):
    path = tmp_path / "source.xlsx"
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = name
    for row in rows:
        ws.append(row)
    book.save(path)
    book.close()
    return path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_typed_date_cast_preserves_calendar_values_with_existing_styles_and_partition(tmp_path):
    from datetime import datetime

    source = workbook(tmp_path, [["unit", "event_date", "amount"],
                                ["north", "2026-05-30", "0.10"],
                                ["south", "2026-05-09", "0.20"]])
    book = openpyxl.load_workbook(source)
    for row in book.active.iter_rows(min_row=2):
        row[1].font = Font(bold=True)
        row[1].number_format = "@"
    book.save(source)
    book.close()
    target = tmp_path / "partitioned.xlsx"
    result = execute_plan(source, target, [
        {"op": "cast_columns", "casts": [{"column": "event_date", "type": "date"},
                                             {"column": "amount", "type": "decimal"}]},
        {"op": "apply_style", "theme": "bleu"},
        {"op": "partition_sheets", "by": ["unit"], "summary_name": "Summary", "totals": ["amount"],
         "keep_source": False}], semantics="typed-v1")
    assert result["serialized_verification"] == "passed"
    check = openpyxl.load_workbook(target)
    try:
        sheets = [sheet for sheet in check if sheet.title != "Summary"]
        assert [sheet["B2"].value for sheet in sheets] == [datetime(2026, 5, 30), datetime(2026, 5, 9)]
        assert all(sheet["B2"].font.bold and sheet["B2"].is_date for sheet in sheets)
        assert [Decimal(str(sheet["C2"].value)) for sheet in sheets] == [Decimal("0.1"), Decimal("0.2")]
    finally:
        check.close()


def test_legacy_float_aggregation_cannot_publish_binary_rounding_as_exact_excel(tmp_path):
    source = workbook(tmp_path, [["unit", "amount"], ["north", 0.1], ["north", 0.2]])
    target = tmp_path / "aggregate.xlsx"
    target.write_bytes(b"previous publication")
    with pytest.raises(SpreadsheetError) as error:
        execute_plan(source, target, [{"op": "aggregate_rows", "group_by": ["unit"],
            "aggregations": [{"column": "amount", "function": "sum", "as": "amount"}]}],
            semantics="legacy-v1")
    assert error.value.code == "excel_precision_limit"
    assert "typed-v1" in str(error.value)
    assert target.read_bytes() == b"previous publication"
    result = execute_plan(source, target, [
        {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
        {"op": "aggregate_rows", "group_by": ["unit"],
        "aggregations": [{"column": "amount", "function": "sum", "as": "amount"}]}],
        semantics="typed-v1")
    assert result["serialized_verification"] == "passed"
    check = openpyxl.load_workbook(target)
    try:
        assert Decimal(str(check.active["B2"].value)) == Decimal("0.3")
    finally:
        check.close()


def test_partition_preserves_existing_sixteen_digit_float_that_round_trips(tmp_path):
    value = 0.1000000000000001
    source = workbook(tmp_path, [["unit", "ratio"], ["north", value]])
    target = tmp_path / "float-preserved.xlsx"
    result = execute_plan(source, target, [{"op": "partition_sheets", "by": ["unit"],
        "keep_source": False}], semantics="typed-v1")
    assert result["serialized_verification"] == "passed"
    check = openpyxl.load_workbook(target)
    try:
        assert check.active["B2"].value == value
    finally:
        check.close()


def test_partition_all_buyers_rows_totals_names_and_source_immutable(tmp_path):
    source = workbook(
        tmp_path,
        [
            ["buyer_id", "buyer", "net"],
            ["1", "Ach/Paris", Decimal("12.50")],
            ["2", "Ach:Paris", Decimal("23.25")],
            ["1", "Ach/Paris", Decimal("7.75")],
            [None, "Sans acheteur", Decimal("4.25")],
            ["3", "SYNTHÈSE", Decimal("1.25")],
        ],
    )
    book = openpyxl.load_workbook(source)
    ws = book.active
    ws["C2"].number_format = "#,##0.00"
    ws["B2"].font = Font(bold=True)
    ws["B2"].hyperlink = "https://example.test/buyer/1"
    ws["B2"].comment = Comment("Conserver le fournisseur", "Analyste")
    ws.column_dimensions["B"].width = 34
    ws.row_dimensions[2].height = 28
    other = book.create_sheet("Notice")
    other["A1"] = "À conserver"
    other["A1"].fill = PatternFill("solid", fgColor="123456")
    book.save(source)
    book.close()
    before = digest(source)
    target = tmp_path / "result.xlsx"
    result = execute_plan(
        source,
        target,
        [
            {
                "op": "partition_sheets",
                "by": ["buyer_id"],
                "name_column": "buyer",
                "keep_source": False,
                "summary_name": "Synthèse",
                "totals": ["net"],
            }
        ],
    )
    assert digest(source) == before
    assert result["serialized_verification"] == "passed"
    check = result["operations"][0]
    assert check["source_rows"] == check["partition_rows"] == 5
    assert check["numeric_checks"]["net"] == {"source": "49.00", "partitions": "49.00", "equal": True}
    names = [entry["sheet"] for entry in check["mapping"]]
    assert len({name.casefold() for name in [*names, "Synthèse"]}) == 5
    assert not any(any(char in name for char in "/:*?[]\\") or len(name) > 31 for name in names)
    output = openpyxl.load_workbook(target)
    assert output["Notice"]["A1"].value == "À conserver"
    assert output["Notice"]["A1"].fill.fgColor.rgb == "00123456"
    found = []
    for name in names:
        found.extend(list(output[name].values)[1:])
    assert len(found) == 5
    assert sum(Decimal(str(row[2])) for row in found) == Decimal("49")
    selected = next(entry["sheet"] for entry in check["mapping"] if entry["key"] == ["1"])
    assert output[selected]["B2"].font.bold
    assert output[selected]["B2"].hyperlink.target == "https://example.test/buyer/1"
    assert output[selected]["B2"].comment.text == "Conserver le fournisseur"
    assert output[selected].column_dimensions["B"].width == 34
    assert output[selected].row_dimensions[2].height == 28
    assert output[selected]["C2"].number_format == "#,##0.00"
    output.close()


def test_csv_literal_formula_injection_and_explicit_native_formula(tmp_path):
    source = tmp_path / "input.csv"
    source.write_text('buyer;amount;note\n01;12.50;=HYPERLINK("bad")\n', encoding="utf-8")
    target = tmp_path / "out.xlsx"
    result = execute_plan(
        source,
        target,
        [
            {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
            {"op": "write_formula", "cell": "D2", "formula": "=SUM(B2:B2)"},
        ],
        delimiter=",",
    )
    book = openpyxl.load_workbook(target)
    assert book.active["A2"].value == "01"
    assert book.active["C2"].value == '=HYPERLINK("bad")' and book.active["C2"].data_type == "s"
    assert book.active["D2"].value == "=SUM(B2:B2)" and book.active["D2"].data_type == "f"
    assert result["formula_results"] == "not_calculated"
    book.close()
    cached = openpyxl.load_workbook(target, data_only=True)
    assert cached.active["D2"].value is None
    cached.close()


def test_derived_column_is_dependency_not_relocated_source_column(tmp_path):
    source = tmp_path / "input.csv"
    source.write_text("v\n1\n")
    target = tmp_path / "out.xlsx"
    execute_plan(
        source,
        target,
        [
            {"op": "cast_columns", "casts": [{"column": "v", "type": "int"}]},
            {
                "op": "derive_column",
                "name": "twice",
                "expression": {"op": "multiply", "args": [{"column": "v"}, 2]},
            },
        ],
    )
    book = openpyxl.load_workbook(target)
    assert list(book.active.values) == [("v", "twice"), (1, 2)]
    book.close()


@pytest.mark.parametrize(
    "formula",
    [
        '=WEBSERVICE("x")',
        '=HYPERLINK("https://example.test")',
        "=cmd|' /C calc'!A0",
        "='[other.xlsx]Data'!A1",
    ],
)
def test_unsafe_new_formula_refused_atomically(tmp_path, formula):
    source = workbook(tmp_path, [["id"], [1]])
    target = tmp_path / "out.xlsx"
    target.write_bytes(b"previous result")
    with pytest.raises(Exception) as raised:
        execute_plan(source, target, [{"op": "write_formula", "cell": "B2", "formula": formula}])
    assert raised.value.code == "unsafe_formula"
    assert target.read_bytes() == b"previous result"


def test_copy_rich_sheet_preserves_objects_and_retargets_references(tmp_path):
    source = workbook(
        tmp_path, [["id", "value", "formula"], ["a", 4, "=SUM(B2:B3)"], ["b", 8, "=Source!B2"]], name="Source"
    )
    book = openpyxl.load_workbook(source)
    ws = book.active
    ws["A2"].font = Font(name="DejaVu Sans", bold=True, color="123456")
    ws["A2"].comment = Comment("Important", "Auteur")
    ws["A2"].hyperlink = "https://example.test/a"
    ws["B2"].number_format = "#,##0.00"
    ws["F1"] = "Titre"
    ws.merge_cells("F1:G1")
    ws.freeze_panes = "B2"
    ws.oddHeader.center.text = "Rapport"
    ws.column_dimensions["B"].width = 27
    validation = DataValidation(type="list", formula1="Source!$A$2:$A$3")
    validation.add("B2:B3")
    ws.add_data_validation(validation)
    ws.conditional_formatting.add(
        "B2:B3", FormulaRule(formula=["Source!B2>0"], fill=PatternFill("solid", fgColor="FFFF00"))
    )
    table = Table(displayName="Facts", ref="A1:C3")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2")
    ws.add_table(table)
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=3), titles_from_data=True)
    ws.add_chart(chart, "I2")
    book.save(source)
    book.close()
    before = digest(source)
    target = tmp_path / "out.xlsx"
    execute_plan(source, target, [{"op": "copy_sheet", "name": "Copie"}])
    output = openpyxl.load_workbook(target)
    clone = output["Copie"]
    original = output["Source"]
    assert clone["C3"].value == "='Copie'!B2"
    assert clone["A2"].font == copy(original["A2"].font)
    assert clone["A2"].comment.text == "Important"
    assert clone["A2"].hyperlink.target == "https://example.test/a"
    assert clone["B2"].number_format == "#,##0.00" and clone.column_dimensions["B"].width == 27
    assert str(next(iter(clone.merged_cells.ranges))) == "F1:G1" and clone.freeze_panes == "B2"
    assert clone.oddHeader.center.text == "Rapport"
    assert len(clone._charts) == len(original._charts) == 1
    assert clone._charts[0].ser[0].val.numRef.f == "'Copie'!$B$2:$B$3"
    assert list(clone.tables) == ["Facts_2"]
    assert clone.data_validations.dataValidation[0].formula1 == "'Copie'!$A$2:$A$3"
    assert next(iter(clone.conditional_formatting._cf_rules.values()))[0].formula == ["'Copie'!B2>0"]
    assert digest(source) == before
    output.close()


def test_rename_sheet_updates_dependents_and_delete_refuses(tmp_path):
    source = workbook(tmp_path, [["id", "n"], ["A", 3]], name="Achats")
    book = openpyxl.load_workbook(source)
    book.create_sheet("Synthèse")["A1"] = "=Achats!B2"
    book.save(source)
    book.close()
    target = tmp_path / "out.xlsx"
    execute_plan(source, target, [{"op": "rename_sheet", "name": "Achats France"}])
    output = openpyxl.load_workbook(target)
    assert output["Synthèse"]["A1"].value == "='Achats France'!B2"
    output.close()
    with pytest.raises(Exception) as raised:
        execute_plan(source, tmp_path / "no.xlsx", [{"op": "delete_sheet", "sheet": "Achats"}])
    assert raised.value.code == "sheet_dependency_conflict"


def test_tabular_metadata_and_formula_reorder_are_preserved(tmp_path):
    source = workbook(tmp_path, [["id", "net", "double"], ["a", 5, "=B2*2"], ["b", 7, "=B3*2"]])
    book = openpyxl.load_workbook(source)
    ws = book.active
    ws["B2"].number_format = "0.00"
    ws["B2"].comment = Comment("net", "A")
    ws.column_dimensions["B"].width = 22
    book.create_sheet("Synthèse")["A1"] = "='Données'!B2"
    book.save(source)
    book.close()
    target = tmp_path / "out.xlsx"
    execute_plan(source, target, [{"op": "reorder_columns", "columns": ["double", "id", "net"]}])
    output = openpyxl.load_workbook(target)
    ws = output["Données"]
    assert list(ws.values) == [("double", "id", "net"), ("=C2*2", "a", 5), ("=C3*2", "b", 7)]
    assert ws["C2"].number_format == "0.00" and ws["C2"].comment.text == "net"
    assert output["Synthèse"]["A1"].value == "='Données'!C2"
    assert ws.column_dimensions["C"].width == 22
    output.close()


def test_table_selection_with_offset_and_totals_preserves_other_cells(tmp_path):
    source = workbook(tmp_path, [["Titre métier"]])
    book = openpyxl.load_workbook(source)
    ws = book.active
    for row, values in enumerate(
        [["buyer", "net"], ["B", 5], ["A", 7], ["Total", "=SUBTOTAL(109,D5:D6)"]], 4
    ):
        for column, value in enumerate(values, 3):
            ws.cell(row, column, value)
    table = Table(displayName="Achats", ref="C4:D7", totalsRowCount=1)
    ws.add_table(table)
    ws["G8"] = "À garder"
    book.save(source)
    book.close()
    target = tmp_path / "out.xlsx"
    execute_plan(
        source, target, [{"op": "reorder_columns", "columns": ["net", "buyer"], "table_name": "Achats"}]
    )
    output = openpyxl.load_workbook(target)
    ws = output.active
    assert ws["A1"].value == "Titre métier" and ws["G8"].value == "À garder"
    assert ws["C4"].value == "net" and ws["D4"].value == "buyer"
    assert ws["C7"].value == "=SUBTOTAL(109,C5:C6)" and ws["D7"].value == "Total"
    assert ws.tables["Achats"].ref == "C4:D7" and [
        column.name for column in ws.tables["Achats"].tableColumns
    ] == ["net", "buyer"]
    assert ws.tables["Achats"].totalsRowCount == 1
    output.close()


def test_source_range_expansion_cannot_overwrite_outside_data(tmp_path):
    source = workbook(tmp_path, [["id", "net", "Ne pas effacer"], ["A", 2, "texte"]])
    with pytest.raises(Exception) as raised:
        execute_plan(
            source,
            tmp_path / "out.xlsx",
            [{"op": "derive_column", "source_range": "A1:B2", "name": "more", "expression": 1}],
        )
    assert raised.value.code == "table_expansion_conflict"
    assert not (tmp_path / "out.xlsx").exists()


def test_consolidation_union_retains_values_styles_and_provenance(tmp_path):
    source = workbook(tmp_path, [["buyer", "net"], ["Alice", Decimal("12.5")]], name="Janvier")
    book = openpyxl.load_workbook(source)
    book.active["B2"].number_format = "0.00"
    other = book.create_sheet("Février")
    other.append(["buyer", "tax"])
    other.append(["Bob", 2])
    book.save(source)
    book.close()
    target = tmp_path / "out.xlsx"
    result = execute_plan(
        source,
        target,
        [
            {
                "op": "consolidate_sheets",
                "sheets": ["Janvier", "Février"],
                "destination": "Total",
                "schema_mode": "union",
                "source_column": "mois",
            }
        ],
    )
    output = openpyxl.load_workbook(target)
    assert list(output["Total"].values) == [
        ("buyer", "net", "mois", "tax"),
        ("Alice", 12.5, "Janvier", None),
        ("Bob", None, "Février", 2),
    ]
    assert output["Total"]["B2"].number_format == "0.00"
    assert result["operations"][0]["rows_preserved"] and result["operations"][0]["rows"] == 2
    assert output.sheetnames == ["Janvier", "Février", "Total"]
    output.close()


def test_failed_consolidation_or_late_operation_never_replaces_target(tmp_path):
    source = workbook(tmp_path, [["id", "amount"], ["a", 3]])
    book = openpyxl.load_workbook(source)
    book.create_sheet("Autre").append(["id", "tax"])
    book.save(source)
    book.close()
    target = tmp_path / "out.xlsx"
    target.write_bytes(b"keep old version")
    with pytest.raises(Exception):
        execute_plan(
            source,
            target,
            [
                {
                    "op": "consolidate_sheets",
                    "sheets": ["Données", "Autre"],
                    "destination": "Total",
                    "schema_mode": "strict",
                }
            ],
        )
    assert target.read_bytes() == b"keep old version"
    with pytest.raises(Exception):
        execute_plan(
            source, target, [{"op": "copy_sheet", "name": "New"}, {"op": "merge_cells", "range": "A1:B2"}]
        )
    assert target.read_bytes() == b"keep old version"


def test_actual_serialized_corruption_is_caught_before_publication(tmp_path, monkeypatch):
    source = workbook(tmp_path, [["id", "amount"], ["a", 3]])
    target = tmp_path / "out.xlsx"
    target.write_bytes(b"old")
    real_save = openpyxl.Workbook.save

    def corrupt(book, path):
        real_save(book, path)
        with zipfile.ZipFile(path) as sourcezip:
            entries = {name: sourcezip.read(name) for name in sourcezip.namelist()}
        entries["xl/worksheets/sheet1.xml"] = entries["xl/worksheets/sheet1.xml"].replace(
            b"<v>3</v>", b"<v>9</v>"
        )
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as output:
            for name, content in entries.items():
                output.writestr(name, content)

    monkeypatch.setattr(openpyxl.Workbook, "save", corrupt)
    with pytest.raises(WorkbookError) as raised:
        transform_workbook(source, target, [])
    assert raised.value.code == "workbook_serialization_mismatch" and target.read_bytes() == b"old"


def test_inspection_reports_real_tables_ranges_without_disclosing_rows(tmp_path):
    source = workbook(tmp_path, [["private buyer", "amount"], ["SECRET", 3]])
    book = openpyxl.load_workbook(source)
    book.active.add_table(Table(displayName="Facts", ref="A1:B2"))
    book.save(source)
    book.close()
    result = inspect_workbook(source)
    assert result["sheets"][0]["tables"][0]["ref"] == "A1:B2"
    assert result["sheets"][0]["tables"][0]["headerRowCount"] == 1
    assert "SECRET" not in str(result)


def test_existing_native_function_can_be_preserved_without_evaluation(tmp_path):
    source = workbook(tmp_path, [["id", "future"], ["a", "=VSTACK(A2:A2)"]])
    target = tmp_path / "out.xlsx"
    result = execute_plan(source, target, [{"op": "format_cells", "range": "A1:B1", "font": {"bold": True}}])
    output = openpyxl.load_workbook(target)
    assert output.active["B2"].value == "=VSTACK(A2:A2)"
    output.close()
    assert result["formula_results"] == "not_calculated"


def test_literal_empty_text_survives_serialization_separately_from_null(tmp_path):
    source = tmp_path / "in.csv"
    source.write_text("id,note\n1,\n2,something\n")
    target = tmp_path / "out.xlsx"
    result = execute_plan(source, target, [{"op": "select_columns", "columns": ["id", "note"]}])
    book = openpyxl.load_workbook(target)
    assert book.active["B2"].value == "" and book.active["B2"].data_type == "s"
    assert result["serialized_verification"] == "passed"
    book.close()


def test_single_sheet_consolidation_and_typed_totals(tmp_path):
    source = workbook(tmp_path, [["buyer", "net"], ["Alice", Decimal("12.5")]], name="Source")
    target = tmp_path / "out.xlsx"
    result = execute_plan(
        source, target, [{"op": "consolidate_sheets", "sheets": ["Source"], "destination": "Total"}]
    )
    assert result["operations"][0]["numeric_checks"]["net"] == {
        "source": "12.5",
        "combined": "12.5",
        "equal": True,
    }
    book = openpyxl.load_workbook(target)
    assert list(book["Total"].values) == [("buyer", "net"), ("Alice", 12.5)]
    book.close()


def test_unknown_ooxml_part_and_vba_are_rejected_before_load(tmp_path):
    source = workbook(tmp_path, [["id"], [1]])
    for extra, code in [
        ("customXml/item1.xml", "unsupported_workbook_part"),
        ("xl/vbaProject.bin", "workbook_active_content"),
    ]:
        modified = tmp_path / (extra.split("/")[-1] + ".xlsx")
        with zipfile.ZipFile(source) as original, zipfile.ZipFile(modified, "w") as output:
            for entry in original.infolist():
                output.writestr(entry, original.read(entry.filename))
            output.writestr(extra, b"unknown content")
        with pytest.raises(WorkbookError) as raised:
            transform_workbook(modified, tmp_path / "no.xlsx", [])
        assert raised.value.code == code


def test_sparse_oversize_selection_refused_before_iterating(tmp_path, monkeypatch):
    source = workbook(tmp_path, [["id"], [1]])
    from openpyxl.worksheet.worksheet import Worksheet

    def forbidden(*args, **kwargs):
        raise AssertionError("No rectangular iteration allowed before bounds check")

    monkeypatch.setattr(Worksheet, "iter_rows", forbidden)
    with pytest.raises(WorkbookError) as raised:
        transform_workbook(
            source,
            tmp_path / "out.xlsx",
            [{"op": "partition_sheets", "source_range": "A1:XFD1048576", "by": ["id"]}],
        )
    assert raised.value.code == "workbook_dimension_limit"


def test_replacing_existing_formula_by_literal_never_promotes_it(tmp_path):
    source = workbook(tmp_path, [["id", "note"], ["1", "=SUM(1,2)"]])
    target = tmp_path / "out.xlsx"
    execute_plan(
        source,
        target,
        [
            {"op": "set_cell", "row": 0, "column": "note", "value": '=WEBSERVICE("bad")'},
            {"op": "select_columns", "columns": ["id", "note"]},
        ],
    )
    book = openpyxl.load_workbook(target)
    assert book.active["B2"].value == '=WEBSERVICE("bad")'
    assert book.active["B2"].data_type == "s"
    book.close()


def test_precision_and_timezone_refusals_are_explicit_and_atomic(tmp_path):
    source = tmp_path / "in.csv"
    target = tmp_path / "out.xlsx"
    target.write_bytes(b"previous")
    source.write_text("amount\n123456789012345678901234567890.01\n")
    with pytest.raises(Exception) as raised:
        execute_plan(
            source, target, [{"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]}]
        )
    assert raised.value.code == "excel_precision_limit" and target.read_bytes() == b"previous"
    source.write_text("time\n2026-11-11T10:30:00+02:00\n")
    with pytest.raises(Exception) as raised:
        execute_plan(
            source, target, [{"op": "cast_columns", "casts": [{"column": "time", "type": "datetime"}]}]
        )
    assert raised.value.code == "timezone_not_supported" and target.read_bytes() == b"previous"


def test_csv_output_delimiter_is_independent_of_source_and_checked_values(tmp_path):
    source = tmp_path / "in.csv"
    source.write_text("id;amount\n01;12.50\n")
    target = tmp_path / "out.csv"
    execute_plan(
        source,
        target,
        [{"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]}],
        delimiter=",",
        encoding="utf-8",
    )
    assert target.read_text() == "id,amount\n01,12.50\n"


def test_null_group_total_remains_unknown_in_summary(tmp_path):
    source = workbook(tmp_path, [["buyer", "net"], ["A", None], ["B", Decimal("3.5")]])
    target = tmp_path / "out.xlsx"
    result = execute_plan(
        source,
        target,
        [{"op": "partition_sheets", "by": ["buyer"], "summary_name": "Synthèse", "totals": ["net"]}],
    )
    missing = next(item for item in result["operations"][0]["mapping"] if item["key"] == ["A"])
    assert missing["totals"]["net"] is None and missing["numeric_counts"]["net"] == {"non_null": 0, "null": 1}
    book = openpyxl.load_workbook(target)
    rows = list(book["Synthèse"].values)
    assert next(row for row in rows[1:] if row[0] == "A")[-1] is None
    book.close()


def test_explicit_sheet_lifecycle_formatting_and_native_tables(tmp_path):
    source = workbook(tmp_path, [["id", "amount"], ["A", 2]])
    target = tmp_path / "out.xlsx"
    execute_plan(
        source,
        target,
        [
            {"op": "create_sheet", "name": "Aide"},
            {"op": "write_formula", "cell": "A1", "formula": "=SUM(1,2)"},
            {"op": "rename_sheet", "name": "Notice"},
            {"op": "reorder_sheet", "index": 0},
            {
                "op": "format_cells",
                "sheet": "Données",
                "range": "A1:B1",
                "font": {"bold": True},
                "fill": "ABCDEF",
            },
            {"op": "freeze_panes", "cell": "B2"},
            {"op": "set_column_width", "columns": ["amount"], "width": 25},
            {"op": "add_table", "name": "Achats", "range": "A1:B2"},
            {"op": "merge_cells", "range": "D1:E1"},
            {"op": "unmerge_cells", "range": "D1:E1"},
        ],
    )
    book = openpyxl.load_workbook(target)
    assert book.sheetnames == ["Notice", "Données"]
    assert book["Données"]["A1"].font.bold and book["Données"]["A1"].fill.fgColor.rgb == "00ABCDEF"
    assert book["Données"].freeze_panes == "B2" and book["Données"].column_dimensions["B"].width == 25
    assert list(book["Données"].tables) == ["Achats"] and not book["Données"].merged_cells.ranges
    book.close()


def test_partition_offset_header_row_and_dependencies_are_explicit(tmp_path):
    source = workbook(tmp_path, [["Rapport métier"]])
    book = openpyxl.load_workbook(source)
    ws = book.active
    for row, values in enumerate([["buyer", "net"], ["A", 1], ["B", 2]], 4):
        for col, value in enumerate(values, 3):
            ws.cell(row, col, value)
    ws.column_dimensions["D"].width = 31
    book.create_sheet("Suivi")["A1"] = "='Données'!D5"
    book.save(source)
    book.close()
    target = tmp_path / "out.xlsx"
    result = execute_plan(
        source,
        target,
        [{"op": "partition_sheets", "source_range": "C4:D6", "by": ["buyer"], "keep_source": True}],
    )
    book = openpyxl.load_workbook(target)
    for entry in result["operations"][0]["mapping"]:
        assert (
            book[entry["sheet"]]["A1"].value == "buyer"
            and book[entry["sheet"]].column_dimensions["B"].width == 31
        )
    book.close()
    with pytest.raises(Exception) as raised:
        execute_plan(
            source,
            tmp_path / "no.xlsx",
            [{"op": "partition_sheets", "source_range": "C4:D6", "by": ["buyer"], "keep_source": False}],
        )
    assert raised.value.code == "sheet_dependency_conflict"
