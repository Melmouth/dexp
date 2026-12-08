"""Isolated document execution and source-bound typed receipts."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


class DocumentExecution:
    def __init__(self, name, arguments, workspace):
        self.name, self.root = name, Path(workspace).resolve()
        self.arguments = dict(arguments)
        self.semantics = self.arguments.pop("semantics", "legacy-v1") if name == "file_write" else None
        if self.semantics not in (None, "legacy-v1", "typed-v1"):
            raise ValueError("Unknown spreadsheet semantics")
        self.payload = None
        self.failure = None
        self.backend_diagnostic = None
        self.query_receipt = None
        self.executed_operations = None
        self.sources = []
        for field in ("path", "right"):
            value = self.arguments.get(field)
            if not value or name == "export_query_to_file":
                continue
            path = Path(value)
            path = (self.root / path) if not path.is_absolute() else path
            if not path.is_file() or path.is_symlink():
                continue
            try:
                relative = path.resolve().relative_to(self.root)
            except ValueError:
                raise ValueError("File receipt must remain within the admitted workspace") from None
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            self.sources.append(
                {
                    "argument": field,
                    "path": relative.as_posix(),
                    "sha256": digest,
                    "resource": "urn:harness:file:sha256:" + digest,
                }
            )

    def observe_export(self, previous):
        def fetch(sql, db="dwh", max_rows=50000, batch_size=5000):
            columns, rows, truncated = previous(sql, db, max_rows=max_rows)
            self.query_receipt = {
                "rows_total": len(rows),
                "rows_exported": len(rows),
                "columns_total": len(columns),
                "columns": list(columns),
                "truncated": bool(truncated),
                "source": db,
                "statement_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
                "population_scope": "exported_query_result",
                "source_population_total": None,
            }
            return columns, rows, truncated

        return fetch

    def run(self, command, path, extra_args, timeout):
        def fail(code, message):
            self.failure = {"code": code, "message": message}
            return f"❌ ERREUR [{command}] {code} — {message}"

        extra = list(extra_args)
        if command == "write":
            if "--ops" in extra:
                self.executed_operations = json.loads(extra[extra.index("--ops") + 1])
            elif "--ops-file" in extra:
                with open(extra[extra.index("--ops-file") + 1], "rb") as stream:
                    raw = stream.read(1_048_577)
                if len(raw) > 1_048_576:
                    raise ValueError("Executed plan is too large")
                self.executed_operations = json.loads(raw)
            extra.extend(["--semantics", self.semantics or "legacy-v1"])
        try:
            process = subprocess.run(
                [sys.executable, "-I", "-m", "harness.files.cli", command, path, *extra],
                cwd=self.root,
                env={
                    **{key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ},
                    "HARNESS_REPO_ROOT": str(self.root),
                },
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            self.backend_diagnostic = {"schema_version": 1, "component": "document_worker",
                "command": command, "reason": "timeout", "timeout_seconds": timeout}
            return fail("FILE_TIMEOUT", "Le traitement du document a dépassé le délai admis.")
        except OSError as error:
            self.backend_diagnostic = {"schema_version": 1, "component": "document_worker",
                "command": command, "reason": "launch_failed", "exception_type": type(error).__name__}
            return fail("FILE_WORKER_UNAVAILABLE", "Le moteur de documents est indisponible.")
        stdout, stderr = process.stdout or "", getattr(process, "stderr", "") or ""
        # Operator diagnostics exclude cell contents, command arguments and raw
        # stderr. Preserve exit/resource evidence without exposing document data.
        self.backend_diagnostic = {"schema_version": 1, "component": "document_worker",
            "command": command, "returncode": process.returncode,
            "stdout_bytes": len(stdout.encode('utf-8')), "stderr_bytes": len(stderr.encode('utf-8')),
            "stderr_sha256": hashlib.sha256(stderr.encode('utf-8')).hexdigest()}
        exceptions = re.findall(r'(?m)^([A-Za-z][A-Za-z0-9_]*(?:Error|Exception))(?::|$)', stderr)
        if exceptions:
            self.backend_diagnostic['exception_type'] = exceptions[-1][:80]
        if process.returncode < 0:
            self.backend_diagnostic['signal'] = -process.returncode
            return fail("FILE_WORKER_TERMINATED", "Le moteur de documents a été interrompu avant de confirmer le résultat.")
        try:
            payload = json.loads(stdout)
            if (not isinstance(payload, dict) or type(payload.get("ok")) is not bool
                    or payload.get("command") != command):
                raise ValueError()
            if not payload["ok"]:
                error = payload.get("error", {})
                if (
                    not isinstance(error, dict)
                    or not isinstance(error.get("code"), str)
                    or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", error["code"])
                    or not isinstance(error.get("message"), str)
                    or len(error["message"]) > 2048
                    or any(ord(char) < 32 or ord(char) == 127 for char in error["message"])
                ):
                    raise ValueError("Invalid file error receipt")
                diagnostic = payload.get('_worker_diagnostic')
                if isinstance(diagnostic, dict):
                    exception = diagnostic.get('exception_type')
                    limit = diagnostic.get('memory_limit_bytes')
                    if isinstance(exception, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', exception):
                        self.backend_diagnostic['exception_type'] = exception
                    if type(limit) is int and limit >= 0:
                        self.backend_diagnostic['memory_limit_bytes'] = limit
                return fail(error["code"], error["message"])
            if (
                process.returncode
                or payload.get("command") != command
                or not isinstance(payload.get("data"), dict)
                or not isinstance(payload.get("meta"), dict)
            ):
                raise ValueError()
            self.payload = payload
            self.backend_diagnostic = None
            return (
                json.dumps(payload["data"], ensure_ascii=False, indent=2)
                + "\n\nmeta: "
                + json.dumps(payload["meta"], ensure_ascii=False)
            )
        except (ValueError, TypeError):
            return fail("FILE_WORKER_PROTOCOL", "Le moteur de documents a renvoyé une réponse invalide.")

    def result(self, raw_text):
        if self.payload is None and self.query_receipt is None:
            return None
        payload = self.payload or {"command": "export", "data": {}, "meta": {}}
        value = {
            "format": "file_result",
            "text": raw_text,
            "tool": self.name,
            "command": payload["command"],
            "data": payload["data"],
            "meta": dict(payload["meta"], **(self.query_receipt or {})),
            "source_files": self.sources,
        }
        relationship = value["meta"].get("relationship_observation")
        if payload["command"] == "join" and isinstance(relationship, dict):
            from copy import deepcopy

            relationship = deepcopy(relationship)
            for side, argument in [("left", "path"), ("right", "right")]:
                sources = [source for source in self.sources if source["argument"] == argument]
                if len(sources) != 1:
                    raise ValueError("A measured file join requires both admitted source identities")
                relationship[side]["source"] = dict(sources[0])
                relationship[side]["sheet"] = self.arguments.get(side + "_sheet") or None
            output = Path(payload["path"])
            with output.open("rb") as stream:
                fingerprint = hashlib.file_digest(stream, "sha256").hexdigest()
            relationship["output"] = {
                "path": output.resolve().relative_to(self.root).as_posix(),
                "sha256": fingerprint,
                "sheet": self.arguments.get("output_sheet") or None,
            }
            value["meta"]["relationship_observation"] = relationship
        if self.semantics is not None:
            value["semantics"] = self.semantics
            value["meta"] = dict(value["meta"], semantics=self.semantics)
        if self.executed_operations is not None:
            value["meta"]["executed_operations"] = self.executed_operations
            value["meta"]["executed_plan_sha256"] = hashlib.sha256(
                json.dumps(
                    self.executed_operations, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode()
            ).hexdigest()
        # An export may append SQL coverage and truncation notices outside the
        # file CLI. Preserve that information until its producer supplies a typed
        # receipt; it must not be inferred as a measured business observation.
        if self.name == "export_query_to_file":
            value["legacy_summary"] = raw_text
        return value


def render_text(receipt):
    """Compatibility presentation is derivable; model delivery keeps typed data."""
    return receipt.get("legacy_summary") or (
        json.dumps(receipt["data"], ensure_ascii=False, indent=2)
        + "\n\nmeta: "
        + json.dumps(receipt["meta"], ensure_ascii=False)
    )
