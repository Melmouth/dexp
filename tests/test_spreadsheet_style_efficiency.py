"""Theme application preserves per-cell formatting without repeated registry work."""

from copy import copy

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Protection
import pytest

from harness.files.workbook_style import _apply_style
from harness.reporting.style import ZEBRA_BG, argb_of


def test_theme_preserves_existing_fields_and_later_edits_stay_local(tmp_path):
    source, output = tmp_path / 'source.xlsx', tmp_path / 'output.xlsx'
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(['amount', 'code'])
    for index in range(4):
        sheet.append([index + 0.25, f'code-{index}'])
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.font = Font(name='Arial', italic=True, size=13)
            cell.alignment = Alignment(horizontal='right', wrap_text=True)
            cell.fill = PatternFill(fill_type='solid', fgColor='FFFF0000')
            cell.protection = Protection(locked=False, hidden=True)
            cell.number_format = '0.0000'
            cell.quotePrefix = True
    other = book.create_sheet('Unchanged')
    other['A1'] = 17
    other['A1']._style = copy(sheet['A2']._style)
    book.save(source)
    book.close()
    loaded = openpyxl.load_workbook(source)
    sheet, other = loaded.worksheets
    untouched = copy(other['A1']._style)
    _apply_style(sheet, autofit=False, freeze_header=False)
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            assert cell.font.name == 'Arial' and cell.font.italic
            assert cell.alignment.horizontal == 'right' and cell.alignment.wrap_text
            assert not cell.protection.locked and cell.protection.hidden
            assert cell.number_format == '0.0000' and cell.quotePrefix
            assert cell.border.left.style == 'thin'
            expected_fill = argb_of(ZEBRA_BG) if cell.row % 2 else 'FFFF0000'
            assert cell.fill.fgColor.rgb == expected_fill
    assert other['A1']._style == untouched
    sheet['A3'].number_format = '0%'
    sheet['A3'].font = Font(bold=True)
    assert sheet['B3'].number_format == '0.0000' and sheet['B3'].font.italic
    loaded.save(output)
    loaded.close()
    result = openpyxl.load_workbook(output)
    try:
        assert result.active['A3'].number_format == '0%'
        assert result.active['B3'].number_format == '0.0000'
        assert result['Unchanged']['A1']._style == untouched
    finally:
        result.close()


def test_style_registry_additions_do_not_grow_with_cell_count(monkeypatch):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(['a', 'b', 'c'])
    for _ in range(2000):
        sheet.append([1, 2, 3])
    added = []
    previous = book._borders.add
    monkeypatch.setattr(book._borders, 'add', lambda value: added.append(value) or previous(value))
    _apply_style(sheet, autofit=False)
    assert len(added) == 1
    assert all(cell.border.left.style == 'thin' for row in sheet for cell in row)
    book.close()


@pytest.mark.parametrize('zebra', [False, True])
def test_theme_on_empty_sheet_and_existing_fill(zebra):
    book = openpyxl.Workbook()
    sheet = book.active
    _apply_style(sheet, zebra=zebra)
    assert sheet['A1'].font.bold and sheet.freeze_panes == 'A2'
    sheet.append([12])
    sheet.append([24])
    sheet['A3'].fill = PatternFill(fill_type='solid', fgColor='FFFF0000')
    _apply_style(sheet, zebra=zebra)
    assert sheet['A3'].fill.fgColor.rgb == (argb_of(ZEBRA_BG) if zebra else 'FFFF0000')
    book.close()
