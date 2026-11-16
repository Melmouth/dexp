"""Documentation inventory is static, deterministic and explicit about coverage."""
from pathlib import Path

from tools.documentation_inventory import inventory, render, source_paths


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_inventory_resolves_relative_imports_and_calls_without_running_modules(tmp_path):
    write(tmp_path, 'src/harness/__init__.py', '')
    write(tmp_path, 'src/harness/one.py', 'def execute(): pass\n')
    write(tmp_path, 'src/harness/two.py', 'def execute(): pass\n')
    write(tmp_path, 'src/harness/entry.py', '''
from .one import execute as first
import harness.two
raise RuntimeError("this module must never execute during documentation")
first()
harness.two.execute()
''')
    rows = inventory(tmp_path)
    entry = next(row for row in rows if row['path'].endswith('/entry.py'))
    assert entry['imports'] == ['src/harness/one.py', 'src/harness/two.py']
    assert entry['import_calls'] == entry['imports']
    assert render(rows) == render(inventory(tmp_path))


def test_ts_resolution_preserves_local_modules_but_does_not_scan_dependencies(tmp_path):
    write(tmp_path, 'apps/console/apps/web/src/a.ts', 'export const value = 1;')
    write(tmp_path, 'apps/console/apps/web/src/b.tsx', 'import { value } from "@/a";')
    write(tmp_path, 'apps/console/node_modules/library/index.js', 'throw new Error();')
    write(tmp_path, 'apps/console/dist/output.js', 'throw new Error();')
    write(tmp_path, 'apps/console/packages/harness-mode/a.test.ts', 'throw new Error();')
    rows = inventory(tmp_path)
    assert len(rows) == 2
    assert rows[1]['imports'] == ['apps/console/apps/web/src/a.ts']


def test_script_formats_and_published_migrations_are_included_without_execution(tmp_path):
    names = ['install.py', 'install.sh', 'install.ps1', 'Makefile',
        'DEMO/start.bsh', 'DEMO/environment/models/source.sql',
        'src/harness/persistence/alembic/versions/v1.py', 'product/installers/install_server.py']
    for name in names:
        write(tmp_path, name, '' if name.endswith('.py') else '# static')
    write(tmp_path, 'tests/fixtures/danger.py', 'raise RuntimeError()')
    write(tmp_path, 'DEMO/environment/tests/danger.py', 'raise RuntimeError()')
    assert {path.relative_to(tmp_path).as_posix() for path in source_paths(tmp_path)} == set(names)
    assert len(inventory(tmp_path)) == len(names)


def test_each_import_target_is_present_and_every_index_anchor_is_unique():
    rows = inventory()
    paths = {row['path'] for row in rows}
    assert len(paths) == len(rows)
    assert all(set(row['imports']) <= paths and set(row['import_calls']) <= paths for row in rows)
    text = render(rows)
    assert text.count('<a id="script-') == len(rows)
    assert Path('src/harness/product/runtime_bridge.py').as_posix() in paths
    assert 'apps/console/apps/desktop/src/harness-mode/preload.ts' in paths
    assert 'DEMO/deployment/manager.py' in paths
