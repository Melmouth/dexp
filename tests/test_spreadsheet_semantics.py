"""Versioned file semantics remain stable when neutral workbook operations are added."""

import json
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest

from harness.compat.file_worker import FileExecution
from harness.spreadsheets import execute_plan, contract_summary


CLI = Path(__file__).resolve().parents[1] / "src/harness/files/cli.py"


def run_file(root, source, target, operations, semantics="legacy-v1"):
    server = SimpleNamespace(_FILE_CLI_PATH=str(CLI))
    execution = FileExecution(
        server, "file_write", {"path": str(source), "output": str(target), "semantics": semantics}, root
    )
    text = execution.run("write", str(source), ["--output", str(target), "--ops", json.dumps(operations)], 30)
    assert not text.startswith("❌"), text
    return execution.result(text)


def test_legacy_default_sort_is_identical_with_neutral_new_operation(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_REPO_ROOT", str(tmp_path))
    source = tmp_path / "input.csv"
    source.write_text("id,label\n10,TEN\n2,TWO\n001,ONE\n")
    sort = {"op": "sort_rows", "by": [{"column": "id", "order": "asc"}]}
    legacy = tmp_path / "legacy.xlsx"
    modern = tmp_path / "neutral.xlsx"
    first = run_file(tmp_path, source, legacy, [sort])
    second = run_file(
        tmp_path,
        source,
        modern,
        [{"op": "select_columns", "columns": ["id", "label"]}, sort, {"op": "freeze_panes", "cell": "A2"}],
    )
    books = [openpyxl.load_workbook(path) for path in (legacy, modern)]
    try:
        values = [list(book.active.values) for book in books]
        assert values[0] == values[1] == [("id", "label"), ("001", "ONE"), ("2", "TWO"), ("10", "TEN")]
        assert all(book.active["A2"].data_type == "s" for book in books)
    finally:
        for book in books:
            book.close()
    assert first["semantics"] == second["semantics"] == "legacy-v1"
    assert first["source_files"] == second["source_files"]
    assert source.read_text() == "id,label\n10,TEN\n2,TWO\n001,ONE\n"


def test_explicit_typed_sort_preserves_lexical_identifiers(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_REPO_ROOT", str(tmp_path))
    source = tmp_path / "input.csv"
    source.write_text("id\n10\n2\n001\n")
    target = tmp_path / "out.csv"
    result = run_file(tmp_path, source, target, [{"op": "sort_rows", "by": [{"column": "id"}]}], "typed-v1")
    assert target.read_text(encoding="utf-8-sig") == "id\n001\n10\n2\n"
    assert result["meta"]["semantics"] == "typed-v1"
    assert result["format"] == "file_result" and isinstance(result["text"], str)


def test_explicit_decimal_cast_keeps_precision_across_sheet_operation(tmp_path):
    source = tmp_path / "input.csv"
    source.write_text("id,amount\n001,12.10\n002,0.20\n")
    target = tmp_path / "out.xlsx"
    result = execute_plan(
        source,
        target,
        [
            {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
            {"op": "freeze_panes", "cell": "A2"},
            {
                "op": "aggregate_rows",
                "aggregations": [{"column": "amount", "function": "sum", "as": "total"}],
            },
        ],
    )
    book = openpyxl.load_workbook(target)
    assert book.active["A2"].value == 12.3
    assert result["operations"][1]["details"]["operations"][0]["comparison_policy"] == "explicit_types"
    book.close()


def test_decimal_csv_is_exact_beyond_excel_precision(tmp_path):
    source = tmp_path / "input.csv"
    source.write_text("amount\n123456789012345678901234567890.01\n0.02\n")
    target = tmp_path / "out.csv"
    execute_plan(
        source,
        target,
        [
            {"op": "cast_columns", "casts": [{"column": "amount", "type": "decimal"}]},
            {
                "op": "aggregate_rows",
                "aggregations": [{"column": "amount", "function": "sum", "as": "total"}],
            },
        ],
    )
    assert target.read_text(encoding="utf-8-sig") == "total\n123456789012345678901234567890.03\n"


def test_unknown_semantics_refuses_before_output(tmp_path):
    target = tmp_path / "out.csv"
    with pytest.raises(Exception) as raised:
        execute_plan(None, target, [{"op": "add_column", "name": "id"}], semantics="future")
    assert raised.value.code == "invalid_semantics" and not target.exists()
    contract = contract_summary()
    assert (
        contract["semantics_versions"] == ["legacy-v1", "typed-v1"]
        and contract["default_semantics"] == "legacy-v1"
    )
