"""Workbook presentation using the shared report themes."""

from __future__ import annotations

from copy import copy

from harness.reporting.style import THEMES, ZEBRA_BG, GRID, SIGNATURE, argb_of, hex_of
from .errors import CliError


def _apply_style(ws, *, theme="bleu", title=None, freeze_header=True, zebra=True, autofit=True):
    """Apply the shared report theme to a worksheet."""
    if theme not in THEMES:
        raise CliError(
            "INVALID_OPERATION", f"thème inconnu : {theme} — valeurs valides : {', '.join(THEMES)}"
        )
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.styles.cell_style import StyleArray
    from openpyxl.utils import get_column_letter

    colors = THEMES[theme]
    header_fill = PatternFill(
        start_color=argb_of(colors["fg"]), end_color=argb_of(colors["fg"]), fill_type="solid"
    )
    header_font = Font(bold=True, color="FFFFFFFF")
    zebra_fill = PatternFill(start_color=argb_of(ZEBRA_BG), end_color=argb_of(ZEBRA_BG), fill_type="solid")
    thin = Side(style="thin", color=argb_of(GRID))
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    maximum_row, maximum_column = ws.max_row, ws.max_column
    if maximum_row and maximum_row >= 1:
        # Register shared immutable style components once. The public setters
        # otherwise hash the same nested Border/Fill objects for every cell.
        # Each cell keeps its own StyleArray: later formatting cannot mutate a
        # neighbouring cell or the workbook's shared loaded style definitions.
        book = ws.parent
        header_fill_id = book._fills.add(header_fill)
        header_font_id = book._fonts.add(header_font)
        alignment_id = book._alignments.add(Alignment(horizontal="center", vertical="center"))
        border_id = book._borders.add(border)
        for cell in next(ws.iter_rows(min_row=1, max_row=1, max_col=maximum_column)):
            style = copy(cell._style) if cell._style is not None else StyleArray()
            style.fillId, style.fontId = header_fill_id, header_font_id
            style.alignmentId, style.borderId = alignment_id, border_id
            cell._style = style
        zebra_fill_id = book._fills.add(zebra_fill) if zebra and maximum_row >= 3 else None
        if maximum_row >= 2:
            for r_idx, row in enumerate(ws.iter_rows(min_row=2, max_row=maximum_row,
                                                   max_col=maximum_column), start=2):
                is_odd_data_row = (r_idx - 2) % 2 == 1
                use_zebra = zebra and is_odd_data_row
                for cell in row:
                    style = copy(cell._style) if cell._style is not None else StyleArray()
                    style.borderId = border_id
                    if use_zebra:
                        style.fillId = zebra_fill_id
                    cell._style = style
    if freeze_header:
        ws.freeze_panes = "A2"
    if autofit:
        _AUTOFIT_SAMPLE_ROWS = 500
        col_count = maximum_column or 0
        max_lengths = [0] * col_count
        sample_max_row = min(maximum_row or 1, 1 + _AUTOFIT_SAMPLE_ROWS)
        for row in ws.iter_rows(min_row=1, max_row=sample_max_row, values_only=True):
            for idx, value in enumerate(row):
                if value is not None:
                    length = len(str(value))
                    if length > max_lengths[idx]:
                        max_lengths[idx] = length
        for idx, length in enumerate(max_lengths):
            col_letter = get_column_letter(idx + 1)
            ws.column_dimensions[col_letter].width = min(max(length + 2, 8), 60)
    if title:
        ws.oddHeader.center.text = title
        ws.oddHeader.center.size = 14
        ws.oddHeader.center.font = "Calibri,Bold"
        ws.oddHeader.center.color = hex_of(colors["fg"])
    ws.oddFooter.center.text = SIGNATURE
    ws.oddFooter.center.size = 8
    ws.oddFooter.right.text = "&P / &N"


def _col_index_1based(headers, name):
    if name not in headers:
        raise CliError("INVALID_OPERATION", f"colonne inconnue : {name}")
    return headers.index(name) + 1


def _normalize_hex_color(value, default):
    raw = (value or default).lstrip("#").upper()
    if len(raw) == 6:
        return "FF" + raw
    if len(raw) == 8:
        return raw
    raise CliError("INVALID_OPERATION", f"couleur hexadécimale invalide : {value!r}")


def _add_chart(
    ws, headers, n_rows, *, type="bar", title=None, category_column=None, value_columns=None, anchor=None
):
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.utils import get_column_letter

    chart_classes = {"bar": BarChart, "line": LineChart, "pie": PieChart}
    if type not in chart_classes:
        raise CliError(
            "INVALID_OPERATION",
            f"type de graphique inconnu : {type} — valeurs valides : {', '.join(chart_classes)}",
        )
    if not value_columns:
        raise CliError("INVALID_OPERATION", "add_chart requiert 'value_columns' (liste non vide)")
    data_end_row = 1 + n_rows
    if data_end_row < 1:
        raise CliError("INVALID_OPERATION", "add_chart : aucune donnée à représenter")
    chart = chart_classes[type]()
    if title:
        chart.title = title
    for col_name in value_columns:
        col_idx = _col_index_1based(headers, col_name)
        ref = Reference(ws, min_col=col_idx, max_col=col_idx, min_row=1, max_row=data_end_row)
        chart.add_data(ref, titles_from_data=True)
    if category_column:
        cat_idx = _col_index_1based(headers, category_column)
        cats = Reference(ws, min_col=cat_idx, max_col=cat_idx, min_row=2, max_row=data_end_row)
        chart.set_categories(cats)
    if not anchor:
        anchor = f"{get_column_letter(len(headers) + 2)}2"
    ws.add_chart(chart, anchor)


