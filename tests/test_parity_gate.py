"""The audit must fail on drift instead of silently reapproving source changes."""
import importlib.util
import json
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location('parity_gate', Path(__file__).parents[1] / 'tools/check_parity.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def test_reviewed_compatibility_baseline_is_complete():
    result = gate.verify()
    assert result['tools'] == 72
    assert not result['errors'], result['errors']


@pytest.mark.parametrize('path', [
    'src/harness/core/runtime.py', 'src/harness/core/store.py',
    'tests/parity/test_contracts.py', 'tests/parity/conftest.py', 'tools/check_parity.py',
    'install.py', 'tools/build_release.py', 'tools/prepare_dbt_deployment.py',
    'tests/fixtures/nifi/parity-flow.json',
    'tools/qualify_methodology_behavior.py', 'tools/recipes/empirical_native_acceptance.json',
    'docs/INSTALLATION/RECETTE.md', 'docs/FUNCTIONNALS/TOOLS.md',
])
def test_changed_source_or_evidence_cannot_silently_pass_the_audit(monkeypatch, path):
    actual = gate.fingerprints()
    assert path in actual
    altered = dict(actual)
    altered[path] = 'unreviewed-code'
    monkeypatch.setattr(gate, 'fingerprints', lambda: altered)
    assert any('Reviewed code changed' in error for error in gate.verify()['errors'])


def patch_audit(monkeypatch, change):
    audit_path = gate.ROOT / 'product/manifests/parity.json'
    audit = json.loads(audit_path.read_text())
    change(audit)
    original = Path.read_text
    def read(path, *args, **kwargs):
        return json.dumps(audit) if path == audit_path else original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', read)


def test_nonexistent_parameter_case_cannot_borrow_an_existing_test_function(monkeypatch):
    missing = ('tests/parity/test_contracts.py::'
               'test_every_signature_and_default_matches_original_and_ported_source[DOES_NOT_EXIST]')
    patch_audit(monkeypatch, lambda audit: audit['tools'][0]['contract_tests'].append(missing))
    assert f'Test reference was not collected by pytest: {missing}' in gate.verify()['errors']


@pytest.mark.parametrize(('field', 'value'), [('permission', 'legacy'), ('read_only', True)])
def test_audit_cannot_mislabel_mutation_as_read_only(monkeypatch, field, value):
    def change(audit):
        tool = next(item for item in audit['tools'] if item['name'] == 'km_delete')
        tool[field] = value
    patch_audit(monkeypatch, change)
    assert any(f'Audit {field} differs' in error and 'km_delete' in error
               for error in gate.verify()['errors'])


def test_real_collection_returns_parameter_cases_without_executing_tests(tmp_path, monkeypatch):
    tests = tmp_path / 'tests'
    tests.mkdir()
    (tests / 'test_probe.py').write_text(
        'from pathlib import Path\nimport pytest\n'
        '@pytest.mark.parametrize("value", [1, 2], ids=["one", "two"])\n'
        'def test_probe(value):\n'
        '    Path("executed").write_text(str(value))\n'
        '    raise AssertionError("collection must not execute the test")\n')
    monkeypatch.setattr(gate, 'ROOT', tmp_path)
    monkeypatch.setenv('PYTEST_ADDOPTS', '--deselect tests/test_probe.py::test_probe[one]')
    assert gate.collect_test_nodeids() == {
        'tests/test_probe.py::test_probe[one]', 'tests/test_probe.py::test_probe[two]',
    }
    assert not (tmp_path / 'executed').exists()


def test_incomplete_collection_is_not_accepted_as_evidence(tmp_path, monkeypatch):
    tests = tmp_path / 'tests'
    tests.mkdir()
    (tests / 'test_broken.py').write_text('raise RuntimeError("fixture collection failure")\n')
    monkeypatch.setattr(gate, 'ROOT', tmp_path)
    with pytest.raises(RuntimeError, match='Pytest collection failed with exit code'):
        gate.collect_test_nodeids()
