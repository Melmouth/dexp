"""Presentation facts projected from the actual runtime register, never model text."""

from __future__ import annotations

import json
import math
from pathlib import Path
import sqlite3
from harness.persistence import connect, is_postgres
import threading
import time
import re
from contextvars import ContextVar
from copy import deepcopy

from harness.core import Failure, Result, StoreError
from harness.core.store import redact

from .native_events import project_mcp_result
from .tool_labels import tool_label


_READER_NAMES = frozenset(
    {
        "harness_read_result",
        "harness.read_result",
        "mcp__harness__harness_read_result",
        "mcp__harness.harness_read_result",
        "harness.harness_read_result",
    }
)


_FAILURE_MESSAGES = {
    "invalid_arguments": "Les paramètres transmis à cet outil ne correspondent pas à son contrat.",
    "unknown_capability": "Cet outil ne fait pas partie des capacités disponibles.",
    "permission_denied": "Les droits actuels ne permettent pas cette opération.",
    "access_denied": "Les droits actuels ne permettent pas d’accéder à cette ressource.",
    "authorization_denied": "Cette opération n’est pas autorisée dans ce parcours.",
    "authorization_context_required": "Cette opération nécessite un accord explicite.",
    "authorization_invalid": "L’autorisation de cette opération ne peut pas être vérifiée.",
    "authorization_scope_mismatch": "Le contenu de l’opération a changé depuis sa validation.",
    "idempotency_required": "Cette modification ne possède pas les garanties nécessaires pour éviter un doublon.",
}


