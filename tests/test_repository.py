import pytest

from harness.core import Registry, Runtime
from harness.plugins.repository import register


def runtime(tmp_path):
    registry = Registry()
    register(registry, tmp_path)
    return Runtime(registry, tmp_path / '.harness/runtime.db')


def test_search_supports_multiple_languages_and_cites_lines(tmp_path):
    (tmp_path / 'query.sql').write_text('SELECT item\nFROM products;\n')
    (tmp_path / 'app.js').write_text('const products = [];\n')
    (tmp_path / '.env').write_text('PASSWORD=products\n')
    result = runtime(tmp_path).call('repository.search', {'query': 'products'})
    assert result.ok
    assert {r['resource'] for r in result.data['hits']} == {'repo:query.sql', 'repo:app.js'}
    assert result.evidence_ids


@pytest.mark.parametrize('path', ['../outside', '/etc/passwd', '.env', '.env.local'])
def test_rejects_private_or_escaping_paths(tmp_path, path):
    result = runtime(tmp_path).call('repository.read', {'path': path})
    assert not result.ok


def test_symlink_escape_and_excessive_result_rejected(tmp_path):
    (tmp_path / 'escape').symlink_to('/etc/passwd')
    app = runtime(tmp_path)
    assert not app.call('repository.read', {'path': 'escape'}).ok
    assert not app.call('repository.list', {'limit': 100000}).ok


def test_read_is_bounded_even_with_long_lines(tmp_path):
    (tmp_path / 'large.txt').write_text('a' * 100000)
    result = runtime(tmp_path).call('repository.read', {'path': 'large.txt'})
    assert result.ok and result.data['truncated']
    assert len(result.data['text']) == 24000
