"""Typed-plan integration preserves exact provenance and legacy-only behavior."""

from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from types import SimpleNamespace

import pytest

from harness.compat.bridge import LegacyBridge
from harness.compat.file_actions import prepare_file_action
from harness.core import Failure, Result, StoreError
from harness.spreadsheets import SpreadsheetError, contract_summary, needs_plan, validate_plan
from harness.spreadsheets import _table_executor
from harness.spreadsheets.contracts import (
    DEFAULT_LIMITS,
    SUPPORTED_OPERATIONS,
    TABULAR_OPERATIONS,
    plan_schema,
)
from harness.spreadsheets.tabular import CellOrigin, ColumnOrigin, OPERATIONS, RowOrigin


def apply(headers, rows, operations):
    validate_plan(operations)
    return _table_executor(headers, rows, operations, source="sheet:Achats", limits=DEFAULT_LIMITS)


def test_decimal_cast_then_aggregate_keeps_exact_totals_and_full_source_provenance():
    rows = [["123456789012345678901234567890.01"], ["0.02"], [None]]
    original = deepcopy(rows)
    result = apply(
        ["amount"],
        rows,
        [
            {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
            {
                "op": "aggregate_rows",
                "aggregations": [{"column": "amount", "function": "sum", "as": "total"}],
            },
        ],
    )
    assert result.rows == [[Decimal("123456789012345678901234567890.03")]]
    assert result.row_origins == [tuple(RowOrigin("sheet:Achats", i) for i in range(3))]
    assert result.column_origins["total"] == (ColumnOrigin("sheet:Achats", "amount"),)
    assert result.cell_origins[0][0] == tuple(CellOrigin("sheet:Achats", i, "amount") for i in range(3))
    assert result.report["source_rows"] == {"sheet:Achats": 3}
    assert result.report["contributing_source_rows"] == 3
    assert result.report["discarded_source_rows"] == result.report["null_cells"] == 0
    assert [item["op"] for item in result.report["operations"]] == ["cast_columns", "aggregate_rows"]
    assert rows == original


def test_mixed_legacy_rename_and_sort_keeps_styles_origin_coordinates_after_filter():
    result = apply(
        ["id", "value"],
        [["001", "2"], ["002", "1"], ["003", "9"]],
        [
            {"op": "rename_column", "from": "value", "to": "amount"},
            {"op": "cast_columns", "casts": [{"column": "amount", "type": "int"}]},
            {"op": "filter_rows", "predicate": {"column": "amount", "operator": "lt", "value": 3}},
            {"op": "sort_rows", "by": [{"column": "amount"}]},
        ],
    )
    assert result.rows == [["002", 1], ["001", 2]]
    assert result.cell_origins[0][1] == (CellOrigin("sheet:Achats", 1, "value"),)
    assert result.column_origins["amount"] == (ColumnOrigin("sheet:Achats", "value"),)
    assert result.report["discarded_source_rows"] == 1


def test_repeated_appends_get_stable_distinct_origins_without_mutating_plan():
    operations = [
        {"op": "append_rows", "tables": [{"headers": ["id"], "rows": [["002"]]}]},
        {"op": "append_rows", "tables": [{"headers": ["id"], "rows": [["003"]]}]},
        {"op": "filter_rows", "predicate": {"column": "id", "operator": "ne", "value": "002"}},
    ]
    original = deepcopy(operations)
    result = apply(["id"], [["001"]], operations)
    assert result.rows == [["001"], ["003"]]
    assert result.row_origins == [(RowOrigin("sheet:Achats", 0),), (RowOrigin("append:2", 0),)]
    assert result.report["source_rows"] == {"sheet:Achats": 1, "append:1": 1, "append:2": 1}
    assert result.report["contributing_source_rows"] == 2
    assert result.report["discarded_source_rows"] == 1
    assert operations == original
    operations[0]["tables"][0]["source"] = "same"
    operations[1]["tables"][0]["source"] = "same"
    with pytest.raises(SpreadsheetError, match="origine distincte"):
        apply(["id"], [["001"]], operations)


def test_mixed_historical_arithmetic_is_declarative_exact_and_tracks_dependencies():
    result = apply(
        ["amount"],
        [["123456789012345678901234567890.01"]],
        [
            {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
            {"op": "add_computed_column", "name": "adjusted", "expression": "amount + 0.02"},
        ],
    )
    assert result.rows[0][1] == Decimal("123456789012345678901234567890.03")
    assert result.cell_origins[0][1] == (CellOrigin("sheet:Achats", 0, "amount"),)
    with pytest.raises(SpreadsheetError, match="arithmétique"):
        apply(
            ["amount"],
            [[Decimal("1")]],
            [{"op": "add_computed_column", "name": "bad", "expression": '__import__("os")'}],
        )


def test_set_cell_does_not_claim_the_original_value_as_provenance():
    result = apply(
        ["id"],
        [["001"]],
        [
            {"op": "set_cell", "row": 0, "column": "id", "value": "002"},
            {"op": "select_columns", "columns": ["id"]},
        ],
    )
    assert result.rows == [["002"]]
    assert result.cell_origins == [[()]]


def test_public_schema_is_complete_closed_and_discovery_summary_stays_small():
    schema = plan_schema()
    assert {item["properties"]["op"]["const"] for item in schema["items"]["oneOf"]} == SUPPORTED_OPERATIONS
    assert TABULAR_OPERATIONS == OPERATIONS
    assert len(json.dumps(contract_summary())) < 3000
    validate_plan(
        [
            {
                "op": "pivot_table",
                "index": [],
                "columns": "buyer",
                "values": "amount",
                "function": "count_values",
                "prefix": "P_",
            }
        ]
    )
    for operation in [
        {"op": "cast_columns", "casts": [{"column": "id", "type": "int"}], "script": "arbitrary"},
        {"op": "select_columns", "columns": ["id"], "source_range": "A1:A2", "table_name": "Achats"},
    ]:
        with pytest.raises(SpreadsheetError):
            validate_plan([operation])
    assert not needs_plan(
        [{"op": "aggregate_rows", "aggregations": [{"function": "sum", "column": "amount"}]}]
    )


def test_complete_operation_contract_is_deferred_to_explicit_tool_details(tmp_path):
    from harness.app import create_app
    from harness.config import Config
    from harness.transports.controls import _catalog, catalog, install_controls
    from harness.transports.schema_compaction import compact_schema
    from harness.transports.tool_names import named_input_schema

    runtime = create_app(Config(tmp_path / "public", tmp_path / "state", compatibility=True))
    try:
        install_controls(runtime)
        initial = catalog(runtime)
        tool = next(item for item in initial if item["name"] == "legacy.file_write")
        initial_schema = compact_schema(named_input_schema(tool["input_schema"]))
        assert "urn:data-explorer:spreadsheet-plan:1" not in json.dumps(initial_schema)
        context = SimpleNamespace(runtime=runtime)
        assert all("operation_contracts" not in item for item in _catalog({}, context)["items"])
        assert all(
            "operation_contracts" not in item for item in _catalog({"details": True}, context)["items"]
        )
        targeted = _catalog({"names": ["file_write"], "details": True}, context)
        detail = targeted["items"][0]["operation_contracts"]["ops_json"]
        assert detail["schema"] == plan_schema()
        assert detail["schema_sha256"] == contract_summary()["schema_sha256"]
        assert len(detail["operations"]) == 42
        assert contract_summary()["discovery_contract_field"] == "items[].operation_contracts.ops_json"
    finally:
        runtime.store.close()


@pytest.mark.parametrize(
    ("tool", "text"),
    [
        ("file_write", '{"cell":"❌ ERREUR [write] unknown_column — Cell contents"}'),
        ("file_write", "❌ ERREUR [inspect] unknown_column — Wrong operation"),
        ("search_columns", "❌ ERREUR [write] unknown_column — Wrong tool"),
        ("file_write", "Prefix ❌ ERREUR [write] unknown_column — Not an envelope"),
        ("file_write", "❌ ERREUR [write] unknown_column — First line\nInjected second line"),
        ("file_write", "❌ ERREUR [write] unknown_column — " + "x" * 2049),
        ("file_write", "❌ ERREUR [write] " + "x" * 65 + " — Invalid code"),
    ],
)
def test_file_worker_rejects_text_as_authoritative_error_receipt(tmp_path, monkeypatch, tool, text):
    from harness.files.execution import DocumentExecution
    from harness.files.service import call

    monkeypatch.setattr('harness.files.execution.subprocess.run',
                        lambda *args, **kwargs: SimpleNamespace(stdout=text, returncode=1))
    if tool == 'search_columns':
        assert call(tool, {}, tmp_path).error.code == 'unknown_tool'
        return
    execution = DocumentExecution(tool, {}, tmp_path)
    execution.run('write', 'file.xlsx', [], 10)
    assert execution.failure['code'] == 'FILE_WORKER_PROTOCOL'
    assert execution.payload is None


@pytest.mark.parametrize(
    ("tool", "command", "code"),
    [
        ("file_write", "write", "sheet_not_found"),
        ("file_inspect", "inspect", "SHEET_NOT_FOUND"),
        ("file_read", "read", "UNKNOWN_COLUMN"),
        ("file_search", "search", "FILE_NOT_FOUND"),
        ("file_join", "join", "INVALID_OPERATION"),
        ("export_query_to_file", "export", "FILE_TOO_LARGE"),
    ],
)
def test_file_worker_typed_error_receipt_preserves_exact_original_codes(tmp_path, monkeypatch, tool, command, code):
    from harness.files.execution import DocumentExecution

    payload = {'ok': False, 'command': command, 'error': {'code': code, 'message': 'Message utile'}}
    monkeypatch.setattr('harness.files.execution.subprocess.run',
                        lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(payload), returncode=1))
    execution = DocumentExecution(tool, {}, tmp_path)
    execution.run(command, 'file.xlsx', [], 10)
    assert execution.failure == {'code': code, 'message': 'Message utile'}


@pytest.mark.parametrize('change', [
    {'command': 'inspect'},
    {'error': {'code': 'x' * 65, 'message': 'Too long code'}},
    {'error': {'code': 'INVALID_OPERATION', 'message': 'x' * 2049}},
    {'error': {'code': 'INVALID_OPERATION', 'message': 'First line\nInjected second line'}},
])
def test_typed_file_error_cannot_mismatch_operation_or_exceed_bounds(tmp_path, monkeypatch, change):
    from harness.files.execution import DocumentExecution

    payload = {'ok': False, 'command': 'write', 'error': {'code': 'UNKNOWN_COLUMN', 'message': 'Unrecognized'}, **change}
    monkeypatch.setattr('harness.files.execution.subprocess.run',
                        lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(payload), returncode=1))
    execution = DocumentExecution('file_write', {}, tmp_path)
    execution.run('write', 'file.xlsx', [], 10)
    assert execution.failure['code'] == 'FILE_WORKER_PROTOCOL'


