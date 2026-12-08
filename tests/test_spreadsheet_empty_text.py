"""Literal empty text is repaired linearly without hiding serialization defects."""
import re
import zipfile

import openpyxl
from openpyxl.styles import Font
import pytest

from harness.spreadsheets import workbook


def _fixture(path):
    book = openpyxl.Workbook()
    book.active.append(["identifier", "empty", "null"])
    book.active.append([7, "", None])
    book.active["B2"].font = Font(bold=True)
    book.active["C2"].font = Font(italic=True)
    book.save(path)
    return book


def _rewrite(path, change):
    with zipfile.ZipFile(path) as source:
        entries = [(entry, source.read(entry)) for entry in source.infolist()]
        comment = source.comment
    with zipfile.ZipFile(path, "w") as target:
        target.comment = comment
        for entry, content in entries:
            if entry.filename == "xl/worksheets/sheet1.xml":
                content = change(content)
                if content is None:
                    continue
            target.writestr(entry, content)


def test_many_empty_cells_use_one_xml_scan_per_affected_sheet_and_keep_metadata(tmp_path, monkeypatch):
    path = tmp_path / "many.xlsx"
    book = openpyxl.Workbook()
    for index, count in enumerate((6000, 4000)):
        sheet = book.active if index == 0 else book.create_sheet("Second")
        sheet.append(["identifier", "empty", "null", "literal"])
        for row in range(count):
            sheet.append([row, "", None, "<unchanged> & data"])
        sheet["B2"].font = Font(bold=True)
        sheet["C2"].font = Font(italic=True)
    book.create_sheet("Untouched").append(["ordinary", 12.5, True])
    book.save(path)
    with zipfile.ZipFile(path, "a") as archive:
        archive.comment = b"Retain archive comment"
    with zipfile.ZipFile(path) as archive:
        unchanged = archive.read("xl/worksheets/sheet3.xml")
        metadata = {entry.filename: (entry.date_time, entry.compress_type, entry.comment,
                    entry.extra, entry.external_attr, entry.internal_attr, entry.create_system)
                    for entry in archive.infolist()}
    calls = []
    scanner = workbook._EMPTY_TEXT_CELL_XML
    class CountScans:
        def sub(self, callback, content):
            calls.append(len(content))
            return scanner.sub(callback, content)
    monkeypatch.setattr(workbook, "_EMPTY_TEXT_CELL_XML", CountScans())
    workbook._preserve_empty_strings(path, book)
    book.close()
    assert len(calls) == 2
    with zipfile.ZipFile(path) as archive:
        assert archive.comment == b"Retain archive comment"
        assert archive.read("xl/worksheets/sheet3.xml") == unchanged
        assert {entry.filename: (entry.date_time, entry.compress_type, entry.comment,
                entry.extra, entry.external_attr, entry.internal_attr, entry.create_system)
                for entry in archive.infolist()} == metadata
    result = openpyxl.load_workbook(path)
    try:
        for sheet, count in zip(result.worksheets, (6000, 4000)):
            assert sheet["B2"].font.bold and sheet["C2"].font.italic
            for index, row in enumerate(sheet.iter_rows(min_row=2, max_row=count + 1)):
                assert [cell.value for cell in row] == [index, "", None, "<unchanged> & data"]
                assert row[1].data_type == "s"
    finally:
        result.close()


@pytest.mark.parametrize("corruption", ["missing", "duplicate", "wrong_type", "nonempty_body",
                                      "unexpected_child", "duplicate_attribute", "missing_sheet"])
def test_empty_text_repair_refuses_ambiguous_or_unexpected_cell_xml(tmp_path, corruption):
    path = tmp_path / "staging.xlsx"
    book = _fixture(path)
    def damage(content):
        if corruption == "missing_sheet":
            return None
        cell = re.search(rb'<c\b(?=[^>]*\br="B2")([^>]*?)(?:\s*/>|>.*?</c>)', content).group()
        paired = re.sub(rb'\s*/>$', b"></c>", cell)
        replacements = {
            "missing": b"",
            "duplicate": cell + cell,
            "wrong_type": cell.replace(b't="inlineStr"', b't="n"'),
            "nonempty_body": paired.replace(b"></c>", b"><is><t>unexpected</t></is></c>"),
            "unexpected_child": paired.replace(b"></c>", b"><v>7</v></c>"),
            "duplicate_attribute": cell.replace(b'r="B2"', b'r="B2" r="B2"'),
        }
        return content.replace(cell, replacements[corruption])
    _rewrite(path, damage)
    before = path.read_bytes()
    try:
        with pytest.raises(workbook.WorkbookError) as error:
            workbook._preserve_empty_strings(path, book)
        assert error.value.code == "workbook_serialization_mismatch"
        assert path.read_bytes() == before
        assert not list(tmp_path.glob(".xlsx-text-*"))
    finally:
        book.close()


def test_empty_text_repair_is_idempotent_and_accepts_self_closing_generated_cell(tmp_path):
    path = tmp_path / "staging.xlsx"
    book = _fixture(path)
    _rewrite(path, lambda content: re.sub(
        rb'(<c\b[^>]*\br="B2"[^>]*)></c>', rb'\1/>', content))
    try:
        workbook._preserve_empty_strings(path, book)
        with zipfile.ZipFile(path) as archive:
            first = archive.read("xl/worksheets/sheet1.xml")
        workbook._preserve_empty_strings(path, book)
        with zipfile.ZipFile(path) as archive:
            assert archive.read("xl/worksheets/sheet1.xml") == first
    finally:
        book.close()


def test_no_empty_text_performs_no_xml_repair_or_replacement(tmp_path, monkeypatch):
    path = tmp_path / "ordinary.xlsx"
    book = openpyxl.Workbook()
    book.active.append(["ordinary", None, 7])
    book.save(path)
    before = path.read_bytes()
    monkeypatch.setattr(workbook, "_repair_empty_text_xml", lambda *_: pytest.fail("No repair needed"))
    try:
        workbook._preserve_empty_strings(path, book)
        assert path.read_bytes() == before
    finally:
        book.close()
