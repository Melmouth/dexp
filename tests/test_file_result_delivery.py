"""Typed file views avoid duplicate prose while retaining exact authorized text."""

from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Runtime, StoreError


@pytest.fixture
def file_receipt(tmp_path):
    payload = {"headers": ["id", "label"], "rows": [[f"{i:03}", "Été漢字" * 8] for i in range(35)]}
    meta = {"rows_total": 35, "rows_returned": 35, "truncated": False, "format": "csv"}
    text = (
        json.dumps(payload, ensure_ascii=False, indent=2)
        + "\n\nmeta: "
        + json.dumps(meta, ensure_ascii=False)
    )
    source = [
        {"path": "input/achats.csv", "sha256": "a" * 64, "resource": "urn:harness:file:sha256:" + "a" * 64}
    ]
    original = {
        "format": "file_result",
        "text": text,
        "data": payload,
        "meta": meta,
        "source_files": source,
        "tool": "file_read",
        "command": "read",
    }
    allowed, calls = [True], []

    @contextmanager
    def guard(_arguments):
        if not allowed[0]:
            raise StoreError("permission_denied", "Current file access was revoked")
        yield

    registry = Registry()
    registry.register(
        Capability(
            "fixture.file",
            "Read file",
            lambda a, c: calls.append(1) or deepcopy(original),
            execution_guard=guard,
        )
    )
    runtime = Runtime(registry, tmp_path / "journal.sqlite3")
    delivery = install_result_delivery(runtime)
    try:
        yield runtime, delivery, original, calls, allowed
    finally:
        runtime.store.close()


def test_file_view_preserves_typed_data_and_declares_exact_retained_text(file_receipt):
    runtime, delivery, original, calls, _ = file_receipt
    raw = runtime.call("fixture.file", {})
    before = deepcopy(runtime.store.get_call(raw.call_id))
    view = delivery.project("fixture.file", {}, raw)
    assert view.delivery["encoding"] == "file-result-structured-v1"
    assert view.delivery["complete"] is False and view.delivery["structured_complete"] is True
    assert view.delivery["structured_scope"] == "/data"
    assert view.data == {key: value for key, value in original.items() if key != "text"}
    section = view.delivery["legacy_sections"][0]
    assert section["path"] == "/data/text" and section["size"] == len(original["text"])
    assert section["sha256"] == hashlib.sha256(original["text"].encode()).hexdigest()
    assert delivery._wire_count(view.to_dict()).value < delivery._wire_count(raw.to_dict()).value
    assert delivery._wire_count(view.to_dict()).value <= delivery._limit()
    assert raw.data == original and runtime.store.get_call(raw.call_id) == before
    assert calls == [1]


def test_real_mcp_typed_view_and_paginated_legacy_text_recheck_current_rights(file_receipt):
    from starlette.testclient import TestClient
    from harness.transports.mcp import make_server
    from mcp_protocol import initialize, rpc_result

    runtime, delivery, original, calls, allowed = file_receipt
    token = "local-file-result-qualification-token-123456789"
    server = make_server(runtime, transport="streamable-http", token=token)
    headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + token}
    with TestClient(server.streamable_http_app(), base_url="http://127.0.0.1:8000") as client:
        initialize(client, headers)

        def call(name, arguments):
            value = rpc_result(
                client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                )
            )
            return value.get("structuredContent") or json.loads(value["content"][0]["text"])

        value = call("fixture_file", {})
        assert value["ok"] and value["delivery"]["structured_complete"] is True
        assert value["data"]["data"] == original["data"]
        assert value["data"]["meta"] == original["meta"]
        assert value["data"]["source_files"] == original["source_files"]
        reference = value["delivery"]["read_arguments"]
        request = {**reference, "path": "/data/text", "limit": 512}
        first = call("harness_read_result", request)
        assert first["ok"] and first["data"]["next_offset"] is not None
        assert first["data"]["source_reexecuted"] is False
        allowed[0] = False
        denied = call("harness_read_result", {**request, "offset": first["data"]["next_offset"]})
        assert not denied["ok"] and denied["error"]["code"] == "permission_denied"
        assert "Été漢字" not in json.dumps(denied, ensure_ascii=False)
        allowed[0] = True
        parts, offset = [], 0
        while offset is not None:
            page = call("harness_read_result", {**request, "offset": offset})
            assert page["ok"] and page["data"]["source_reexecuted"] is False
            parts.append(page["data"]["content"])
            offset = page["data"]["next_offset"]
        rebuilt = "".join(parts)
        assert rebuilt == original["text"]
        assert (
            hashlib.sha256(rebuilt.encode()).hexdigest() == value["delivery"]["legacy_sections"][0]["sha256"]
        )
        assert calls == [1]
        assert runtime.store.get_call(value["call_id"])["result"]["data"] == original


