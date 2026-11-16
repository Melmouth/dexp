"""Document commands producing typed results before presentation."""

from __future__ import annotations

import hashlib
import json
import shutil
from copy import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from .errors import CliError
from .paths import INPUT_DIR_NAME, OUTPUT_DIR_NAME, resolve_path, resolve_write_path, atomic_write
from .dependencies import _import_openpyxl
from .tabular import TableData, _parse_ops
from .workbook_style import _dispatch_sheet_ops, _SHEET_LEVEL_OPS
from .io import (
    _detect_format,
    _check_size,
    _read_csv_all,
    _write_csv_all,
    _resolve_columns,
    _infer_columns,
    _INSPECT_SAMPLE_ROWS,
    _read_table_full,
    _open_target_sheet,
    _write_table_new,
    _serialization_receipt,
    _SourceFormula,
    _append_literal_row,
)


def _ok(command, path, data=None, meta=None):
    if command == "write":
        meta = dict(meta or {}, semantics=(meta or {}).get("semantics", "legacy-v1"))
    return {"ok": True, "command": command, "path": str(path), "data": data or {}, "meta": meta or {}}


def _err(command, path, code, message):
    return {
        "ok": False,
        "command": command,
        "path": str(path) if path else None,
        "error": {"code": code, "message": message},
    }


def _fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _inspected(path, data, meta, expected):
    if _fingerprint(path) != expected:
        raise CliError(
            "FILE_VERSION_CONFLICT", "Le fichier a changé pendant son inspection ; recommencez la lecture."
        )
    from harness.spreadsheets import contract_summary

    return _ok(
        "inspect",
        path,
        dict(data, sha256=expected, write_plan=contract_summary()),
        dict(meta, sha256=expected),
    )


def cmd_inspect(args):
    path = resolve_path(args.path, must_exist=True, prefer_dir=INPUT_DIR_NAME)
    if not path.exists():
        raise CliError("FILE_NOT_FOUND", f"fichier introuvable : {path}")
    fmt = _detect_format(path)
    _check_size(path, fmt)
    fingerprint = _fingerprint(path)
    if fmt == "csv":
        headers, rows = _read_csv_all(path, encoding=args.encoding or None)
        columns = _infer_columns(headers, rows[:_INSPECT_SAMPLE_ROWS], rows_total=len(rows))
        data = {"format": "csv", "headers": headers, "columns": columns, "rows_total": len(rows)}
        meta = {
            "format": "csv",
            "rows_total": len(rows),
            "truncated": False,
            "type_inference_sample": min(_INSPECT_SAMPLE_ROWS, len(rows)),
        }
        return _inspected(path, data, meta, fingerprint)
    openpyxl = _import_openpyxl()
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        sheets_info = [
            {"name": name, "max_row": wb[name].max_row or 0, "max_column": wb[name].max_column or 0}
            for name in wb.sheetnames
        ]
        sheet_name = args.sheet or wb.sheetnames[0]
        if sheet_name not in wb.sheetnames:
            raise CliError(
                "SHEET_NOT_FOUND",
                f"feuille introuvable : {sheet_name} — disponibles : {', '.join(wb.sheetnames)}",
            )
        ws = wb[sheet_name]
        rows_iter = ws.iter_rows(values_only=True)
        headers = list(next(rows_iter, ()) or ())
        sample = [list(row) for i, row in zip(range(_INSPECT_SAMPLE_ROWS), rows_iter)]
        rows_total = max((ws.max_row or 1) - 1, 0)
        columns = _infer_columns(headers, sample, rows_total=rows_total)
        data = {
            "format": "xlsx",
            "sheets": sheets_info,
            "active_sheet": sheet_name,
            "headers": headers,
            "columns": columns,
            "rows_total": rows_total,
        }
        meta = {
            "format": "xlsx",
            "sheet": sheet_name,
            "rows_total": rows_total,
            "truncated": False,
            "type_inference_sample": min(_INSPECT_SAMPLE_ROWS, rows_total),
        }
        from harness.spreadsheets.workbook import WorkbookError, inspect_workbook

        try:
            data["workbook"] = dict(inspect_workbook(path, sheet=sheet_name), editing_supported=True)
        except WorkbookError as error:
            if error.code != "unsupported_workbook_feature":
                raise CliError(error.code, error.message) from None
            data["workbook"] = {
                "editing_supported": False,
                "limitation": {"code": error.code, "message": error.message},
            }
        return _inspected(path, data, meta, fingerprint)
    finally:
        wb.close()


