"""Named document capabilities over one isolated engine and a trusted query port."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.core import Failure, Result
from harness.results.query_errors import QueryFailure, failure_code, MESSAGES

from .errors import CliError
from .execution import DocumentExecution, render_text
from .paths import INPUT_DIR_NAME, OUTPUT_DIR_NAME, resolve_path, resolve_write_path, atomic_write

TOOLS = frozenset(
    {"file_inspect", "file_read", "file_search", "file_write", "file_join", "export_query_to_file"}
)
_MAX_OPERATIONS_BYTES = 1_048_576
_MAX_EXPORT_BYTES = 64 * 1024 * 1024


def _resolved(name, arguments, workspace):
    values = dict(arguments)
    for field in ("path", "right", "output", "ops_file"):
        raw = values.get(field)
        if not raw:
            continue
        if field == "ops_file":
            path = Path(raw)
            if ".." in path.parts:
                raise CliError("INVALID_OPERATION", "Le plan doit rester dans son périmètre autorisé.")
            path = path if path.is_absolute() else workspace / path
        elif field == "path" and name == "file_write":
            path = resolve_write_path(raw, root=workspace)
        else:
            output = field == "output" or field == "path" and name == "export_query_to_file"
            path = resolve_path(
                raw,
                must_exist=not output,
                prefer_dir=OUTPUT_DIR_NAME if output else INPUT_DIR_NAME,
                root=workspace,
            )
        values[field] = str(path)
    return values


def _flags(arguments, names):
    flags = []
    for name in names:
        value = arguments.get(name)
        if value is None or value == "":
            continue
        flag = "--" + name.replace("_", "-")
        if isinstance(value, bool):
            if value:
                flags.append(flag)
        else:
            flags.extend((flag, str(value)))
    return flags


def _write_json(path, payload, maximum):
    size = 0
    with path.open("w", encoding="utf-8") as stream:
        for part in json.JSONEncoder(ensure_ascii=False, allow_nan=False).iterencode(payload):
            size += len(part.encode("utf-8"))
            if size > maximum:
                raise CliError("FILE_TOO_LARGE", "Le résultat dépasse la taille admise pour cette opération.")
            stream.write(part)


def _query_export(execution, args, query_executor):
    target = Path(args["path"])
    fmt = args.get("format", "csv")
    if fmt not in ("csv", "xlsx"):
        raise CliError("INVALID_OPERATION", "Le format doit être csv ou xlsx.")
    expected = {".csv": "csv", ".tsv": "csv", ".xlsx": "xlsx", ".xls": "xlsx"}.get(target.suffix.lower())
    if expected is not None and expected != fmt:
        raise CliError("FORMAT_MISMATCH", "Le format demandé ne correspond pas à l’extension du fichier.")
    maximum = args.get("max_rows", 50_000)
    if type(maximum) is not int or maximum < 1 or maximum > 5_000_000:
        raise CliError("ROW_LIMIT", "Le nombre de lignes demandé dépasse les limites du service.")
    if maximum > 500_000 and not args.get("confirm_large_export", False):
        raise CliError("ROW_LIMIT", "Un export de plus de 500 000 lignes doit être demandé explicitement.")
    if target.exists() and not args.get("overwrite", False):
        raise CliError("WRITE_REFUSED_NO_OVERWRITE", "Le fichier cible existe déjà.")
    if query_executor is None:
        raise QueryFailure("query_unsupported")
    source = args.get("db", "dwh")
    columns, rows, truncated = execution.observe_export(query_executor)(args["sql"], source, max_rows=maximum)
    if fmt == "csv":
        from .io import _write_csv_body

        atomic_write(
            target,
            lambda temporary: _write_csv_body(
                temporary, columns, rows, args.get("delimiter", ","), args.get("encoding", "utf-8")
            ),
        )
        execution.payload = {
            "command": "export",
            "path": str(target),
            "data": {},
            "meta": {"format": "csv", "sheet": None},
        }
    else:
        # The same closed scalar codec as connector receipts preserves decimals,
        # dates and literal strings. The child receives data, never credentials.
        from harness.compat.query_broker import encode

        with TemporaryDirectory(prefix="data-explorer-export-") as directory:
            data = Path(directory) / "rows.json"
            _write_json(
                data,
                {"headers": columns, "rows": encode(rows), "encoding": "query-values-v1"},
                _MAX_EXPORT_BYTES,
            )
            extra = [
                "--data-file",
                str(data),
                "--format",
                fmt,
                *_flags(args, ("sheet", "theme", "title", "overwrite")),
            ]
            execution.run("export", str(target), extra, 180)
            if execution.failure:
                return
    summary = f"Export {fmt.upper()} — {len(rows)} ligne(s), {len(columns)} colonne(s) — {target}"
    if args.get("sheet") and fmt == "xlsx":
        summary += "\nFeuille : " + args["sheet"]
    summary += "\ntruncated: " + str(bool(truncated)).lower()
    if truncated:
        summary += "\nLe fichier contient uniquement la fenêtre de résultat exportée."
    return summary


def call(name, arguments, workspace, query_executor=None):
    """Execute after runtime authorization; writes use the caller's publication boundary."""
    if name not in TOOLS:
        return Result(ok=False, error=Failure("unknown_tool", "Outil document inconnu."))
    try:
        root = Path(workspace).resolve()
        args = _resolved(name, arguments, root)
        execution = DocumentExecution(name, args, root)
        if name == "export_query_to_file":
            text = _query_export(execution, args, query_executor)
        else:
            command = name.removeprefix("file_")
            names = {
                "inspect": ("sheet", "encoding"),
                "read": ("sheet", "encoding", "columns", "limit", "offset"),
                "search": ("query", "sheet", "encoding", "column", "limit"),
                "write": ("sheet", "output", "overwrite", "create", "delimiter", "encoding"),
                "join": (
                    "right",
                    "output",
                    "left_key",
                    "right_key",
                    "how",
                    "left_sheet",
                    "right_sheet",
                    "output_sheet",
                    "left_columns",
                    "right_columns",
                    "right_prefix",
                    "overwrite",
                    "delimiter",
                    "encoding",
                ),
            }[command]
            flags = _flags(args, names)
            if command == "write":
                if args.get("ops_json") and args.get("ops_file"):
                    raise CliError("INVALID_OPERATION", "ops_json et ops_file sont mutuellement exclusifs.")
                if args.get("ops_file"):
                    with Path(args["ops_file"]).open("rb") as source:
                        raw = source.read(_MAX_OPERATIONS_BYTES + 1)
                else:
                    raw = (args.get("ops_json") or "[]").encode("utf-8")
                if len(raw) > _MAX_OPERATIONS_BYTES:
                    raise CliError("INVALID_OPERATION", "Le plan dépasse la limite de 1 Mio.")
                with TemporaryDirectory(prefix="data-explorer-operations-") as directory:
                    plan = Path(directory) / "operations.json"
                    plan.write_bytes(raw)
                    text = execution.run(command, args["path"], ["--ops-file", str(plan), *flags], 60)
            else:
                text = execution.run(command, args["path"], flags, 60 if command == "join" else 30)
        if execution.failure:
            return Result(ok=False, error=Failure(execution.failure["code"], execution.failure["message"]),
                backend_diagnostic=execution.backend_diagnostic)
        receipt = execution.result(text or "")
        if receipt is None:
            return Result(
                ok=False,
                error=Failure("FILE_WORKER_PROTOCOL", "Le document ne possède pas de résultat vérifiable."),
            )
        if not receipt.get("text"):
            receipt["text"] = render_text(receipt)
        return Result(ok=True, data=receipt)
    except CliError as error:
        return Result(ok=False, error=Failure(error.code, error.message))
    except QueryFailure as error:
        code = failure_code(error)
        return Result(ok=False, error=Failure(code, MESSAGES[code]))
    except (ValueError, TypeError, UnicodeError):
        return Result(
            ok=False, error=Failure("INVALID_OPERATION", "La demande de traitement du fichier est invalide.")
        )
    except OSError:
        return Result(
            ok=False,
            error=Failure("FILE_WORKER_UNAVAILABLE", "Le fichier ou son emplacement est indisponible."),
        )
