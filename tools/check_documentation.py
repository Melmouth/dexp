#!/usr/bin/env python3
"""Check reader guides and local Markdown navigation without network access."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from harness.product.documentation import DOCUMENTATION_FILES

PARSER = MarkdownIt('commonmark').enable('table')
IGNORED = {'.git', '.venv', 'node_modules', '__pycache__', 'dist', 'build'}
READER_FILES = ('README.md', 'AGENTS.md', 'apps/console/README.md', 'apps/console/UPSTREAM.md',
    'product/connectors/README.md', 'product/manifests/README.md', 'DEMO/README.md',
    'DEMO/DEMO.md', 'DEMO/environment/README.md', 'DEMO/environment/semantic/README.md')


def documents(root, *, bundle=False):
    if bundle:
        return sorted(p for p in root.rglob('*.md') if not any(x in IGNORED for x in p.relative_to(root).parts))
    return sorted({*(root / name for name in READER_FILES), *(root / 'docs').rglob('*.md')})


def tokens(path):
    return PARSER.parse(path.read_text(encoding='utf-8'))


def descendants(items):
    for item in items:
        yield item
        yield from descendants(item.children or ())


def anchors(path):
    found, counts = set(), {}
    items = tokens(path)
    for i, token in enumerate(items):
        if token.type == 'heading_open' and i + 1 < len(items):
            children = items[i + 1].children or ()
            text = ''.join(child.content for child in children if child.type in {'text', 'code_inline'})
            slug = re.sub(r'[^\w\-\s]', '', text.lower(), flags=re.UNICODE).replace(' ', '-')
            count = counts.get(slug, 0)
            candidate = slug if count == 0 else f'{slug}-{count}'
            while candidate in found:
                count += 1
                candidate = f'{slug}-{count}'
            counts[slug] = count + 1
            found.add(candidate)
    for token in descendants(items):
        if token.type in {'html_block', 'html_inline'}:
            found.update(re.findall(r'\bid=["\']([^"\']+)["\']', token.content))
    return found


def check(root, paths, *, navigation=False, bundle=False):
    root = root.resolve()
    errors, edges, cache = [], {}, {}
    if bundle:
        entry = root / 'README.md'
        if not entry.is_file() or entry.is_symlink():
            errors.append('README.md: missing or non-regular distribution entry guide')
        actual = {p.relative_to(root / 'docs').as_posix() for p in (root / 'docs').rglob('*.md')}
        required = set(DOCUMENTATION_FILES)
        if actual != required:
            errors.append('Distribution documentation inventory differs from the product contract: '
                          + json.dumps({'missing': sorted(required - actual),
                                        'unexpected': sorted(actual - required)}, ensure_ascii=False))
    for path in paths:
        path = path.absolute()
        if not path.is_file() or path.is_symlink():
            errors.append(f'{path.relative_to(root)}: missing or non-regular guide')
            continue
        relative = path.relative_to(root).as_posix()
        edges[relative] = []
        for token in descendants(tokens(path)):
            if token.type not in {'link_open', 'image'}:
                continue
            target = token.attrGet('href' if token.type == 'link_open' else 'src') or ''
            value = urlsplit(target)
            if value.scheme or value.netloc:
                continue
            destination = (path.parent / unquote(value.path)).resolve() if value.path else path.resolve()
            if not destination.is_relative_to(root):
                errors.append(f'{relative}: target escapes distribution: {target}')
                continue
            if not destination.exists():
                errors.append(f'{relative}: missing target: {target}')
                continue
            if value.fragment and destination.suffix == '.md':
                if destination not in cache:
                    cache[destination] = anchors(destination)
                if unquote(value.fragment) not in cache[destination]:
                    errors.append(f'{relative}: missing anchor: {target}')
            if destination.suffix == '.md':
                edges[relative].append(destination.relative_to(root).as_posix())
    if navigation:
        for path in sorted(root.joinpath('docs').rglob('*.md')):
            relative = path.relative_to(root).as_posix()
            if not any(target != relative for target in edges.get(relative, ())):
                errors.append(f'{relative}: no link to another guide')
        reached, pending = set(), ['README.md']
        while pending:
            node = pending.pop()
            if node not in reached:
                reached.add(node)
                pending.extend(edges.get(node, ()))
        for path in paths:
            relative = path.relative_to(root).as_posix()
            if relative not in reached:
                errors.append(f'{relative}: not reachable from README.md')
    return {'documents': len(paths), 'local_document_links': sum(map(len, edges.values())),
            'external_links_fetched': False, 'errors': errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--bundle', action='store_true', help='Check local links in an extracted distribution')
    args = parser.parse_args()
    root = args.root.resolve()
    result = check(root, documents(root, bundle=args.bundle), navigation=not args.bundle, bundle=args.bundle)
    if not args.bundle:
        actual = {p.relative_to(root / 'docs').as_posix() for p in (root / 'docs').rglob('*.md')}
        if actual != set(DOCUMENTATION_FILES):
            result['errors'].append('Reader documentation inventory differs from packaged documentation')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return bool(result['errors'])


if __name__ == '__main__':
    raise SystemExit(main())
