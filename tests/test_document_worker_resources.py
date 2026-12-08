"""Document failures keep bounded diagnostics without exposing file contents."""
import json
from types import SimpleNamespace

import pytest

from harness.core import Capability, Registry, Runtime
from harness.files import cli
from harness.files.errors import CliError
from harness.files.execution import DocumentExecution
from harness.files.service import call


@pytest.mark.parametrize('soft,hard,expected', [
    (-1, -1, 512 * 1024 * 1024),
    (64 * 1024 * 1024, -1, 64 * 1024 * 1024),
    (64 * 1024 * 1024, 128 * 1024 * 1024, 64 * 1024 * 1024),
    (1024 * 1024 * 1024, 1024 * 1024 * 1024, 512 * 1024 * 1024),
])
def test_memory_guard_never_raises_an_inherited_limit(monkeypatch, soft, hard, expected):
    assigned = []
    monkeypatch.setattr(cli, 'resource', SimpleNamespace(RLIMIT_AS=1, RLIM_INFINITY=-1,
        getrlimit=lambda _: (soft, hard), setrlimit=lambda _, limits: assigned.append(limits)))
    assert cli._apply_resource_limits() == expected
    assert assigned == [(expected, hard)]


def test_memory_guard_failure_is_explicit_before_document_execution(monkeypatch):
    def denied(*_):
        raise OSError('private operator information')
    monkeypatch.setattr(cli, 'resource', SimpleNamespace(RLIMIT_AS=1, RLIM_INFINITY=-1,
        getrlimit=lambda _: (-1, -1), setrlimit=denied))
    with pytest.raises(CliError) as error:
        cli._apply_resource_limits()
    assert error.value.code == 'FILE_RESOURCE_GUARD_UNAVAILABLE'
    assert 'private' not in error.value.message


@pytest.mark.parametrize('command', ['read', 'export'])
def test_memory_exhaustion_is_a_typed_receipt_including_export(monkeypatch, capsys, command):
    calls = []
    def exhaust(args):
        assert calls == ['limit']
        raise MemoryError('PRIVATE CELL MUST NOT BECOME A MESSAGE')
    monkeypatch.setattr(cli, '_apply_resource_limits', lambda: calls.append('limit') or 123456)
    monkeypatch.setitem(cli._COMMANDS, command, exhaust)
    arguments = ['cli', command, 'output/book.xlsx']
    if command == 'export':
        arguments += ['--format', 'xlsx', '--data-file', 'data.json']
    monkeypatch.setattr(cli.sys, 'argv', arguments)
    with pytest.raises(SystemExit) as exit:
        cli.main()
    assert exit.value.code == 1
    receipt = json.loads(capsys.readouterr().out)
    assert not receipt['ok'] and receipt['error']['code'] == 'FILE_MEMORY_LIMIT'
    assert receipt['_worker_diagnostic'] == {'exception_type': 'MemoryError', 'memory_limit_bytes': 123456}
    assert 'PRIVATE' not in json.dumps(receipt)


def test_reserve_allocation_failure_still_returns_a_typed_receipt(monkeypatch, capsys):
    def exhausted(*_):
        raise MemoryError()
    monkeypatch.setattr(cli, 'bytearray', exhausted, raising=False)
    monkeypatch.setattr(cli.sys, 'argv', ['cli', 'read', 'input/data.csv'])
    with pytest.raises(SystemExit) as exit:
        cli.main()
    assert exit.value.code == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt['error']['code'] == 'FILE_MEMORY_LIMIT'
    assert receipt['_worker_diagnostic']['memory_limit_bytes'] is None


def test_terminated_worker_keeps_signal_without_claiming_success_or_leaking_stderr(tmp_path, monkeypatch):
    monkeypatch.setattr('harness.files.execution.subprocess.run', lambda *a, **k:
        SimpleNamespace(returncode=-9, stdout='', stderr='PRIVATE CONTENT\nMemoryError\n'))
    execution = DocumentExecution('file_write', {}, tmp_path)
    execution.run('write', 'output/book.xlsx', [], 1)
    assert execution.failure['code'] == 'FILE_WORKER_TERMINATED'
    assert execution.backend_diagnostic['signal'] == 9
    assert execution.backend_diagnostic['exception_type'] == 'MemoryError'
    assert 'PRIVATE' not in json.dumps(execution.backend_diagnostic)
    assert execution.payload is None


def test_worker_failure_diagnostics_are_private_in_runtime_and_document_is_unchanged(tmp_path, monkeypatch):
    target = tmp_path / 'input' / 'data.csv'
    target.parent.mkdir()
    target.write_text('id\n1\n')
    before = target.read_bytes()
    monkeypatch.setattr('harness.files.execution.subprocess.run', lambda *a, **k:
        SimpleNamespace(returncode=1, stdout=json.dumps({'ok': False, 'command': 'read',
            'error': {'code': 'FILE_MEMORY_LIMIT', 'message': 'Mémoire disponible dépassée.'},
            '_worker_diagnostic': {'exception_type': 'MemoryError', 'memory_limit_bytes': 536870912,
                'ignored_private_field': 'PRIVATE CONTENT'}}), stderr='PRIVATE CONTENT'))
    registry = Registry()
    registry.register(Capability('fixture.file_read', 'Local document worker fixture',
        lambda args, context: call('file_read', {'path': 'input/data.csv'}, tmp_path)))
    runtime = Runtime(registry)
    try:
        result = runtime.call('fixture.file_read', {})
        assert not result.ok and result.error.code == 'FILE_MEMORY_LIMIT'
        assert result.error.details['backend_diagnostic_retained']
        journal = runtime.store.get_call(result.call_id)['result']
        assert journal['backend_diagnostic']['memory_limit_bytes'] == 536870912
        assert journal['backend_diagnostic']['exception_type'] == 'MemoryError'
        assert 'backend_diagnostic' not in result.to_dict()
        assert 'PRIVATE' not in json.dumps(journal)
        assert target.read_bytes() == before
    finally:
        runtime.store.close()