def cmd_read(args):
    path = resolve_path(args.path, must_exist=True, prefer_dir=INPUT_DIR_NAME)
    if not path.exists():
        raise CliError("FILE_NOT_FOUND", f"fichier introuvable : {path}")
    fmt = _detect_format(path)
    _check_size(path, fmt)
    wanted_cols = [c.strip() for c in args.columns.split(",")] if args.columns else None
    if fmt == "csv":
        headers, rows = _read_csv_all(path, encoding=args.encoding or None)
        sel_idx = _resolve_columns(headers, wanted_cols)
        total = len(rows)
        window = rows[args.offset : args.offset + args.limit]
        out_headers = [headers[i] for i in sel_idx] if sel_idx else headers
        out_rows = [[r[i] for i in sel_idx] for r in window] if sel_idx else window
        truncated = args.offset + len(window) < total
        data = {"headers": out_headers, "rows": out_rows}
        meta = {"format": "csv", "rows_total": total, "rows_returned": len(out_rows), "truncated": truncated}
        return _ok("read", path, data, meta)
    openpyxl = _import_openpyxl()
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        sheet_name = args.sheet or wb.sheetnames[0]
        if sheet_name not in wb.sheetnames:
            raise CliError(
                "SHEET_NOT_FOUND",
                f"feuille introuvable : {sheet_name} — disponibles : {', '.join(wb.sheetnames)}",
            )
        ws = wb[sheet_name]
        rows_iter = ws.iter_rows(values_only=True)
        headers = list(next(rows_iter, ()) or ())
        sel_idx = _resolve_columns(headers, wanted_cols)
        out_headers = [headers[i] for i in sel_idx] if sel_idx else headers
        window, total = ([], 0)
        for i, row in enumerate(rows_iter):
            total += 1
            if args.offset <= i < args.offset + args.limit:
                row = list(row)
                if sel_idx:
                    window.append([row[j] if j < len(row) else None for j in sel_idx])
                else:
                    window.append(row)
        truncated = args.offset + len(window) < total
        data = {"headers": out_headers, "rows": window}
        meta = {
            "format": "xlsx",
            "sheet": sheet_name,
            "rows_total": total,
            "rows_returned": len(window),
            "truncated": truncated,
        }
        return _ok("read", path, data, meta)
    finally:
        wb.close()


