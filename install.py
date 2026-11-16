#!/usr/bin/env python3
"""Install a release in a private prefix, without touching workspace state."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import email.parser
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import uuid
import venv
import zipfile

FORMAT = 1
MARKER = '.harness-install.json'
MANIFEST = 'release.json'
LOCKS = {
    'none': 'requirements-core.txt',
    'data': 'requirements-data.txt',
    'mcp': 'requirements-mcp.txt',
    'data,mcp': 'requirements-data-mcp.txt',
    'data,mcp,product': 'requirements-data-mcp-product.txt',
    'data,mcp,product,artifacts': 'requirements-data-mcp-product-artifacts.txt',
}

LAUNCHER = '''#!/usr/bin/env python3
"""Stable launcher for an installation managed by install.py."""
import json
import os
from pathlib import Path
import sys

prefix = Path(__file__).resolve().parent.parent
try:
    current = json.loads((prefix / 'current.json').read_text(encoding='utf-8'))
    relative = Path(current['python'])
    if relative.is_absolute() or '..' in relative.parts or relative.parts[0] != 'releases':
        raise ValueError('Invalid active environment')
    executable = prefix / relative
    executable.parent.resolve().relative_to((prefix / 'releases').resolve())
    if not executable.is_file():
        raise ValueError('Active Python is missing')
except (OSError, ValueError, KeyError, IndexError) as exc:
    sys.exit('Harness installation unavailable: ' + str(exc))
os.execv(str(executable), [str(executable), '-I', '-m', 'harness', *sys.argv[1:]])
'''
WINDOWS_LAUNCHER = '@echo off\r\npython "%~dp0harness" %*\r\n'


class InstallError(ValueError):
    """A failure which leaves the previously activated environment intact."""


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise InstallError(f'Expected a JSON object: {path.name}')
    return value


def atomic_json(path: Path, data: dict) -> None:
    descriptor, name = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, indent=2, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def relative_file(root: Path, name: str) -> Path:
    if not isinstance(name, str) or '\\' in name or ':' in name:
        raise InstallError('Invalid release path')
    relative = PurePosixPath(name)
    if not relative.parts or relative.is_absolute() or '..' in relative.parts:
        raise InstallError(f'Invalid release path: {name}')
    candidate = root.joinpath(*relative.parts)
    cursor = candidate
    while cursor != root:
        if cursor.is_symlink():
            raise InstallError(f'Symlinks are not allowed in release paths: {name}')
        cursor = cursor.parent
    candidate.resolve().relative_to(root.resolve())
    return candidate


def verify_release(root: Path) -> dict:
    manifest = read_json(relative_file(root, MANIFEST))
    if manifest.get('schema_version') != FORMAT or manifest.get('package') != 'data-harness':
        raise InstallError('Unsupported release manifest')
    files = manifest.get('files')
    if not isinstance(files, dict) or not files:
        raise InstallError('Release manifest has no file inventory')
    for name, expected in files.items():
        if not isinstance(expected, str) or not re.fullmatch(r'[a-f0-9]{64}', expected):
            raise InstallError(f'Invalid SHA256 for {name}')
        path = relative_file(root, name)
        if not path.is_file() or digest(path) != expected:
            raise InstallError(f'Release integrity check failed: {name}')
    if manifest.get('wheel') not in files:
        raise InstallError('Release wheel is missing from its integrity inventory')
    return manifest


def inspect_wheel(wheel: Path) -> str:
    if wheel.suffix != '.whl' or wheel.is_symlink():
        raise InstallError('Expected a regular wheel file')
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata_files = [name for name in names if name.endswith('.dist-info/METADATA')]
        if len(metadata_files) != 1:
            raise InstallError('Expected a single distribution in the wheel')
        metadata_root = metadata_files[0].split('/')[0]
        if not metadata_root.startswith('data_harness-'):
            raise InstallError('Expected a data-harness distribution')
        for name in names:
            parts = PurePosixPath(name).parts
            if (not parts or name.startswith('/') or '..' in parts or '\\' in name
                    or parts[0] not in ('harness', metadata_root)):
                raise InstallError(f'Unexpected wheel content: {name}')
        metadata = email.parser.Parser().parsestr(archive.read(metadata_files[0]).decode('utf-8'))
        if metadata['Name'] != 'data-harness':
            raise InstallError('Incorrect wheel package name')
        version = metadata['Version']
        if not version or not re.fullmatch(r'[A-Za-z0-9.+_-]+', version):
            raise InstallError('Invalid package version')
        return version


def clean_environment() -> dict[str, str]:
    # A caller's source checkout must never become an import source for the install.
    return {key: value for key, value in os.environ.items()
            if key not in {'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'}}


def validate_locked_requirements(raw):
    """Admit pinned requirements and SHA256 hashes, never pip directives."""
    if not isinstance(raw, bytes) or len(raw) > 2_000_000:
        raise InstallError('Invalid hashed dependency lock')
    try:
        text = raw.decode('utf-8')
    except UnicodeError:
        raise InstallError('Invalid hashed dependency lock') from None
    logical, pending = [], ''
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        continued = line.endswith('\\')
        pending += ' ' + (line[:-1] if continued else line)
        if not continued:
            logical.append(pending.strip())
            pending = ''
    requirement = re.compile(
        r'[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9,._-]+\])?'
        r'==[A-Za-z0-9][A-Za-z0-9.!+_-]*'
        r'''(?:\s*;\s*[A-Za-z0-9_'". <>=!~()&|+\-]+)?'''
        r'(?:\s+--hash=sha256:[a-f0-9]{64})+'
    )
    if pending or not logical or any(requirement.fullmatch(line) is None for line in logical):
        raise InstallError('Invalid hashed dependency lock')
    return raw


def wheel_core_requirements(wheel):
    """Read inert, hashed base dependencies after wheel integrity admission."""
    with zipfile.ZipFile(wheel) as archive:
        name = 'harness/_core-requirements.txt'
        if name not in archive.namelist():
            # Historical dependency-free wheels remain installable.
            metadata = next(p for p in archive.namelist() if p.endswith('.dist-info/METADATA'))
            fields = email.parser.Parser().parsestr(archive.read(metadata).decode('utf-8'))
            required = [value for value in fields.get_all('Requires-Dist', []) if 'extra ==' not in value]
            if required:
                raise InstallError('Core dependencies require their hashed release lock')
            return None
        if archive.getinfo(name).file_size > 2_000_000:
            raise InstallError('Oversized core dependency lock')
        raw = archive.read(name)
    return validate_locked_requirements(raw)


def validate_wheelhouse(directory: Path, locks, *, expected_hashes=None):
    """Admit regular locked wheels and optionally attest a cache manifest."""
    if directory.is_symlink() or not directory.is_dir():
        raise InstallError('Invalid dependency wheelhouse')
    allowed = set()
    for raw in locks:
        validate_locked_requirements(raw)
        allowed.update(match.decode() for match in re.findall(rb'--hash=sha256:([a-f0-9]{64})', raw))
    if expected_hashes is not None and (
            not isinstance(expected_hashes, dict) or not expected_hashes
            or any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+\-]*\.whl', name)
                   or not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{64}', value)
                   for name, value in expected_hashes.items())):
        raise InstallError('Invalid dependency wheel cache manifest')
    observed = {}
    for path in sorted(directory.iterdir()):
        if (path.is_symlink() or not path.is_file()
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+\-]*\.whl', path.name)):
            raise InstallError('Unexpected dependency wheel cache entry')
        identity = digest(path)
        if identity not in allowed:
            raise InstallError('Dependency wheel is not admitted by the hashed lock')
        observed[path.name] = identity
    if not observed:
        raise InstallError('The dependency wheelhouse is empty')
    if expected_hashes is not None and observed != expected_hashes:
        raise InstallError('Dependency wheel cache does not match its manifest')
    return observed


def run(command: list[str], *, cwd: Path) -> None:
    subprocess.run(command, cwd=cwd, env=clean_environment(), check=True)


def python_path(environment: Path) -> Path:
    return environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def check_runtime(python: Path, active: Path, version: str, locked_requirements: bytes | None = None) -> None:
    """Verify the admitted environment before activation or a reuse success."""
    run([str(python), '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'check'], cwd=active)
    script = ('import harness, harness.cli; from importlib.metadata import version; '
              'import sys; assert version("data-harness") == sys.argv[1]')
    run([str(python), '-I', '-c', script, version], cwd=active)
    if locked_requirements is not None:
        validate_locked_requirements(locked_requirements)
        # Parse markers in the candidate interpreter, not the installer's host.
        # A private file avoids OS argument-size limits for large extras locks.
        with tempfile.TemporaryDirectory(prefix='harness-runtime-lock-') as temporary:
            lock = Path(temporary) / 'requirements.txt'
            lock.write_bytes(locked_requirements)
            lock.chmod(0o600)
            script = '''from importlib.metadata import version
from packaging.requirements import Requirement
from pathlib import Path
import re, sys
pending = ''
for line in Path(sys.argv[1]).read_text(encoding='utf-8').splitlines():
    line = line.strip()
    if not line or line.startswith('#'):
        continue
    continued = line.endswith('\\\\')
    pending += ' ' + (line[:-1] if continued else line)
    if continued:
        continue
    requirement = Requirement(re.split(r'\\s+--hash=', pending.strip(), maxsplit=1)[0])
    pending = ''
    if requirement.marker is None or requirement.marker.evaluate():
        if not requirement.specifier.contains(version(requirement.name), prereleases=True):
            raise RuntimeError('Installed dependency differs from admitted lock: ' + requirement.name)
'''
            run([str(python), '-I', '-c', script, str(lock)], cwd=active)


def managed_prefix(prefix: Path) -> dict:
    if prefix.is_symlink():
        raise InstallError('The installation prefix must not be a symlink')
    marker = prefix / MARKER
    if marker.exists():
        if marker.is_symlink():
            raise InstallError('The installation marker must not be a symlink')
        info = read_json(marker)
        if info.get('schema_version') != FORMAT or info.get('package') != 'data-harness':
            raise InstallError('This prefix is not a managed harness installation')
        if not isinstance(info.get('managed_files'), dict):
            raise InstallError('Invalid installation file inventory')
        for name, expected in info.get('managed_files', {}).items():
            path = relative_file(prefix, name)
            if not path.is_file() or digest(path) != expected:
                raise InstallError(f'User-modified installation file; refusing to overwrite: {name}')
        return info
    if prefix.exists() and (not prefix.is_dir() or any(prefix.iterdir())):
        raise InstallError('Refusing a nonempty, unmanaged installation prefix')
    prefix.mkdir(parents=True, exist_ok=True)
    info = {'schema_version': FORMAT, 'package': 'data-harness', 'managed_files': {}}
    atomic_json(marker, info)
    return info


@contextmanager
def install_lock(prefix: Path):
    lock = prefix / '.install.lock'
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise InstallError('Installation locked; another installer may be running. '
                           'After checking, remove .install.lock to recover from an interrupted install.') from None
    try:
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(str(os.getpid()) + '\n')
        yield
    finally:
        lock.unlink(missing_ok=True)


def install_launchers(prefix: Path, marker: dict) -> None:
    product_launcher = LAUNCHER.replace("'-m', 'harness'", "'-m', 'harness.product_cli'")
    files = {'bin/harness': LAUNCHER.encode(), 'bin/harness.cmd': WINDOWS_LAUNCHER.encode(),
             'bin/harness-product': product_launcher.encode(),
             'bin/harness-product.cmd': WINDOWS_LAUNCHER
                 .replace('"%~dp0harness"', '"%~dp0harness-product"').encode()}
    # Preflight all paths before writing either launcher.
    for name, content in files.items():
        path = relative_file(prefix, name)
        if path.exists() and name not in marker.get('managed_files', {}):
            raise InstallError(f'Refusing to overwrite an unmanaged file: {name}')
    for name, content in files.items():
        path = prefix / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.read_bytes() != content:
            descriptor, temporary = tempfile.mkstemp(prefix='.launcher-', dir=path.parent)
            try:
                with os.fdopen(descriptor, 'wb') as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                Path(temporary).chmod(0o755 if name in ('bin/harness', 'bin/harness-product') else 0o644)
                os.replace(temporary, path)
            finally:
                Path(temporary).unlink(missing_ok=True)
        path.chmod(0o755 if name in ('bin/harness', 'bin/harness-product') else 0o644)
        marker['managed_files'][name] = hashlib.sha256(content).hexdigest()
    atomic_json(prefix / MARKER, marker)


def export_clients(python: Path, workspace: Path, args: argparse.Namespace,
                   snapshot: Path | None = None) -> None:
    if args.client == 'none':
        return
    command = [str(python), '-I', '-m', 'harness.clients', 'export', '--workspace', str(workspace),
               '--client', args.client, '--token-env', args.token_env]
    if args.mcp_url:
        command.extend(['--mcp-url', args.mcp_url])
    if snapshot:
        command.extend(['--rollback-snapshot', str(snapshot)])
    run(command, cwd=workspace)


def rollback_clients(python: Path, workspace: Path, snapshot: Path) -> None:
    run([str(python), '-I', '-m', 'harness.clients', 'rollback',
         '--workspace', str(workspace), '--snapshot', str(snapshot)], cwd=workspace)


def install(args: argparse.Namespace) -> dict:
    if sys.version_info < (3, 11):
        raise InstallError('Python 3.11 or newer is required')
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        raise InstallError('Run the installer as your normal user, without sudo')
    requested_prefix = args.prefix.expanduser().absolute()
    if requested_prefix.is_symlink():
        raise InstallError('The installation prefix must not be a symlink')
    # Resolve parent aliases before checking the workspace boundary.
    prefix = requested_prefix.resolve()
    workspace = args.workspace.expanduser().resolve()
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', args.token_env):
        raise InstallError('--token-env must name an environment variable')
    if args.mcp_url:
        endpoint = urlsplit(args.mcp_url)
        if (endpoint.scheme not in {'http', 'https'} or not endpoint.hostname or endpoint.username
                or endpoint.password or endpoint.query or endpoint.fragment):
            raise InstallError('--mcp-url must be HTTP(S), without credentials, query or fragment')
        try:
            endpoint.port
        except ValueError:
            raise InstallError('--mcp-url has an invalid port') from None
    extras = args.extras
    release = args.release.expanduser().resolve() if args.release else None
    if release is None and args.wheel is None:
        release = Path(__file__).resolve().parent
    manifest = verify_release(release) if release else None
    if manifest and args.wheel:
        raise InstallError('Choose --release or --wheel, not both')
    wheel = relative_file(release, manifest['wheel']) if manifest else args.wheel.expanduser().absolute()
    version = inspect_wheel(wheel)
    wheel_digest = digest(wheel)
    if args.sha256 and wheel_digest != args.sha256.lower():
        raise InstallError('Wheel SHA256 does not match --sha256')
    requirements = None
    requirements_data = None
    if extras != 'none' or manifest and LOCKS['none'] in manifest['files']:
        name = LOCKS[extras]
        if not manifest or name not in manifest['files']:
            raise InstallError('Extras require a release containing hashed dependency locks; '
                               'use --release, or --extras none for a standalone core wheel')
        requirements = relative_file(release, name)
        validate_locked_requirements(requirements.read_bytes())
    elif extras == 'none':
        requirements_data = wheel_core_requirements(wheel)
    admitted_lock = requirements.read_bytes() if requirements else requirements_data
    wheelhouse = args.wheelhouse.expanduser().resolve() if args.wheelhouse else None
    if wheelhouse is None and release and (release / 'wheelhouse').is_dir():
        wheelhouse = release / 'wheelhouse'
    if wheelhouse is None and (wheel.parent/'wheelhouse').is_dir():
        wheelhouse = wheel.parent/'wheelhouse'
    if wheelhouse and not wheelhouse.is_dir():
        raise InstallError('The wheelhouse must be an existing directory')
    if args.offline and (requirements or requirements_data) and wheelhouse is None:
        raise InstallError('Offline dependencies require --wheelhouse or a bundled wheelhouse')
    if workspace == prefix or prefix in workspace.parents or workspace in prefix.parents:
        raise InstallError('Keep the installation prefix and workspace in separate directory trees')
    if workspace.exists() and not workspace.is_dir():
        raise InstallError('The workspace must be a directory')
    fingerprint = hashlib.sha256(json.dumps({
        'wheel': wheel_digest, 'lock': digest(requirements) if requirements else hashlib.sha256(requirements_data).hexdigest() if requirements_data else None,
        'extras': extras, 'python': list(sys.version_info[:3]), 'platform': sys.platform,
    }, sort_keys=True).encode()).hexdigest()
    marker = managed_prefix(prefix)
    with install_lock(prefix):
        marker = managed_prefix(prefix)
        # Validate before dependency work and, especially, before client export.
        for name in ('bin/harness', 'bin/harness.cmd'):
            path = relative_file(prefix, name)
            if path.exists() and name not in marker['managed_files']:
                raise InstallError(f'Refusing to overwrite an unmanaged file: {name}')
        current_file = relative_file(prefix, 'current.json')
        current = read_json(current_file) if current_file.exists() else None
        reuse = False
        if current:
            active = relative_file(prefix, current.get('release', ''))
            if active.parent != prefix / 'releases':
                raise InstallError('Invalid active release directory')
            receipt = read_json(active / 'installed.json')
            reuse = receipt.get('fingerprint') == fingerprint and python_path(active / 'venv').is_file()
        workspace.mkdir(parents=True, exist_ok=True)
        if reuse:
            python = python_path(active / 'venv')
            check_runtime(python, active, version, admitted_lock)
            install_launchers(prefix, marker)
            export_clients(python, workspace, args)
            return {**current, 'reused': True, 'workspace': str(workspace), 'launcher': str(prefix / 'bin/harness')}
        releases = relative_file(prefix, 'releases')
        releases.mkdir(exist_ok=True)
        active = releases / f'{version}-{fingerprint[:12]}-{uuid.uuid4().hex[:8]}'
        active.mkdir()
        committed = False
        retain_candidate = False
        snapshot_directory = None
        snapshot = None
        try:
            if requirements_data is not None:
                requirements = active/'requirements-core.txt'
                requirements.write_bytes(requirements_data)
            environment = active / 'venv'
            # The venv is created at its final path: entry points embed absolute paths.
            venv.EnvBuilder(with_pip=True).create(environment)
            python = python_path(environment)
            pip = [str(python), '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check']
            options = ['--no-index'] if args.offline else []
            if wheelhouse:
                options.extend(['--find-links', str(wheelhouse)])
            if requirements:
                run([*pip, 'install', '--require-hashes', '--only-binary=:all:', *options,
                     '-r', str(requirements)], cwd=active)
            run([*pip, 'install', '--no-deps', '--no-index', str(wheel)], cwd=active)
            check_runtime(python, active, version, admitted_lock)
            receipt = {'schema_version': FORMAT, 'version': version, 'wheel_sha256': wheel_digest,
                       'fingerprint': fingerprint, 'extras': extras,
                       'requirements_sha256': digest(requirements) if requirements else None}
            atomic_json(active / 'installed.json', receipt)
            install_launchers(prefix, marker)
            if args.client != 'none':
                snapshot_directory = Path(tempfile.mkdtemp(prefix='.client-rollback-', dir=prefix))
                snapshot = snapshot_directory / 'profiles.json'
            export_clients(python, workspace, args, snapshot)
            current = {**receipt, 'release': active.relative_to(prefix).as_posix(),
                       'python': python.relative_to(prefix).as_posix()}
            atomic_json(current_file, current)
            committed = True
            return {**current, 'reused': False, 'workspace': str(workspace),
                    'launcher': str(prefix / 'bin/harness')}
        except BaseException:
            # A signal or final I/O error can arrive after os.replace succeeded.
            # Never remove a venv which current.json already references.
            try:
                observed = read_json(current_file) if current_file.exists() else None
            except (OSError, ValueError) as pointer_error:
                retain_candidate = True
                raise InstallError(
                    'Activation status could not be read. The prepared environment and any '
                    'private client rollback snapshot were retained; inspect current.json before retrying.'
                ) from pointer_error
            if observed and observed.get('release') == active.relative_to(prefix).as_posix():
                committed = True
                raise InstallError('Runtime activation completed, but the installer was interrupted. '
                                   'The active environment and client profiles have been preserved.')
            if snapshot and snapshot.exists():
                try:
                    rollback_clients(python, workspace, snapshot)
                except BaseException as rollback_error:
                    # Concurrent user edits must not be overwritten. Retain any
                    # interpreter which surviving profiles may still reference.
                    retain_candidate = True
                    raise InstallError(
                        'Installation failed and client profile rollback could not complete. '
                        'The CLI pointer was not changed. The prepared environment and private '
                        f'rollback snapshot at {snapshot} have been retained. '
                        'Resolve the reported profile conflict, then rerun the installer.'
                    ) from rollback_error
            raise
        finally:
            if not committed and not retain_candidate:
                shutil.rmtree(active)
            if snapshot_directory and not retain_candidate:
                shutil.rmtree(snapshot_directory)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument('--prefix', type=Path, required=True, help='Private runtime directory')
    result.add_argument('--workspace', type=Path, required=True, help='Separate project workspace')
    source = result.add_mutually_exclusive_group()
    source.add_argument('--release', type=Path, help='Unpacked release directory; defaults to script directory')
    source.add_argument('--wheel', type=Path, help='Standalone core wheel; requires --extras none')
    result.add_argument('--sha256', help='Optional expected wheel digest from a trusted source')
    result.add_argument('--extras', choices=('data,mcp', 'data,mcp,product', 'data,mcp,product,artifacts', 'data', 'mcp', 'none'), default='data,mcp',
                        metavar='EXTRAS', help='data,mcp (default), data, mcp, or none')
    result.add_argument('--client', choices=('both', 'codex', 'claude', 'none'), default='both')
    result.add_argument('--offline', action='store_true')
    result.add_argument('--wheelhouse', type=Path)
    result.add_argument('--mcp-url', help='Remote MCP endpoint; never include credentials in this URL')
    result.add_argument('--token-env', default='HARNESS_MCP_TOKEN')
    return result


def main(argv: list[str] | None = None) -> int:
    try:
        result = install(parser().parse_args(argv))
        print(json.dumps(result, indent=2))
        return 0
    except subprocess.CalledProcessError as exc:
        print(f'Installation command failed (exit status {exc.returncode}); see diagnostics above.',
              file=sys.stderr)
        return 1
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        print(f'Installation failed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
