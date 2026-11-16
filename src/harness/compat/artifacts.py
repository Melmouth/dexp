"""Controlled publication of user-requested text through the existing file tool."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
from uuid import uuid4


class PublicationUnavailable(RuntimeError):
    pass


def require_secure_filesystem():
    if os.name != 'posix' or os.open not in os.supports_dir_fd:
        raise PublicationUnavailable('Secure text publication requires a POSIX backend with descriptor-relative filesystem operations')


@contextmanager
def _directory(root, parts):
    require_secure_filesystem()
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def publish_text(workspace, state_path, *, path, content, expected_sha256=None):
    """No executable payload, path traversal or implicit replacement.

    The runtime authorizes the exact path, content and replacement fingerprint
    before entering this function. The publication directory belongs to the
    trusted service, outside the model's native write scope.
    """
    require_secure_filesystem()
    import fcntl
    if not isinstance(content, str) or '\x00' in content or len(content.encode('utf-8')) > 1_048_576:
        raise ValueError('Text artifacts must be UTF-8 text of at most 1 MiB without NUL')
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise ValueError('A bounded relative output path is required')
    relative = Path(path)
    if relative.is_absolute() or any(part in ('..', '.') or part.startswith('.') for part in relative.parts):
        raise ValueError('Use a relative public output path without hidden components or parent traversal')
    if relative.parts[0] == 'output':
        relative = Path(*relative.parts[1:])
    if not relative.name or relative.suffix.lower() not in ('.md', '.txt'):
        raise ValueError('Text publication accepts .md and .txt files')
    if expected_sha256 is not None and (not isinstance(expected_sha256, str)
                                       or not re.fullmatch('[a-f0-9]{64}', expected_sha256)):
        raise ValueError('Replacement requires the exact previous SHA-256 fingerprint')
    output = Path(workspace) / 'output'
    output.mkdir(mode=0o750, exist_ok=True)
    lock_path = Path(state_path) / 'artifact-publication.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    payload = content.encode('utf-8')
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        with _directory(output, relative.parts[:-1]) as directory:
            previous = None
            try:
                existing = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            except FileNotFoundError:
                if expected_sha256 is not None:
                    raise ValueError('The artifact to replace no longer exists') from None
            else:
                try:
                    info = os.fstat(existing)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > 1_048_576:
                        raise ValueError('Existing artifact is not an eligible regular text file')
                    with os.fdopen(os.dup(existing), 'rb') as stream:
                        previous = hashlib.sha256(stream.read()).hexdigest()
                    if expected_sha256 is None or previous != expected_sha256:
                        raise ValueError('Artifact already exists or changed; review its current fingerprint before replacement')
                finally:
                    os.close(existing)
            temporary = '.publish-' + uuid4().hex
            created = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640, dir_fd=directory)
            try:
                with os.fdopen(created, 'wb') as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                if previous is None:
                    os.link(temporary, relative.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                else:
                    current = os.stat(relative.name, dir_fd=directory, follow_symlinks=False)
                    if (current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size) != (
                            info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size):
                        raise ValueError('Artifact changed during publication')
                    os.replace(temporary, relative.name, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
    finally:
        os.close(lock_fd)
    return {'path': 'output/' + relative.as_posix(), 'bytes': len(payload),
            'sha256': hashlib.sha256(payload).hexdigest(), 'replaced': previous is not None,
            'format': 'text_artifact'}
