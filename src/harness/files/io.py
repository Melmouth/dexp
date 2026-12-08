"""CSV and workbook serialization with explicit sampling and numeric precision receipts."""

from __future__ import annotations

import csv
import math
from decimal import Decimal
from .errors import CliError
from .paths import atomic_write
from .dependencies import _import_openpyxl
from .tabular import _is_int, _is_float
from .workbook_style import _apply_style

_MAX_CSV_BYTES = 50 * 1024 * 1024


_MAX_XLSX_BYTES = 30 * 1024 * 1024


_INSPECT_SAMPLE_ROWS = 200


def _detect_format(path):
    ext = path.suffix.lower()
    if ext in (".csv", ".tsv"):
        return "csv"
    if ext == ".xlsx":
        return "xlsx"
    raise CliError(
        "UNSUPPORTED_FORMAT",
        f"format non supporté : {ext or '(aucune extension)'} — seuls .csv/.tsv et .xlsx sont gérés",
    )


def _check_size(path, fmt):
    size = path.stat().st_size
    limit = _MAX_CSV_BYTES if fmt == "csv" else _MAX_XLSX_BYTES
    if size > limit:
        raise CliError(
            "FILE_TOO_LARGE",
            f"fichier trop volumineux ({size / 1000000.0:.1f} Mo > {limit / 1000000.0:.0f} Mo)",
        )


def _sniff_dialect(sample):
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        return csv.get_dialect("excel")


def _read_csv_all(path, encoding=None):
    enc = encoding or "utf-8-sig"
    try:
        with open(path, newline="", encoding=enc, errors="strict" if encoding else "replace") as f:
            sample = f.read(4096)
            f.seek(0)
            dialect = _sniff_dialect(sample) if sample.strip() else csv.get_dialect("excel")
            rows = list(csv.reader(f, dialect))
    except UnicodeDecodeError as exc:
        raise CliError(
            "INVALID_ENCODING",
            f"décodage impossible avec l'encodage '{enc}' : {exc} — vérifier l'encodage réel du fichier (paramètre --encoding)",
        ) from exc
    if not rows:
        return ([], [])
    headers = rows[0]
    width = len(headers)
    data = []
    for r in rows[1:]:
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        data.append(r)
    return (headers, data)


def _write_csv_body(tmp_path, headers, rows, delimiter=",", encoding="utf-8"):
    with open(tmp_path, "w", newline="", encoding=encoding) as f:
        writer = csv.writer(f, delimiter=delimiter)
        writer.writerow(headers)
        writer.writerows(rows)


def _write_csv_all(target, headers, rows, delimiter=",", encoding="utf-8"):
    atomic_write(target, lambda tmp: _write_csv_body(tmp, headers, rows, delimiter, encoding))


def _resolve_columns(headers, wanted):
    if not wanted:
        return None
    idx = []
    for name in wanted:
        if name not in headers:
            raise CliError("INVALID_OPERATION", f"colonne inconnue : {name}")
        idx.append(headers.index(name))
    return idx


def _infer_type(values):
    present = [v for v in values if v not in (None, "")]
    if not present:
        return "unknown"
    if all((_is_int(v) for v in present)):
        return "integer"
    if all((_is_float(v) for v in present)):
        return "float"
    return "text"


def _infer_columns(headers, sample_rows, rows_total=None):
    """Déduit le type de chaque colonne à partir d'un échantillon."""
    columns = []
    echantillon = len(sample_rows)
    for idx, name in enumerate(headers):
        values = [row[idx] for row in sample_rows if idx < len(row)]
        present = [v for v in values if v not in (None, "")]
        columns.append(
            {
                "name": name,
                "type": _infer_type(values),
                "inference_only": True,
                "physical_types": sorted(
                    {
                        {
                            "NoneType": "null",
                            "str": "string",
                            "bool": "boolean",
                            "int": "integer",
                            "float": "number",
                            "Decimal": "decimal",
                            "datetime": "datetime",
                            "date": "date",
                        }.get(type(value).__name__, type(value).__name__)
                        for value in values
                    }
                ),
                "physical_types_sample_only": rows_total is not None and rows_total > echantillon,
                "sample": present[:5],
                "inferred_from_rows": echantillon,
                "non_empty": len(present),
                "is_sample": rows_total is not None and rows_total > echantillon,
            }
        )
    return columns


