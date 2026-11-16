#!/usr/bin/env python3
"""Inventory current product modules without importing sources or model clients."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAYERS = {
    'execution': ('core', 'persistence', 'results', 'assessment', 'analysis'),
    'sources': ('connectors', 'graph', 'data'),
    'capabilities': ('knowledge', 'relations', 'spreadsheets', 'reporting', 'plugins', 'files', 'telemetry'),
    'delivery': ('product', 'clients', 'transports', 'models', 'context'),
    'compatibility': ('compat',),
}


def inventory() -> dict:
    package = ROOT / 'src/harness'
    modules = {}
    assigned = set()
    for layer, directories in LAYERS.items():
        modules[layer] = sorted(path.relative_to(ROOT).as_posix()
            for name in directories for path in (package / name).rglob('*.py'))
        assigned.update(modules[layer])
    modules['composition'] = sorted(p.relative_to(ROOT).as_posix()
        for p in package.glob('*.py'))
    assigned.update(modules['composition'])
    actual = {p.relative_to(ROOT).as_posix() for p in package.rglob('*.py')}
    if assigned != actual:
        raise ValueError('Unclassified product modules: ' + ', '.join(sorted(actual - assigned)))
    tools = json.loads((package / 'compat/tool-manifest.json').read_text())
    version = json.loads((package / 'product_manifest.json').read_text())
    baseline = json.loads((ROOT / 'tests/fixtures/compatibility/manifest.json').read_text())
    return {
        'schema_version': 1, 'product': 'Data Explorer', 'product_version': version['version'],
        'layers': modules,
        'compatibility_contracts': sorted(t['name'] for t in tools),
        'baseline_sha256': baseline['archive_sha256'],
        'functional_coverage': 'product/manifests/functions.json',
        'permissions': 'product/schemas/permission-inventory.json',
        'deployment_templates': sorted(p.relative_to(ROOT).as_posix()
            for p in (ROOT / 'product/connectors').glob('*') if p.is_file()),
        'documentation': sorted(p.relative_to(ROOT).as_posix()
            for p in (ROOT / 'docs').rglob('*.md')),
        'source_or_model_requests': 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    arguments = parser.parse_args()
    target = ROOT / 'product/manifests/components.json'
    rendered = json.dumps(inventory(), ensure_ascii=False, indent=2) + '\n'
    if arguments.check:
        if not target.is_file() or target.read_text() != rendered:
            raise SystemExit('Product component inventory is stale; run tools/source_inventory.py')
    else:
        target.write_text(rendered)
    print(json.dumps({'modules': sum(map(len, inventory()['layers'].values())),
                      'source_or_model_requests': 0}))


if __name__ == '__main__':
    main()
