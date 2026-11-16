"""Small JSON CLI over the same application used by MCP and model adapters."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from harness.config import Config


def _json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='harness', description=__doc__)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--workspace', type=Path)
    parser.add_argument('--legacy', action='store_true', help='Register compatible business tools')
    parser.add_argument('--grant', action='append', help='Explicit capability permission (repeatable)')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('capabilities', help='List structured capability contracts')
    commands.add_parser('doctor', help='Check local setup without contacting external services')
    invalidate = commands.add_parser('catalog-invalidate', help='Invalidate one catalog freshness assurance without contacting its source')
    invalidate.add_argument('--source', required=True, help='Exact configured connector alias')
    call = commands.add_parser('call', help='Execute one capability')
    call.add_argument('name')
    call.add_argument('--args', default='{}', help='JSON object')
    call.add_argument('--run-id')
    call.add_argument('--idempotency-key')
    mcp = commands.add_parser('mcp', help='Serve MCP over stdio or authenticated HTTP')
    mcp.add_argument('--transport', choices=['stdio', 'streamable-http'], default='stdio')
    mcp.add_argument('--host', default='127.0.0.1', help='Concrete HTTP bind IP')
    mcp.add_argument('--port', type=int, default=8000)
    mcp.add_argument('--token-env', default='HARNESS_MCP_TOKEN', help='HTTP bearer secret environment variable')
    mcp.add_argument('--agent-role', choices=['main', 'subagent'], default='main',
                     help='Operator-owned server role; subagent rejects all modifying model calls')
    commands.add_parser('runs', help='List durable runs')
    inspect = commands.add_parser('inspect', help='Read a run, its calls and evidence')
    inspect.add_argument('run_id')
    cancel = commands.add_parser('cancel', help='Cancel a run at the next cooperative boundary')
    cancel.add_argument('run_id')
    commands.add_parser('demo', help='Run a local, deterministic integration demonstration')
    ask = commands.add_parser('ask', help='Run an agent against an explicitly configured model endpoint')
    ask.add_argument('objective', nargs='?', default='')
    ask.add_argument('--base-url', required=True, help='API prefix of a Chat Completions compatible server')
    ask.add_argument('--model', required=True)
    ask.add_argument('--api-key-env', help='Environment variable containing the API key')
    ask.add_argument('--max-steps', type=int, default=20)
    ask.add_argument('--max-context-characters', type=int, default=100000)
    ask.add_argument('--run-id', help='Resume an existing agent checkpoint')
    args = parser.parse_args(argv)
    try:
        config_path = args.config
        if config_path is None:
            candidate = (args.workspace or Path.cwd()) / 'harness.toml'
            if candidate.is_file():
                config_path = candidate
        config = Config.load(config_path, args.workspace)
        if args.grant:
            from dataclasses import replace
            config = replace(config, grants=tuple(dict.fromkeys((*config.grants, *args.grant))))
        if args.command == 'demo':
            from harness.demo import run_demo
            result = run_demo(config.state / 'demo')
            _json(result)
            return 0 if result['ok'] else 1
        from harness.app import create_app
        runtime = create_app(config, legacy=args.legacy)
        if args.command == 'capabilities':
            _json(runtime.registry.describe())
        elif args.command == 'doctor':
            from harness.diagnostics import diagnose
            report = diagnose(config, runtime, legacy=args.legacy or config.compatibility)
            _json(report)
            return 0 if report['ok'] else 1
        elif args.command == 'catalog-invalidate':
            from harness.data.orchestration import CatalogOrchestrator
            if 'data.write' not in config.grants:
                raise PermissionError('Catalog invalidation requires the data.write permission')
            _json(CatalogOrchestrator(runtime.data_service, config.sources).invalidate(args.source))
        elif args.command == 'runs':
            _json(runtime.store.list_runs())
        elif args.command == 'inspect':
            _json({'run': runtime.store.get_run(args.run_id),
                   'calls': runtime.store.list_calls(args.run_id),
                   'evidence': runtime.store.list_evidence(args.run_id),
                   'events': runtime.store.events(args.run_id)})
        elif args.command == 'cancel':
            runtime.cancel(args.run_id)
            _json(runtime.store.get_run(args.run_id))
        elif args.command == 'ask':
            from dataclasses import asdict
            from harness.models import Agent, ChatCompletionsModel
            from harness.models.agent import DEFAULT_INSTRUCTIONS
            if not args.objective and not args.run_id:
                raise ValueError('An objective or --run-id is required')
            key = None
            if args.api_key_env:
                key = os.environ.get(args.api_key_env)
                if not key:
                    raise ValueError(f'API key environment variable is missing: {args.api_key_env}')
            model = ChatCompletionsModel(args.base_url, args.model, key)
            agent = Agent(runtime, model, max_steps=args.max_steps,
                          max_context_characters=args.max_context_characters,
                          instructions=DEFAULT_INSTRUCTIONS + '\n' + config.instructions)
            _json(asdict(agent.run(args.objective, run_id=args.run_id)))
        elif args.command == 'call':
            arguments = json.loads(args.args)
            if not isinstance(arguments, dict):
                raise ValueError('--args must be a JSON object')
            result = runtime.call(args.name, arguments, run_id=args.run_id,
                                  idempotency_key=args.idempotency_key)
            _json(result.to_dict())
            return 0 if result.ok else 1
        elif args.command == 'mcp':
            if config.bootstrap_catalog:
                from harness.data.orchestration import initialize_catalog
                initialize_catalog(runtime)
            from harness.transports.mcp import make_server
            make_server(runtime, transport=args.transport, host=args.host, port=args.port,
                        token=os.environ.get(args.token_env), agent_role=args.agent_role).run(transport=args.transport)
        return 0
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        print(json.dumps({'ok': False, 'error': {'code': 'configuration_error', 'message': str(exc)}}),
              file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
