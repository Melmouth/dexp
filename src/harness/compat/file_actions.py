"""Consent-bound table edits and exports, prepared on private working copies.

The service owns publication directories. All service writers use the same
lock, but a filesystem lock cannot constrain unrelated host processes. Native
agent processes must have read-only mounts; host administrators remain trusted.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from uuid import uuid4

from harness.core import StoreError

from .artifacts import _directory, require_secure_filesystem


TOOLS = frozenset({'file_write', 'file_join', 'export_query_to_file'})
_CHUNK = 1024 * 1024
_MAX_BYTES = 512 * _CHUNK
_DIGEST = re.compile('[a-f0-9]{64}\\Z')


def _relative(workspace, path):
    if not isinstance(path, str) or not path or len(path) > 4096:
        raise ValueError('File paths must be bounded strings')
    candidate = Path(path)
    if not candidate.is_absolute():
        raise ValueError('Prepared file actions require resolved absolute paths')
    relative = candidate.relative_to(workspace)
    if (not relative.name or len(relative.as_posix()) > 1024
            or any(part in ('.', '..') or part.startswith('.') for part in relative.parts)):
        raise ValueError('Prepared file paths must stay in the public workspace')
    return relative


def _paths(workspace, name, arguments):
    if name not in TOOLS:
        raise ValueError('Unsupported file action')
    fields = ('path', 'right', 'output') if name == 'file_join' else (
        ('path', 'output') if name == 'file_write' else ('path',))
    paths = {field: _relative(workspace, arguments[field]) for field in fields if arguments.get(field)}
    if 'path' not in paths or (name == 'file_join' and not {'right', 'output'} <= paths.keys()):
        raise ValueError('File action requires all source and destination paths')
    target = paths['output'] if 'output' in paths else paths['path']
    return paths, target


@contextmanager
def publication_lock(state_path):
    """The same process-shared lock as controlled text publication."""
    require_secure_filesystem()
    import fcntl
    lock = Path(state_path) / 'artifact-publication.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _state(root, relative, *, copy_to=None):
    """Hash a regular file through no-follow descriptors, optionally copying it."""
    try:
        with _directory(root, relative.parts[:-1]) as directory:
            descriptor = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_BYTES:
            raise ValueError('File actions require regular files of at most 512 MiB')
        digest, size = hashlib.sha256(), 0
        with os.fdopen(os.dup(descriptor), 'rb') as source:
            destination = None
            try:
                if copy_to is not None:
                    copy_to.parent.mkdir(parents=True, exist_ok=True)
                    destination = copy_to.open('xb')
                while block := source.read(_CHUNK):
                    size += len(block)
                    if size > _MAX_BYTES:
                        raise ValueError('File changed beyond the bounded publication size')
                    digest.update(block)
                    if destination is not None:
                        destination.write(block)
            finally:
                if destination is not None:
                    destination.close()
        after = os.fstat(descriptor)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        if any(getattr(before, field) != getattr(after, field) for field in fields) or size != after.st_size:
            raise StoreError('file_version_conflict', 'A file changed while its approved version was being read.')
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def _expected(workspace, name, arguments):
    paths, target = _paths(workspace, name, arguments)
    manifest = arguments.get('expected_files')
    if not isinstance(manifest, list) or not 1 <= len(manifest) <= 3:
        raise ValueError('Prepared file actions require a bounded expected_files manifest')
    expected = {}
    for entry in manifest:
        if not isinstance(entry, dict) or set(entry) != {'path', 'sha256'}:
            raise ValueError('Each file version must contain exactly path and sha256')
        path, fingerprint = entry['path'], entry['sha256']
        if not isinstance(path, str) or path in expected:
            raise ValueError('File versions must have unique relative paths')
        if fingerprint is not None and (not isinstance(fingerprint, str) or not _DIGEST.fullmatch(fingerprint)):
            raise ValueError('File versions require a SHA-256 fingerprint or explicit absence')
        expected[path] = fingerprint
    if set(expected) != {path.as_posix() for path in paths.values()}:
        raise ValueError('File versions must cover exactly every source and destination')
    if [item['path'] for item in manifest] != sorted(expected):
        raise ValueError('Prepared file versions must use canonical path order')
    return paths, target, expected


def prepare_file_action(workspace, state_path, name, arguments, *, state_reader=None):
    """Bind all file versions before consent; exact retries never reread them."""
    require_secure_filesystem()
    prepared = dict(arguments)
    if 'expected_files' in prepared:
        paths, _, expected = _expected(workspace, name, prepared)
        _source_precondition(paths, prepared, expected)
        if prepared.get('ops_file'):
            raise ValueError('A prepared action cannot reopen a mutable operations file')
        return prepared
    paths, _ = _paths(workspace, name, prepared)
    read = state_reader or _state
    with publication_lock(state_path):
        prepared['expected_files'] = [
            {'path': path.as_posix(), 'sha256': read(workspace, path)}
            for path in sorted(set(paths.values()))]
    _source_precondition(paths, prepared, {item['path']: item['sha256'] for item in prepared['expected_files']})
    return prepared


def _source_precondition(paths, arguments, expected):
    fingerprint = arguments.get('expected_sha256')
    if fingerprint is None:
        return
    if not isinstance(fingerprint, str) or not _DIGEST.fullmatch(fingerprint):
        raise ValueError('The inspected source version requires a SHA-256 fingerprint')
    if expected[paths['path'].as_posix()] != fingerprint:
        raise StoreError('file_version_conflict',
            'The source changed since inspection. Inspect its current version before preparing an edit.')


def _verify(workspace, expected, *, staging=None, state_reader=None):
    read = state_reader or _state
    for path, fingerprint in expected.items():
        relative = Path(path)
        current = read(workspace, relative, copy_to=staging / relative if staging is not None else None)
        if current != fingerprint:
            raise StoreError('file_version_conflict',
                'A source or destination file changed after the proposal. Review the current files before requesting a new action.')


@contextmanager
def _destination_directory(workspace, parts):
    with _directory(workspace, ()) as root:
        descriptor = os.dup(root)
        try:
            for part in parts:
                try:
                    os.mkdir(part, mode=0o750, dir_fd=descriptor)
                except FileExistsError:
                    pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            yield descriptor
        finally:
            os.close(descriptor)


def _publish(workspace, relative, staged, *, replace):
    with _destination_directory(workspace, relative.parts[:-1]) as directory:
        temporary = '.publish-' + uuid4().hex
        created = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          0o640, dir_fd=directory)
        try:
            with os.fdopen(created, 'wb') as destination, staged.open('rb') as source:
                while block := source.read(_CHUNK):
                    destination.write(block)
                destination.flush()
                os.fsync(destination.fileno())
            if replace:
                os.replace(temporary, relative.name, src_dir_fd=directory, dst_dir_fd=directory)
            else:
                os.link(temporary, relative.name, src_dir_fd=directory,
                        dst_dir_fd=directory, follow_symlinks=False)
            os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass


def execute_file_action(workspace, state_path, name, arguments, invoke, *, publications=None, context=None):
    """Workers only modify copies. A stale original prevents any publication."""
    paths, target, expected = _expected(workspace, name, arguments)
    _source_precondition(paths, arguments, expected)
    read = publications.file_state if publications is not None else None
    private = Path(state_path) / 'file-actions'
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='action-', dir=private) as temporary:
        staging = Path(temporary)
        with publication_lock(state_path):
            _verify(workspace, expected, staging=staging, state_reader=read)
        staged_args = {key: value for key, value in arguments.items() if key not in {'expected_files', 'expected_sha256'}}
        for field, relative in paths.items():
            local = staging / relative
            local.parent.mkdir(parents=True, exist_ok=True)
            staged_args[field] = str(local)
        result = invoke(staged_args, staging)
        if not result.ok:
            return result
        fingerprint = _state(staging, target)
        if fingerprint is None:
            raise StoreError('file_publication_failed', 'The file operation returned without producing the requested document.')
        staged = staging / target
        size = staged.stat().st_size
        with publication_lock(state_path):
            _verify(workspace, expected, state_reader=read)
            if publications is not None:
                artifact = publications.publish_file(name, arguments, target, staged, expected, context)
            else:
                artifact = None
                _publish(workspace, target, staged, replace=expected[target.as_posix()] is not None)
        if isinstance(result.data.get('text'), str):
            result.data['text'] = result.data['text'].replace(str(staging), str(workspace))
        result.data['publication'] = {'path': target.as_posix(), 'sha256': fingerprint,
            'bytes': size, 'replaced': expected[target.as_posix()] is not None}
        if artifact is not None:
            result.data['artifact'] = artifact
        return result
