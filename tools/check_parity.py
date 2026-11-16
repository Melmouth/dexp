#!/usr/bin/env python3
"""Verify the reviewed compatibility scope, contracts and evidence inventory.

This gate validates an audit baseline. It never approves new code automatically
and never claims that fixture comparisons qualify an external deployment.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'src'))
from tools.compatibility_baseline import baseline_path, manifest as baseline_manifest
from harness.compat.contracts import extract_manifest
from harness.compat import LegacyBridge
from harness.core import Registry


def frontend_patch_inventory(console: Path) -> tuple[dict[str, dict], list[str]]:
    """Read explicit reviewed patches without rebaselining the upstream tree.

    Test file references document review coverage; execution receipts remain a
    separate qualification. Unknown paths and missing references fail closed.
    """
    errors = []
    path = console / 'PRODUCT_PATCHES.json'
    if not path.exists():
        return {}, errors
    if path.is_symlink():
        return {}, ['Frontend patch inventory must be a regular file']
    try:
        value = json.loads(path.read_text())
        upstream = json.loads((console / 'UPSTREAM.json').read_text())
        source = {entry['path']: entry['sha256'] for entry in upstream['source_files']}
        if (not isinstance(value, dict) or value.get('schema_version') != 1
                or value.get('upstream_commit') != upstream.get('commit')
                or not isinstance(value.get('patches'), list)):
            return {}, ['Unsupported frontend patch inventory']
        patches = {}
        for patch in value['patches']:
            if not isinstance(patch, dict):
                errors.append('Invalid frontend patch descriptor')
                continue
            name = patch.get('path')
            if not isinstance(name, str):
                errors.append('Invalid frontend patch path')
                continue
            relative = Path(name)
            if (relative.is_absolute() or '..' in relative.parts or '\\' in name
                    or relative.as_posix() != name or name not in source):
                errors.append('Unsafe or unknown frontend patch path')
                continue
            if name in patches:
                errors.append('Duplicate frontend patch descriptor')
                continue
            if (patch.get('upstream_sha256') != source[name]
                    or not isinstance(patch.get('product_sha256'), str)
                    or len(patch['product_sha256']) != 64
                    or any(c not in '0123456789abcdef' for c in patch['product_sha256'])
                    or not isinstance(patch.get('reason'), str) or not patch['reason'].strip()
                    or not isinstance(patch.get('reviewed_by'), str) or not patch['reviewed_by'].strip()):
                errors.append('Frontend patch requires exact hashes and an explicit review')
                continue
            tests = patch.get('tests')
            if not isinstance(tests, list) or not tests:
                errors.append('Frontend patch requires test file references')
                continue
            for test in tests:
                if not isinstance(test, str):
                    errors.append('Invalid frontend patch test reference')
                    continue
                target = Path(test)
                location = console.parents[1] / target
                if (target.is_absolute() or '..' in target.parts or '\\' in test
                        or target.as_posix() != test or location.is_symlink()
                        or not location.is_file()
                        or not (test.startswith('tests/') or '.test.' in target.name)
                        or target.suffix not in {'.py', '.ts', '.tsx', '.mjs', '.cjs'}):
                    errors.append('Missing or unsafe frontend patch test reference')
            patches[name] = patch
        return patches, errors
    except (KeyError, TypeError, ValueError, OSError):
        return {}, ['Malformed frontend patch inventory']


def verify_frontend_provenance(console: Path) -> list[str]:
    try:
        upstream = json.loads((console / 'UPSTREAM.json').read_text())
        if upstream.get('commit') != '322f6544dfad0a3c8a0c8cbecf2c7f7874b14268':
            return ['Unreviewed frontend upstream revision']
        patches, errors = frontend_patch_inventory(console)
        for item in upstream['source_files']:
            relative = Path(item['path'])
            if relative.is_absolute() or '..' in relative.parts or '\\' in item['path']:
                return [*errors, 'Unsafe frontend provenance entry']
            path = console / relative
            expected = patches.get(item['path'], {}).get('product_sha256', item['sha256'])
            if (any(p.is_symlink() for p in (path, *path.parents) if p != console.parent)
                    or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
                errors.append('Frontend upstream file changed without an exact reviewed product patch: ' + item['path'])
        return errors
    except (KeyError, TypeError, ValueError, OSError):
        return ['Malformed frontend provenance inventory']


def reviewed_components() -> list[Path]:
    """Seal product source, operators, templates and executable regression data.

    Generated outputs and qualification receipts are checked separately. Retained
    upstream originals are verified by their immutable provenance inventory.
    """
    ignored = {'__pycache__', '.cache', 'node_modules', 'dist', 'build', '.git', '.pytest_cache'}
    paths = set()
    for area in ('src/harness', 'tests', 'tools', 'docs', 'examples', 'product', 'DEMO'):
        for path in (ROOT / area).rglob('*'):
            relative = path.relative_to(ROOT)
            if (not path.is_file() or any(part in ignored for part in relative.parts)
                    or path.suffix in {'.pyc', '.pyo'}
                    or relative.as_posix() == 'product/manifests/parity.json'
                    or relative.as_posix().startswith('product/qualification/')):
                continue
            paths.add(path)
    console = ROOT / 'apps/console'
    upstream = {item['path'] for item in json.loads((console / 'UPSTREAM.json').read_text())['source_files']}
    for area in ('apps/web/src', 'apps/desktop/src', 'packages', 'scripts', 'fixtures', 'product-patches'):
        for path in (console / area).rglob('*'):
            if (path.is_file() and not any(part in ignored for part in path.relative_to(console).parts)
                    and path.relative_to(console).as_posix() not in upstream):
                paths.add(path)
    paths.update(p for p in console.glob('*') if p.is_file() and p.suffix != '.log')
    paths.update(ROOT / name for name in (
        'README.md', 'AGENTS.md', '.gitignore', '.dockerignore', '.github/workflows/check.yml',
        'install.py', 'install.sh', 'install.ps1', 'pyproject.toml', 'uv.lock', 'Makefile'))
    patches, errors = frontend_patch_inventory(console)
    if not errors:
        paths.update(console / name for name in patches)
    return sorted(paths)


def fingerprints() -> dict[str, str]:
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in reviewed_components()}


def contract(items):
    return {item['name']: item['arguments'] for item in items}


def collect_test_nodeids() -> set[str]:
    """Use pytest's actual collection, without executing tests or other projects."""
    env = os.environ.copy()
    # Inherited CLI arguments could deselect evidence or add another test tree.
    env.pop('PYTEST_ADDOPTS', None)
    env.pop('PYTEST_CURRENT_TEST', None)
    try:
        collected = subprocess.run(
            [sys.executable, '-m', 'pytest', '--collect-only', '-q', '--color=no', 'tests'],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f'Pytest collection failed: {type(exc).__name__}') from exc
    if collected.returncode != 0:
        raise RuntimeError(f'Pytest collection failed with exit code {collected.returncode}')
    nodeids = {line.strip() for line in collected.stdout.splitlines()
               if line.startswith('tests/') and '::' in line}
    if not nodeids:
        raise RuntimeError('Pytest collection produced no test cases')
    return nodeids