def _read_table_full(path, sheet_name):
    """Lit intégralement un CSV/Excel (headers, rows) — utilisé par `join`,     qui a besoin des deux fichiers entiers en mémoire (pas de fenêtrage     offset/limit comme `read`/`search`)."""
    fmt = _detect_format(path)
    _check_size(path, fmt)
    if fmt == "csv":
        headers, rows = _read_csv_all(path)
        return (fmt, headers, rows)
    openpyxl = _import_openpyxl()
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        name = sheet_name or wb.sheetnames[0]
        if name not in wb.sheetnames:
            raise CliError(
                "SHEET_NOT_FOUND", f"feuille introuvable : {name} — disponibles : {', '.join(wb.sheetnames)}"
            )
        ws = wb[name]
        rows_iter = ws.iter_rows(values_only=True)
        headers = list(next(rows_iter, ()) or ())
        rows = [list(r) for r in rows_iter]
        return (fmt, headers, rows)
    finally:
        wb.close()


def _open_target_sheet(openpyxl, target, sheet_name):
    """Ouvre la feuille visée d'un classeur, en préservant ses AUTRES feuilles."""
    if target.exists():
        wb = openpyxl.load_workbook(str(target))
        name = sheet_name or wb.sheetnames[0]
        ws = wb[name] if name in wb.sheetnames else wb.create_sheet(title=name)
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = sheet_name or ws.title
    return (wb, ws)


def _write_table_new(
    target, fmt, headers, rows, sheet_name, style_kwargs=None, delimiter=",", encoding="utf-8"
):
    """Sérialise (headers, rows) vers la feuille visée — préserve les autres     feuilles d'un classeur xlsx déjà existant (voir `_open_target_sheet`).     Utilisé par `join` et `export`."""
    if fmt == "csv":
        if style_kwargs:
            raise CliError("UNSUPPORTED_FORMAT", "le style n'est disponible que pour les fichiers .xlsx")
        atomic_write(target, lambda tmp: _write_csv_body(tmp, headers, rows, delimiter, encoding))
        return None
    openpyxl = _import_openpyxl()
    wb, ws = _open_target_sheet(openpyxl, target, sheet_name)
    conversions = {}
    try:
        if ws.max_row and ws.max_row > 0:
            ws.delete_rows(1, ws.max_row)
        if headers:
            _append_literal_row(ws, headers, conversions, section="headers")
        for row in rows:
            _append_literal_row(ws, row, conversions)
        if style_kwargs:
            _apply_style(ws, **style_kwargs)
        atomic_write(target, lambda tmp: wb.save(str(tmp)))
    finally:
        wb.close()
    return _serialization_receipt(conversions)


def _serialization_receipt(conversions):
    if not conversions:
        return None
    return {
        "policy": "lossless-literals-v1",
        "numeric_values_stored_as_text": sum(conversions.values()),
        "columns": [
            {
                "column": column,
                "section": section,
                "source_type": kind,
                "reason": "excel_precision_limit",
                "count": count,
            }
            for (column, section, kind), count in sorted(conversions.items())
        ],
    }


class _SourceFormula(str):
    """A formula read from an existing Excel cell, never a JSON operation value."""


def _append_literal_row(sheet, values, conversions, *, section="data"):
    """Serialize tabular data without promoting source strings to Excel code."""
    converted = []
    for column, value in enumerate(values, 1):
        kind = None
        if type(value) is int and len(str(abs(value))) > 15:
            kind = "integer"
        elif isinstance(value, Decimal):
            if not value.is_finite():
                raise CliError("NON_FINITE_VALUE", "Une cellule contient un nombre non fini.")
            digits = value.as_tuple().digits
            significant = len(digits)
            while significant > 1 and digits[significant - 1] == 0:
                significant -= 1
            if significant > 15 or (value and (not -307 <= value.adjusted() < 15)):
                kind = "decimal"
        elif type(value) is float:
            if not math.isfinite(value):
                raise CliError("NON_FINITE_VALUE", "Une cellule contient un nombre non fini.")
            if float(format(value, ".15g")) != value:
                kind = "float"
        if kind is not None:
            value = str(value)
            key = (column, section, kind)
            conversions[key] = conversions.get(key, 0) + 1
        converted.append(value)
    values = converted
    sheet.append(values)
    # Worksheet.append records the exact inserted row in openpyxl 3.1.x.
    # max_row scans all accumulated cells: querying it per row makes exports
    # quadratic. The append cursor also preserves existing and empty row offsets.
    row = sheet._current_row
    for column, value in enumerate(values, 1):
        if isinstance(value, str):
            sheet.cell(row, column).data_type = "f" if isinstance(value, _SourceFormula) else "s"
