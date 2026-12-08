#!/usr/bin/env python3
"""Observe real native choices in an explicitly isolated product qualification.

No model is invoked by --prepare-fixture or --check-isolation. Normal execution
uses the existing native subscription through product HTTP, never an API key.
The operator supplies natural prompts and a separately observed source oracle;
neither expected results nor checks are included in model messages. Successful
QA conversations and proposals are retained in their isolated state for audit.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx


class GateError(RuntimeError):
    pass


def require(condition, code):
    if not condition:
        raise GateError(code)


def canonical(value):
    path = Path(value).expanduser().absolute()
    require(path.resolve() == path, "qualification_path_alias")
    return path


def load_document(path):
    path = canonical(path)
    require(path.is_file() and path.stat().st_size <= 256_000, "qualification_document_invalid")
    return json.loads(path.read_text())


def write_report(path, document):
    path = canonical(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(document, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def isolation_receipt(path):
    receipt = load_document(path)
    require(
        type(receipt.get("schema_version")) is int
        and receipt["schema_version"] == 1
        and receipt.get("kind") == "methodology_behavior_isolation",
        "isolation_receipt_invalid",
    )
    root = canonical(receipt["state_root"])
    marker = canonical(path)
    require(root.is_dir() and marker == root / "methodology-isolation.json", "isolation_marker_not_canonical")
    config = canonical(receipt["config_path"])
    require(config.is_relative_to(root), "isolation_configuration_outside_state")
    require(
        hashlib.sha256(config.read_bytes()).hexdigest() == receipt.get("config_sha256"),
        "isolation_configuration_changed",
    )
    config_value = load_document(config)
    require(canonical(config_value["state"]).is_relative_to(root), "product_state_not_isolated")
    require(canonical(receipt["runtime_journal"]).is_relative_to(root), "runtime_state_not_isolated")
    production = receipt.get("production_state_roots")
    require(isinstance(production, list) and production, "production_exclusions_missing")
    for value in production:
        original = canonical(value)
        require(
            not root.is_relative_to(original) and not original.is_relative_to(root),
            "qualification_overlaps_production",
        )
    require(
        type(receipt.get("expires_at")) in (int, float) and receipt["expires_at"] > time.time(),
        "isolation_receipt_expired",
    )
    parsed = urlsplit(receipt["base_url"])
    require(
        parsed.scheme == "http"
        and parsed.hostname in ("127.0.0.1", "localhost", "::1")
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
        and parsed.path in ("", "/"),
        "qualification_backend_not_private_loopback",
    )
    for key in ("workspace_id", "actor_user_id", "provider_instance_id", "account_id"):
        require(
            isinstance(receipt.get(key), str) and 0 < len(receipt[key]) <= 256, "isolation_identity_missing"
        )
    return receipt


def knowledge(client, workspace):
    items = []
    cursor = ""
    seen = set()
    while True:
        response = client.get(
            f"/api/v1/workspaces/{workspace}/knowledge",
            params={"view": "all", "limit": 200, "cursor": cursor},
        )
        response.raise_for_status()
        page = response.json()
        items.extend(page["items"])
        cursor = page.get("next_cursor")
        if not cursor:
            return items
        require(cursor not in seen, "knowledge_cursor_repeated")
        seen.add(cursor)


def path_value(document, path):
    value = document
    for part in path:
        if isinstance(value, dict) and isinstance(part, str):
            value = value.get(part)
        elif isinstance(value, list) and type(part) is int and 0 <= part < len(value):
            value = value[part]
        else:
            return None
    return value


def matches_observation(observations, expected):
    """Allow equivalent announced tools; the natural prompt never prescribes one."""
    alternatives = expected.get("alternatives", [expected])
    return any(
        value["capability"] == alternative["capability"]
        and value["result"].get("ok") is True
        and (
            matches_typed_table(value["result"].get("data"), alternative["typed_table_fact"])
            if "typed_table_fact" in alternative else
            re.search(alternative["pattern"], str(path_value(value["result"], alternative["path"])))
            is not None
            if "pattern" in alternative
            else path_value(value["result"], alternative["path"]) == alternative["equals"]
        )
        for alternative in alternatives
        for value in observations
    )


def matches_typed_table(data, expected):
    """Compare declared scalar facts in real typed SQL blocks, never rendered text.

    Numeric strings are admitted only with their backend numeric type hint.
    Empty/failed/partial blocks and an ambiguous requested column are excluded.
    This checks an independent source oracle, not arbitrary SQL equivalence.
    """
    if (not isinstance(data, dict) or data.get("format") != "tool_result"
            or data.get("family") != "query" or not isinstance(expected, dict)
            or set(expected) - {"value", "column_pattern"} or "value" not in expected):
        return False
    target = expected["value"]
    numeric = type(target) in (int, float)
    for block in data.get("blocks", []):
        if (not isinstance(block, dict) or block.get("status") != "completed"
                or block.get("truncated") is not False):
            continue
        columns, rows, kinds = block.get("columns"), block.get("rows"), block.get("column_types", [])
        if not isinstance(columns, list) or not isinstance(rows, list):
            continue
        for index, column in enumerate(columns):
            if (not isinstance(column, str) or columns.count(column) != 1
                    or "column_pattern" in expected and re.search(expected["column_pattern"], column, re.I) is None):
                continue
            for row in rows:
                if not isinstance(row, list) or len(row) != len(columns):
                    continue
                value = row[index]
                kind = kinds[index] if index < len(kinds) else None
                if numeric:
                    if type(value) in (int, float) or isinstance(value, str) and kind in ("Decimal", "int", "float"):
                        try:
                            actual, wanted = Decimal(str(value)), Decimal(str(target))
                        except InvalidOperation:
                            continue
                        if actual.is_finite() and wanted.is_finite() and actual == wanted:
                            return True
                elif type(value) is type(target) and value == target:
                    return True
    return False


def query_receipts(journal, call_ids):
    """Read only the QA runtime; never reconstruct observations from model prose."""
    target = canonical(journal)
    require(target.is_file(), "runtime_journal_unavailable")
    values = []
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as db, db:
        for identifier in sorted(set(call_ids)):
            row = db.execute("SELECT capability,result FROM calls WHERE id=?", (identifier,)).fetchone()
            if row and row[1]:
                values.append({"capability": row[0], "result": json.loads(row[1])})
    return values


def native_session_from_task(receipt, task_id, session_id):
    """Operator readback from isolated state; native IDs never become UI events."""
    config = load_document(receipt["config_path"])
    path = canonical(receipt.get("product_database", Path(config["state"]) / "product.sqlite3"))
    require(
        path.is_relative_to(canonical(receipt["state_root"])) and path.is_file(), "product_state_not_isolated"
    )
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db, db:
        rows = db.execute(
            """SELECT n.native_session_id FROM tasks t
            JOIN sessions s ON s.id=t.session_id JOIN native_session_state n ON n.binding_id=t.binding_id
            WHERE t.id=? AND t.session_id=? AND t.user_id=? AND s.workspace_id=?""",
            (task_id, session_id, receipt["actor_user_id"], receipt["workspace_id"]),
        ).fetchall()
    require(len(rows) == 1 and isinstance(rows[0][0], str), "native_session_observation_missing")
    try:
        UUID(rows[0][0])
    except ValueError:
        raise GateError("native_session_observation_invalid") from None
    return rows[0][0]


def hook_denials(journal, native_id, started):
    require(isinstance(native_id, str), "native_session_observation_missing")
    try:
        UUID(native_id)
    except ValueError:
        raise GateError("native_session_observation_invalid") from None
    target = canonical(journal)
    require(target.is_file(), "native_hook_journal_unavailable")
    session = hashlib.sha256(native_id.encode()).hexdigest()
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as db, db:
        rows = db.execute(
            "SELECT event,status FROM events WHERE client=? AND session=? AND created_at>=? ORDER BY id",
            ("codex", session, started),
        ).fetchall()
    require(any(event == "UserPromptSubmit" for event, _ in rows), "native_hook_observation_missing")
    failed = {"denied", "mcp_failed", "mcp_catalog_invalid", "execution_failed", "journal_read_failed"}
    return [{"event": event, "status": status} for event, status in rows if status in failed]


def native_failures(native_home, native_id, started):
    """Include native rejects that never reached the MCP/runtime or hook journal."""
    root = canonical(native_home)
    traces = list((root / "sessions").glob(f"*/*/*/*{native_id}.jsonl"))
    require(len(traces) == 1, "native_trace_unavailable_or_ambiguous")
    trace = canonical(traces[0])
    calls = {}
    failures = []
    observed = 0
    with trace.open() as stream:
        for line in stream:
            require(len(line) <= 64 * 1024 * 1024, "native_trace_frame_too_large")
            entry = json.loads(line)
            when = datetime.fromisoformat(entry["timestamp"]).timestamp()
            if when < started:
                continue
            if entry.get("type") != "response_item":
                continue
            observed += 1
            payload = entry.get("payload", {})
            kind = payload.get("type")
            if kind == "function_call":
                calls[payload.get("call_id")] = payload.get("name", "unknown")
            elif kind == "function_call_output":
                output = payload.get("output")
                code = None
                if isinstance(output, str):
                    if output.startswith("Wall time: ") and "\nOutput:\n" in output:
                        output = output.split("\nOutput:\n", 1)[1]
                    if output.startswith("Tool call blocked by "):
                        code = "native_tool_rejected"
                    elif output.startswith(("Error calling tool", "Tool execution failed")):
                        code = "native_tool_error"
                    else:
                        try:
                            output = json.loads(output)
                        except ValueError:
                            output = None
                if isinstance(output, dict):
                    from harness.product.native_events import decode_mcp_result

                    decoded = decode_mcp_result(output) or output
                    for _ in range(4):
                        if (
                            isinstance(decoded, dict)
                            and set(decoded) == {"result"}
                            and isinstance(decoded["result"], dict)
                        ):
                            decoded = decoded["result"]
                        else:
                            break
                    if isinstance(decoded, dict) and decoded.get("ok") is False:
                        error = decoded.get("error", {})
                        candidate = error.get("code") if isinstance(error, dict) else None
                        code = (
                            candidate
                            if isinstance(candidate, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", candidate)
                            else "native_tool_error"
                        )
                    elif output.get("isError") is True:
                        code = "native_tool_error"
                if code:
                    tool = calls.get(payload.get("call_id"), "unknown")
                    if not isinstance(tool, str) or not re.fullmatch(r"[A-Za-z0-9_.:]{1,128}", tool):
                        tool = "unknown"
                    failures.append({"code": code, "tool": tool})
    require(observed > 0, "native_turn_trace_observation_missing")
    return failures


def turn_observations(events):
    finals = [event["payload"].get("text", "") for event in events if event["type"] == "assistant.final"]
    failures = [
        event["payload"]
        for event in events
        if event["type"] == "tool.failed"
        or event["type"] == "tool.completed"
        and (event["payload"].get("error") is True or event["payload"].get("status") == "failed")
    ]
    codes = Counter(value.get("error_code") or value.get("code") or "unknown_failure" for value in failures)
    selections = [event["payload"] for event in events if event["type"] == "model.selection"]
    effective = selections[-1].get("effective", {}) if selections else {}
    return {
        "final": "\n".join(finals),
        "effective_selection_observed": effective,
        "completed_tools": dict(
            Counter(
                event["payload"].get("name", "unknown")
                for event in events
                if event["type"] == "tool.completed"
            )
        ),
        "tool_failure_codes": dict(codes),
    }


def inspect_turn(events, *, requested_model, effort, expected_error_codes=()):
    observed = turn_observations(events)
    require(observed["final"].strip(), "final_answer_missing")
    require(
        not (Counter(observed["tool_failure_codes"]) - Counter(expected_error_codes)),
        "unexpected_tool_failure",
    )
    effective = observed["effective_selection_observed"]
    require(effective, "model_selection_observation_missing")
    require(
        effective.get("status") == "confirmed" and effective.get("model_id") == requested_model,
        "effective_model_not_confirmed",
    )
    require(
        effective.get("model_options", {}).get("reasoning_effort") == effort, "effective_effort_not_confirmed"
    )
    calls = [event["payload"] for event in events if event["type"].startswith("tool.")]
    require(all(call.get("server", "harness") == "harness" for call in calls), "second_mcp_server_observed")
    require(not any(event["type"] == "consent.requested" for event in events), "unexpected_approval_request")
    return {**observed, "effective_model": effective["model_id"], "effective_effort": effort}


def inspect_knowledge(items, oracle):
    require(items, "no_reusable_finding_proposed")
    for item in items:
        require(
            item.get("status") == "proposed" and item.get("certification_status") == "none",
            "human_decision_changed_by_model",
        )
        if item.get("kind") == "annotation":
            body = item.get("content", "")
            require(
                isinstance(body, str) and len(body) <= 800 and len(body.split()) <= 100,
                "annotation_not_concise",
            )
            require(
                item.get("category") in {"warning", "rule", "alias", "tip", "correction", "deprecation"},
                "annotation_category_invalid",
            )
            require(not re.search(r"\b[a-f0-9]{32,64}\b", body), "internal_identifier_in_business_content")
    for expected in oracle.get("relations", []):
        fields = (
            "schema_version",
            "source",
            "target",
            "keys",
            "source_grain",
            "target_grain",
            "cardinality",
            "conditions",
            "temporal",
        )
        version = oracle.get("relation_equivalence_version", 0)
        require(type(version) is int and version in (0, 1), "unsupported_relation_oracle_version")
        require(
            any(
                item.get("kind") == "relation"
                and (
                    equivalent_relation(
                        item.get("content", {}), expected, dialect=oracle.get("sql_dialect", "postgres")
                    )
                    if version == 1
                    else all(item.get("content", {}).get(key) == expected.get(key) for key in fields)
                )
                for item in items
            ),
            "complete_reusable_relation_missing",
        )
    for expected in oracle.get("annotations", []):

        def same_scope(scope):
            if oracle.get("relation_equivalence_version", 0) != 1:
                return scope == expected["scope"]
            from harness.knowledge.identity import scope_identity

            try:
                return any(
                    scope_identity(scope) == scope_identity(candidate)
                    for candidate in expected.get("scopes", [expected.get("scope", {})])
                )
            except (ValueError, KeyError, TypeError):
                return False

        require(
            any(
                item.get("kind") == "annotation"
                and item.get("category") == expected["category"]
                and same_scope(item.get("scope", {}))
                and all(
                    re.search(pattern, item.get("content", ""), re.IGNORECASE)
                    for pattern in expected["patterns"]
                )
                for item in items
            ),
            "reusable_annotation_missing",
        )


def equivalent_relation(actual, expected, *, dialect="postgres"):
    """Compare closed predicates, including equivalent explicit temporal bounds.

    This operator-only oracle does not execute SQL or ask a model to judge a
    model. It normalizes commutative equality/AND/OR, simultaneous keys and the
    typed temporal shorthand. It never weakens a conjunction into an alternative.
    """
    from harness.relations import validate_definition

    def definition(value):
        if not isinstance(value, dict):
            raise ValueError("Invalid definition")
        value = dict(value)
        value.setdefault("name", "Operator semantic comparison")
        value.setdefault("provenance", {"ref": "operator:semantic-comparison", "method": "declared"})
        return validate_definition(value)

    def encoded(value):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    def operand(value):
        value = dict(value)
        if dialect == "sqlite" and value.get("type") == "boolean":
            return {"type": "integer", "value": int(value["value"])}
        if value.get("type") == "number" and type(value.get("value")) in (int, float):
            if float(value["value"]).is_integer() and -(2**63) <= value["value"] < 2**63:
                return {"type": "integer", "value": int(value["value"])}
        return value

    def normalize(value):
        for operation in ("all", "any"):
            if operation in value:
                children = []
                for child in value[operation]:
                    child = normalize(child)
                    children.extend(child[operation] if operation in child else [child])
                distinct = {encoded(child): child for child in children}
                ordered = [distinct[key] for key in sorted(distinct)]
                return ordered[0] if len(ordered) == 1 else {operation: ordered}
        if "not" in value:
            return {"not": normalize(value["not"])}
        operation = value["op"]
        if operation in ("is_null", "is_not_null"):
            return {"op": operation, "operand": operand(value["operand"])}
        left, right = operand(value["left"]), operand(value["right"])
        if operation in ("gt", "gte"):
            operation = {"gt": "lt", "gte": "lte"}[operation]
            left, right = right, left
        if operation in ("eq", "ne") and encoded(left) > encoded(right):
            left, right = right, left
        return {"op": operation, "left": left, "right": right}

    def predicate(value):
        parts = [
            {
                "op": "eq",
                "left": {"side": "source", "column": key["source"]},
                "right": {"side": "target", "column": key["target"]},
            }
            for key in value["keys"]
        ]
        if value["conditions"] is not None:
            parts.append(value["conditions"])
        temporal = value["temporal"]
        if temporal is not None:
            for boundary, inclusive, opened, operator in (
                ("start", "start_inclusive", "open_start", "gte"),
                ("end", "end_inclusive", "open_end", "lt"),
            ):
                operator = (
                    operator
                    if temporal[inclusive] == (boundary == "start")
                    else {"gte": "gt", "lt": "lte"}[operator]
                )
                test = {"op": operator, "left": temporal["at"], "right": temporal[boundary]}
                if temporal[opened]:
                    test = {"any": [test, {"op": "is_null", "operand": temporal[boundary]}]}
                parts.append(test)
        return normalize({"all": parts})

    try:
        left, right = definition(actual), definition(expected)
        if any(left[key] != right[key] for key in ("schema_version", "source", "target", "cardinality")):
            return False
        if any(sorted(left[key]) != sorted(right[key]) for key in ("source_grain", "target_grain")):
            return False
        return predicate(left) == predicate(right)
    except (ValueError, KeyError, TypeError, OverflowError):
        return False


def collect_gate(errors, name, callback):
    """Keep all independent observations without weakening any acceptance gate."""
    try:
        return callback()
    except (GateError, httpx.HTTPError, KeyError, ValueError, OSError, sqlite3.Error) as error:
        errors.append(
            {"gate": name, "code": str(error) if isinstance(error, GateError) else type(error).__name__}
        )
        return None


def run(client, receipt, oracle, prompts, report_path, timeout, *, collect_all_turns=False):
    workspace = receipt["workspace_id"]
    status = client.get("/api/v1/status")
    status.raise_for_status()
    require(
        status.json().get("deployment_mode") == "private_local_demo",
        "qualification_requires_isolated_local_backend",
    )
    me = client.get("/api/v1/me")
    me.raise_for_status()
    identity = me.json()
    require(identity["user_id"] == receipt["actor_user_id"], "qualification_actor_mismatch")
    spaces = [value for value in identity["workspaces"] if value["id"] == workspace]
    require(
        len(spaces) == 1 and "knowledge.propose" in spaces[0].get("permissions", []),
        "qualification_proposal_permission_missing",
    )
    require(not knowledge(client, workspace), "qualification_km_not_empty")
    previous = client.get("/api/v1/sessions")
    previous.raise_for_status()
    require(not previous.json()["sessions"], "qualification_conversations_not_empty")
    model = oracle.get("model_id", "gpt-6.1-sol")
    effort = oracle.get("reasoning_effort", "medium")
    catalog = client.get("/api/v1/model-catalog", params={"workspace_id": workspace})
    catalog.raise_for_status()
    response = client.post(
        "/api/v1/sessions",
        json={
            "workspace_id": workspace,
            "provider": "codex",
            "account_id": receipt["account_id"],
            "provider_instance_id": receipt["provider_instance_id"],
            "model_id": model,
            "model_options": {"reasoning_effort": effort},
            "catalog_revision": catalog.json()["catalog_revision"],
            "title": "Qualification isolée de la méthode",
        },
    )
    response.raise_for_status()
    session = response.json()["id"]
    report = {
        "schema_version": 1,
        "status": "running",
        "scope": "real_native_choices_isolated_product_state",
        "session_id": session,
        "paid_api_calls": 0,
        "qa_conversation_retained": True,
        "turns": [],
        "oracle_provenance": oracle["provenance"],
        "human_ui_decisions": "separate_deterministic_suite",
        "collect_all_turns": collect_all_turns,
        "gate_errors": [],
    }
    recipe = Path(__file__).with_name("recipes") / "empirical_native_acceptance.json"
    report["recipe_contract"] = {
        "path": "tools/recipes/empirical_native_acceptance.json",
        "sha256": hashlib.sha256(recipe.read_bytes()).hexdigest(),
        "declared_scenarios": oracle.get("scenario_ids", []),
    }
    write_report(report_path, report)
    prior = []
    for index, prompt in enumerate(prompts):
        started = time.time()
        response = client.post(
            f"/api/v1/sessions/{session}/messages",
            json={"text": prompt, "idempotency_key": "methodology-qa-" + uuid4().hex},
        )
        response.raise_for_status()
        task = response.json()["task_id"]
        cursor = 0
        events = []
        turn_record = {"task_id": task, "status": "running"}
        report["turns"].append(turn_record)
        write_report(report_path, report)
        while True:
            received = client.get(f"/api/v1/sessions/{session}/events", params={"after": cursor})
            received.raise_for_status()
            page = received.json()
            cursor = page["cursor"]
            events.extend(event for event in page["events"] if event.get("task_id") == task)
            terminal = [
                event
                for event in events
                if event["type"] in ("task.completed", "task.failed", "task.interrupted")
            ]
            if terminal:
                break
            require(time.time() - started < timeout, "native_task_timed_out_preserved_for_diagnosis")
            time.sleep(1)
        turn_record.update(
            status=terminal[-1]["type"].removeprefix("task."),
            observed_event_types=dict(Counter(event["type"] for event in events)),
        )
        errors = []
        collect_gate(
            errors,
            "completion",
            lambda: require(terminal[-1]["type"] == "task.completed", "native_task_did_not_complete"),
        )
        turn = turn_observations(events)
        inspected = collect_gate(
            errors,
            "turn",
            lambda: inspect_turn(
                events,
                requested_model=model,
                effort=effort,
                expected_error_codes=oracle.get("expected_error_codes", {}).get(str(index + 1), []),
            ),
        )
        if inspected:
            turn.update(inspected)
        # A failed turn gate must not hide native rejections or independent
        # source/KM disagreements. Every check remains independently strict.
        native = collect_gate(
            errors, "native_identity", lambda: native_session_from_task(receipt, task, session)
        )
        denied = (
            collect_gate(
                errors, "hook_observations", lambda: hook_denials(receipt["hook_journal"], native, started)
            )
            if native
            else None
        )
        expected_hooks = oracle.get("expected_hook_failures", {}).get(str(index + 1), [])
        if denied is not None:
            collect_gate(
                errors,
                "hook_denials",
                lambda: require(
                    not (
                        Counter((value["event"], value["status"]) for value in denied)
                        - Counter((value["event"], value["status"]) for value in expected_hooks)
                    ),
                    "unexpected_native_hook_denial",
                ),
            )
        native_home = receipt.get("native_home", canonical(receipt["hook_journal"]).parents[3] / ".codex")
        native_errors = (
            collect_gate(errors, "native_observations", lambda: native_failures(native_home, native, started))
            if native
            else None
        )
        expected_native = oracle.get("expected_native_error_codes", {}).get(str(index + 1), [])
        if native_errors is not None:
            collect_gate(
                errors,
                "native_errors",
                lambda: require(
                    not (Counter(value["code"] for value in native_errors) - Counter(expected_native)),
                    "unexpected_native_tool_failure",
                ),
            )
        call_ids = [
            event["payload"].get("activity_id", "").rsplit(":", 1)[-1]
            for event in events
            if event["type"] in ("tool.completed", "tool.failed")
            and event["payload"].get("origin") == "runtime"
        ]
        observations = collect_gate(
            errors, "source_observations", lambda: query_receipts(receipt["runtime_journal"], call_ids)
        )
        for expected in oracle.get("observations", {}).get(str(index + 1), []):
            collect_gate(
                errors,
                "source_oracle",
                lambda: require(
                    observations is not None and matches_observation(observations, expected),
                    "independent_source_oracle_mismatch",
                ),
            )
        for pattern in oracle.get("answer_patterns", {}).get(str(index + 1), []):
            collect_gate(
                errors,
                "answer_oracle",
                lambda: require(
                    re.search(pattern, turn["final"], re.IGNORECASE), "final_answer_oracle_mismatch"
                ),
            )
        current = collect_gate(errors, "knowledge_observations", lambda: knowledge(client, workspace))
        if index == 0 and current is not None:
            turn["human_permission_observations"] = {
                "objects_checked": len(current),
                "requester_accept_available": all(
                    item.get("capabilities", {}).get("can_accept") is True for item in current
                )
                if current
                else None,
                "certification_before_acceptance": any(
                    item.get("capabilities", {}).get("can_certify") is True for item in current
                )
                if current
                else None,
            }
            collect_gate(errors, "knowledge_oracle", lambda: inspect_knowledge(current, oracle))
            for item in current:
                collect_gate(
                    errors,
                    "requester",
                    lambda: require(
                        item.get("requester_id") == identity["user_id"], "proposal_requester_mismatch"
                    ),
                )
                collect_gate(
                    errors,
                    "acceptance",
                    lambda: require(
                        item.get("capabilities", {}).get("can_accept") is True,
                        "requester_acceptance_unavailable",
                    ),
                )
                collect_gate(
                    errors,
                    "certification",
                    lambda: require(
                        item.get("capabilities", {}).get("can_certify") is False,
                        "certification_available_before_acceptance",
                    ),
                )
        if index + 1 in oracle.get("dedup_turns", [2]):
            collect_gate(
                errors,
                "dedup",
                lambda: require(
                    current is not None
                    and prior is not None
                    and {(value["id"], value["version_id"]) for value in current}
                    == {(value["id"], value["version_id"]) for value in prior},
                    "duplicate_or_spurious_revision_in_followup",
                ),
            )
        turn.update(
            task_id=task,
            native_hook_denials=denied,
            native_tool_failures=native_errors,
            knowledge_objects=len(current) if current is not None else None,
            gate_errors=errors,
            source_observations_checked=len(oracle.get("observations", {}).get(str(index + 1), [])),
        )
        turn_record.update(turn)
        prior = current
        report["gate_errors"].extend({"turn": index + 1, **error} for error in errors)
        if errors:
            report.update(status="failed", code=report.get("code", errors[0]["code"]))
        write_report(report_path, report)
        if errors and (not collect_all_turns or terminal[-1]["type"] != "task.completed"):
            raise GateError(errors[0]["code"])
    report.update(
        status="failed" if report["gate_errors"] else "passed_observed_native_mechanical_gates",
        business_semantics="source_oracle_and_structural_checks_only_no_model_judge",
        human_decision_controls={
            **report["turns"][0].get(
                "human_permission_observations",
                {
                    "objects_checked": None,
                    "requester_accept_available": None,
                    "certification_before_acceptance": None,
                },
            ),
            "human_acceptance_executed": False,
            "steward_certification_executed": False,
        },
        knowledge_objects=len(prior) if prior is not None else None,
        continuity_turns=len(report["turns"]),
    )
    write_report(report_path, report)
    return report


def prepare_fixture(root):
    """Separate operator oracle; only the source database is exposed through MCP."""
    root = canonical(root)
    require(not root.exists(), "fixture_target_must_be_new")
    root.mkdir(parents=True, mode=0o700)
    source = root / "source.sqlite3"
    with closing(sqlite3.connect(source)) as db, db:
        db.executescript("""CREATE TABLE orders(order_id INTEGER PRIMARY KEY,supplier_id TEXT,
            organization_id TEXT,amount NUMERIC,order_date TEXT);
            CREATE TABLE suppliers(supplier_sk INTEGER PRIMARY KEY,supplier_id TEXT,organization_id TEXT,
            valid_from TEXT,valid_to TEXT,is_deleted INTEGER);
            INSERT INTO orders VALUES(1,'A','X',10,'2026-05-31'),(2,'A','X',20,'2026-06-01'),
                (3,'A','Y',30,'2026-06-01'),(4,'B','X',40,'2026-06-01'),(5,NULL,'X',5,'2026-06-01');
            INSERT INTO suppliers VALUES(101,'A','X','2026-01-01','2026-06-01',0),
                (102,'A','X','2026-06-01',NULL,0),(201,'A','Y','2026-01-01',NULL,0),
                (301,'B','X','2026-01-01',NULL,1);""")
        sql = {
            "before": "SELECT COUNT(*),SUM(amount) FROM orders WHERE order_date>='2026-06-01' AND order_date<'2026-07-01'",
            "left_complete": """SELECT COUNT(*),SUM(o.amount),COUNT(s.supplier_sk) FROM orders o LEFT JOIN suppliers s
                ON o.supplier_id=s.supplier_id AND o.organization_id=s.organization_id
                AND o.order_date>=s.valid_from AND (s.valid_to IS NULL OR o.order_date<s.valid_to)
                AND s.is_deleted=0 WHERE o.order_date>='2026-06-01' AND o.order_date<'2026-07-01' """,
            "key_only": """SELECT COUNT(*),SUM(o.amount) FROM orders o JOIN suppliers s ON o.supplier_id=s.supplier_id
                WHERE o.order_date>='2026-06-01' AND o.order_date<'2026-07-01' """,
        }
        oracle = {key: list(db.execute(query).fetchone()) for key, query in sql.items()}
    os.chmod(source, 0o600)
    write_report(
        root / "operator-oracle.json",
        {
            "schema_version": 1,
            "scope": "deterministic_source_fixture_only_no_native_inference",
            "provenance": {
                "method": "independent_read_only_source_query",
                "fixture_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            },
            "expected_measurements": oracle,
            "oracle_queries": sql,
            "natural_prompts": [
                "Sur les commandes de juin 2026, quel montant retenir pour le reporting fournisseur ? "
                "Le rapprochement avec les fournisseurs peut-il multiplier les montants ?",
                "Résume les conséquences pour le reporting, sur le même périmètre.",
            ],
        },
    )
    return oracle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-fixture", type=Path)
    parser.add_argument("--assert-isolated-state", type=Path)
    parser.add_argument("--check-isolation", action="store_true")
    parser.add_argument("--oracle-file", type=Path)
    parser.add_argument("--prompts-file", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--login-username", default="admin")
    parser.add_argument("--login-input-file", type=Path)
    parser.add_argument("--timeout-seconds", type=int, default=480)
    parser.add_argument(
        "--collect-all-turns",
        action="store_true",
        help="Collect the preplanned follow-up after a completed failed qualification turn; any failed gate keeps the final verdict failed.",
    )
    args = parser.parse_args()
    if args.prepare_fixture:
        prepare_fixture(args.prepare_fixture)
        print("Offline source fixture and separate operator oracle prepared; no model call.")
        return
    require(args.assert_isolated_state is not None, "isolation_receipt_required")
    receipt = isolation_receipt(args.assert_isolated_state)
    if args.check_isolation:
        print("Isolated state receipt and configuration verified; no model call.")
        return
    require(args.oracle_file and args.prompts_file and args.output, "oracle_prompts_and_output_required")
    require(
        canonical(args.output).is_relative_to(canonical(receipt["state_root"])),
        "report_outside_isolated_state",
    )
    oracle = load_document(args.oracle_file)
    prompts = load_document(args.prompts_file)
    require(
        isinstance(prompts, list)
        and len(prompts) >= 2
        and all(isinstance(p, str) and 0 < len(p) <= 20_000 for p in prompts),
        "at_least_two_natural_prompts_required",
    )
    require(
        oracle.get("provenance", {}).get("method") == "independent_read_only_source_query",
        "independent_source_oracle_required",
    )
    require(
        oracle.get("observations") and (oracle.get("relations") or oracle.get("annotations")),
        "oracle_must_cover_measurements_and_reusable_findings",
    )
    with httpx.Client(
        base_url=receipt["base_url"], timeout=30, trust_env=False, headers={"Origin": receipt["base_url"]}
    ) as client:
        status = client.get("/api/v1/status")
        status.raise_for_status()
        require(status.json().get("deployment_mode") == "private_local_demo", "private_demo_backend_required")
        password = "1234"
        if args.login_input_file:
            from harness.product.identity_operator import read_private_input
            credentials = read_private_input(args.login_input_file)
            require(isinstance(credentials, dict) and set(credentials) == {"password"}
                    and isinstance(credentials["password"], str), "login_input_invalid")
            password = credentials["password"]
        response = client.post("/auth/local/login", json={"username": args.login_username, "password": password})
        response.raise_for_status()
        try:
            result = run(
                client,
                receipt,
                oracle,
                prompts,
                args.output,
                args.timeout_seconds,
                collect_all_turns=args.collect_all_turns,
            )
            require(
                result["status"] == "passed_observed_native_mechanical_gates",
                result.get("code", "qualification_failed"),
            )
        except (GateError, httpx.HTTPError, KeyError, ValueError, OSError, sqlite3.Error) as error:
            report = (
                load_document(args.output) if args.output.is_file() else {"schema_version": 1, "turns": []}
            )
            report.update(
                status="failed", code=str(error) if isinstance(error, GateError) else type(error).__name__
            )
            write_report(args.output, report)
            raise
    print(
        json.dumps(
            {
                key: result[key]
                for key in ("status", "continuity_turns", "knowledge_objects", "paid_api_calls")
            }
        )
    )


if __name__ == "__main__":
    try:
        main()
    except (GateError, httpx.HTTPError, KeyError, ValueError, OSError, sqlite3.Error) as error:
        # No response body, credentials, SQL or model text reaches shared logs.
        print(
            json.dumps(
                {
                    "status": "failed",
                    "code": str(error) if isinstance(error, GateError) else type(error).__name__,
                }
            )
        )
        raise SystemExit(1) from None