def tool_failure_presentation_payload(payload):
    """Give receipt-less failures a safe diagnostic, also when replaying old events.

    Admission rejects precede execution and have no calls row. Their private
    validation body must not be reconstructed from provider traces or arguments.
    """
    if not isinstance(payload, dict) or not (
        payload.get("status") == "failed" or payload.get("error") is True
    ):
        return payload
    details = payload.get("details")
    result = details.get("result") if isinstance(details, dict) else None
    error = result.get("error") if isinstance(result, dict) else None
    code = (
        payload.get("error_code")
        or payload.get("code")
        or (error.get("code") if isinstance(error, dict) else None)
    )
    if not isinstance(code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
        code = "operation_failed"
    projected = {**payload, "error_code": code}
    if details is None:
        projected["details"] = {
            "result": {
                "ok": False,
                "error": {
                    "code": code,
                    "message": _FAILURE_MESSAGES.get(
                        code,
                        "Cette opération a échoué. Le diagnostic est conservé dans le registre du service.",
                    ),
                },
            }
        }
    return projected


def reader_presentation_result(result):
    """Only a reading receipt reaches the UI; the model retains the full page."""
    if not isinstance(result, dict):
        result = {}
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    summary = {"kind": "stored_result_read"}
    for key in ("returned", "selection_size"):
        value = data.get(key)
        if type(value) is int and value >= 0:
            summary[key] = value
    for key in ("complete", "content_deferred", "source_reexecuted", "freshness_rechecked"):
        if type(data.get(key)) is bool:
            summary[key] = data[key]
    error = result.get("error")
    if isinstance(error, dict):
        error = {
            "code": error.get("code"),
            "message": "La lecture du résultat enregistré a échoué.",
            "retryable": error.get("retryable") is True,
        }
    return {
        **{key: result[key] for key in ("ok", "cached", "replayed") if key in result},
        "data": summary,
        "error": error,
        "warnings": [],
    }


def reader_presentation_payload(payload):
    """Sanitize current and historical reading activities, including old envelopes."""
    if not isinstance(payload, dict) or payload.get("name") not in _READER_NAMES:
        return payload
    keep = (
        "activity_id",
        "group_id",
        "parent_id",
        "status",
        "error",
        "error_code",
        "code",
        "origin",
        "authority",
        "duration_ms",
        "first_sequence",
        "replayed",
        "counts_as_operation",
        "observed_status",
        "late_result",
        "terminal_sequence",
        "task_status",
    )
    result = {key: payload[key] for key in keep if key in payload}
    result.update(name="harness_read_result", server="harness", label=tool_label("harness.read_result"))
    details = payload.get("details")
    if isinstance(details, dict) and isinstance(details.get("result"), dict):
        result["details"] = {"arguments": {}, "result": reader_presentation_result(details["result"])}
    return result


def safe_details(value):
    value = redact(value)

    def clean(item, depth=0):
        if depth > 12:
            return "[Contenu imbriqué non affiché]"
        if isinstance(item, dict):
            secret_keys = {
                "token",
                "id_token",
                "cookie",
                "cookies",
                "private_key",
                "credentials",
                "credential",
            }
            return {
                str(key): "[REDACTED]" if str(key).lower() in secret_keys else clean(val, depth + 1)
                for key, val in item.items()
                if str(key).lower() not in {"traceback", "stack", "environment", "env", "configuration"}
            }
        if isinstance(item, list):
            return [clean(val, depth + 1) for val in item]
        if isinstance(item, str):
            item = re.sub(r"([A-Za-z][A-Za-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@", r"\1[REDACTED]@", item)
            return re.sub(r'\bBearer\s+[^\s"\'<>]+', "Bearer [REDACTED]", item, flags=re.IGNORECASE)
        return item

    result = clean(value)
    size = len(json.dumps(result, ensure_ascii=False).encode())
    return (
        result
        if size <= 32_000
        else {
            "content_state": "too_large",
            "bytes": size,
            "message": "Le détail de cette opération dépasse la fenêtre de présentation.",
        }
    )


class RuntimeProjection:
    event_topics = frozenset(
        {"call.started", "call.rejected", "call.completed", "call.failed", "call.replayed"}
    )

    def __init__(
        self,
        product_store,
        runtime,
        binding,
        *,
        artifact_root=None,
        durable=False,
        validate_authority=None,
        commit_authority=None,
    ):
        self.store = product_store
        self.runtime = runtime
        self.binding = binding
        self.artifact_root = Path(artifact_root).resolve() if artifact_root is not None else None
        self._started = {}
        self._lock = threading.RLock()
        self.durable = durable
        self.consumer = None
        if durable and not callable(validate_authority):
            raise ValueError("Durable projection requires current backend authority validation")
        self.validate_authority = validate_authority
        self.commit_authority = commit_authority
        self.authority_scope = None
        self._authority = ContextVar("projection_current_authority", default=(None, {}))
        self._planning = ContextVar("projection_frame_plan", default=None)
        from .store import fingerprint

        self.consumer_id = "presentation:" + fingerprint(
            {
                key: binding.get(key)
                for key in ("runtime_scope", "workspace_id", "session_id", "task_id", "user_id")
            }
        )

    def authorize_run(self, run_id):
        from .store import fingerprint, ProductError

        scope = fingerprint(
            {"tenant": self.binding.get("tenant_id", "default"), "workspace": self.binding["workspace_id"]}
        )
        # The composition root supplies the actual tenant scope explicitly.
        scope = self.binding.get("runtime_scope", scope)
        owner = self.store.authorize_runtime_run(scope, run_id, self.binding)
        if any(
            owner[key] != self.binding[field]
            for key, field in (
                ("task_id", "task_id"),
                ("session_id", "session_id"),
                ("actor_user_id", "user_id"),
            )
        ):
            raise ProductError(
                "projection_scope_denied", "Cette restitution appartient à une autre demande.", 403
            )
        self.store.authorize_session(self.binding["session_id"], self.binding["user_id"])

    def attach(self):
        if not self.durable:
            self.runtime.subscribe("*", self)
            return self
        self.consumer = self.runtime.subscribe(
            "*", self, consumer_id=self.consumer_id, authorize_run=self.authorize_run
        )
        self.runtime.recover_projections = self.recover
        return self

    def recover(self, run_ids=None):
        if not self.durable or self.consumer is None:
            return 0
        self.validate_authority(None, {})
        if run_ids is None:
            with self.store.read_db() as db:
                rows = db.execute(
                    """SELECT run_id FROM product_runtime_runs WHERE session_id=?
                    AND task_id=? AND actor_user_id=? ORDER BY created_at,run_id""",
                    (self.binding["session_id"], self.binding["task_id"], self.binding["user_id"]),
                ).fetchall()
            run_ids = [row["run_id"] for row in rows]
        return sum(self.consumer.replay(run_id) for run_id in run_ids)

    def _emit(self, kind, payload, *, private=False):
        plan = self._planning.get()
        if plan is not None:
            plan["frames"].append((kind, payload, private))
            return None
        if self.validate_authority:
            self.validate_authority(*self._authority.get())
        return self.store.event(
            self.binding["session_id"],
            kind,
            payload,
            self.binding["task_id"],
            audience=self.binding["user_id"] if private else None,
        )

    def _activity(self, event, name):
        identity = event.get("call_id") or "event:" + str(event["sequence"])
        label = tool_label(name)
        if hasattr(self.store, "knowledge_authority"):
            if name in ("legacy.doc_add", "data.annotate"):
                label = "Proposer une annotation métier"
            elif name in ("legacy.km_add", "data.relate"):
                label = "Proposer une relation métier complète"
        return {
            "activity_id": "activity:" + self.binding["task_id"] + ":" + identity,
            "group_id": "task:" + self.binding["task_id"],
            "parent_id": None,
            "server": "harness",
            "name": name.removeprefix("legacy.").replace(".", "_"),
            "label": label,
            "origin": "runtime",
            "authority": "runtime",
        }

    def _receipt(self, call_id):
        if not isinstance(call_id, str):
            return None
        path = Path(self.runtime.store.path)
        if not path.is_file() and not is_postgres(path):
            return None
        with connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT id,run_id,capability,arguments,started_at,finished_at FROM calls WHERE id=?",
                (call_id,),
            ).fetchone()
            if row is None:
                return None
            arguments = json.loads(row["arguments"])
            if self.validate_authority:
                self.validate_authority(row["capability"], arguments)
            receipt = db.execute("SELECT result FROM calls WHERE id=?", (call_id,)).fetchone()
        if receipt is None or not receipt["result"]:
            return None
        if self.validate_authority:
            self.validate_authority(row["capability"], arguments)
        return {**dict(row), "arguments": arguments, "result": json.loads(receipt["result"])}

    def _sources(self, receipt):
        if not receipt["result"].get("ok"):
            return
        data = receipt["result"].get("data")
        candidates = set()
        complete = True
        maximum, budget = 100, 64 * 1024

        def add(resource):
            nonlocal complete
            if resource in candidates:
                return
            if len(candidates) >= maximum:
                complete = False
                return
            candidates.add(resource)

        def visit(value, depth=0):
            nonlocal complete
            if depth > 10:
                complete = False
                return
            if isinstance(value, dict):
                for key, child in value.items():
                    if (
                        key in ("resource", "source_resource", "target_resource")
                        and isinstance(child, str)
                        or key in ("id", "source", "target")
                        and isinstance(child, str)
                        and child.startswith("data://")
                    ):
                        add(child)
                    elif key == "resources" and isinstance(child, list):
                        if len(child) > maximum:
                            complete = False
                        for resource in child[:maximum]:
                            if isinstance(resource, str):
                                add(resource)
                    elif isinstance(child, (dict, list)):
                        visit(child, depth + 1)
            elif isinstance(value, list):
                if len(value) > maximum:
                    complete = False
                for child in value[:maximum]:
                    visit(child, depth + 1)

        visit(data)
        service = getattr(self.runtime, "data_service", None)
        if service is None:
            return
        sources = []
        for resource in sorted(candidates):
            try:
                _, namespace, name, row = service._resource(resource)
            except (ValueError, PermissionError):
                continue
            sources.append(
                {
                    "label": ".".join(filter(None, (row["source"], namespace, name))),
                    "resource": resource,
                    "detail": row["kind"],
                }
            )
        if sources:
            from .store import encode

            def payload(selected, truncated):
                return {
                    "sources": selected,
                    "sources_truncated": truncated,
                    "sources_cap": maximum,
                    "sources_total_known": complete,
                    "sources_total": len(sources) if complete else None,
                }

            selected = []
            for source in sources:
                # False occupies one more byte than True, keeping the final
                # envelope within budget whichever truncation flag applies.
                if len(encode(payload([*selected, source], False)).encode()) > budget:
                    break
                selected.append(source)
            self._emit("sources", payload(selected, not complete or len(selected) < len(sources)))

    def _artifact(self, receipt):
        plan = self._planning.get()
        if plan is not None:
            plan["deferred"].append(lambda: self._artifact(receipt))
            return
        repository = getattr(self.store, "artifacts", None)
        result = receipt["result"]
        if (
            repository is None
            or self.artifact_root is None
            or not result.get("ok")
            or receipt["capability"]
            not in {"legacy.file_write", "legacy.file_join", "legacy.export_query_to_file", "document.render"}
        ):
            return
        data = result.get("data") or {}
        if isinstance(data.get("artifact"), dict):
            # The document repository already committed its ready event with
            # the verified publication.
            return
        # A replay may recover a legacy export whose bytes were produced but
        # could not be mirrored. Ready receipts need no new publication event.
        with self.store.read_db() as db:
            published = db.execute(
                """SELECT 1 FROM private_artifacts
                WHERE session_id=? AND receipt_key=? AND status='ready'""",
                (self.binding["session_id"], receipt["id"]),
            ).fetchone()
        if published:
            return
        publication = data.get("publication", data)
        if not isinstance(publication, dict) or not isinstance(publication.get("path"), str):
            self._emit(
                "artifact.unavailable",
                {"message": "Le document produit ne possède pas de référence vérifiable."},
            )
            return
        raw = Path(publication["path"])
        target = (self.artifact_root / raw).resolve()
        if raw.is_absolute() or not target.is_relative_to(self.artifact_root) or target.is_symlink():
            self._emit(
                "artifact.unavailable",
                {"message": "Le document ne peut pas être publié depuis cette destination."},
            )
            return
        try:
            import os, stat, hashlib

            fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError("Expected regular artifact")
                content = stream.read(repository.maximum + 1)
            if (
                len(content) > repository.maximum
                or publication.get("sha256") != hashlib.sha256(content).hexdigest()
            ):
                raise ValueError("Artifact receipt mismatch")
            repository.publish(
                self.binding["session_id"],
                self.binding["user_id"],
                target.name,
                content,
                receipt["id"],
                task_id=self.binding["task_id"],
                path=raw.as_posix(),
            )
        except Exception:
            # The source action's verified receipt remains intact. Failure to
            # mirror its bytes is reported separately, never as a fake download.
            self._emit(
                "artifact.unavailable",
                {"message": "Le document a été produit, mais sa mise à disposition a échoué."},
            )

    def __call__(self, event):
        if self.durable and self.authority_scope is not None:
            with self.authority_scope():
                return self._deliver(event)
        return self._deliver(event)

    def _deliver(self, event):
        if self.durable:
            from contextlib import nullcontext
            from .projection_delivery import delivery_scope, completion_receipt, existing, record

            self.authorize_run(event["run_id"])
            self.validate_authority(None, {})
            complete = completion_receipt(self.consumer_id, self.binding, event)
            with self.store.read_db() as db:
                if existing(db, complete) is not None:
                    return
            name = event.get("payload", {}).get("capability")
            arguments = {}
            identifier = event.get("payload", {}).get("original_call_id") or event.get("call_id")
            if identifier:
                with self.runtime.store._lock:
                    row = self.runtime.store._connection.execute(
                        "SELECT capability,arguments FROM calls WHERE id=?", (identifier,)
                    ).fetchone()
                if row:
                    name, arguments = row["capability"], json.loads(row["arguments"])
                elif event.get("topic") == "call.rejected":
                    name = None
            token = self._authority.set((name, arguments))
            try:
                authority = getattr(self.store, "knowledge_authority", None)
                admin = getattr(authority, "admin", None)
                plan = {"frames": [], "deferred": []}
                planning = self._planning.set(plan)
                try:
                    with admin.evaluation() if admin is not None else nullcontext():
                        proof = self.validate_authority(name, arguments)
                        self._project(event)
                finally:
                    self._planning.reset(planning)
                from .read_evaluation import fresh

                with fresh(), self.store.db() as db:
                    if self.store.is_postgres:
                        db.lock_resources(
                            [("registry", "product-administration"), ("identity", self.binding["user_id"])],
                            shared=True,
                        )
                    if self.commit_authority:
                        self.commit_authority(proof, name, arguments)
                    else:
                        self.validate_authority(name, arguments)
                    if existing(db, complete) is not None:
                        return
                    with delivery_scope(self.consumer_id, self.binding, event):
                        last = None
                        for kind, payload, private in plan["frames"]:
                            last = self.store._event(
                                db,
                                self.binding["session_id"],
                                kind,
                                payload,
                                self.binding["task_id"],
                                audience=self.binding["user_id"] if private else None,
                            )
                        if last is not None:
                            record(db, complete, last, self.store.clock())
                for deferred in plan["deferred"]:
                    self.validate_authority(name, arguments)
                    deferred()
                return
            finally:
                self._authority.reset(token)
        return self._project(event)

    def _project(self, event):
        topic = event["topic"]
        payload = event["payload"]
        name = payload.get("capability", "")
        if topic not in ("call.started", "call.rejected", "call.completed", "call.failed", "call.replayed"):
            return
        from harness.knowledge import PROPOSAL_NAMES

        private = name in PROPOSAL_NAMES
        identifiers = [v for v in (event.get("run_id"), event.get("call_id")) if isinstance(v, str) and v]
        identifiers.extend(v for v in payload.get("evidence_ids", []) if isinstance(v, str) and v)
        if identifiers:
            self._emit(
                "internal_identifiers",
                {"internal_identifiers": list(dict.fromkeys(identifiers))},
                private=private,
            )
        if topic == "call.started":
            activity = self._activity(event, name)
            with self._lock:
                sequence = self._emit("tool.started", {**activity, "status": "running"}, private=private)
                self._started[activity["activity_id"]] = (time.monotonic(), sequence)
        elif topic == "call.rejected":
            self._emit(
                "tool.failed",
                tool_failure_presentation_payload(
                    {
                        **self._activity(event, name),
                        "status": "failed",
                        "error": True,
                        "code": payload.get("code"),
                        "duration_ms": None,
                    }
                ),
                private=private,
            )
        elif topic in ("call.completed", "call.failed", "call.replayed"):
            receipt = self._receipt(payload.get("original_call_id") or event.get("call_id"))
            if receipt is None:
                self._emit(
                    "projection.unavailable", {"message": "Le reçu de cette opération est indisponible."}
                )
                return
            result = receipt["result"]
            tool_name = receipt["capability"].removeprefix("legacy.").replace(".", "_")
            activity = self._activity(event, receipt["capability"])
            with self._lock:
                started = self._started.pop(activity["activity_id"], None)
            first, last = receipt.get("started_at"), receipt.get("finished_at")
            valid_times = all(type(value) in (int, float) and math.isfinite(value) for value in (first, last))
            timing = {
                "duration_ms": 0
                if topic == "call.replayed"
                else max(0, (last - first) * 1000)
                if valid_times
                else None
            }
            if started and started[1] is not None:
                timing["first_sequence"] = started[1]
            elif topic != "call.replayed":
                with self.store.read_db() as db:
                    first = db.execute(
                        """SELECT sequence FROM events WHERE session_id=? AND task_id=?
                        AND type='tool.started' AND json_extract(payload,'$.activity_id')=? ORDER BY sequence LIMIT 1""",
                        (self.binding["session_id"], self.binding["task_id"], activity["activity_id"]),
                    ).fetchone()
                if first:
                    timing["first_sequence"] = first["sequence"]
            knowledge = getattr(self.store, "knowledge_authority", None)
            reader = receipt["capability"] == "harness.read_result"
            if reader:
                # A page can contain an authorized private comparison. It may
                # never be persisted into shared presentation history, even if
                # the conversation is shared only after this read completes.
                result = reader_presentation_result(result)
                receipt = {**receipt, "arguments": {}, "result": result}
            elif receipt["capability"] == "harness.capabilities":
                # A historical catalogue may describe contracts no longer
                # admitted for this actor. Presentation keeps the discovery
                # receipt, never a stale copy of its role-specific schemas.
                result = {**result, "data": {"kind": "capability_discovery"}, "warnings": []}
                receipt = {**receipt, "arguments": {}, "result": result}
            if knowledge is not None:
                try:
                    from .knowledge_delivery import project_delivery

                    # Presentation never persists private comparison prose, even
                    # before a future share. The internal journal stays complete.
                    result = project_delivery(
                        knowledge,
                        self.binding,
                        receipt["capability"],
                        deepcopy(receipt["arguments"]),
                        Result.from_dict(deepcopy(result)),
                        presentation=True,
                    ).to_dict()
                    receipt = {**receipt, "result": result}
                except Exception as error:
                    code = error.code if isinstance(error, StoreError) else "delivery_projection_failed"
                    failure = Failure(code, "Ce résultat ne peut pas être présenté sous les droits actuels.")
                    self._emit(
                        "tool.failed",
                        {
                            **activity,
                            **timing,
                            "status": "failed",
                            "error": True,
                            "error_code": code,
                            "details": {
                                "result": {
                                    "ok": False,
                                    "error": {"code": failure.code, "message": failure.message},
                                }
                            },
                        },
                        private=private,
                    )
                    return
            known = [result.get("run_id"), result.get("call_id"), *result.get("evidence_ids", [])]
            self._emit(
                "internal_identifiers",
                {"internal_identifiers": [v for v in known if isinstance(v, str) and v]},
                private=private,
            )
            arguments = receipt["arguments"]
            if tool_name == "file_write" and "content" in arguments:
                arguments = {key: value for key, value in arguments.items() if key != "content"}
            from .document_outputs import document_detail

            document_details = document_detail(receipt["capability"], receipt["arguments"])
            presentation_data = result.get("data")
            if document_details and isinstance(presentation_data, dict):
                presentation_data = {
                    k: v
                    for k, v in presentation_data.items()
                    if k in {"path", "format", "name", "bytes", "truncated", "next_offset"}
                }
            for kind, projected in project_mcp_result("harness", tool_name, result, arguments=arguments):
                if kind == "tool.completed":
                    self._emit(
                        "tool.failed" if projected.get("error") else kind,
                        {
                            **{k: v for k, v in projected.items() if k != "result"},
                            **activity,
                            **timing,
                            **({"document_details": True} if document_details else {}),
                            "details": safe_details(
                                {
                                    "arguments": arguments,
                                    "result": {
                                        "ok": result.get("ok"),
                                        "data": presentation_data,
                                        "error": result.get("error"),
                                    },
                                }
                            ),
                            "replayed": topic == "call.replayed",
                        },
                        private=private,
                    )
            if knowledge and result.get("ok"):
                plan = self._planning.get()
                if plan is not None:
                    plan["deferred"].append(
                        lambda: knowledge.record_dependencies(self.binding, result.get("data"))
                    )
                else:
                    knowledge.record_dependencies(self.binding, result.get("data"))
            if private and result.get("ok"):
                self._emit("knowledge.updated", {"counts_as_operation": False}, private=True)
            elif result.get("ok"):
                self._sources(receipt)
            self._artifact(receipt)
