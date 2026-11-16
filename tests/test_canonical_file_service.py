"""Complete local document pipeline, without historical bootstrap or model calls."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys

import openpyxl
import pytest

from harness.files.paths import atomic_write
from harness.files.service import call
from harness.reporting.pdf_cli import generate_pdf


@pytest.mark.parametrize("extension", ["csv", "xlsx"])
def test_query_export_uses_trusted_port_and_keeps_literals_and_precision(tmp_path, extension):
    invocations = []
    target = tmp_path / f"report.{extension}"
    amount = Decimal("1234567890123456789.0123456789")

    def fetch(sql, db, *, max_rows):
        invocations.append((sql, db, max_rows))
        return ["amount", "name"], [(amount, "=1+1")], True

    result = call(
        "export_query_to_file",
        {
            "path": str(target),
            "sql": "SELECT amount, name FROM items",
            "db": "client",
            "format": extension,
            "max_rows": 1,
        },
        tmp_path,
        fetch,
    )
    assert result.ok, result.to_dict()
    assert invocations == [("SELECT amount, name FROM items", "client", 1)]
    assert result.data["meta"]["truncated"] is True
    assert result.data["meta"]["source_population_total"] is None
    assert result.data["meta"]["source"] == "client"
    assert result.data["data"] == {}
    if extension == "csv":
        assert str(amount) in target.read_text()
        assert "=1+1" in target.read_text()
    else:
        book = openpyxl.load_workbook(target)
        try:
            assert book.active["A2"].value == str(amount)
            assert book.active["B2"].value == "=1+1"
            assert book.active["B2"].data_type == "s"
        finally:
            book.close()


@pytest.mark.parametrize(
    "arguments,code",
    [
        ({"format": "pdf"}, "INVALID_OPERATION"),
        ({"format": "xlsx"}, "FORMAT_MISMATCH"),
        ({"max_rows": 500001}, "ROW_LIMIT"),
        ({"max_rows": True}, "ROW_LIMIT"),
        ({"overwrite": False}, "WRITE_REFUSED_NO_OVERWRITE"),
    ],
)
def test_invalid_exports_never_query_or_mutate_existing_file(tmp_path, arguments, code):
    target = tmp_path / "report.csv"
    target.write_bytes(b"preserved")

    def forbidden(*args, **kwargs):
        pytest.fail("Invalid export must not touch a source")

    result = call(
        "export_query_to_file",
        {
            "sql": "SELECT 1",
            "path": str(target),
            **arguments,
        },
        tmp_path,
        forbidden,
    )
    assert not result.ok and result.error.code == code
    assert target.read_bytes() == b"preserved"


@pytest.mark.parametrize("existing", [False, True])
def test_scalar_conversion_and_late_styling_failure_publish_nothing(tmp_path, existing):
    source, target = tmp_path / "source.csv", tmp_path / "target.xlsx"
    source.write_text("id,amount\n001,12.50\n")
    if existing:
        book = openpyxl.Workbook()
        book.active["A1"] = "Existing sheet must be preserved"
        book.save(target)
        book.close()
    previous = target.read_bytes() if existing else None
    operations = [
        {"op": "add_column", "name": "new", "default": "value"},
        {"op": "add_chart", "value_columns": ["absent"]},
    ]
    result = call(
        "file_write",
        {"path": str(source), "output": str(target), "overwrite": True, "ops_json": json.dumps(operations)},
        tmp_path,
    )
    assert not result.ok, result.to_dict()
    assert result.error.code == "INVALID_OPERATION"
    assert source.read_text() == "id,amount\n001,12.50\n"
    assert target.read_bytes() == previous if existing else not target.exists()
    assert not list(tmp_path.glob(".document-write-*"))


def test_operations_file_is_workspace_relative_and_execution_stays_isolated(tmp_path, monkeypatch):
    source = tmp_path / "source.csv"
    source.write_text("amount\n3\n")
    (tmp_path / "plan.json").write_text(
        json.dumps(
            [
                {"op": "add_computed_column", "name": "double", "expression": "amount * 2"},
            ]
        )
    )
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-not-a-secret")
    original_run = subprocess.run
    calls = []

    def observe(argv, **kwargs):
        calls.append((argv, kwargs["env"]))
        return original_run(argv, **kwargs)

    monkeypatch.setattr("harness.files.execution.subprocess.run", observe)
    result = call(
        "file_write", {"path": "source.csv", "output": "result.csv", "ops_file": "plan.json"}, tmp_path
    )
    assert result.ok, result.to_dict()
    assert (tmp_path / "output/result.csv").read_text() == "amount,double\n3,6.0\n"
    assert calls[0][0][1:4] == ["-I", "-m", "harness.files.cli"]
    assert "OPENAI_API_KEY" not in calls[0][1]
    assert result.data["source_files"][0]["path"] == "source.csv"
    assert result.data["meta"]["executed_operations"][0]["name"] == "double"


def test_concurrent_atomic_writes_never_share_staging_path(tmp_path):
    target = tmp_path / "output.csv"
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(
            executor.map(
                lambda number: atomic_write(target, lambda stage: stage.write_text(str(number) * 1000)),
                range(8),
            )
        )
    assert len(target.read_text()) == 1000
    assert len(set(target.read_text())) == 1
    assert list(tmp_path.iterdir()) == [target]


def test_operator_pdf_cli_and_function_share_product_renderer(tmp_path):
    source = tmp_path / "report.md"
    source.write_text("# Résultat\n\nUne conclusion vérifiée.\n")
    target = tmp_path / "report.pdf"
    process = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "harness.reporting.pdf_cli",
            "--input",
            str(source),
            "--title",
            "Analyse",
            "--subtitle",
            "Résultat",
            "--color",
            "bleu",
            "--output",
            str(target),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert process.returncode == 0, process.stderr
    assert target.read_bytes().startswith(b"%PDF-")
    before = target.read_bytes()
    with pytest.raises(ValueError):
        generate_pdf("# Content", str(target), color="unknown")
    assert target.read_bytes() == before
