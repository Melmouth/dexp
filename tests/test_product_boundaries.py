"""Prevent source/provider/application coupling in the reusable kernel."""
import ast
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from tools.compatibility_baseline import baseline_path, manifest

ROOT = Path(__file__).resolve().parents[1]


def imports(path):
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            yield from (item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def test_kernel_imports_neither_model_providers_nor_product_or_connector_implementations():
    forbidden = ('harness.product', 'harness.clients', 'harness.models', 'harness.compat',
                 'harness.connectors', 'openai', 'anthropic', 'litellm', 'db_sandbox_demo')
    for path in (ROOT / 'src/harness/core').glob('*.py'):
        assert not any(name == prefix or name.startswith(prefix + '.')
            for name in imports(path) for prefix in forbidden), path


def test_connectors_do_not_depend_on_model_or_ui_implementations():
    forbidden = ('harness.product', 'harness.clients', 'harness.models', 'openai', 'anthropic', 'litellm')
    for path in (ROOT / 'src/harness/connectors').glob('*.py'):
        assert not any(name == prefix or name.startswith(prefix + '.')
            for name in imports(path) for prefix in forbidden), path


def test_product_source_does_not_import_a_development_laboratory():
    for path in (ROOT / 'src/harness').rglob('*.py'):
        assert not any(name.startswith('db_sandbox_demo') for name in imports(path)), path
    project = (ROOT / 'pyproject.toml').read_text()
    assert 'dbt-postgres' not in project
    assert 'db_sandbox_demo' not in (ROOT / 'Makefile').read_text()


def test_immutable_behavior_fixture_retains_all_hashes_and_public_contracts():
    contract = manifest()
    for name, expected in contract['files'].items():
        assert hashlib.sha256(baseline_path(name).read_bytes()).hexdigest() == expected
    assert hashlib.sha256((ROOT / 'src/harness/compat/tool-manifest.json').read_bytes()).hexdigest() == contract['public_tools_sha256']


@pytest.mark.parametrize('name', ['../outside', '/tmp/outside', 'scripts/../outside', 'scripts\\outside', ''])
def test_baseline_path_cannot_escape_its_verified_fixture(name):
    with pytest.raises(ValueError):
        baseline_path(name)


def test_fixture_archive_tampering_is_refused_before_extraction(tmp_path, monkeypatch):
    path = ROOT / 'tools/compatibility_baseline.py'
    spec = importlib.util.spec_from_file_location('_baseline_integrity_check', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    original = manifest()
    (tmp_path / 'manifest.json').write_text(json.dumps(original))
    (tmp_path / original['archive']).write_bytes(b'broken archive')
    monkeypatch.setattr(module, 'FIXTURES', tmp_path)
    with pytest.raises(ValueError, match='integrity'):
        module.baseline_path('scripts/data_analysis/server.py')
