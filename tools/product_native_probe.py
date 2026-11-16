#!/usr/bin/env python3
"""Explicit offline qualification; never connects a real account or model."""
import argparse
import json
from pathlib import Path

from harness.product.native_probe import qualify_codex


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--provider',choices=('codex','claude'),default='codex')
    parser.add_argument('--executable')
    parser.add_argument('--model')
    parser.add_argument('--effort',help='Explicit native effort to verify against the localhost-only model fixture')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.provider=='claude':
        from harness.product.native_claude_probe import qualify_claude
        report=qualify_claude(args.executable or 'claude',model_options={'effort':args.effort} if args.effort else None)
    else:
        report=qualify_codex(args.executable or 'codex',model=args.model,
                            model_options={'reasoning_effort':args.effort} if args.effort else None)
    body = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(body)
    print(body, end='')
    return 0 if report.get('status') == 'passed_local_dispatch_probe' else 1


if __name__ == '__main__':
    raise SystemExit(main())