def cmd_search(args):
    path = resolve_path(args.path, must_exist=True, prefer_dir=INPUT_DIR_NAME)
    if not path.exists():
        raise CliError("FILE_NOT_FOUND", f"fichier introuvable : {path}")
    fmt = _detect_format(path)
    _check_size(path, fmt)
    needle = args.query.lower()

    def _match_row(headers, row, col_filter):
        matches = []
        for idx, val in enumerate(row):
            if col_filter is not None and idx != col_filter:
                continue
            if val is not None and needle in str(val).lower():
                matches.append({"column": headers[idx], "value": val})
        return matches

    if fmt == "csv":
        headers, rows = _read_csv_all(path, encoding=args.encoding or None)
        col_filter = None
        if args.column:
            if args.column not in headers:
                raise CliError("INVALID_OPERATION", f"colonne inconnue : {args.column}")
            col_filter = headers.index(args.column)
        results = []
        matches_total = 0
        for r_idx, row in enumerate(rows):
            matches = _match_row(headers, row, col_filter)
            if matches:
                matches_total += 1
                if len(results) < args.limit:
                    results.append({"row": r_idx, "matches": matches})
        data = {"headers": headers, "results": results}
        meta = {
            "format": "csv",
            "matches_returned": len(results),
            "matches_total": matches_total,
            "truncated": matches_total > len(results),
        }
        return _ok("search", path, data, meta)
    openpyxl = _import_openpyxl()
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        sheet_name = args.sheet or wb.sheetnames[0]
        if sheet_name not in wb.sheetnames:
            raise CliError(
                "SHEET_NOT_FOUND",
                f"feuille introuvable : {sheet_name} — disponibles : {', '.join(wb.sheetnames)}",
            )
        ws = wb[sheet_name]
        rows_iter = ws.iter_rows(values_only=True)
        headers = list(next(rows_iter, ()) or ())
        col_filter = None
        if args.column:
            if args.column not in headers:
                raise CliError("INVALID_OPERATION", f"colonne inconnue : {args.column}")
            col_filter = headers.index(args.column)
        results = []
        matches_total = 0
        for r_idx, row in enumerate(rows_iter):
            matches = _match_row(headers, list(row), col_filter)
            if matches:
                matches_total += 1
                if len(results) < args.limit:
                    results.append({"row": r_idx, "matches": matches})
        data = {"headers": headers, "results": results}
        meta = {
            "format": "xlsx",
            "sheet": sheet_name,
            "matches_returned": len(results),
            "matches_total": matches_total,
            "truncated": matches_total > len(results),
        }
        return _ok("search", path, data, meta)
    finally:
        wb.close()


def _resolve_ops_json(args):
    """Read one bounded operation plan, inline or from a staged JSON file."""
    if getattr(args, "ops_file", None):
        try:
            with open(args.ops_file, "rb") as operations_file:
                payload = operations_file.read(1048577)
            if len(payload) > 1048576:
                raise CliError("INVALID_OPERATION", "Le plan dépasse la limite de 1 Mio.")
            return payload.decode("utf-8")
        except OSError as exc:
            raise CliError("FILE_NOT_FOUND", f"fichier d'opérations introuvable : {args.ops_file}") from exc
        except UnicodeDecodeError:
            raise CliError(
                "INVALID_OPERATION", "Le plan doit être un tableau JSON encodé en UTF-8."
            ) from None
    value = args.ops if getattr(args, "ops", None) is not None else "[]"
    if len(value) > 1048576 or len(value.encode("utf-8")) > 1048576:
        raise CliError("INVALID_OPERATION", "Le plan dépasse la limite de 1 Mio.")
    return value