def test_large_structured_payload_stays_explicitly_partial_without_duplicate_text(file_receipt):
    runtime, delivery, original, calls, _ = file_receipt
    original["data"]["rows"] *= 30
    original["text"] = json.dumps(original["data"], ensure_ascii=False, indent=2)
    raw = runtime.call("fixture.file", {})
    view = delivery.project("fixture.file", {}, raw)
    assert view.delivery["complete"] is False
    assert view.delivery["encoding"] == "file-result-structured-v1"
    assert view.delivery["structured_complete"] is False
    assert "text" not in view.data
    page = delivery.read({**view.delivery["read_arguments"], "path": "/data/data/rows", "limit": 3})
    assert page["content"] == original["data"]["rows"][:3]
    assert page["source_reexecuted"] is False and calls == [1]


def test_large_methodology_cannot_hide_small_exact_file_data(file_receipt):
    from harness.core import Result

    runtime, delivery, original, _, _ = file_receipt
    runtime.registry.register(
        Capability(
            "fixture.methodology",
            "Read with review",
            lambda a, c: Result(
                data=deepcopy(original),
                methodology={
                    "phase": "observation",
                    "business_correctness_certified": False,
                    "review": {"limitations": ["Detailed retained methodological context " * 100] * 20},
                },
            ),
        )
    )
    raw = runtime.call("fixture.methodology", {})
    view = delivery.project("fixture.methodology", {}, raw)
    assert view.delivery["structured_complete"] is True
    assert view.delivery["methodology_complete"] is False
    assert view.data == {key: value for key, value in original.items() if key != "text"}
    assert view.methodology["phase"] == "observation"
    retained = delivery.read(
        {**view.delivery["read_arguments"], "path": "/methodology/review/limitations/0", "limit": 16384}
    )
    assert retained["content"] == raw.methodology["review"]["limitations"][0]


def test_actual_excel_inspection_prioritizes_typed_contract_and_provenance(tmp_path, monkeypatch):
    from datetime import datetime
    import openpyxl
    from harness.compat.file_worker import FileExecution
    from harness.core import Result

    source = tmp_path / "achats.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Achats"
    sheet.append(["record_id", "buyer_id", "buyer_name", "amount", "posting_date"])
    for index in range(7):
        sheet.append([index, f"{index:03}", "Équipe / Ouest", 12.25, datetime(2026, 2, 15)])
    book.create_sheet("Notes").append(["À conserver", "Texte utilisateur"])
    book.save(source)
    book.close()
    monkeypatch.setenv("HARNESS_REPO_ROOT", str(tmp_path))
    cli = Path(__file__).resolve().parents[1] / "src/harness/files/cli.py"
    execution = FileExecution(
        SimpleNamespace(_FILE_CLI_PATH=str(cli)),
        "file_inspect",
        {"path": str(source), "sheet": "Achats"},
        tmp_path,
    )
    text = execution.run("inspect", str(source), ["--sheet", "Achats"], 30)
    assert not text.startswith("❌"), text
    receipt = execution.result(text)
    methodology = {
        "phase": "observation",
        "business_correctness_certified": False,
        "capitalization": {"create_when": "established_reusable_finding", "automatic_business_write": False},
        "review": {
            "phase": "observation",
            "business_acceptance": False,
            "limitations": ["Retained detailed methodological context " * 100] * 20,
        },
    }
    registry = Registry()
    registry.register(
        Capability(
            "fixture.inspect", "Inspect workbook", lambda a, c: Result(data=receipt, methodology=methodology)
        )
    )
    runtime = Runtime(registry)
    try:
        delivery = install_result_delivery(runtime)
        raw = runtime.call("fixture.inspect", {})
        view = delivery.project("fixture.inspect", {}, raw)
        assert view.delivery["structured_complete"] is True
        assert view.delivery["complete"] is False
        assert view.data["data"] == receipt["data"]
        assert view.data["meta"] == receipt["meta"]
        assert view.data["source_files"] == receipt["source_files"]
        assert view.data["data"]["write_plan"]["schema_tool"] == "file_write"
        assert delivery._wire_count(view.to_dict()).value <= delivery._limit()
        assert runtime.store.get_call(raw.call_id)["result"]["data"]["text"] == text
    finally:
        runtime.store.close()