def test_successful_file_cells_cannot_masquerade_as_worker_errors(tmp_path, monkeypatch):
    from harness.files.execution import DocumentExecution

    text = '❌ ERREUR [read] UNKNOWN_COLUMN — A literal spreadsheet cell'
    payload = {'ok': True, 'command': 'read', 'data': {'rows': [[text]]}, 'meta': {}}
    monkeypatch.setattr('harness.files.execution.subprocess.run',
                        lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(payload), returncode=0))
    execution = DocumentExecution('file_read', {}, tmp_path)
    execution.run('read', 'file.xlsx', [], 10)
    assert execution.failure is None
    assert execution.payload['data']['rows'] == [[text]]


def test_inline_operations_limit_is_enforced_before_json_allocation(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("oversized JSON must be rejected before parsing")

    monkeypatch.setattr("harness.compat.bridge.json.loads", forbidden)
    for oversized in [" " * 1_048_577, "é" * 524_289]:
        with pytest.raises(StoreError) as error:
            LegacyBridge._validate_spreadsheet_plan(oversized)
        assert error.value.code == "spreadsheet_plan_limit"


def test_inspection_precondition_uses_frozen_version_and_rejects_stale_source(tmp_path):
    workspace = tmp_path / "files"
    (workspace / "input").mkdir(parents=True)
    (workspace / "output").mkdir()
    source = workspace / "input/values.csv"
    source.write_bytes(b"id\n001\n")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    arguments = {
        "path": str(source),
        "output": str(workspace / "output/result.xlsx"),
        "expected_sha256": digest,
        "ops_json": '[{"op":"select_columns","columns":["id"]}]',
    }
    prepared = prepare_file_action(workspace, tmp_path / "state", "file_write", arguments)
    source.write_bytes(b"id\n999\n")
    assert prepare_file_action(workspace, tmp_path / "state", "file_write", prepared) == prepared
    with pytest.raises(StoreError) as error:
        prepare_file_action(workspace, tmp_path / "state", "file_write", arguments)
    assert error.value.code == "file_version_conflict"


def test_immutable_read_preserves_real_worker_failure_when_data_is_none(tmp_path, monkeypatch):
    from harness.app import create_app
    from harness.config import Config
    from harness.product.file_scope import conversation_file_scope

    base = create_app(Config(tmp_path / "public", tmp_path / "state", compatibility=True))
    original = Result(
        ok=False, error=Failure("unsupported_workbook_feature", "Unsupported preserved feature")
    )

    class Publications:
        @staticmethod
        def file_state(_workspace, _relative, *, copy_to=None):
            if copy_to is not None:
                copy_to.parent.mkdir(parents=True, exist_ok=True)
                copy_to.write_bytes(b"original document")
            return "a" * 64

    try:
        scope = conversation_file_scope(
            base,
            files_root=tmp_path / "private",
            workspace_id="main",
            session_id="one",
            publications=Publications(),
        )
        monkeypatch.setattr(LegacyBridge, "_invoke", lambda *_args, **_kwargs: original)
        context = SimpleNamespace(
            run_id="run", call_id="call", record_evidence=lambda *_args, **_kwargs: None
        )
        actual = scope.capabilities["legacy.file_inspect"].handler(
            {"path": "input/" + "a" * 32 + ".xlsx"}, context
        )
        assert actual is original and actual.data is None
        assert actual.error.code == "unsupported_workbook_feature"
    finally:
        base.store.close()


def test_real_inspection_exposes_physical_identifier_types_and_exact_digest(tmp_path):
    import openpyxl
    from harness.files.cli import build_parser
    from harness.files.commands import cmd_inspect

    source = tmp_path / "identifiers.xlsx"
    book = openpyxl.Workbook()
    book.active.append(["string_id", "number"])
    book.active.append(["001", 1])
    book.save(source)
    book.close()
    result = cmd_inspect(build_parser().parse_args(["inspect", str(source)]))
    assert result["data"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    columns = result["data"]["columns"]
    assert columns[0]["type"] == "integer"  # retained inference contract, never a cast
    assert columns[0]["physical_types"] == ["string"] and columns[0]["inference_only"]
    assert columns[1]["physical_types"] == ["integer"]
    assert result["data"]["workbook"]["editing_supported"]
    csv = tmp_path / "identifiers.csv"
    csv.write_text("id,amount\n001,10\n", encoding="utf-8")
    inspected = cmd_inspect(build_parser().parse_args(["inspect", str(csv)]))
    assert all(column["physical_types"] == ["string"] for column in inspected["data"]["columns"])


def test_real_cli_new_plan_csv_to_excel_is_atomic_and_preserves_legacy_csv_parsing(tmp_path):
    import openpyxl
    from harness.files.errors import CliError
    from harness.files.cli import build_parser
    from harness.files.commands import cmd_write

    source, target = tmp_path / "achats.csv", tmp_path / "achats.xlsx"
    source.write_text("buyer;amount\n001;12.25\n002;3.50\n", encoding="utf-8-sig")
    original = source.read_bytes()
    plan = [
        {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
        {"op": "partition_sheets", "by": ["buyer"], "keep_source": True},
    ]
    arguments = ["write", str(source), "--output", str(target), "--ops", json.dumps(plan)]
    result = cmd_write(build_parser().parse_args(arguments))
    assert result["meta"]["plan_contract"] == "spreadsheet-plan-1"
    assert source.read_bytes() == original
    book = openpyxl.load_workbook(target)
    try:
        assert len(book.sheetnames) == 3
        assert any(list(sheet.values) == [("buyer", "amount"), ("001", 12.25)] for sheet in book)
    finally:
        book.close()
    previous = target.read_bytes()
    broken = [
        {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
        {"op": "delete_column", "name": "missing"},
    ]
    with pytest.raises(CliError):
        cmd_write(
            build_parser().parse_args(
                ["write", str(source), "--output", str(target), "--overwrite", "--ops", json.dumps(broken)]
            )
        )
    assert target.read_bytes() == previous and source.read_bytes() == original
    assert not list(tmp_path.glob(".spreadsheet-plan-*"))


def test_legacy_only_cli_stays_on_original_numeric_coercion_path(tmp_path):
    from harness.files.cli import build_parser
    from harness.files.commands import cmd_write

    source, target = tmp_path / "legacy.csv", tmp_path / "result.csv"
    source.write_text("amount\n01\n02\n")
    operation = [
        {"op": "aggregate_rows", "aggregations": [{"column": "amount", "function": "sum", "as": "total"}]}
    ]
    result = cmd_write(
        build_parser().parse_args(
            ["write", str(source), "--output", str(target), "--ops", json.dumps(operation)]
        )
    )
    assert "plan_contract" not in result["meta"]
    assert target.read_text() == "total\n3.0\n"
