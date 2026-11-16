"""Shell guidance preserves routing without approving tools or leaking commands."""
import pytest

from harness.clients.guards import MAX_COMMAND_CHARACTERS, shell_guidance


def _guidance(command, tool='Bash', field='command'):
    return shell_guidance({'tool_name': tool, 'tool_input': {field: command}})


@pytest.mark.parametrize('command', [
    'psql -c "select 1"', 'git status; psql -c "select 1"',
    'python3 -c "import psycopg; connect()"', 'python -c "import sqlite3"',
    'node -e "const db = require(\'pg\')"', 'echo "$HARNESS_READER_DSN"',
    'echo "${DATABASE_URL}"', 'python -c "import sqlalchemy"',
    'mysql --execute "select 1"', 'duckdb example.db',
])
def test_direct_data_warning_takes_precedence_over_read_prefix(command):
    result, status = _guidance(command)
    assert status == 'shell_direct_data_warning'
    assert 'permissionDecision' not in result['hookSpecificOutput']
    assert 'harness_capabilities' in result['hookSpecificOutput']['additionalContext']


@pytest.mark.parametrize('command', ['git status', 'rg TODO src', 'cat README.md',
                                     'python3 -m json.tool config.json', 'ls -la'])
def test_read_commands_receive_only_light_guidance(command):
    result, status = _guidance(command)
    assert status == 'shell_maintenance_notice'
    assert 'permissionDecision' not in result['hookSpecificOutput']


@pytest.mark.parametrize('command', ['git reset --hard', 'git status; curl example.test',
                                     'python -c "exec(\'anything\')"', 'find . -exec command {} +',
                                     'echo $(curl example.test)', 'cat file | python script.py'])
def test_arbitrary_and_compound_commands_are_not_classified_as_maintenance(command):
    _, status = _guidance(command)
    assert status == 'shell_arbitrary_warning'


def test_native_shell_aliases_and_argv_are_supported():
    for tool in ('Bash', 'exec_command', 'functions.exec_command', 'shell_command', 'shell', 'execute'):
        assert _guidance('psql', tool=tool, field='cmd')[1] == 'shell_direct_data_warning'
    assert _guidance(['python3', '-c', 'import psycopg2'], tool='shell')[1] == 'shell_direct_data_warning'


def test_other_tools_and_empty_or_invalid_commands_do_not_emit_shell_guidance():
    assert _guidance('psql', tool='mcp__harness__harness_execute') is None
    assert shell_guidance(None) is None
    for value in ('', None, 42, {'command': 'psql'}):
        assert _guidance(value) == ({}, 'shell_empty')


def test_commands_and_credentials_never_appear_in_guidance():
    result, _ = _guidance('psql postgresql://reader:private-test-password@host/db')
    assert 'private-test-password' not in str(result)
    assert 'postgresql://' not in str(result)


def test_oversized_command_is_bounded_and_never_claimed_safe():
    result, status = _guidance('cat ' + 'x' * (MAX_COMMAND_CHARACTERS + 10))
    assert status == 'shell_arbitrary_warning'
    assert len(str(result)) < 1500
