"""Distribution and installer behavior, without models, databases or network."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


installer = load_module('release_installer', ROOT / 'install.py')
builder = load_module('release_builder', ROOT / 'tools/build_release.py')


@pytest.mark.parametrize('directive', [
    '-r other.txt', '--extra-index-url https://invalid.example', '--trusted-host invalid.example',
    'package @ file:///tmp/package.whl', '-e local-project', 'package==1',
])
def test_dependency_lock_rejects_unhashed_packages_and_pip_directives(directive):
    hashed = b'allowed==1.0 \\\n    --hash=sha256:' + b'0'*64 + b'\n'
    assert installer.validate_locked_requirements(hashed) == hashed
    with pytest.raises(installer.InstallError, match='hashed dependency lock'):
        installer.validate_locked_requirements(hashed+directive.encode()+b'\n')


@pytest.fixture(scope='module')
def release(tmp_path_factory):
    root = tmp_path_factory.mktemp('release build')
    source = root / 'source'
    builder.stage_source(ROOT, source)
    (source / 'docs').mkdir()
    for name in builder.DISTRIBUTED_DOCS:
        (source / 'docs' / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / 'docs' / name, source / 'docs' / name)
    for filename in ('install.py', 'install.sh', 'install.ps1'):
        shutil.copy2(ROOT / filename, source / filename)
    # A dirty checkout previously packaged this source. The clean staging
    # boundary must exclude both stale build outputs and cached manifests.
    stale = source / 'build/lib/unrelated_project'
    stale.mkdir(parents=True)
    (stale / 'generator.py').write_text('SYNTHETIC_ORACLE_SENTINEL = True\n')
    retired = source / 'build/lib/harness/compat/legacy'
    retired.mkdir(parents=True)
    (retired / 'worker.py').write_text('RETIRED_RUNTIME_SENTINEL = True\n')
    egg = source / 'src/data_harness.egg-info'
    egg.mkdir()
    (egg / 'SOURCES.txt').write_text('build/lib/unrelated_project/generator.py\n'
        'build/lib/harness/compat/legacy/worker.py\n')
    (source / '.env').write_text('DO_NOT_PACKAGE=secret-sentinel\n')
    archive = builder.build_release(source, root / 'archives', offline=True)
    with zipfile.ZipFile(archive) as compressed:
        compressed.extractall(root / 'unpacked')
    bundle = next((root / 'unpacked').iterdir())
    manifest = installer.verify_release(bundle)
    return bundle, bundle / manifest['wheel'], source


def arguments(tmp_path, wheel, *extra):
    return installer.parser().parse_args([
        '--prefix', str(tmp_path / 'runtime with spaces'),
        '--workspace', str(tmp_path / 'workspace with spaces'),
        '--wheel', str(wheel), '--extras', 'none', '--client', 'none', '--offline',
        '--wheelhouse', str(wheel.parent/'wheelhouse'), *extra,
    ])


@pytest.fixture(autouse=True)
def normal_user(monkeypatch):
    if hasattr(os, 'geteuid'):
        monkeypatch.setattr(installer.os, 'geteuid', lambda: 1000)


def test_release_excludes_stale_build_state_and_private_sources(release):
    bundle, wheel, source = release
    with zipfile.ZipFile(wheel) as compressed:
        names = compressed.namelist()
        assert all(name.split('/')[0] == 'harness' or name.split('/')[0].endswith('.dist-info')
                   for name in names)
        assert not any('unrelated_project' in name for name in names)
        assert not any('/compat/legacy/' in name for name in names)
        assert 'harness/graph/schema-v1.json' in names
        entrypoint = next(name for name in names if name.endswith('.dist-info/entry_points.txt'))
        assert 'procurement-sandbox' not in compressed.read(entrypoint).decode()
        assert all(b'SYNTHETIC_ORACLE_SENTINEL' not in compressed.read(name) for name in names)
    assert (source / 'build/lib/unrelated_project/generator.py').exists()


    assert (source / '.env').read_text() == 'DO_NOT_PACKAGE=secret-sentinel\n'
    lock = (bundle / 'requirements-data-mcp.txt').read_text()
    assert 'psycopg2-binary==' in lock and 'mcp==' in lock and '--hash=sha256:' in lock
    assert 'dbt-' not in lock and '://' not in lock
    assert 'sqlglot==30.29.0' in lock
    assert all((bundle / 'docs' / name).is_file() for name in builder.DISTRIBUTED_DOCS)
    assert {path.relative_to(bundle / 'docs').as_posix()
            for path in (bundle / 'docs').rglob('*') if path.is_file()} == set(builder.DISTRIBUTED_DOCS)
    assert 'docs/INSTALLATION/DEPLOY.md' in (bundle / 'INSTALL.md').read_text()
    with zipfile.ZipFile(wheel) as compressed:
        assert 'harness/clients/desktop-seccomp.json' in compressed.namelist()
        assert 'harness/clients/desktop-seccomp-LICENSE.md' in compressed.namelist()
        assert 'harness/clients/business-requirements.toml' in compressed.namelist()


@pytest.mark.parametrize('fault', ['retired', 'modified', 'omitted'])
def test_wheel_source_verification_rejects_stale_or_missing_application_files(tmp_path, fault):
    source = tmp_path / 'source'
    module = source / 'src/harness/current.py'
    module.parent.mkdir(parents=True)
    module.write_text('VALUE = "current"\n')
    wheel = tmp_path / 'data_harness-0.9.0-py3-none-any.whl'
    with zipfile.ZipFile(wheel, 'w') as archive:
        if fault != 'omitted':
            archive.writestr('harness/current.py', 'VALUE = "old"\n' if fault == 'modified' else module.read_bytes())
        if fault == 'retired':
            archive.writestr('harness/deleted.py', 'VALUE = "retired"\n')
    with pytest.raises(ValueError, match='staged source'):
        builder.verify_packaged_sources(wheel, source)


def test_install_reinstall_and_failed_upgrade_preserve_runtime_and_state(tmp_path, release):
    bundle, wheel, _ = release
    args = arguments(tmp_path, wheel)
    args.client = 'both'
    first = installer.install(args)
    workspace = args.workspace
    assert not (workspace / '.harness').exists()
    config = workspace / 'harness.toml'
    config.write_text('# user-owned configuration\n')
    state = workspace / '.harness/knowledge.sqlite'
    state.parent.mkdir()
    state.write_bytes(b'existing workspace knowledge')
    installed_python = args.prefix / first['python']
    client_config = json.loads((workspace / '.mcp.json').read_text())
    assert client_config['mcpServers']['harness']['command'] == str(installed_python)
    assert (workspace / 'AGENTS.md').exists() and (workspace / 'CLAUDE.md').exists()
    client_manifest = (workspace / '.harness-client-profile.json').read_bytes()
    # Run from outside the checkout, with malicious PYTHONPATH, to establish
    # that neither package imports nor sandbox code come from the source tree.
    result = subprocess.run([
        str(installed_python), '-I', '-c',
        'import harness, importlib.util, json; '
        'print(json.dumps({"module":harness.__file__, '
        '"sandbox": importlib.util.find_spec("unrelated_project") is not None}))',
    ], cwd=workspace, env={**os.environ, 'PYTHONPATH': str(ROOT)}, text=True, capture_output=True, check=True)
    observed = json.loads(result.stdout)
    assert observed['module'].startswith(str(args.prefix))
    assert observed['sandbox'] is False
    second = installer.install(args)
    assert second['reused'] is True
    assert second['release'] == first['release']
    assert state.read_bytes() == b'existing workspace knowledge'
    assert config.read_text() == '# user-owned configuration\n'
    assert (workspace / '.harness-client-profile.json').read_bytes() == client_manifest
    old_pointer = (args.prefix / 'current.json').read_bytes()
    old_releases = sorted(path.name for path in (args.prefix / 'releases').iterdir())
    empty_wheelhouse = tmp_path / 'empty wheelhouse'
    empty_wheelhouse.mkdir()
    missing_dependencies = installer.parser().parse_args([
        '--prefix', str(args.prefix), '--workspace', str(workspace), '--release', str(bundle),
        '--offline', '--wheelhouse', str(empty_wheelhouse), '--client', 'none',
    ])
    with pytest.raises(subprocess.CalledProcessError):
        installer.install(missing_dependencies)
    assert (args.prefix / 'current.json').read_bytes() == old_pointer
    assert sorted(path.name for path in (args.prefix / 'releases').iterdir()) == old_releases
    candidate_dir = tmp_path / 'updated'
    candidate_dir.mkdir()
    candidate = candidate_dir / wheel.name
    shutil.copy2(wheel, candidate)
    with zipfile.ZipFile(candidate, 'a') as compressed:
        compressed.comment = b'candidate-release'
    upgrade = arguments(tmp_path, candidate)
    upgrade.wheelhouse = bundle / 'wheelhouse'
    upgrade.client = 'both'
    skill = workspace / '.agents/skills/harness-investigate/SKILL.md'
    skill.write_text(skill.read_text() + '\nUser-authored addition\n')
    with pytest.raises(subprocess.CalledProcessError):
        installer.install(upgrade)
    assert (args.prefix / 'current.json').read_bytes() == old_pointer
    assert sorted(path.name for path in (args.prefix / 'releases').iterdir()) == old_releases
    launcher = args.prefix / 'bin/harness'
    result = subprocess.run([sys.executable, str(launcher), '--help'], cwd=workspace,
                            text=True, capture_output=True, check=True)
    assert 'capabilities' in result.stdout
    assert state.read_bytes() == b'existing workspace knowledge'
    assert skill.read_text().endswith('User-authored addition\n')
    assert (workspace / '.harness-client-profile.json').read_bytes() == client_manifest
    assert not (args.prefix / '.install.lock').exists()
    launcher.write_text('user modified launcher\n')
    with pytest.raises(installer.InstallError, match='User-modified'):
        installer.install(args)
    assert launcher.read_text() == 'user modified launcher\n'


def test_release_hash_mismatch_rejected_before_creating_prefix(tmp_path, release):
    bundle, _, _ = release
    damaged = tmp_path / 'release'
    shutil.copytree(bundle, damaged)
    (damaged / 'requirements-data-mcp.txt').write_text('tampered\n')
    args = installer.parser().parse_args([
        '--release', str(damaged), '--prefix', str(tmp_path / 'prefix'),
        '--workspace', str(tmp_path / 'workspace'), '--client', 'none',
    ])
    with pytest.raises(installer.InstallError, match='integrity'):
        installer.install(args)
    assert not args.prefix.exists()
    assert not args.workspace.exists()


def test_matching_receipt_cannot_reuse_environment_with_missing_core_dependency(tmp_path, release):
    _, wheel, _ = release
    args = arguments(tmp_path, wheel)
    installed = installer.install(args)
    pointer = (args.prefix/'current.json').read_bytes()
    python = args.prefix/installed['python']
    result = subprocess.run([str(python), '-I', '-c',
        'from importlib.metadata import distribution; print(distribution("alembic")._path)'],
        text=True, capture_output=True, check=True)
    metadata = Path(result.stdout.strip())
    metadata.rename(metadata.with_name(metadata.name+'.removed'))
    with pytest.raises(subprocess.CalledProcessError):
        installer.install(args)
    assert (args.prefix/'current.json').read_bytes() == pointer
    assert not (args.prefix/'.install.lock').exists()


def test_matching_receipt_rejects_in_range_dependency_drift_and_evaluates_markers(tmp_path, release):
    _, wheel, _ = release
    args = arguments(tmp_path, wheel)
    installed = installer.install(args)
    pointer = (args.prefix/'current.json').read_bytes()
    python = args.prefix/installed['python']
    active = python.parent.parent.parent
    lock = installer.wheel_core_requirements(wheel)
    # A platform-inapplicable pin must not require an absent distribution.
    inactive = b"not-installed-marker-probe==1 ; python_version < '0' --hash=sha256:" + b'0'*64 + b'\n'
    installer.check_runtime(python, active, installed['version'], lock + b'\n' + inactive)
    result = subprocess.run([str(python), '-I', '-c',
        'from importlib.metadata import distribution; print(distribution("alembic")._path)'],
        text=True, capture_output=True, check=True)
    metadata = Path(result.stdout.strip())
    fields = metadata/'METADATA'
    fields.write_text(re.sub(r'^Version: .+$', 'Version: 1.20.2', fields.read_text(), flags=re.MULTILINE))
    metadata.rename(metadata.with_name('alembic-1.20.2.dist-info'))
    # Standard dependency ranges remain satisfied; the admitted exact lock does not.
    subprocess.run([str(python), '-I', '-m', 'pip', '--isolated', 'check'], check=True)
    with pytest.raises(subprocess.CalledProcessError):
        installer.install(args)
    assert (args.prefix/'current.json').read_bytes() == pointer
    assert not (args.prefix/'.install.lock').exists()


@pytest.mark.parametrize('defect', ['tampered', 'missing', 'extra', 'renamed', 'manifest_path', 'manifest_hash'])
def test_dependency_cache_attests_actual_files_lock_and_manifest(tmp_path, defect):
    cache = tmp_path/'wheels'
    cache.mkdir()
    wheel = cache/'package-1-py3-none-any.whl'
    wheel.write_bytes(b'locked wheel bytes')
    identity = installer.digest(wheel)
    lock = b'package==1 --hash=sha256:' + identity.encode() + b'\n'
    manifest = {wheel.name: identity}
    assert installer.validate_wheelhouse(cache, [lock], expected_hashes=manifest) == manifest
    if defect == 'tampered':
        wheel.write_bytes(b'changed')
    elif defect == 'missing':
        wheel.unlink()
    elif defect == 'extra':
        (cache/'other-1-py3-none-any.whl').write_bytes(wheel.read_bytes())
    elif defect == 'renamed':
        wheel.rename(cache/'renamed-1-py3-none-any.whl')
    elif defect == 'manifest_path':
        manifest = {'../'+wheel.name: identity}
    else:
        manifest[wheel.name] = 'f'*64
    with pytest.raises(installer.InstallError):
        installer.validate_wheelhouse(cache, [lock], expected_hashes=manifest)


def test_reinstall_launcher_failure_cannot_publish_changed_client_endpoint(tmp_path, release, monkeypatch):
    _, wheel, _ = release
    args = arguments(tmp_path, wheel)
    args.client = 'both'
    installer.install(args)
    before = {path.relative_to(args.workspace): path.read_bytes()
              for path in args.workspace.rglob('*') if path.is_file()}
    pointer_before = (args.prefix / 'current.json').read_bytes()
    args.mcp_url = 'http://127.0.0.1:8999/mcp'

    def fail_launchers(*unused):
        raise OSError('simulated launcher publication failure')

    monkeypatch.setattr(installer, 'install_launchers', fail_launchers)
    with pytest.raises(OSError, match='simulated launcher publication failure'):
        installer.install(args)
    assert {path.relative_to(args.workspace): path.read_bytes()
            for path in args.workspace.rglob('*') if path.is_file()} == before
    assert (args.prefix / 'current.json').read_bytes() == pointer_before


def test_manifest_rejects_path_escape_and_symlink(tmp_path):
    secret = tmp_path / 'private'
    secret.write_text('not release material')
    release = tmp_path / 'release'
    release.mkdir()
    manifest = {'schema_version': 1, 'package': 'data-harness', 'wheel': '../private',
                'files': {'../private': installer.digest(secret)}}
    (release / 'release.json').write_text(json.dumps(manifest))
    with pytest.raises(installer.InstallError, match='Invalid release path'):
        installer.verify_release(release)
    (release / 'linked.whl').symlink_to(secret)
    manifest.update(wheel='linked.whl', files={'linked.whl': installer.digest(secret)})
    (release / 'release.json').write_text(json.dumps(manifest))
    with pytest.raises(installer.InstallError, match='Symlink'):
        installer.verify_release(release)


def test_unmanaged_prefix_and_nested_workspace_are_rejected(tmp_path, release):
    _, wheel, _ = release
    args = arguments(tmp_path, wheel)
    args.prefix.mkdir()
    user_file = args.prefix / 'user-file'
    user_file.write_text('preserve me')
    with pytest.raises(installer.InstallError, match='unmanaged'):
        installer.install(args)
    assert user_file.read_text() == 'preserve me'
    assert not (args.prefix / installer.MARKER).exists()
    args.prefix = tmp_path / 'fresh'
    args.workspace = args.prefix / 'project'
    with pytest.raises(installer.InstallError, match='separate directory trees'):
        installer.install(args)
    assert not args.prefix.exists()


def test_standalone_wheel_cannot_install_unlocked_extras(tmp_path, release):
    _, wheel, _ = release
    args = arguments(tmp_path, wheel)
    args.extras = 'data,mcp'
    with pytest.raises(installer.InstallError, match='hashed dependency locks'):
        installer.install(args)
    assert not args.prefix.exists()


def test_prefix_parent_alias_cannot_bypass_workspace_boundary(tmp_path, release):
    _, wheel, _ = release
    args = arguments(tmp_path, wheel)
    args.workspace.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(args.workspace, target_is_directory=True)
    args.prefix = alias / 'runtime'
    with pytest.raises(installer.InstallError, match='separate directory trees'):
        installer.install(args)
    assert not (args.workspace / 'runtime').exists()


def test_endpoint_credentials_rejected_before_installation_without_echo(tmp_path, release, capsys):
    _, wheel, _ = release
    result = installer.main([
        '--prefix', str(tmp_path / 'prefix'), '--workspace', str(tmp_path / 'workspace'),
        '--wheel', str(wheel), '--extras', 'none',
        '--mcp-url', 'https://user:SECRET_SENTINEL@example.invalid/mcp',
    ])
    assert result == 1
    output = capsys.readouterr()
    assert 'SECRET_SENTINEL' not in output.out + output.err
    assert not (tmp_path / 'prefix').exists()


def test_failed_activation_restores_previous_runtime_and_all_client_profiles(tmp_path, release, monkeypatch):
    _, wheel, _ = release
    args = arguments(tmp_path, wheel)
    args.client = 'both'
    original = installer.install(args)
    pointer_before = (args.prefix / 'current.json').read_bytes()
    launcher_before = (args.prefix / 'bin/harness').read_bytes()
    profiles_before = {path.relative_to(args.workspace): (path.read_bytes(), path.stat().st_mode)
                       for path in args.workspace.rglob('*') if path.is_file()}
    candidate_dir = tmp_path / 'updated'
    candidate_dir.mkdir()
    candidate = candidate_dir / wheel.name
    shutil.copy2(wheel, candidate)
    with zipfile.ZipFile(candidate, 'a') as compressed:
        compressed.comment = b'candidate-release'
    args.wheel = candidate
    original_atomic_json = installer.atomic_json
    exported_python = None

    def fail_pointer(path, data):
        nonlocal exported_python
        if path.name == 'current.json':
            config = json.loads((args.workspace / '.mcp.json').read_text())
            exported_python = Path(config['mcpServers']['harness']['command'])
            assert exported_python != args.prefix / original['python']
            assert exported_python.is_file()
            raise OSError('simulated final pointer write failure')
        return original_atomic_json(path, data)

    monkeypatch.setattr(installer, 'atomic_json', fail_pointer)
    with pytest.raises(OSError, match='simulated final pointer write failure'):
        installer.install(args)
    assert (args.prefix / 'current.json').read_bytes() == pointer_before
    assert (args.prefix / 'bin/harness').read_bytes() == launcher_before
    assert {path.relative_to(args.workspace): (path.read_bytes(), path.stat().st_mode)
            for path in args.workspace.rglob('*') if path.is_file()} == profiles_before
    assert exported_python is not None and not exported_python.exists()
    assert not list(args.prefix.glob('.client-rollback-*'))
    subprocess.run([str(args.prefix / original['python']), '-I', '-c', 'import harness.cli'], check=True,
                   cwd=args.workspace)
    assert not (args.prefix / '.install.lock').exists()
    monkeypatch.setattr(installer, 'atomic_json', original_atomic_json)
    repaired = installer.install(args)
    config = json.loads((args.workspace / '.mcp.json').read_text())
    assert config['mcpServers']['harness']['command'] == str(args.prefix / repaired['python'])
    assert (args.prefix / original['python']).is_file()


@pytest.mark.parametrize('failure_mode', ['concurrent_profile_edit', 'after_pointer_replaced'])
def test_activation_edge_failures_never_remove_referenced_environments(
        tmp_path, release, monkeypatch, failure_mode):
    _, wheel, _ = release
    args = arguments(tmp_path, wheel)
    args.client = 'both'
    original = installer.install(args)
    pointer_before = (args.prefix / 'current.json').read_bytes()
    candidate_dir = tmp_path / 'updated'
    candidate_dir.mkdir()
    candidate = candidate_dir / wheel.name
    shutil.copy2(wheel, candidate)
    with zipfile.ZipFile(candidate, 'a') as compressed:
        compressed.comment = b'candidate-release'
    args.wheel = candidate
    original_atomic_json = installer.atomic_json
    profile = args.workspace / '.mcp.json'

    def fail_pointer(path, data):
        if path.name != 'current.json':
            return original_atomic_json(path, data)
        if failure_mode == 'after_pointer_replaced':
            original_atomic_json(path, data)
        else:
            profile.write_text(profile.read_text() + '\n')
        raise OSError('simulated activation interruption')

    monkeypatch.setattr(installer, 'atomic_json', fail_pointer)
    expected = ('Runtime activation completed' if failure_mode == 'after_pointer_replaced'
                else 'rollback could not complete')
    with pytest.raises(installer.InstallError, match=expected):
        installer.install(args)
    exported_python = Path(json.loads(profile.read_text())['mcpServers']['harness']['command'])
    assert exported_python != args.prefix / original['python']
    assert exported_python.is_file()
    assert (args.prefix / original['python']).is_file()
    if failure_mode == 'after_pointer_replaced':
        current = json.loads((args.prefix / 'current.json').read_text())
        assert args.prefix / current['python'] == exported_python
        assert not list(args.prefix.glob('.client-rollback-*'))
    else:
        assert (args.prefix / 'current.json').read_bytes() == pointer_before
        assert profile.read_text().endswith('\n\n')
        snapshots = list(args.prefix.glob('.client-rollback-*/profiles.json'))
        assert len(snapshots) == 1
        if os.name != 'nt':
            assert snapshots[0].stat().st_mode & 0o777 == 0o600
            assert snapshots[0].parent.stat().st_mode & 0o777 == 0o700
    assert not (args.prefix / '.install.lock').exists()


def test_source_staging_refuses_external_symlinks(tmp_path):
    source = tmp_path / 'source'
    package = source / 'src/harness'
    package.mkdir(parents=True)
    (source / 'pyproject.toml').write_text('')
    (source / 'uv.lock').write_text('')
    outside = tmp_path / 'secret.py'
    outside.write_text('SECRET = "test sentinel"')
    (package / 'external.py').symlink_to(outside)
    with pytest.raises(ValueError, match='Symlink'):
        builder.stage_source(source, tmp_path / 'stage')
    assert not (tmp_path / 'stage').exists()


@pytest.mark.parametrize('alias', ['src', 'src/harness'])
def test_staging_rejects_parent_alias_before_traversal(tmp_path, monkeypatch, alias):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'pyproject.toml').write_text('')
    (source / 'uv.lock').write_text('')
    external = tmp_path / 'external'
    external.mkdir()
    destination = source / alias
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.symlink_to(external, target_is_directory=True)

    def forbidden_traversal(*unused, **ignored):
        raise AssertionError('A source alias must be rejected before any directory traversal')

    monkeypatch.setattr(Path, 'rglob', forbidden_traversal)
    with pytest.raises(ValueError, match='Symlink'):
        builder.stage_source(source, tmp_path / 'stage')
    assert not (tmp_path / 'stage').exists()


@pytest.mark.parametrize('alias', ['pyproject.toml', 'install.py', 'docs/INSTALLATION/DEPLOY.md'])
def test_release_input_aliases_rejected_before_reading_or_building(tmp_path, alias):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'pyproject.toml').write_text('[project]\nname = "data-harness"\n')
    external = tmp_path / 'external'
    external.write_text('this is deliberately invalid TOML and not release source')
    destination = source / alias
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.unlink(missing_ok=True)
    destination.symlink_to(external)
    with pytest.raises(ValueError, match='Symlink'):
        builder.build_release(source, tmp_path / 'output', offline=True)
    assert not (tmp_path / 'output').exists()


def test_build_refuses_outdated_dependency_lock(tmp_path, release):
    _, _, source = release
    stale_source = tmp_path / 'source'
    shutil.copytree(source, stale_source)
    project = stale_source / 'pyproject.toml'
    project.write_text(project.read_text().replace('mcp>=1.30,<2', 'mcp>=99,<100'))
    original_lock = (stale_source / 'uv.lock').read_bytes()
    output = tmp_path / 'releases'
    with pytest.raises(subprocess.CalledProcessError):
        builder.build_release(stale_source, output, offline=True)
    assert not output.exists()
    assert (stale_source / 'uv.lock').read_bytes() == original_lock
