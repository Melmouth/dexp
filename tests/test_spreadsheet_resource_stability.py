"""Workbook verification stays exhaustive inside the isolated worker budget."""
from datetime import date, time, timedelta
from decimal import Decimal, localcontext
import json
import subprocess
import sys

import openpyxl
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.comments import Comment
from openpyxl.styles import Font
import pytest

from harness.spreadsheets import SpreadsheetError, execute_plan
from harness.spreadsheets.workbook import _snapshot, _verify_serialized


def test_bounded_snapshot_preserves_rich_values_and_decimal_equivalence(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "result.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["decimal", "zero", "date", "time", "duration", "rich", "formula"])
    sheet.append([Decimal("10.5000"), Decimal("-0.000"), date(2026, 2, 3), time(12, 30),
                  timedelta(days=2, seconds=61), CellRichText("Alpha ", TextBlock(InlineFont(b=True), "Bold")), "=1+2"])
    sheet["E2"].number_format = "[h]:mm:ss"
    sheet["A2"].font = Font(bold=True)
    sheet["A2"].comment = Comment("Preserved note", "Analyst")
    sheet["A2"].hyperlink = "https://example.invalid/definition"
    book.save(source)
    book.close()
    with localcontext() as context:
        context.prec = 3
        loaded = openpyxl.load_workbook(source, rich_text=True)
        try:
            expected = _snapshot(loaded)
        finally:
            loaded.close()
        result = execute_plan(source, target, [{"op": "reorder_sheet", "index": 0}])
    assert result["serialized_verification"] == "passed"
    check = openpyxl.load_workbook(target, rich_text=True)
    try:
        assert _snapshot(check) == expected
        assert check.active["F2"].value[1].font.b
        assert check.active["A2"].comment.text == "Preserved note"
        assert check.active["A2"].hyperlink.target == "https://example.invalid/definition"
        assert isinstance(check.active["D2"].value, time)
        assert check.active["E2"].value == timedelta(days=2, seconds=61)
    finally:
        check.close()


def test_cell_digest_distinguishes_rich_text_format_and_uses_semantic_numbers():
    book = openpyxl.Workbook()
    sheet = book.active
    sheet["A1"] = Decimal("1.0000")
    sheet["A2"] = Decimal("-0.00")
    sheet["B1"] = CellRichText(TextBlock(InlineFont(b=True), "Same visible text"))
    original = _snapshot(book)
    sheet["A1"] = 1
    sheet["A2"] = 0
    assert _snapshot(book) == original
    sheet["B1"] = CellRichText(TextBlock(InlineFont(i=True), "Same visible text"))
    assert _snapshot(book) != original
    book.close()


@pytest.mark.parametrize("values_only", [False, True])
def test_copy_admits_cell_budget_before_allocating_sheet(tmp_path, monkeypatch, values_only):
    source, target = tmp_path / "source.xlsx", tmp_path / "result.xlsx"
    book = openpyxl.Workbook()
    book.active.append(["id", "amount"])
    book.active.append(["one", 3])
    book.save(source)
    book.close()
    target.write_bytes(b"previous publication")
    # Loading a workbook itself needs create_sheet; attach the guard afterward.
    original_load = openpyxl.load_workbook
    def guarded_load(*args, **kwargs):
        loaded = original_load(*args, **kwargs)
        monkeypatch.setattr(loaded, "create_sheet", lambda *a, **kw:
                            pytest.fail("Budget must be checked before creating the destination"))
        monkeypatch.setattr(loaded, "copy_worksheet", lambda *a, **kw:
                            pytest.fail("Budget must be checked before copying cells"))
        return loaded
    monkeypatch.setattr(openpyxl, "load_workbook", guarded_load)
    with pytest.raises(SpreadsheetError) as denied:
        execute_plan(source, target, [{"op": "copy_sheet", "name": "Summary", "values_only": values_only}],
                     limits={"max_cells": 6})
    assert denied.value.code == "workbook_cell_limit"
    assert target.read_bytes() == b"previous publication"


def test_verification_memory_exhaustion_keeps_its_real_cause(tmp_path, monkeypatch):
    def exhausted(*args, **kwargs):
        raise MemoryError("fixture exhaustion")
    monkeypatch.setattr(openpyxl, "load_workbook", exhausted)
    with pytest.raises(MemoryError):
        _verify_serialized(tmp_path / "staging.xlsx", [], {})


@pytest.mark.skipif(sys.platform != "linux", reason="The product file worker uses Linux RLIMIT_AS")
def test_large_detail_and_dashboard_round_trip_under_worker_memory_limit(tmp_path):
    source, target = tmp_path / "source.xlsx", tmp_path / "dashboard.xlsx"
    book = openpyxl.Workbook(write_only=True)
    sheet = book.create_sheet("Detail")
    sheet.append(["id", *[f"column_{index}" for index in range(21)]])
    for index in range(19_531):
        sheet.append([f"line_{index}", *range(21)])
    book.save(source)
    book.close()
    script = """
import json, resource, sys
from pathlib import Path
from harness.spreadsheets import execute_plan
resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
result = execute_plan(Path(sys.argv[1]), Path(sys.argv[2]), [
    {"op": "create_sheet", "name": "Dashboard", "index": 0,
     "headers": ["Population", "Count"], "rows": [["Visible lines", 19531]]},
    {"op": "apply_style", "sheet": "Dashboard", "theme": "bleu"},
    {"op": "freeze_panes", "sheet": "Detail", "cell": "D2"}])
print(json.dumps({"verified": result["serialized_verification"], "sheets": result["sheets"]}))
"""
    run = subprocess.run([sys.executable, "-c", script, str(source), str(target)],
                         capture_output=True, text=True, timeout=90)
    assert run.returncode == 0, run.stderr
    report = json.loads(run.stdout)
    assert report["verified"] == "passed"
    assert report["sheets"] == [
        {"name": "Dashboard", "rows": 1, "columns": 2},
        {"name": "Detail", "rows": 19_531, "columns": 22},
    ]
