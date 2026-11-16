"""Source checks measure availability without managing customer infrastructure."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest


@pytest.fixture
def checker():
    spec = importlib.util.spec_from_file_location('check_source_readiness',
        Path(__file__).parents[1] / 'tools/check_source_readiness.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_real_sqlite_check_preserves_existing_rows_and_metadata_only_source_is_not_contacted(checker, tmp_path):
    from harness.connectors.sql import SqlConnector
    from harness.data.sources import Source
    path = tmp_path / 'customer.sqlite3'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE contracts(id INTEGER)')
        connection.execute('INSERT INTO contracts VALUES (42)')
    before = path.read_bytes()
    metadata = SimpleNamespace(name='lineage', capabilities=frozenset({'discover'}))
    report = checker.check_connectors([SqlConnector(Source('customer', 'sqlite', str(path))), metadata])
    assert report['ok'] and report['query_probes'] == 1
    assert report['sources'] == [{'source': 'customer', 'status': 'available'},
        {'source': 'lineage', 'status': 'not_probed', 'reason': 'metadata_only_connector'}]
    assert report['source_services_started'] is False and path.read_bytes() == before


@pytest.mark.parametrize('failure', ['offline', 'invalid_result'])
def test_unavailable_source_never_runs_a_repair_or_exposes_connection_details(checker, failure):
    calls = []
    def query(sql, **arguments):
        calls.append((sql, arguments))
        if failure == 'offline':
            raise RuntimeError('PRIVATE_DSN password=PRIVATE_PASSWORD')
        return {'columns': ['source_ready'], 'rows': [[0]], 'truncated': False}
    connector = SimpleNamespace(name='customer', capabilities=frozenset({'query'}), query=query)
    report = checker.check_connectors([connector])
    assert not report['ok'] and report['sources'][0]['status'] == 'unavailable'
    assert calls == [('SELECT 1 AS source_ready', {'limit': 1})]
    assert report['source_services_started'] is False and 'PRIVATE' not in json.dumps(report)


def test_metadata_only_workspace_needs_no_sql_probe(checker):
    report = checker.check_connectors([SimpleNamespace(name='etl', capabilities=frozenset({'discover'}))])
    assert report['ok'] and report['query_probes'] == 0
    assert report['sources'][0]['status'] == 'not_probed'


def test_configured_missing_source_is_reported_without_creating_database_or_runtime_state(checker, tmp_path):
    (tmp_path / 'harness.toml').write_text('[sources.customer]\ndriver="sqlite"\nlocation="missing.sqlite3"\n')
    report = checker.check(tmp_path)
    assert not report['ok'] and report['sources'] == [{'source': 'customer', 'status': 'unavailable'}]
    assert not (tmp_path / 'missing.sqlite3').exists() and not (tmp_path / '.harness').exists()


def test_only_configured_dsn_values_are_selected_and_environment_is_restored(checker, tmp_path, monkeypatch):
    path = tmp_path / 'credentials.json'
    path.write_text(json.dumps({'CUSTOMER_DSN': 'private dsn', 'HARNESS_MCP_TOKEN': 'private token',
                                'PYTHONPATH': 'untrusted import path'}))
    path.chmod(0o600)
    values = checker.secret_values(path, {'CUSTOMER_DSN'})
    assert values == {'CUSTOMER_DSN': 'private dsn'}
    monkeypatch.setenv('CUSTOMER_DSN', 'original')
    with pytest.raises(RuntimeError):
        with checker.source_environment(values):
            assert os.environ['CUSTOMER_DSN'] == 'private dsn'
            raise RuntimeError('fixture failure')
    assert os.environ['CUSTOMER_DSN'] == 'original'
    path.chmod(0o644)
    with pytest.raises(ValueError):
        checker.secret_values(path, {'CUSTOMER_DSN'})
    path.chmod(0o600)
    with pytest.raises(ValueError):
        checker.secret_values(path, {'PYTHONPATH'})


def test_cli_reports_configuration_failure_without_private_text(checker, monkeypatch, capsys, tmp_path):
    def fail(*args):
        raise RuntimeError('PRIVATE_CONFIGURATION')
    monkeypatch.setattr(checker, 'check', fail)
    assert checker.main(['--workspace', str(tmp_path)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report['ok'] and 'PRIVATE' not in json.dumps(report)
