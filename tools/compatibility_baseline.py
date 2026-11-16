"""Verified, test-only behavior fixtures; no application bootstrap is executed."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/compatibility'


def manifest():
    path = FIXTURES / 'manifest.json'
    if path.is_symlink() or not path.is_file():
        raise ValueError('Compatibility baseline manifest must be a regular file')
    value = json.loads(path.read_text())
    if (value.get('schema_version') != 1 or value.get('archive') != 'algorithms.zip'
            or not isinstance(value.get('files'), dict) or not value['files']):
        raise ValueError('Invalid compatibility baseline manifest')
    return value


@lru_cache(maxsize=1)
def _extracted():
    specification = manifest()
    archive = FIXTURES / specification['archive']
    if archive.is_symlink() or hashlib.sha256(archive.read_bytes()).hexdigest() != specification['archive_sha256']:
        raise ValueError('Compatibility baseline integrity check failed')
    temporary = TemporaryDirectory(prefix='data-explorer-behavior-')
    target = Path(temporary.name)
    try:
        with zipfile.ZipFile(archive) as zipped:
            names = zipped.namelist()
            if sum(info.file_size for info in zipped.infolist()) > 8_000_000:
                raise ValueError('Compatibility baseline exceeds extraction limit')
            if len(names) != len(set(names)) or set(names) != set(specification['files']):
                raise ValueError('Unexpected compatibility baseline member')
            for name in names:
                relative = PurePosixPath(name)
                if (relative.is_absolute() or '..' in relative.parts or '\\' in name
                        or relative.as_posix() != name or not name.startswith('scripts/')):
                    raise ValueError('Unsafe compatibility baseline member')
                info = zipped.getinfo(name)
                if info.file_size > 4_000_000 or (info.external_attr >> 16) & 0o170000 != 0o100000:
                    raise ValueError('Invalid compatibility baseline member type or size')
                raw = zipped.read(name)
                if hashlib.sha256(raw).hexdigest() != specification['files'][name]:
                    raise ValueError('Compatibility baseline member changed')
                destination = target.joinpath(*relative.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(raw)
        return temporary
    except BaseException:
        temporary.cleanup()
        raise


def baseline_path(name: str) -> Path:
    """Return a verified fixture file/directory, retained for this process only."""
    relative = PurePosixPath(name)
    if relative.is_absolute() or '..' in relative.parts or '\\' in name or relative.as_posix() != name:
        raise ValueError('Invalid compatibility fixture path')
    path = Path(_extracted().name).joinpath(*relative.parts)
    if not path.exists():
        raise ValueError('Unknown compatibility fixture')
    return path
