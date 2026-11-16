#!/usr/bin/env python3
"""Build a standalone release from an allowlisted, clean source staging area."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from harness.product.documentation import CORE_BUNDLE_README, DOCUMENTATION_FILES

DISTRIBUTED_DOCS = DOCUMENTATION_FILES


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def reject_source_alias(source: Path, path: Path) -> None:
    """Validate every component before opening a file or traversing a directory."""
    path.relative_to(source)
    cursor = path
    while cursor != source:
        if cursor.is_symlink():
            raise ValueError(f'Symlink not allowed in release source: {cursor.relative_to(source)}')
        cursor = cursor.parent


def stage_source(source: Path, target: Path) -> None:
    """Exclude checkout build caches, sandbox, references, workspaces and secrets."""
    package = source / 'src/harness'
    for path in (source / 'pyproject.toml', source / 'uv.lock', package):
        reject_source_alias(source, path)
    # Validate the package root and its parents before starting rglob: the
    # traversal itself must never enumerate an aliased external directory.
    for path in package.rglob('*'):
        reject_source_alias(source, path)
        if path.is_file() and (path.name == '.env' or path.suffix in {'.db', '.sqlite', '.sqlite3'}):
            raise ValueError(f'Runtime data not allowed in package source: {path.relative_to(source)}')
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / 'pyproject.toml', target / 'pyproject.toml')
    shutil.copy2(source / 'uv.lock', target / 'uv.lock')
    shutil.copytree(package, target / 'src/harness', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for name in ('README.md', 'trusted_backend.py'):
        path = source / 'product/connectors' / name
        reject_source_alias(source, path)
        if not path.is_file():
            raise ValueError('Missing reviewed connector template: ' + name)
        destination = target / 'product/connectors' / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)


def run(command: list[str], cwd: Path) -> None:
    environment = {key: value for key, value in os.environ.items()
                   if key not in {'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'}}
    environment.setdefault('SOURCE_DATE_EPOCH', '1793923200')
    completed = subprocess.run(command, cwd=cwd, env=environment, capture_output=True, text=True)
    if completed.returncode:
        # Keep successful builds concise; preserve diagnostics when a build fails.
        sys.stderr.write(completed.stdout[-8000:] + completed.stderr[-8000:])
        raise subprocess.CalledProcessError(completed.returncode, command)


def installer_module(installer: Path):
    spec = importlib.util.spec_from_file_location('_release_installer', installer)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inspect_wheel(wheel: Path, installer: Path) -> str:
    return installer_module(installer).inspect_wheel(wheel)


def verify_packaged_sources(wheel: Path, source: Path) -> None:
    """Reject deleted or modified package files from a stale build cache.

    Wheel metadata has its own installer validation. Every shipped application
    file must still belong to this staged source, and all its Python modules
    must be present. This also catches a reintroduced cache inside the staging.
    """
    expected = {path.relative_to(source / 'src').as_posix()
        for path in (source / 'src/harness').rglob('*.py') if '__pycache__' not in path.parts}
    with zipfile.ZipFile(wheel) as archive:
        packaged = set()
        for item in archive.infolist():
            if item.is_dir() or not item.filename.startswith('harness/'):
                continue
            name = item.filename
            relative = Path(name)
            if '..' in relative.parts or '\\' in name or name in packaged:
                raise ValueError('Invalid or duplicated application path in wheel')
            packaged.add(name)
            path = source / 'src' / relative
            reject_source_alias(source, path)
            if not path.is_file() or archive.read(item) != path.read_bytes():
                raise ValueError('Wheel application file differs from staged source: ' + name)
        if not expected <= packaged:
            raise ValueError('Wheel omits application Python modules from staged source')


def build_release(source: Path, output: Path, *, wheelhouse: Path | None = None,
                  offline: bool = False) -> Path:
    source, output = source.resolve(), output.resolve()
    if shutil.which('uv') is None:
        raise ValueError('The release builder requires uv; the installer itself only needs Python')
    for name in ('pyproject.toml', 'uv.lock', 'src/harness', 'install.py', 'install.sh',
                 'install.ps1', 'docs/INSTALLATION/DEPLOY.md'):
        reject_source_alias(source, source / name)
    for name in DISTRIBUTED_DOCS:
        reject_source_alias(source, source / 'docs' / name)
    project = tomllib.loads((source / 'pyproject.toml').read_text(encoding='utf-8'))['project']
    if project['name'] != 'data-harness':
        raise ValueError('Unexpected project name')
    with tempfile.TemporaryDirectory(prefix='harness-release-') as temporary:
        temporary = Path(temporary)
        staging, bundle = temporary / 'source', temporary / 'bundle'
        stage_source(source, staging)
        run(['uv', 'lock', '--check', '--offline', '--no-python-downloads'], staging)
        bundle.mkdir()
        core_lock = bundle / 'requirements-core.txt'
        run(['uv','export','--frozen','--no-dev','--no-default-groups','--no-emit-project',
             '--no-header','--no-annotate','--format','requirements.txt','--offline',
             '--output-file',str(core_lock),'--no-python-downloads'], staging)
        installer = installer_module(source/'install.py')
        validate_lock = installer.validate_locked_requirements
        validate_lock(core_lock.read_bytes())
        # A standalone wheel carries the same reviewed dependency contract as
        # its complete release. The installer never resolves unlocked extras.
        shutil.copyfile(core_lock, staging/'src/harness/_core-requirements.txt')
        cached_hashes = None
        if wheelhouse is None:
            cached = ROOT/'dist/core-wheelhouse.json'
            if not cached.is_file() or cached.is_symlink():
                raise ValueError('Core wheels are missing; run make install or provide --wheelhouse')
            cached = json.loads(cached.read_text())
            if not isinstance(cached, dict) or cached.get('schema_version') != 1 or cached.get('requirements_sha256') != digest(core_lock):
                raise ValueError('Core wheel cache is stale; run make install')
            if (not isinstance(cached.get('wheelhouse'), str)
                    or not isinstance(cached.get('wheel_hashes'), dict) or not cached['wheel_hashes']):
                raise ValueError('Invalid core wheel cache manifest')
            wheelhouse = Path(cached['wheelhouse'])
            cached_hashes = cached['wheel_hashes']
            installer.validate_wheelhouse(wheelhouse, [core_lock.read_bytes()], expected_hashes=cached_hashes)
        command = ['uv', 'build', '--wheel', '--out-dir', str(bundle), '--no-python-downloads']
        if offline:
            command.append('--offline')
        run(command, staging)
        wheels = list(bundle.glob('*.whl'))
        if len(wheels) != 1:
            raise ValueError('Expected exactly one built wheel')
        version = inspect_wheel(wheels[0], source / 'install.py')
        verify_packaged_sources(wheels[0], staging)
        for extras, filename in [('data', 'requirements-data.txt'), ('mcp', 'requirements-mcp.txt'),
                                 ('data,mcp', 'requirements-data-mcp.txt'),
                                 ('data,mcp,product', 'requirements-data-mcp-product.txt'),
                                 ('data,mcp,product,artifacts','requirements-data-mcp-product-artifacts.txt')]:
            command = ['uv', 'export', '--frozen', '--no-dev', '--no-default-groups', '--no-emit-project',
                       '--no-header', '--no-annotate', '--format', 'requirements.txt',
                       '--output-file', str(bundle / filename), '--offline', '--no-python-downloads']
            for extra in extras.split(','):
                command.extend(['--extra', extra])
            run(command, staging)
            validate_lock((bundle / filename).read_bytes())
        for name in ('install.py', 'install.sh', 'install.ps1'):
            shutil.copy2(source / name, bundle / name)
        (bundle / 'INSTALL.md').write_text(
            '# Installation\n\nVoir le [runtime MCP autonome](docs/INSTALLATION/DEPLOY.md#runtime-mcp-autonome) '
            'et la [recette](docs/INSTALLATION/RECETTE.md).\n', encoding='utf-8')
        (bundle / 'README.md').write_text(CORE_BUNDLE_README, encoding='utf-8')
        for name in DISTRIBUTED_DOCS:
            destination = bundle / 'docs' / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / 'docs' / name, destination)
        shutil.copytree(staging / 'product/connectors', bundle / 'product/connectors')
        if wheelhouse:
            locks = [path.read_bytes() for path in bundle.glob('requirements-*.txt')]
            admitted_wheels = installer.validate_wheelhouse(wheelhouse, locks, expected_hashes=cached_hashes)
            destination = bundle / 'wheelhouse'
            destination.mkdir()
            for path in sorted(wheelhouse.resolve().iterdir()):
                if path.is_symlink() or not path.is_file() or path.suffix != '.whl':
                    raise ValueError('A bundled wheelhouse must contain regular wheel files only')
                shutil.copy2(path, destination / path.name)
            if not any(destination.iterdir()):
                raise ValueError('The wheelhouse is empty')
            installer.validate_wheelhouse(destination, locks, expected_hashes=admitted_wheels)
        files = {path.relative_to(bundle).as_posix(): digest(path)
                 for path in sorted(bundle.rglob('*')) if path.is_file()}
        identity = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:12]
        name = f'data-harness-{version}-{identity}'
        manifest = {'schema_version': 1, 'package': 'data-harness', 'version': version,
                    'wheel': wheels[0].name, 'files': files}
        (bundle / 'release.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n',
                                            encoding='utf-8')
        output.mkdir(parents=True, exist_ok=True)
        archive = output / f'{name}.zip'
        if archive.exists():
            raise ValueError(f'Refusing to overwrite an existing release archive: {archive}')
        descriptor, pending = tempfile.mkstemp(prefix='.release-', suffix='.zip', dir=output)
        os.close(descriptor)
        try:
            with zipfile.ZipFile(pending, 'w', compression=zipfile.ZIP_DEFLATED) as compressed:
                for path in sorted(bundle.rglob('*')):
                    if path.is_file():
                        entry = zipfile.ZipInfo(f'{name}/{path.relative_to(bundle).as_posix()}',
                                                date_time=(2026, 11, 6, 0, 0, 0))
                        entry.compress_type = zipfile.ZIP_DEFLATED
                        entry.external_attr = 0o100644 << 16
                        compressed.writestr(entry, path.read_bytes())
            os.replace(pending, archive)
        finally:
            Path(pending).unlink(missing_ok=True)
        return archive


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/releases')
    parser.add_argument('--wheelhouse', type=Path, help='Include predownloaded dependency wheels')
    parser.add_argument('--offline', action='store_true', help='Build using only cached build dependencies')
    args = parser.parse_args(argv)
    try:
        archive = build_release(ROOT, args.output, wheelhouse=args.wheelhouse, offline=args.offline)
        print(json.dumps({'archive': str(archive), 'sha256': digest(archive)}))
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f'Release build failed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
