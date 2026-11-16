"""Export client profiles without starting models or contacting sources."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .export import export_profiles, rollback_profiles


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("--workspace", type=Path, required=True)
    export.add_argument("--client", choices=["both", "codex", "claude"], default="both")
    export.add_argument("--mcp-url")
    export.add_argument("--token-env", default="HARNESS_MCP_TOKEN")
    export.add_argument("--rollback-snapshot", type=Path)
    export.add_argument('--profile-mode', choices=['business', 'engineering'], default='business')
    rollback = commands.add_parser("rollback")
    rollback.add_argument("--workspace", type=Path, required=True)
    rollback.add_argument("--snapshot", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = (rollback_profiles(args.workspace, args.snapshot) if args.command == "rollback" else
                  export_profiles(args.workspace, args.client, args.mcp_url, args.token_env,
                                  rollback_snapshot=args.rollback_snapshot, profile_mode=args.profile_mode))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