def _add_conditional_format(
    ws,
    headers,
    n_rows,
    *,
    column,
    rule,
    value=None,
    min_color=None,
    mid_color=None,
    max_color=None,
    fill_color=None,
):
    from openpyxl.formatting.rule import CellIsRule, ColorScaleRule, DataBarRule
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter

    if n_rows < 1:
        raise CliError("INVALID_OPERATION", "add_conditional_format : aucune donnée à mettre en forme")
    col_idx = _col_index_1based(headers, column)
    col_letter = get_column_letter(col_idx)
    cell_range = f"{col_letter}2:{col_letter}{1 + n_rows}"
    if rule == "color_scale":
        kwargs = {
            "start_type": "min",
            "start_color": _normalize_hex_color(min_color, "FFFFFF"),
            "end_type": "max",
            "end_color": _normalize_hex_color(max_color, "FF0000"),
        }
        if mid_color:
            kwargs.update(
                mid_type="percentile", mid_value=50, mid_color=_normalize_hex_color(mid_color, "FFFF00")
            )
        cf_rule = ColorScaleRule(**kwargs)
    elif rule in ("greater_than", "less_than", "equal"):
        if value is None:
            raise CliError("INVALID_OPERATION", f"la règle '{rule}' requiert 'value'")
        operator = {"greater_than": "greaterThan", "less_than": "lessThan", "equal": "equal"}[rule]
        fill = PatternFill(
            start_color=_normalize_hex_color(fill_color, "FFCC00"),
            end_color=_normalize_hex_color(fill_color, "FFCC00"),
            fill_type="solid",
        )
        formula_value = f'"{value}"' if isinstance(value, str) else str(value)
        cf_rule = CellIsRule(operator=operator, formula=[formula_value], fill=fill)
    elif rule == "data_bar":
        cf_rule = DataBarRule(
            start_type="min", end_type="max", color=_normalize_hex_color(fill_color, "638EC6")[2:]
        )
    else:
        raise CliError(
            "INVALID_OPERATION",
            f"règle de mise en forme conditionnelle inconnue : {rule} — valeurs valides : color_scale, greater_than, less_than, equal, data_bar",
        )
    ws.conditional_formatting.add(cell_range, cf_rule)


def _add_data_validation(ws, headers, n_rows, *, column, values):
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    if not values or not isinstance(values, list):
        raise CliError("INVALID_OPERATION", "add_data_validation requiert 'values' (liste non vide)")
    if n_rows < 1:
        raise CliError("INVALID_OPERATION", "add_data_validation : aucune donnée à valider")
    formula = '"' + ",".join((str(v) for v in values)) + '"'
    if len(formula) > 255:
        raise CliError(
            "INVALID_OPERATION",
            f"la liste de valeurs ({len(formula)} caractères) dépasse la limite Excel de 255 caractères pour une validation en ligne",
        )
    col_idx = _col_index_1based(headers, column)
    col_letter = get_column_letter(col_idx)
    dv = DataValidation(type="list", formula1=formula, allow_blank=True)
    dv.add(f"{col_letter}2:{col_letter}{1 + n_rows}")
    ws.add_data_validation(dv)


def _set_cell_comment(ws, headers, *, row, column, text, author=None):
    from openpyxl.comments import Comment

    if not isinstance(row, int) or row < 0:
        raise CliError("INVALID_OPERATION", f"ligne invalide pour set_cell_comment : {row!r}")
    if not text:
        raise CliError("INVALID_OPERATION", "set_cell_comment requiert 'text'")
    col_idx = _col_index_1based(headers, column)
    ws.cell(row=2 + row, column=col_idx).comment = Comment(text, author or "Data Explorer")


_SHEET_LEVEL_OPS = {
    "apply_style",
    "add_chart",
    "add_conditional_format",
    "add_data_validation",
    "set_cell_comment",
}


def _dispatch_sheet_ops(ws, headers, n_rows, sheet_ops):
    for op in sheet_ops:
        kind = op.get("op")
        kwargs = {k: v for k, v in op.items() if k != "op"}
        if kind == "apply_style":
            _apply_style(ws, **kwargs)
        elif kind == "add_chart":
            _add_chart(ws, headers, n_rows, **kwargs)
        elif kind == "add_conditional_format":
            _add_conditional_format(ws, headers, n_rows, **kwargs)
        elif kind == "add_data_validation":
            _add_data_validation(ws, headers, n_rows, **kwargs)
        elif kind == "set_cell_comment":
            _set_cell_comment(ws, headers, **kwargs)
