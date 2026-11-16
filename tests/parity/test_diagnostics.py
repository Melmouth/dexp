import json
import subprocess
import sys


def test_replacement_diagnostics_checks_local_runtime_without_external_calls(tmp_path):
    result = subprocess.run([sys.executable, '-m', 'harness', '--workspace', str(tmp_path),
                             '--legacy', 'doctor'], text=True, capture_output=True, check=True)
    report = json.loads(result.stdout)
    assert report['ok'] and report['journal_readable']
    assert report['capabilities'] == 93
    assert report['sources'] == []
    assert 'no database' in report['scope']


def test_missing_source_configuration_is_not_declared_available(tmp_path, monkeypatch):
    (tmp_path / 'harness.toml').write_text('[sources.fixture]\ndriver="postgres"\nlocation="PARITY_MISSING_DSN"\n')
    monkeypatch.delenv('PARITY_MISSING_DSN', raising=False)
    result = subprocess.run([sys.executable, '-m', 'harness', '--workspace', str(tmp_path),
                             'doctor'], text=True, capture_output=True)
    report = json.loads(result.stdout)
    assert result.returncode == 1 and not report['ok']
    assert report['sources'][0]['connection_tested'] is False
    assert report['sources'][0]['configured'] is False
