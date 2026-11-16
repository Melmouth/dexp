#!/usr/bin/env python3
"""Document static script dependencies without importing or executing the product.

Imports describe possible coupling, not a complete runtime call graph. Dynamic
factories, process arguments and network boundaries have a separate reviewed
contract in docs/ARCHITECTURE/INTERFACES.md.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
AREAS = ('src/harness', 'tools', 'product', 'DEMO', 'apps/console', 'examples', 'packs')
ROOT_SCRIPTS = ('install.py', 'install.sh', 'install.ps1', 'Makefile')
EXTENSIONS = {'.py', '.ts', '.tsx', '.js', '.mjs', '.cjs', '.sh', '.bsh', '.ps1', '.sql'}
EXCLUDED = {'node_modules', '.git', '.venv', '__pycache__', 'dist', 'build',
            'test-results', 'playwright-report', 'tests', 'fixtures', 'native'}
TARGET = 'docs/ARCHITECTURE/COMMUNICATIONS.md'


def source_paths(root: Path) -> list[Path]:
    found = {root / name for name in ROOT_SCRIPTS if (root / name).is_file()}
    for area in AREAS:
        for directory, children, files in os.walk(root / area, followlinks=False):
            children[:] = sorted(name for name in children if name not in EXCLUDED
                                 and not (Path(directory) / name).is_symlink())
            for name in files:
                path = Path(directory) / name
                if (not path.is_file() or path.is_symlink() or path.suffix not in EXTENSIONS
                        or '.test.' in name or '.spec.' in name):
                    continue
                found.add(path)
    return sorted(found)


def module_name(relative: str) -> str | None:
    if not relative.endswith('.py'):
        return None
    parts = relative.removesuffix('.py').split('/')
    if parts[0] == 'src':
        parts.pop(0)
    if parts[-1] == '__init__':
        parts.pop()
    return '.'.join(parts)


def python_dependencies(path: Path, root: Path, modules: dict[str, str]):
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    relative = path.relative_to(root).as_posix()
    current = module_name(relative)
    package = current if path.name == '__init__.py' else current.rpartition('.')[0]
    imports, aliases, calls, dynamic = set(), {}, set(), set()

    def resolve(name):
        probe = name
        while probe:
            if probe in modules:
                return modules[probe]
            probe = probe.rpartition('.')[0]
        # Standalone operator scripts may import their adjacent modules.
        local = path.parent / (name.replace('.', '/') + '.py')
        if local.is_file():
            value = local.relative_to(root).as_posix()
            if value in modules.values():
                return value
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for value in node.names:
                target = resolve(value.name)
                if target:
                    imports.add(target)
                    aliases.setdefault(value.asname or value.name, set()).add(target)
        elif isinstance(node, ast.ImportFrom):
            prefix = node.module or ''
            if node.level:
                parts = package.split('.') if package else []
                prefix = '.'.join(parts[:len(parts) - node.level + 1] + ([prefix] if prefix else []))
            for value in node.names:
                target = resolve(prefix + '.' + value.name) or resolve(prefix)
                if target:
                    imports.add(target)
                    aliases.setdefault(value.asname or value.name, set()).add(target)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = ast.unparse(node.func)
        matches = [name for name in aliases if function == name or function.startswith(name + '.')]
        if matches:
            calls.update(aliases[max(matches, key=len)])
        if (function.endswith(('import_module', '__import__', 'create_subprocess_exec',
                              'create_subprocess_shell', 'Popen', 'subprocess.run',
                              'Process', 'socket', 'urlopen', 'execv', 'execve'))
                or 'httpx.' in function):
            dynamic.add((node.lineno, function))
    imports.discard(relative)
    calls.discard(relative)
    return sorted(imports), sorted(calls), sorted(dynamic)


def javascript_dependencies(path: Path, root: Path, paths: set[str]):
    text = path.read_text(encoding='utf-8')
    names = re.findall(r'''(?:\bfrom\s+|\bimport\s*\(?\s*|\brequire\s*\(\s*)["']([^"']+)["']''', text)
    found = set()
    for name in names:
        if name.startswith('.'):
            candidate = path.parent / name
        elif name.startswith('@/'):
            candidate = root / 'apps/console/apps/web/src' / name[2:]
        else:
            continue
        candidate = candidate.resolve()
        if not candidate.is_relative_to(root.resolve()):
            continue
        probes = [candidate, *(Path(str(candidate) + ext) for ext in ('.ts', '.tsx', '.mjs', '.js')),
                  *(candidate / ('index' + ext) for ext in ('.ts', '.tsx', '.js'))]
        if candidate.suffix in {'.js', '.mjs'}:
            probes.extend(candidate.with_suffix(ext) for ext in ('.ts', '.tsx'))
        for probe in probes:
            relative = probe.relative_to(root.resolve()).as_posix()
            if relative in paths:
                found.add(relative)
                break
    return sorted(found)


def provenance(root):
    path = root / 'apps/console/UPSTREAM.json'
    if not path.exists():
        return {}
    upstream = json.loads(path.read_text())
    patches_path = root / 'apps/console/PRODUCT_PATCHES.json'
    patches = json.loads(patches_path.read_text())['patches'] if patches_path.exists() else []
    adapted = {item['path'] for item in patches}
    return {'apps/console/' + item['path']: 'T3 adapté' if item['path'] in adapted else 'T3 conservé'
            for item in upstream['source_files']}


def inventory(root=ROOT):
    root = root.resolve()
    paths = source_paths(root)
    relative_paths = {path.relative_to(root).as_posix() for path in paths}
    modules = {name: relative for relative in relative_paths if (name := module_name(relative))}
    origins = provenance(root)
    rows = []
    for path in paths:
        relative = path.relative_to(root).as_posix()
        imports, calls, dynamic = [], [], []
        if path.suffix == '.py':
            imports, calls, dynamic = python_dependencies(path, root, modules)
        elif path.suffix in {'.ts', '.tsx', '.mjs', '.js', '.cjs'}:
            imports = javascript_dependencies(path, root, relative_paths)
        rows.append({'path': relative, 'language': path.suffix.removeprefix('.') or 'make',
            'provenance': origins.get(relative, 'produit' if relative.startswith(('src/', 'apps/', 'product/'))
                else 'environnement' if relative.startswith('DEMO/') else 'opérateur'),
            'imports': imports, 'import_calls': calls, 'dynamic_sites': dynamic,
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    return rows


def anchor(path):
    return 'script-' + hashlib.sha256(path.encode()).hexdigest()[:16]


def render(rows):
    counts = Counter(row['language'] for row in rows)
    links = lambda paths: '<br>'.join(f'[{path}](#{anchor(path)})' for path in paths) or '—'
    out = ['# Communications entre scripts', '',
        '[Architecture](README.md) · [Interfaces dynamiques](INTERFACES.md) · [Documentation](../README.md)', '',
        'Index généré depuis le code par `python3 tools/documentation_inventory.py`. '
        'Le contrôle `--check` détecte un ajout, une suppression ou une modification de script.', '',
        f'{len(rows)} scripts inventoriés ; ' + ', '.join(f'{name} : {count}' for name, count in sorted(counts.items())) + '.', '',
        'Les imports Python sont lus par AST ; les appels indiqués sont uniquement ceux dont le nom '
        'provient directement d’un import résolu. Les imports TypeScript/JavaScript relatifs et `@/` '
        'sont résolus vers les fichiers locaux. Un import ne prouve pas une exécution. '
        'Les appels de méthodes sur des instances, callbacks, registres, chargements variables et '
        'communications réseau ne constituent pas un graphe d’appels statique complet : leurs contrats '
        'sont détaillés dans [Interfaces](INTERFACES.md), [Exécution](EXECUTION.md) et '
        '[Exploitation](OPERATIONS.md).', '',
        'Les scripts shell, PowerShell, Make et SQL sont recensés avec leur empreinte ; leurs '
        'commandes et flux sont décrits dans [Exploitation](OPERATIONS.md) et '
        '[Sources](SOURCES.md). Aucun de ces scripts n’est exécuté pour produire cet index. '
        'Les bibliothèques externes, dépendances installées, artefacts générés, tests, fixtures, '
        'assets binaires et code natif tiers ne sont pas analysés comme des scripts du produit. '
        'Les fichiers T3 présents sont distingués du code propre ; leur provenance reste dans '
        '`apps/console/UPSTREAM.json` et `PRODUCT_PATCHES.json`.', '']
    last_group = None
    for row in rows:
        parts = row['path'].split('/')
        group = '/'.join(parts[:3]) if parts[0] in {'src', 'apps'} else parts[0] if len(parts) > 1 else 'Racine'
        if group != last_group:
            out.extend([f'## {group}', ''])
            last_group = group
        out.extend([f'<a id="{anchor(row["path"])}"></a>', f'### `{row["path"]}`', '',
            f'Provenance : {row["provenance"]}. Empreinte : `{row["sha256"]}`.', '',
            'Imports locaux : ' + links(row['imports']) + '.', ''])
        if row['import_calls']:
            out.extend(['Appels via imports résolus : ' + links(row['import_calls']) + '.', ''])
        if row['dynamic_sites']:
            out.extend(['Frontières à résoudre à l’exécution : ' + ', '.join(
                f'`{name}` (ligne {line})' for line, name in row['dynamic_sites']) + '.', ''])
    return '\n'.join(out).rstrip() + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    rows = inventory()
    text = render(rows)
    target = ROOT / TARGET
    if args.check:
        if not target.is_file() or target.read_text() != text:
            raise SystemExit('Communication inventory is stale; run tools/documentation_inventory.py')
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
    print(json.dumps({'scripts': len(rows), 'imports': sum(len(row['imports']) for row in rows),
                      'source_or_model_requests': 0}))


if __name__ == '__main__':
    main()