def _write_document(args):
    source = resolve_write_path(args.path)
    target = (
        resolve_path(args.output, must_exist=False, prefer_dir=OUTPUT_DIR_NAME) if args.output else source
    )
    ops = _parse_ops(_resolve_ops_json(args))
    if target.exists() and (not args.overwrite):
        raise CliError(
            "WRITE_REFUSED_NO_OVERWRITE",
            f"le fichier cible existe déjà : {target} — relancer avec overwrite=true pour l'écraser",
        )
    source_exists = source.exists()
    if not source_exists and (not args.create):
        raise CliError("FILE_NOT_FOUND", f"fichier introuvable : {source}")
    read_fmt = _detect_format(source) if source_exists else None
    write_fmt = _detect_format(target)
    from harness.spreadsheets import SpreadsheetError, execute_plan, needs_plan

    semantics = getattr(args, "semantics", "legacy-v1")
    if needs_plan(ops) or semantics != "legacy-v1":
        if source_exists:
            _check_size(source, read_fmt)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with TemporaryDirectory(prefix=".spreadsheet-plan-", dir=target.parent) as directory:
                completed = Path(directory) / ("result" + target.suffix)
                report = execute_plan(
                    source if source_exists else None,
                    completed,
                    ops,
                    sheet=args.sheet,
                    delimiter=args.delimiter,
                    encoding=args.encoding,
                    semantics=semantics,
                )
                atomic_write(target, lambda temporary: shutil.copyfile(completed, temporary))
            return _ok("write", target, {}, report)
        except SpreadsheetError as error:
            raise CliError(error.code, error.message) from None
    sheet_ops = [op for op in ops if op.get("op") in _SHEET_LEVEL_OPS]
    data_ops = [op for op in ops if op.get("op") not in _SHEET_LEVEL_OPS]
    if sheet_ops and write_fmt == "csv":
        raise CliError(
            "UNSUPPORTED_FORMAT",
            "apply_style/add_chart/add_conditional_format/add_data_validation/set_cell_comment ne sont disponibles que pour les fichiers .xlsx",
        )
    if read_fmt is not None and read_fmt != write_fmt:
        _check_size(source, read_fmt)
        _, headers, rows = _read_table_full(source, args.sheet)
        table = TableData(headers, rows)
        for op in data_ops:
            table.apply_op(op)
        serialization = _write_table_new(
            target,
            write_fmt,
            table.headers,
            table.rows,
            args.sheet or "Feuille1",
            delimiter=args.delimiter,
            encoding=args.encoding,
        )
        if sheet_ops:
            openpyxl = _import_openpyxl()
            wb = openpyxl.load_workbook(str(target))
            ws = wb[args.sheet] if args.sheet and args.sheet in wb.sheetnames else wb.active
            try:
                _dispatch_sheet_ops(ws, table.headers, len(table.rows), sheet_ops)
                atomic_write(target, lambda tmp: wb.save(str(tmp)))
            finally:
                wb.close()
        meta = {"format": write_fmt, "rows_total": len(table.rows), "columns_total": len(table.headers)}
        if serialization is not None:
            meta["value_serialization"] = serialization
        meta.update(table.mesures)
        return _ok("write", target, {}, meta)
    fmt = write_fmt
    if source_exists:
        _check_size(source, fmt)
    if fmt == "csv":
        headers, rows = _read_csv_all(source) if source_exists else ([], [])
        table = TableData(headers, rows)
        for op in data_ops:
            table.apply_op(op)
        _write_csv_all(target, table.headers, table.rows, args.delimiter, args.encoding)
        meta = {"format": "csv", "rows_total": len(table.rows), "columns_total": len(table.headers)}
        meta.update(table.mesures)
        return _ok("write", target, {}, meta)
    openpyxl = _import_openpyxl()
    wb, ws = _open_target_sheet(openpyxl, source if source_exists else target, args.sheet)
    sheet_name = ws.title

    def source_value(cell):
        return (
            _SourceFormula(cell.value)
            if cell.data_type == "f" and isinstance(cell.value, str)
            else cell.value
        )

    rows_iter = ws.iter_rows()
    headers = [source_value(cell) for cell in next(rows_iter, ())]
    rows = [[source_value(cell) for cell in row] for row in rows_iter]
    table = TableData(headers, rows)
    for op in data_ops:
        table.apply_op(op)
    if ws.max_row and ws.max_row > 0:
        ws.delete_rows(1, ws.max_row)
    conversions = {}
    if table.headers:
        _append_literal_row(ws, table.headers, conversions, section="headers")
    for row in table.rows:
        _append_literal_row(ws, row, conversions)
    _dispatch_sheet_ops(ws, table.headers, len(table.rows), sheet_ops)
    try:
        atomic_write(target, lambda tmp: wb.save(str(tmp)))
    finally:
        wb.close()
    meta = {
        "format": "xlsx",
        "sheet": sheet_name,
        "rows_total": len(table.rows),
        "columns_total": len(table.headers),
    }
    serialization = _serialization_receipt(conversions)
    if serialization is not None:
        meta["value_serialization"] = serialization
    meta.update(table.mesures)
    return _ok("write", target, {}, meta)


