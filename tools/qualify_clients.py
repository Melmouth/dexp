"""Explicit live client qualification inside a separately prepared Docker image.

This is an operator command, never part of make check. It uses existing client
authentication and may consume model quota. The image must contain only the
installed harness and client binaries. Prepare clean homes and exported client
workspaces first; no repository, database socket or operator directory is mounted.
Supply a private UTF-8 prompt file and an explicit model for each selected client.
The operator recipe defines its observed objects and applicable capabilities;
there is no implicit source, domain, SQL measurement or model selection.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

SECCOMP_SHA256 = '3ed71e4293be3aa16069560d9e2b2b1a1cf82914be694fe42dd5b1f67188ab51'

MAX_PROMPT_BYTES = 64 * 1024


def _canonical(path, *, directory=False):
    absolute = Path(path).absolute()
    if absolute.resolve(strict=True) != absolute:
        raise ValueError('Deployment paths must not contain symlinks or unresolved parent segments')
    if not (absolute.is_dir() if directory else absolute.is_file()):
        raise ValueError('Deployment path has an unexpected file type')
    if ',' in str(absolute) or '\x00' in str(absolute):
        raise ValueError('Deployment paths cannot contain Docker mount separators')
    return absolute


def _client_environment(path):
    path = _canonical(path)
    if os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != 0o600:
        raise ValueError('Client token file must have permissions 0600')
    lines = [line for line in path.read_text().splitlines() if line]
    if len(lines) != 1 or not lines[0].startswith('HARNESS_MCP_TOKEN='):
        raise ValueError('Client environment must contain only HARNESS_MCP_TOKEN')
    token = lines[0].partition('=')[2]
    if len(token) < 32 or re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', token) is None:
        raise ValueError('Client MCP token must be a valid bearer value of at least 32 characters')
    return path


def read_prompt(path, deployment):
    """Read only a bounded private operator recipe, outside exported client roots."""
    path = _canonical(path)
    metadata = path.stat()
    if os.name != 'nt' and (stat.S_IMODE(metadata.st_mode) != 0o600 or metadata.st_uid != os.getuid()):
        raise ValueError('Qualification prompt must be owner-only with permissions 0600')
    deployment = _canonical(deployment, directory=True)
    if any(path.is_relative_to(deployment / ('client-' + client)) for client in ('codex', 'claude')):
        raise ValueError('Qualification prompt must remain outside exported client workspaces')
    with path.open('rb') as stream:
        data = stream.read(MAX_PROMPT_BYTES + 1)
    if not data or len(data) > MAX_PROMPT_BYTES:
        raise ValueError('Qualification prompt must contain 1 to 65536 UTF-8 bytes')
    try:
        prompt = data.decode('utf-8')
    except UnicodeDecodeError:
        raise ValueError('Qualification prompt must be valid UTF-8') from None
    if not prompt.strip() or any(ord(char) < 32 and char not in '\n\r\t' for char in prompt):
        raise ValueError('Qualification prompt must contain text without control characters')
    return prompt


def command(deployment, client, image, docker, *, model=None):
    if client not in {'codex', 'claude'}:
        raise ValueError('Unsupported qualification client')
    if not isinstance(image, str) or not image or image.startswith('-') or '\x00' in image:
        raise ValueError('Expected a Docker image name')
    deployment = _canonical(deployment, directory=True)
    workspace = deployment / f'client-{client}'
    home = deployment / 'operator' / f'{client}-home'
    env_file = deployment / 'operator' / f'{client}.client.env'
    if not workspace.is_dir() or not home.is_dir() or not env_file.is_file():
        raise ValueError('Prepare the exported workspace, clean home and client-only token first')
    workspace = _canonical(workspace, directory=True)
    home = _canonical(home, directory=True)
    env_file = _client_environment(env_file)
    import hashlib
    profile = _canonical(deployment / 'operator/desktop-seccomp.json')
    if hashlib.sha256(profile.read_bytes()).hexdigest() != SECCOMP_SHA256:
        raise ValueError('Qualification requires the reviewed native-sandbox seccomp profile')
    if not isinstance(model, str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}', model) is None:
        raise ValueError('An explicit model identifier is required for each qualification client')
    args = [*docker, 'run', '--rm', '-i', '--name', f'harness-qualification-{client}',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--security-opt', 'seccomp=' + str(profile),
            '--read-only', '--tmpfs', '/tmp:rw,nosuid,size=256m', '--memory', '3g', '--pids-limit', '256',
            '--mount', f'type=bind,src={workspace},dst={workspace},readonly',
            '--mount', f'type=bind,src={home},dst=/home/tester',
            '--env', 'HARNESS_CLIENT_STATE_DIR=/home/tester/.harness-client-state',
            '--env-file', str(env_file), '--workdir', str(workspace), image]
    if client == 'codex':
        args += ['codex', 'exec', '--model', model, '--skip-git-repo-check', '--json', '--ephemeral',
                 '--sandbox', 'read-only', '-c', 'approval_policy="never"', '-']
    else:
        args += ['claude', '-p', '--model', model, '--output-format', 'stream-json',
                 '--verbose', '--include-hook-events', '--no-session-persistence',
                 '--permission-mode', 'dontAsk', '--allowedTools', 'mcp__harness__*',
                 '--strict-mcp-config', '--mcp-config', str(workspace / '.mcp.json'),
                 '--setting-sources', 'project', '--tools', '']
    return args


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--deployment', required=True, type=Path)
    p.add_argument('--client', choices=['codex', 'claude', 'both'], default='both')
    p.add_argument('--image', default='data-harness-qualified-clients:local')
    p.add_argument('--docker-command', default='["docker"]', help='JSON argv prefix; no shell expansion')
    p.add_argument('--prompt-file', type=Path, required=True,
        help='Private owner-only UTF-8 operator recipe, at most 64 KiB; no built-in domain or source assumptions')
    p.add_argument('--codex-model', help='Explicit qualified model identifier when selecting codex')
    p.add_argument('--claude-model', help='Explicit qualified model identifier when selecting claude')
    args = p.parse_args()
    docker = json.loads(args.docker_command)
    if not isinstance(docker, list) or not docker or not all(isinstance(x, str) for x in docker):
        p.error('--docker-command must be a nonempty JSON string array')
    deployment = _canonical(args.deployment, directory=True)
    prompt = read_prompt(args.prompt_file, deployment)
    clients = ['codex', 'claude'] if args.client == 'both' else [args.client]
    # Validate every client and reserve every evidence file before starting any
    # paid process. A bad second client cannot leave the first one running.
    commands = [(client, command(deployment, client, args.image, docker,
        model=getattr(args, client + '_model'))) for client in clients]
    for client, _ in commands:
        for suffix in ('events.jsonl', 'stderr.log'):
            path = deployment / 'operator' / f'{client}.{suffix}'
            if path.exists() or path.is_symlink():
                raise FileExistsError('Qualification evidence already exists; use a new campaign')
    processes = []
    try:
        with ExitStack() as stack:
            streams = []
            for client, argv in commands:
                output = deployment / 'operator' / f'{client}.events.jsonl'
                errors = deployment / 'operator' / f'{client}.stderr.log'
                # Existing evidence is never silently overwritten.
                out = stack.enter_context(output.open('x'))
                err = stack.enter_context(errors.open('x'))
                # Independent regular files cannot block a parent feeder before
                # the process deadline, even when the child never reads stdin.
                # Freeze the validated text; never reopen a mutable prompt path.
                prompt_input = stack.enter_context(tempfile.TemporaryFile(
                    mode='w+t', encoding='utf-8', dir=deployment / 'operator'))
                prompt_input.write(prompt)
                prompt_input.seek(0)
                streams.append((client, argv, out, err, prompt_input))
            for client, argv, out, err, prompt_input in streams:
                proc = subprocess.Popen(argv, stdin=prompt_input, stdout=out, stderr=err, text=True)
                processes.append((client, proc, time.monotonic()))
    except BaseException:
        for client, proc, _ in processes:
            _stop(docker, client, proc)
        raise
    failed = False
    try:
        for client, proc, start in processes:
            try:
                code = proc.wait(timeout=max(1, 900 - (time.monotonic() - start)))
            except subprocess.TimeoutExpired:
                code = _stop(docker, client, proc)
                failed = True
            failed = failed or code != 0
            print(json.dumps({'client': client, 'exit_code': code,
                              'elapsed_seconds': round(time.monotonic() - start, 1)}), flush=True)
    except BaseException:
        for client, proc, _ in processes:
            _stop(docker, client, proc)
        raise
    raise SystemExit(1 if failed else 0)


def _stop(docker, client, proc):
    """Bound teardown even when the Docker daemon or its CLI stops responding."""
    code = proc.poll()
    if code is not None:
        return code
    try:
        subprocess.run([*docker, 'stop', '-t', '10', f'harness-qualification-{client}'],
                       check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        return proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.wait(timeout=10)


if __name__ == '__main__':
    main()
