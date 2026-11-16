"""Bounded source exploration, independent of language and project conventions."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from harness.core import Capability, Registry

SKIP = {'.git', '.venv', 'node_modules', '__pycache__', '.harness', '.pytest_cache'}
PRIVATE = {'.env', '.npmrc', '.pypirc', '.netrc', 'credentials', 'id_rsa', 'id_ed25519'}


def _path(root: Path, name: str) -> Path:
    raw = Path(name)
    if raw.is_absolute() or '..' in raw.parts:
        raise ValueError('Expected a workspace-relative path without traversal')
    target = (root / raw).resolve()
    if not target.is_relative_to(root):
        raise ValueError('Path leaves the workspace')
    relative = target.relative_to(root)
    if any(part in PRIVATE or part.startswith('.env.') or part in SKIP for part in relative.parts):
        raise ValueError('Private or excluded resource')
    return target


def register(registry: Registry, root: Path) -> None:
    root = root.resolve()

    def files(arguments, context):
        directory = _path(root, arguments.get('path', '.'))
        limit = arguments.get('limit', 100)
        result = []
        truncated = False
        if directory.is_file():
            return {'files': [{'path': str(directory.relative_to(root)), 'bytes': directory.stat().st_size}],
                    'truncated': False}
        if not directory.is_dir():
            raise ValueError('Resource does not exist')
        for parent, dirs, names in os.walk(directory, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not (Path(parent) / d).is_symlink())
            for name in sorted(names):
                try:
                    path = _path(root, str((Path(parent) / name).relative_to(root)))
                except ValueError:
                    continue
                if not path.is_file():
                    continue
                if len(result) >= limit:
                    truncated = True
                    break
                result.append({'path': str(path.relative_to(root)), 'bytes': path.stat().st_size})
            if truncated:
                break
        return {'files': result, 'truncated': truncated}

    def read(arguments, context):
        path = _path(root, arguments['path'])
        start = arguments.get('start', 1)
        count = arguments.get('lines', 100)
        with path.open('rb') as stream:
            content = stream.read(2_000_001)
        if len(content) > 2_000_000:
            raise ValueError('File exceeds the 2 MB source-reading limit; split it first')
        text = content.decode('utf-8')
        if '\x00' in text:
            raise ValueError('Binary resource')
        lines = text.splitlines()
        excerpt = '\n'.join(lines[start-1:start-1+count])
        return {'resource': f'repo:{path.relative_to(root).as_posix()}', 'start': start,
                'total_lines': len(lines), 'text': excerpt[:24000],
                'sha256': hashlib.sha256(content).hexdigest(), 'bytes': len(content),
                'truncated': start - 1 + count < len(lines) or len(excerpt) > 24000}

    def search(arguments, context):
        query = arguments['query']
        candidates = files({'path': arguments.get('path', '.'), 'limit': 1000}, context)
        hits = []
        scanned = 0
        for entry in candidates['files']:
            if entry['bytes'] > 2_000_000:
                continue
            path = _path(root, entry['path'])
            try:
                content = path.read_text(encoding='utf-8')
            except (UnicodeError, OSError):
                continue
            if '\x00' in content:
                continue
            scanned += 1
            for number, line in enumerate(content.splitlines(), 1):
                if query.casefold() in line.casefold():
                    hits.append({'resource': f"repo:{entry['path']}", 'line': number, 'text': line[:500]})
                    if len(hits) >= arguments.get('limit', 20):
                        return {'hits': hits, 'scanned': scanned, 'truncated': True}
        return {'hits': hits, 'scanned': scanned, 'truncated': candidates['truncated']}

    def schema(properties, required=()):
        return {'type': 'object', 'properties': properties, 'required': list(required),
                'additionalProperties': False}

    from harness.core.semantics import standard_semantics
    path_prop = {'type': 'string', 'minLength': 1}
    registry.register(Capability('repository.list', 'List bounded workspace files', files,
        semantics=standard_semantics('repository.list'),
        input_schema=schema({'path': path_prop, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 1000}})))
    registry.register(Capability('repository.read', 'Read a bounded source excerpt and its full-file SHA256 for safe replacement', read,
        semantics=standard_semantics('repository.read'),
        input_schema=schema({'path': path_prop, 'start': {'type': 'integer', 'minimum': 1},
                             'lines': {'type': 'integer', 'minimum': 1, 'maximum': 500}}, ['path'])))
    registry.register(Capability('repository.search', 'Literal text search across source languages', search,
        semantics=standard_semantics('repository.search'),
        input_schema=schema({'path': path_prop, 'query': {'type': 'string', 'minLength': 1},
                             'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}, ['query'])))
