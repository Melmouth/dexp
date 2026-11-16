from pathlib import Path

import pytest

from harness.config import Config


def test_config_is_relative_to_its_location(tmp_path):
    path = tmp_path / 'harness.toml'
    path.write_text('[harness]\nstate="state"\ngrants=["read", "knowledge.write"]\n')
    config = Config.load(path)
    assert config.workspace == tmp_path
    assert config.state == tmp_path / 'state'
    assert config.grants == ('read', 'knowledge.write')


@pytest.mark.parametrize('value', ['-1', 'true', 'false', '1.5', '"5"'])
def test_invalid_budget_rejected(tmp_path, value):
    path = tmp_path / 'harness.toml'
    path.write_text('[harness]\nmax_calls=' + value)
    with pytest.raises(ValueError):
        Config.load(path)


@pytest.mark.parametrize('setting, expected', [('', 0), ('max_calls=0', 0), ('max_calls=5', 5)])
def test_call_limit_is_opt_in(tmp_path, setting, expected):
    path = tmp_path / 'harness.toml'
    path.write_text('[harness]\n' + setting)
    assert Config.load(path).max_calls == expected
    assert Config(tmp_path, tmp_path / '.harness').max_calls == 0


@pytest.mark.parametrize('relative', ['examples/harness.toml', 'product/workspace.example.toml'])
def test_shipped_configuration_does_not_limit_investigations(relative):
    path = Path(__file__).resolve().parents[1] / relative
    assert Config.load(path).max_calls == 0