def cmd_write(args):
    """Stage the whole batch, including format conversion and worksheet styling."""
    source = resolve_write_path(args.path)
    target = (
        resolve_path(args.output, must_exist=False, prefer_dir=OUTPUT_DIR_NAME) if args.output else source
    )
    if target.exists() and not args.overwrite:
        raise CliError("WRITE_REFUSED_NO_OVERWRITE", f"le fichier cible existe déjà : {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".document-write-", dir=target.parent) as directory:
        staged = Path(directory) / target.name
        if target.exists():
            shutil.copyfile(target, staged)
        request = copy(args)
        request.path, request.output, request.overwrite = str(source), str(staged), True
        result = _write_document(request)
        atomic_write(target, lambda temporary: shutil.copyfile(staged, temporary))
    return dict(result, path=str(target))


def cmd_join(args):
    """Jointure entre deux fichiers CSV/Excel (inner/left/right/outer), sortie     vers un troisième fichier neuf. Index de hachage sur la clé droite (pas de     tri, pas de coût quadratique) ; les deux fichiers entiers tiennent en     mémoire, bornés par les mêmes plafonds que le reste du CLI (_MAX_*_BYTES)."""
    left_path = resolve_path(args.path, must_exist=True, prefer_dir=INPUT_DIR_NAME)
    right_path = resolve_path(args.right, must_exist=True, prefer_dir=INPUT_DIR_NAME)
    output_path = resolve_path(args.output, must_exist=False, prefer_dir=OUTPUT_DIR_NAME)
    if not left_path.exists():
        raise CliError("FILE_NOT_FOUND", f"fichier introuvable : {left_path}")
    if not right_path.exists():
        raise CliError("FILE_NOT_FOUND", f"fichier introuvable : {right_path}")
    if output_path.exists() and (not args.overwrite):
        raise CliError(
            "WRITE_REFUSED_NO_OVERWRITE",
            f"le fichier cible existe déjà : {output_path} — relancer avec overwrite=true pour l'écraser",
        )
    if args.how not in ("inner", "left", "right", "outer"):
        raise CliError(
            "INVALID_OPERATION",
            f"jointure inconnue : {args.how} — valeurs valides : inner, left, right, outer",
        )
    _, left_headers, left_rows = _read_table_full(left_path, args.left_sheet)
    _, right_headers, right_rows = _read_table_full(right_path, args.right_sheet)
    if args.left_key not in left_headers:
        raise CliError("INVALID_OPERATION", f"colonne de jointure inconnue à gauche : {args.left_key}")
    if args.right_key not in right_headers:
        raise CliError("INVALID_OPERATION", f"colonne de jointure inconnue à droite : {args.right_key}")
    left_wanted = [c.strip() for c in args.left_columns.split(",")] if args.left_columns else None
    right_wanted = [c.strip() for c in args.right_columns.split(",")] if args.right_columns else None
    left_sel = _resolve_columns(left_headers, left_wanted)
    right_sel = _resolve_columns(right_headers, right_wanted)
    out_left_headers = [left_headers[i] for i in left_sel] if left_sel else list(left_headers)
    out_right_headers_raw = [right_headers[i] for i in right_sel] if right_sel else list(right_headers)

    def _dedupe_name(candidate, used):
        if candidate not in used:
            return candidate
        n = 2
        while f"{candidate}_{n}" in used:
            n += 1
        return f"{candidate}_{n}"

    used_names = set(out_left_headers)
    out_right_headers = []
    for name in out_right_headers_raw:
        candidate = f"{args.right_prefix}{name}" if args.right_prefix else name
        if candidate in used_names:
            candidate = f"right_{name}"
        candidate = _dedupe_name(candidate, used_names)
        used_names.add(candidate)
        out_right_headers.append(candidate)
    out_headers = out_left_headers + out_right_headers

    def _project(row, sel):
        return [row[i] if i < len(row) else None for i in sel] if sel else list(row)

    def _is_null_key(v):
        return v is None or v == ""

    right_key_idx = right_headers.index(args.right_key)
    right_index = {}
    right_null_rows = []
    for row in right_rows:
        key = row[right_key_idx] if right_key_idx < len(row) else None
        if _is_null_key(key):
            right_null_rows.append(row)
        else:
            right_index.setdefault(key, []).append(row)
    left_key_idx = left_headers.index(args.left_key)
    left_nulls = [None] * len(out_left_headers)
    right_nulls = [None] * len(out_right_headers)
    matched_right_keys = set()
    out_rows = []
    for lrow in left_rows:
        key = lrow[left_key_idx] if left_key_idx < len(lrow) else None
        matches = right_index.get(key, []) if not _is_null_key(key) else []
        if matches:
            matched_right_keys.add(key)
            for rrow in matches:
                out_rows.append(_project(lrow, left_sel) + _project(rrow, right_sel))
        elif args.how in ("left", "outer"):
            out_rows.append(_project(lrow, left_sel) + right_nulls)
    if args.how in ("right", "outer"):
        for key, matches in right_index.items():
            if key in matched_right_keys:
                continue
            for rrow in matches:
                out_rows.append(left_nulls + _project(rrow, right_sel))
        for rrow in right_null_rows:
            out_rows.append(left_nulls + _project(rrow, right_sel))
    from harness.spreadsheets.joins import bind_key_values, key_value_status, measure_join

    relationship = measure_join(
        left_rows,
        right_rows,
        left_key_idx,
        right_key_idx,
        left_key=args.left_key,
        right_key=args.right_key,
        how=args.how,
        output_rows=len(out_rows),
    )
    bind_key_values(
        relationship,
        key_value_status(left_path, args.left_sheet, left_key_idx, left_rows),
        key_value_status(right_path, args.right_sheet, right_key_idx, right_rows),
    )
    out_fmt = _detect_format(output_path)
    serialization = _write_table_new(
        output_path,
        out_fmt,
        out_headers,
        out_rows,
        args.output_sheet,
        delimiter=args.delimiter,
        encoding=args.encoding,
    )
    meta = {
        "how": args.how,
        "rows_total": len(out_rows),
        "columns_total": len(out_headers),
        "left_rows": len(left_rows),
        "right_rows": len(right_rows),
    }
    meta["relationship_observation"] = relationship
    if relationship.get("limitations"):
        meta["limitations"] = list(relationship["limitations"])
    if serialization is not None:
        meta["value_serialization"] = serialization
    return _ok("join", output_path, {}, meta)


def cmd_export(args):
    """Serialize a complete trusted query result into one document."""
    target = resolve_path(args.path, must_exist=False, prefer_dir=OUTPUT_DIR_NAME)
    if target.exists() and (not args.overwrite):
        raise CliError(
            "WRITE_REFUSED_NO_OVERWRITE",
            f"le fichier cible existe déjà : {target} — relancer avec overwrite=true pour l'écraser",
        )
    data_file = Path(args.data_file)
    if not data_file.exists():
        raise CliError("FILE_NOT_FOUND", f"fichier de données intermédiaire introuvable : {data_file}")
    try:
        payload = json.loads(data_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CliError("PARSE_ERROR", f"fichier de données intermédiaire invalide : {exc}") from exc
    headers = payload.get("headers") or []
    rows = payload.get("rows") or []
    if payload.get("encoding") == "query-values-v1":
        from harness.compat.query_broker import decode

        rows = decode(rows)
    style_kwargs = None
    if args.theme or args.title:
        style_kwargs = {"theme": args.theme or "bleu", "title": args.title or None}
    serialization = _write_table_new(
        target,
        args.format,
        headers,
        rows,
        args.sheet,
        style_kwargs,
        delimiter=args.delimiter,
        encoding=args.encoding,
    )
    meta = {
        "format": args.format,
        "sheet": args.sheet or None,
        "rows_total": len(rows),
        "columns_total": len(headers),
    }
    if serialization is not None:
        meta["value_serialization"] = serialization
    return _ok("export", target, {}, meta)


_COMMANDS = {
    "inspect": cmd_inspect,
    "read": cmd_read,
    "search": cmd_search,
    "write": cmd_write,
    "join": cmd_join,
    "export": cmd_export,
}