def verify() -> dict:
    errors = []
    console = ROOT / 'apps/console'
    errors.extend(verify_frontend_provenance(console))
    reference = extract_manifest(baseline_path('scripts/data_analysis/server.py'))
    manifest = json.loads((ROOT / 'src/harness/compat/tool-manifest.json').read_text())
    if contract(reference) != contract(manifest):
        errors.append('Packaged tool manifest differs from reference contracts')
    audit = json.loads((ROOT / 'product/manifests/parity.json').read_text())
    tools = audit['tools']
    names = [item['name'] for item in tools]
    if len(names) != len(set(names)) or set(names) != set(contract(reference)):
        errors.append('Audit must cover each reference tool exactly once')
    if audit['component_sha256'] != fingerprints():
        errors.append('Reviewed code changed: review the delta and update the audit fingerprints')
    if audit['baseline_sha256'] != baseline_manifest()['archive_sha256']:
        errors.append('The compatibility baseline differs from the reviewed contract')
    with TemporaryDirectory(prefix='harness-parity-registry-') as workspace:
        registry = Registry()
        LegacyBridge(Path(workspace)).register(registry)
        for item in tools:
            try:
                capability = registry.get('legacy.' + item['name'])
            except KeyError:
                errors.append(f"Audit tool is not registered: {item['name']}")
                continue
            if item.get('permission') != capability.permission:
                errors.append(f"Audit permission differs from registered capability: {item['name']}")
            if type(item.get('read_only')) is not bool or item['read_only'] != capability.read_only:
                errors.append(f"Audit read_only differs from registered capability: {item['name']}")
            from harness.compat.contracts import input_schema
            declaration = next(tool for tool in manifest if tool['name'] == item['name'])
            if capability.input_schema != input_schema(declaration):
                errors.append(f"Registered tool differs from its published input contract: {item['name']}")
    evidence = set()
    for item in tools:
        if not item.get('contract_tests') or not item.get('behavior_tests'):
            errors.append(f"Missing contract or behavior evidence: {item['name']}")
        evidence.update(item.get('contract_tests', []))
        evidence.update(item.get('behavior_tests', []))
        evidence.update(item.get('boundary_tests', []))
    for change in audit['behavioral_guarantees']:
        evidence.update(change.get('tests', []))
    try:
        collected = collect_test_nodeids()
    except RuntimeError as exc:
        collected = set()
        errors.append(str(exc))
    else:
        for node in sorted(evidence):
            if node in collected:
                continue
            if '[' not in node and any(case.startswith(node + '[') for case in collected):
                continue
            errors.append(f'Test reference was not collected by pytest: {node}')
    return {'tools': len(tools), 'reviewed_components': len(audit['component_sha256']),
            'test_references': len(evidence), 'collected_tests': len(collected), 'errors': errors,
            'scope': 'Local contracts and differential fixtures only; external qualification is recorded separately'}


if __name__ == '__main__':
    result = verify()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(bool(result['errors']))
