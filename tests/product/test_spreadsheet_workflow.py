"""Authenticated upload -> single MCP -> isolated workbook -> private download.

The provider is deterministic; HTTP, source snapshots, XLSX serialization,
runtime idempotency and immutable publication are the actual product path.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from decimal import Decimal
import hashlib
import io
import json

import openpyxl

from backend_test import env, signing  # noqa: F401
from test_document_creation_policy import document_product, download, outputs  # noqa: F401


def _upload(product, name, data):
    response = product.client.post(
        f"/api/v1/sessions/{product.sid}/documents",
        params={"filename": name},
        headers={"Idempotency-Key": "spreadsheet-upload"},
        content=data,
    )
    assert response.status_code == 201, response.text
    return response.json()["document"]


def _find(value, key):
    if isinstance(value, dict):
        if key in value:
            return value
        for item in value.values():
            found = _find(item, key)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find(item, key)
            if found is not None:
                return found
    elif isinstance(value, str) and value.startswith(("{", "[")):
        try:
            # Retained tools append their metadata after the leading JSON.
            content, end = json.JSONDecoder().raw_decode(value)
            found = _find(content, key)
            if found is not None:
                return found
            suffix = value[end:].strip()
            if suffix.startswith("meta: "):
                return _find(json.loads(suffix[6:]), key)
        except ValueError:
            pass
    return None


async def _file_call(product, mcp, name, arguments, key):
    """Read the typed portions needed by the workbook checks, never legacy prose."""
    result = await product.provider.call(mcp, name, arguments, key)
    delivery = result.get("delivery", {})
    if not result["ok"] or delivery.get("complete", True) or delivery.get("structured_complete"):
        return result
    version = delivery.get("view_sha256")
    requests = 0

    async def read(path):
        nonlocal requests, version
        offset, restored = 0, None
        while offset is not None:
            requests += 1
            assert requests <= 64, "The typed fixture result exceeded its read bound"
            page = await product.provider.call(
                mcp,
                "harness_read_result",
                {
                    "result_id": result["call_id"],
                    "path": path,
                    "offset": offset,
                    "limit": 16384,
                    **({"view_sha256": version} if version else {}),
                },
                key + "-typed-" + str(requests),
            )
            assert page["ok"], page
            data = page["data"]
            version = data["view_sha256"]
            kind = data["section"]["kind"]
            assert data["source_reexecuted"] is False
            if restored is None:
                restored = (
                    {} if kind == "object" else [] if kind == "array" else "" if kind == "string" else None
                )
            if data.get("content_deferred"):
                for child in data["children"]:
                    value = await read(child["path"])
                    if kind == "object":
                        restored[child["path"].rsplit("/", 1)[1].replace("~1", "/").replace("~0", "~")] = (
                            value
                        )
                    else:
                        restored.append(value)
            elif kind == "object":
                restored.update(data["content"])
            elif kind == "array":
                restored.extend(data["content"])
            elif kind == "string":
                restored += data["content"]
            else:
                return data["content"]
            assert data["next_offset"] is None or data["next_offset"] > offset
            offset = data["next_offset"]
        return restored

    typed_data = await read("/data/data")
    typed_meta = await read("/data/meta")
    return {**result, "data": {**result["data"], "data": typed_data, "meta": typed_meta}}


def _workbook():
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Achats"
    sheet.append(["record_id", "buyer_id", "buyer_name", "amount", "posting_date"])
    rows = [
        (1, "001", "Camille", 10.25),
        (2, "001", "Camille", 4.75),
        (3, "01", "Camille", 2),
        (4, "003", "Équipe / Ouest", 3),
        (5, "004", "Un nom particulièrement long qui dépasse trente et un caractères", 5),
        (6, "005", "camille", 6),
        (7, None, None, 7),
    ]
    for row in rows:
        sheet.append([*row, datetime(2026, 2, 15)])
        sheet.cell(sheet.max_row, 4).number_format = '#,##0.00 "€"'
        sheet.cell(sheet.max_row, 5).number_format = "dd/mm/yyyy"
    sheet["A1"].font = openpyxl.styles.Font(bold=True, color="005580")
    sheet["C2"].comment = openpyxl.comments.Comment("Nom affiché, distinct de la clé", "Métier")
    sheet.freeze_panes = "A2"
    notes = book.create_sheet("Notes")
    notes.append(["À conserver", "Texte utilisateur"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue(), rows


def test_deferred_excel_contract_is_accessible_without_bloating_initial_mcp_catalog(document_product):
    product = document_product

    async def plan(mcp, _binding):
        tools = await mcp.list_tools()
        write = next(tool for tool in tools.tools if tool.name == "file_write")
        initial = json.dumps(write.inputSchema, ensure_ascii=False)
        assert "urn:data-explorer:spreadsheet-plan:1" not in initial
        details = await product.provider.call(
            mcp,
            "harness_capabilities",
            {
                "names": ["file_write"],
                "details": True,
            },
            "selected-contract",
        )
        assert details["ok"], details
        # The complete server contract remains accessible through the same
        # audited reader even when its first delivery is compacted for context.
        metadata = await product.provider.call(
            mcp,
            "harness_read_result",
            {
                "result_id": details["call_id"],
                "path": "/data/items/0/operation_contracts/ops_json",
                "fields": ["version", "operations", "schema_sha256"],
            },
            "contract-metadata",
        )
        assert metadata["ok"], metadata
        contract = metadata["data"]["content"]
        assert contract is not None and contract["version"] == "spreadsheet-plan-1", metadata
        assert len(contract["operations"]) == 42
        assert "partition_sheets" in contract["operations"]
        schema = await product.provider.call(
            mcp,
            "harness_read_result",
            {
                "result_id": details["call_id"],
                "path": "/data/items/0/operation_contracts/ops_json/schema",
                "fields": ["$id", "type"],
            },
            "contract-schema",
        )
        assert schema["ok"], schema
        value = schema["data"]["content"]
        assert value is not None and value["$id"] == "urn:data-explorer:spreadsheet-plan:1", schema
        assert value["type"] == "array"
        assert schema["data"]["source_reexecuted"] is False

    product.execute(plan)
    assert outputs(product) == []


def test_partition_uploaded_excel_is_atomic_typed_versioned_and_replayable(document_product):
    product = document_product
    original, rows = _workbook()
    source = _upload(product, "achats.xlsx", original)
    digest = hashlib.sha256(original).hexdigest()
    results = {}

    async def plan(mcp, _binding):
        inspected = await _file_call(
            product, mcp, "file_inspect", {"path": source["path"], "sheet": "Achats"}, "inspect"
        )
        assert inspected["ok"], inspected
        fingerprint = _find(inspected, "sha256")
        assert fingerprint is not None, json.dumps(inspected, ensure_ascii=False)
        assert fingerprint["sha256"] == digest, inspected
        contract = _find(inspected, "schema_argument")
        assert contract and contract["schema_tool"] == "file_write", inspected
        assert "partition_sheets" in contract["operations"], inspected
        read = await _file_call(
            product,
            mcp,
            "file_read",
            {
                "path": source["path"],
                "sheet": "Achats",
                "columns": "buyer_id,amount",
                "limit": 2,
            },
            "read-selected-columns",
        )
        assert read["ok"], read
        table = _find(read, "headers")
        assert table is not None and table["headers"] == ["buyer_id", "amount"], read
        assert table["rows"] == [["001", 10.25], ["001", 4.75]], read
        arguments = {
            "path": source["path"],
            "output": "output/achats_par_acheteur.xlsx",
            "sheet": "Achats",
            "expected_sha256": digest,
            "ops_json": json.dumps(
                [
                    {
                        "op": "partition_sheets",
                        "by": ["buyer_id"],
                        "name_column": "buyer_name",
                        "summary_name": "Synthèse",
                        "keep_source": False,
                        "totals": ["amount"],
                    }
                ]
            ),
        }
        first = await _file_call(product, mcp, "file_write", arguments, "partition")
        assert first["ok"], first
        results["first"] = first
        replay = await product.provider.call(mcp, "file_write", arguments, "partition")
        assert replay["ok"] and replay["replayed"], replay
        edited = await product.provider.call(
            mcp,
            "file_write",
            {
                "path": "output/achats_par_acheteur.xlsx",
                "ops_json": json.dumps(
                    [
                        {"op": "format_cells", "sheet": "Synthèse", "range": "A1:D1", "font": {"bold": True}},
                    ]
                ),
            },
            "format-version",
        )
        assert edited["ok"], edited

    events = product.execute(plan, timeout_seconds=90)
    artifacts = sorted(outputs(product), key=lambda item: item["path_version"])
    assert [item["path_version"] for item in artifacts] == [1, 2]
    assert len([event for event in events if event["type"] == "artifact.ready"]) == 2
    assert product.client.get(source["url"]).content == original
    assert (product.private / source["path"]).read_bytes() == original
    report = _find(results["first"], "plan_contract")
    assert report and report["plan_contract"] == "spreadsheet-plan-1", results
    partition = next(item for item in report["operations"] if item["op"] == "partition_sheets")
    assert partition["source_rows"] == partition["partition_rows"] == len(rows)
    assert partition["rows_preserved"] is True
    assert len(partition["mapping"]) == 6
    assert partition["numeric_checks"]["amount"]["equal"] is True
    assert Decimal(partition["numeric_checks"]["amount"]["source"]) == Decimal("38")
    for artifact in artifacts:
        book = openpyxl.load_workbook(io.BytesIO(download(product, artifact)), data_only=False)
        try:
            assert "Achats" not in book.sheetnames
            assert list(book["Notes"].values) == [("À conserver", "Texte utilisateur")]
            assert len({name.casefold() for name in book.sheetnames}) == len(book.sheetnames)
            assert all(len(name) <= 31 and not set("[]:*?/\\") & set(name) for name in book.sheetnames)
            observed = []
            for mapping in partition["mapping"]:
                sheet = book[mapping["sheet"]]
                assert sheet["A1"].font.bold and sheet.freeze_panes == "A2"
                for row in sheet.iter_rows(min_row=2):
                    observed.append(tuple(cell.value for cell in row[:4]))
                    assert row[3].number_format == '#,##0.00 "€"'
                    assert row[4].value == datetime(2026, 2, 15)
            assert Counter(observed) == Counter(rows)
            assert sum(Decimal(str(row[3])) for row in observed) == Decimal("38")
        finally:
            book.close()


def test_advanced_plan_failure_publishes_nothing_then_pivot_preserves_source(document_product):
    product = document_product
    original = b"buyer,month,amount\n001,2026-01,10.25\n001,2026-02,3.75\n002,2026-01,2.00\n"
    source = _upload(product, "montants.csv", original)

    async def plan(mcp, _binding):
        base = {"path": source["path"], "output": "output/controle.xlsx"}
        invalid = await product.provider.call(
            mcp,
            "file_write",
            {
                **base,
                "ops_json": json.dumps(
                    [
                        {"op": "create_sheet", "name": "Partiel"},
                        {"op": "format_cells", "sheet": "Absent", "range": "A1"},
                    ]
                ),
            },
            "atomic-failure",
        )
        assert not invalid["ok"], invalid
        assert invalid["error"]["code"] == "sheet_not_found", invalid
        assert not (product.private / "output/controle.xlsx").exists()
        unknown = await product.provider.call(
            mcp,
            "file_write",
            {
                **base,
                "ops_json": json.dumps(
                    [
                        {"op": "create_sheet", "name": "Partiel"},
                        {"op": "run_python", "code": "raise Exception()"},
                    ]
                ),
            },
            "closed-contract",
        )
        assert not unknown["ok"], unknown
        stale = await product.provider.call(
            mcp,
            "file_write",
            {
                **base,
                "expected_sha256": "0" * 64,
                "ops_json": json.dumps([{"op": "trim_cells", "columns": ["buyer"]}]),
            },
            "stale-input",
        )
        assert not stale["ok"], stale
        assert not (product.private / "output/controle.xlsx").exists()
        valid = await product.provider.call(
            mcp,
            "file_write",
            {
                **base,
                "ops_json": json.dumps(
                    [
                        {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
                        {
                            "op": "pivot_table",
                            "index": ["buyer"],
                            "columns": "month",
                            "values": "amount",
                            "function": "sum",
                        },
                    ]
                ),
            },
            "pivot",
        )
        assert valid["ok"], valid

    product.execute(plan, timeout_seconds=90)
    artifacts = outputs(product)
    assert len(artifacts) == 1
    assert product.client.get(source["url"]).content == original
    book = openpyxl.load_workbook(io.BytesIO(download(product, artifacts[0])), data_only=False)
    try:
        assert list(book.active.values) == [
            ("buyer", "2026-01", "2026-02"),
            ("001", 10.25, 3.75),
            ("002", 2, None),
        ]
    finally:
        book.close()
