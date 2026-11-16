"""Dependency rules for trusted calculation code and inert historical oracles."""

import ast
from importlib.util import resolve_name
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "src" / "harness"
RETIRED = ("harness.compat.legacy", "harness.compat.worker", "harness.compat.query_worker")


def imports(tree, path):
    package = '.'.join(('harness', *path.relative_to(SOURCE).parent.parts))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name('.' * node.level + (node.module or ''), package) if node.level else node.module
            if base:
                yield base
                yield from (base + '.' + alias.name for alias in node.names if alias.name != '*')


def test_runtime_never_imports_retired_engines_or_qualification_oracles():
    violations = []
    for path in SOURCE.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for module in imports(tree, path):
            if module.startswith((*RETIRED, "tests.", "tools.compatibility_baseline")):
                violations.append((str(path.relative_to(SOURCE)), module))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args:
                first = node.args[0]
                if (
                    isinstance(first, ast.Constant)
                    and isinstance(first.value, str)
                    and first.value.startswith(RETIRED)
                ):
                    violations.append((str(path.relative_to(SOURCE)), first.value))
    assert violations == []
    assert not (SOURCE / "compat" / "legacy").exists()


def test_analysis_and_typed_values_depend_on_ports_not_execution_adapters():
    files = [
        *(SOURCE / "analysis").glob("*.py"),
        SOURCE / "results" / "values.py",
        SOURCE / "results" / "capture.py",
    ]
    forbidden = (
        "harness.compat",
        "harness.connectors",
        "harness.product",
        "harness.models",
        "psycopg2",
        "subprocess",
        "requests",
        "httpx",
    )
    violations = [
        (str(path.relative_to(SOURCE)), module)
        for path in files
        for module in imports(ast.parse(path.read_text()), path)
        if module.startswith(forbidden)
    ]
    assert violations == []


def test_result_and_calculation_services_cannot_execute_python_received_as_data():
    violations = []
    for package in ("analysis", "results", "connectors", "compat"):
        for path in (SOURCE / package).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.Call):
                    continue
                target = node.func
                builtin = isinstance(target, ast.Name) and target.id in {
                    "eval",
                    "exec",
                    "compile",
                    "__import__",
                }
                dynamic = isinstance(target, ast.Attribute) and target.attr in {
                    "spec_from_file_location",
                    "SourceFileLoader",
                    "exec_module",
                    "run_path",
                }
                qualified = (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "builtins"
                    and target.attr in {"eval", "exec", "compile", "__import__"}
                )
                if builtin or dynamic or qualified:
                    violations.append((str(path.relative_to(SOURCE)), node.lineno))
    assert violations == []
