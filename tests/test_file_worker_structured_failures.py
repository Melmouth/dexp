"""File failure codes are retained before rendering; text is not the authority."""
import json
from types import SimpleNamespace

import pytest

from harness.compat.file_worker import FileExecution


@pytest.mark.parametrize('error', [
    {'code': 'FILE_READ_FAILED', 'message': 'The admitted file is unavailable.'},
    {'code': 'INVALID_FORMULA', 'message': 'Use an explicit formula operation.'},
])
def test_file_engine_error_is_preserved_as_a_structured_receipt(tmp_path, monkeypatch, error):
    execution = FileExecution(SimpleNamespace(_FILE_CLI_PATH='unused.py'), 'file_read', {}, tmp_path)
    monkeypatch.setattr('harness.compat.file_worker.subprocess.run', lambda *a, **k: SimpleNamespace(
        returncode=1, stdout=json.dumps({'ok': False, 'command': 'read', 'error': error})))
    text = execution.run('read', str(tmp_path / 'x.csv'), [], 1)
    assert execution.failure == error and execution.payload is None
    assert error['code'] in text


def test_bad_file_protocol_is_not_a_trusted_error_or_success(tmp_path, monkeypatch):
    execution = FileExecution(SimpleNamespace(_FILE_CLI_PATH='unused.py'), 'file_read', {}, tmp_path)
    monkeypatch.setattr('harness.compat.file_worker.subprocess.run', lambda *a, **k: SimpleNamespace(
        returncode=1, stdout=json.dumps({'ok': False, 'command': 'read', 'error': {'code': 'bad\ncode', 'message': 'x'}})))
    execution.run('read', str(tmp_path / 'x.csv'), [], 1)
    assert execution.failure['code'] == 'FILE_WORKER_PROTOCOL'


def test_legitimate_cell_containing_error_words_is_a_successful_payload(tmp_path, monkeypatch):
    execution = FileExecution(SimpleNamespace(_FILE_CLI_PATH='unused.py'), 'file_read', {}, tmp_path)
    payload = {'ok': True, 'command': 'read', 'data': {'rows': [['Erreur : ceci est une valeur métier']]},
               'meta': {'truncated': False}}
    monkeypatch.setattr('harness.compat.file_worker.subprocess.run', lambda *a, **k:
        SimpleNamespace(returncode=0, stdout=json.dumps(payload)))
    execution.run('read', str(tmp_path / 'x.csv'), [], 1)
    assert execution.failure is None and execution.payload == payload
