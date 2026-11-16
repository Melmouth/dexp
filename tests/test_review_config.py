"""Malformed configuration must fail cleanly before starting any connector."""
import json
import subprocess
import sys

import pytest

from harness.config import Config


@pytest.mark.parametrize('content', [
    'harness=[]', 'sources=[]', 'sources="invalid"',
    '[harness]\nstate=5', '[harness]\nstate=""', '[harness]\nname=4',
    '[harness]\ngrants=[""]', '[harness]\nmax_call=5',
    '[sources]\norders=[]', '[sources.orders]\ndriver="sqlite"',
    '[sources.orders]\ndriver="sqlite"\nlocation=42',
    '[sources.orders]\ndriver="sqlite"\nlocation="x"\nschema=5',
    '[sources.orders]\ndriver="sqlite"\nlocation="x"\nschema="attached"',
    '[sources.orders]\ndriver="sqlite"\nlocation="x"\npassword="secret"',
])
def test_invalid_shapes_are_configuration_errors(tmp_path, content):
    path = tmp_path / 'harness.toml'
    path.write_text(content)
    with pytest.raises(ValueError):
        Config.load(path)


def test_cli_does_not_leak_embedded_credentials_or_traceback(tmp_path):
    path = tmp_path / 'harness.toml'
    path.write_text('[sources.orders]\ndriver="postgres"\nlocation="postgres://user:supersecret@host/db"')
    result = subprocess.run([sys.executable, '-m', 'harness', '--config', str(path), 'capabilities'],
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert result.stdout == ''
    assert 'supersecret' not in result.stderr
    assert 'Traceback' not in result.stderr
    assert json.loads(result.stderr)['error']['code'] == 'configuration_error'


def test_arbitrary_named_sources_survive_configuration(tmp_path):
    path = tmp_path / 'harness.toml'
    path.write_text('[sources.finance_2026]\ndriver="postgres"\nlocation="FINANCE_DSN"\nschema="reporting"')
    config = Config.load(path)
    assert config.sources['finance_2026'] == {'driver': 'postgres', 'location': 'FINANCE_DSN', 'schema': 'reporting'}
