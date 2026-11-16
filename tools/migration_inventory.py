#!/usr/bin/env python3
"""Compatibility entrypoint: index current manifests without historical prose."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def inventory():
    product=json.loads((ROOT/'src/harness/product_manifest.json').read_text())
    permissions=json.loads((ROOT/'product/schemas/permission-inventory.json').read_text())
    return {'schema_version':1,'product':'Data Explorer','product_version':product['version'],
            'components':'product/manifests/components.json','functions':'product/manifests/functions.json',
            'permissions':'product/schemas/permission-inventory.json','compatibility':'product/manifests/parity.json',
            'public_model_tools':len(permissions['model_tools']),
            'historical_narrative_included':False,'source_or_model_requests':0}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--check',action='store_true')
    args=parser.parse_args();target=ROOT/'docs/migration.json'
    rendered=json.dumps(inventory(),ensure_ascii=False,indent=2)+'\n'
    if args.check:
        if not target.is_file() or target.read_text()!=rendered:
            raise SystemExit('Current product manifest references are stale; run tools/migration_inventory.py')
    else:target.write_text(rendered)
    print(json.dumps({'status':'current','source_or_model_requests':0}))


if __name__=='__main__':main()
