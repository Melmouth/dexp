"""Start an installed MCP service with private operator credentials.

Run this as the deployment operator, never in a model's client container.
Only the allowlisted service environment is passed to the installed runtime.
"""
import argparse
import json
import os
from pathlib import Path
import stat


def service_environment(secret_file):
    path = Path(secret_file).resolve(strict=True)
    if not path.is_file():
        raise ValueError('Service secret path must be a regular file')
    if os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError('Service secret file must be readable only by its owner')
    values = json.loads(path.read_text())
    if not isinstance(values, dict) or set(values) != {'HARNESS_READER_DSN', 'HARNESS_MCP_TOKEN'} or not all(
            isinstance(v, str) and v and '\x00' not in v for v in values.values()):
        raise ValueError('Invalid service secret file')
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'LANG', 'SYSTEMROOT', 'WINDIR', 'TMPDIR')
           if k in os.environ}
    return {**env, **values, 'PYTHONNOUSERSITE': '1', 'PYTHONUNBUFFERED': '1'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--python', type=Path, required=True)
    p.add_argument('--workspace', type=Path, required=True)
    p.add_argument('--secrets', type=Path, required=True)
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=8000)
    args = p.parse_args()
    workspace = args.workspace.resolve(strict=True)
    if not workspace.is_dir():
        raise ValueError('Service workspace must be a directory')
    if args.secrets.resolve().is_relative_to(workspace):
        raise ValueError('Operator credentials must be outside the exposed workspace')
    # Preserve the venv executable path; resolving its symlink would bypass the venv.
    python = str(args.python.absolute())
    env = service_environment(args.secrets)
    os.chdir(workspace)
    os.execve(python, [python, '-I', '-m', 'harness', '--workspace', str(workspace),
                      'mcp', '--transport', 'streamable-http', '--host', args.host,
                      '--port', str(args.port)], env)


if __name__ == '__main__':
    main()
