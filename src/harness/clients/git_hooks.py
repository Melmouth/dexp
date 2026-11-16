"""Portable repository hooks, with explicit local activation and project policy.

The default checks are local Git checks. Project-specific documentation gates
are explicit argv commands in harness-git.json; the harness supplies no database
or model command and does not forward service credentials to those checks.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

HOOK_DIRECTORY = '.harness-hooks/git'
POLICY_FILE = 'harness-git.json'
DEFAULT_POLICY = {
    'schema_version': 1,
    'commit_message': {'reject_ai_attribution': True},
    'pre_commit': {'whitespace': True, 'checks': [], 'documentation': []},
}
_TOOLS = r'(?:claude|anthropic|copilot|chatgpt|gpt-[0-9]|openai|gemini|cursor|codex|devin)'
_ATTRIBUTION = [
    (rf'^\s*Co-Authored-By\s*:.*{_TOOLS}', 'trailer Co-Authored-By attribué à un outil IA'),
    (rf'^\s*Signed-off-by\s*:.*{_TOOLS}', 'trailer Signed-off-by attribué à un outil IA'),
    (r'noreply@anthropic\.com', 'adresse d’attribution automatique'),
    (rf'Generated\s+with\s+\[?\s*{_TOOLS}', 'mention Generated with'),
    (r'^\s*Claude-Session\s*:', 'trailer de session IA'),
    (r'https?://claude\.ai/code/session', 'lien de session IA'),
    ('\U0001F916', 'marqueur robot'),
]


def profile_files(workspace, python):
    """Files for the existing managed exporter; actual policy remains user-owned."""
    root = Path(workspace).absolute()
    result = {}
    for name in ('pre-commit', 'commit-msg'):
        argv = [str(python), '-I', '-m', 'harness.clients.git_hooks', '--workspace', str(root), name]
        result[f'{HOOK_DIRECTORY}/{name}'] = ('full', '#!/bin/sh\nexec ' + shlex.join(argv) + ' "$@"\n')
    result['.harness-hooks/git-policy.example.json'] = (
        'full', json.dumps(DEFAULT_POLICY, ensure_ascii=False, indent=2) + '\n')
    return result


def _git_environment():
    env = os.environ.copy()
    # The explicit workspace selects the repository. Preserve GIT_INDEX_FILE:
    # Git may use a temporary index for a partial commit.
    for key in list(env):
        if key in {'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR'} or key.startswith('GIT_CONFIG_'):
            env.pop(key)
    return env


def _git(workspace, *arguments, input=None, allowed=(0,)):
    result = subprocess.run(['git', '-C', str(workspace), *arguments], input=input,
                            capture_output=True, timeout=15, env=_git_environment())
    if result.returncode not in allowed:
        raise ValueError(f'Git {arguments[0]} a échoué (code {result.returncode})')
    if len(result.stdout) > 16 * 1024 * 1024:
        raise ValueError('Sortie Git trop volumineuse')
    return result


def _root(workspace):
    path = Path(workspace).resolve(strict=True)
    actual = Path(os.fsdecode(_git(path, 'rev-parse', '--show-toplevel').stdout).strip()).resolve()
    if path != actual:
        raise ValueError('Utiliser la racine du dépôt pour ses hooks Git')
    return path


def _safe_file(root, name):
    path = root / name
    for component in [path, *path.parents]:
        if component == root:
            break
        if component.is_symlink():
            raise ValueError('Un chemin de hook ou de politique est un lien symbolique')
    if path.exists() and not path.is_file():
        raise ValueError('Un fichier de hook ou de politique est invalide')
    return path


def status(workspace):
    root = Path(workspace).resolve()
    probe = _git(root, 'rev-parse', '--is-inside-work-tree', allowed=(0, 128))
    if probe.returncode != 0:
        return {'repository': False, 'active': False, 'reason': 'not_git_repository'}
    root = _root(root)
    configured = _git(root, 'config', '--get', 'core.hooksPath', allowed=(0, 1)).stdout.decode().strip()
    expected = root / HOOK_DIRECTORY
    selected = (root / configured).resolve() if configured else None
    files = [_safe_file(root, f'{HOOK_DIRECTORY}/{name}') for name in ('pre-commit', 'commit-msg')]
    return {'repository': True, 'active': selected == expected and all(
        path.is_file() and os.access(path, os.X_OK) for path in files),
        'configured': bool(configured), 'exported': all(path.is_file() for path in files)}


def activate(workspace):
    """Opt-in repository activation. Never replace another user's hook chain."""
    root = _root(workspace)
    directory = root / HOOK_DIRECTORY
    paths = [_safe_file(root, f'{HOOK_DIRECTORY}/{name}') for name in ('pre-commit', 'commit-msg')]
    if not all(path.is_file() for path in paths):
        raise ValueError('Exporter les profils avant d’activer les hooks Git')
    configured = _git(root, 'config', '--get', 'core.hooksPath', allowed=(0, 1)).stdout.decode().strip()
    if configured and (root / configured).resolve() != directory:
        raise ValueError('Un core.hooksPath existe déjà ; aucun hook utilisateur ne sera remplacé')
    if not configured:
        hook_path = os.fsdecode(_git(root, 'rev-parse', '--git-path', 'hooks').stdout).strip()
        existing = Path(hook_path) if Path(hook_path).is_absolute() else root / hook_path
        if existing.is_dir() and any(path.is_file() and os.access(path, os.X_OK)
                                     and not path.name.endswith('.sample') for path in existing.iterdir()):
            raise ValueError('Des hooks Git utilisateur sont actifs ; activation refusée sans les remplacer')
    gitdir = os.fsdecode(_git(root, 'rev-parse', '--git-dir').stdout).strip()
    common = os.fsdecode(_git(root, 'rev-parse', '--git-common-dir').stdout).strip()
    scope = '--local'
    if (root / gitdir).resolve() != (root / common).resolve():
        enabled = _git(root, 'config', '--bool', '--get', 'extensions.worktreeConfig',
                       allowed=(0, 1)).stdout.strip() == b'true'
        if not enabled:
            raise ValueError('Activer une configuration propre au worktree avant ses hooks')
        scope = '--worktree'
    modes = {path: path.stat().st_mode & 0o777 for path in paths}
    try:
        for path in paths:
            path.chmod(modes[path] | 0o100)
        _git(root, 'config', scope, 'core.hooksPath', HOOK_DIRECTORY)
    except BaseException:
        for path, mode in modes.items():
            path.chmod(mode)
        raise
    return status(root)


def _patterns(value, field):
    if not isinstance(value, list) or not value or any(
            not isinstance(item, str) or not item or '\x00' in item or Path(item).is_absolute()
            or '..' in Path(item).parts for item in value):
        raise ValueError(f'{field} doit contenir des motifs de chemins relatifs')


def load_policy(workspace):
    path = _safe_file(Path(workspace).resolve(), POLICY_FILE)
    if not path.exists():
        return deepcopy(DEFAULT_POLICY)
    if path.stat().st_size > 128 * 1024:
        raise ValueError('Politique Git trop volumineuse')
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Une clé de politique Git est déclarée plusieurs fois')
            result[key] = value
        return result
    policy = json.loads(path.read_text(), object_pairs_hook=unique_object)
    if not isinstance(policy, dict) or set(policy) != set(DEFAULT_POLICY) or type(policy['schema_version']) is not int or policy['schema_version'] != 1:
        raise ValueError('Politique Git invalide ; schema_version=1 attendu')
    commit, pre = policy['commit_message'], policy['pre_commit']
    if not isinstance(commit, dict) or set(commit) != {'reject_ai_attribution'} or type(commit['reject_ai_attribution']) is not bool:
        raise ValueError('Politique de message de commit invalide')
    if not isinstance(pre, dict) or set(pre) != {'whitespace', 'checks', 'documentation'} or type(pre['whitespace']) is not bool:
        raise ValueError('Politique pre-commit invalide')
    for field in ('checks', 'documentation'):
        if not isinstance(pre[field], list) or len(pre[field]) > 50:
            raise ValueError('Trop de règles Git, ou liste invalide')
        names = set()
        for item in pre[field]:
            keys = {'name', 'paths', 'argv', 'timeout'} if field == 'checks' else {'name', 'sources', 'docs'}
            if not isinstance(item, dict) or set(item) != keys:
                raise ValueError('Règle Git invalide')
            name = item['name']
            if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', name) or name in names:
                raise ValueError('Les noms de règles doivent être distincts et simples')
            names.add(name)
            if field == 'checks':
                _patterns(item['paths'], 'paths')
                argv = item['argv']
                if not isinstance(argv, list) or not argv or len(argv) > 100 or any(
                        not isinstance(arg, str) or not arg or '\x00' in arg for arg in argv):
                    raise ValueError('argv doit être une commande explicite, sans shell')
                if type(item['timeout']) is not int or not 1 <= item['timeout'] <= 300:
                    raise ValueError('timeout doit être compris entre 1 et 300 secondes')
            else:
                _patterns(item['sources'], 'sources')
                _patterns(item['docs'], 'docs')
    return policy


def message_violations(message, *, strip_comments=True):
    """Paths and ordinary mentions are allowed; attribution markers are checked."""
    content = ('\n'.join(line for line in message.splitlines() if not line.lstrip().startswith('#'))
               if strip_comments else message)
    return [label for pattern, label in _ATTRIBUTION if re.search(pattern, content, re.I | re.M)]


def check_commit_message(workspace, message_file):
    root = _root(workspace)
    policy = load_policy(root)
    if not policy['commit_message']['reject_ai_attribution']:
        return {'ok': True, 'policy': 'disabled', 'violations': []}
    path = Path(message_file)
    with path.open('rb') as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError('Message de commit trop volumineux')
    # Git itself removes comments according to core.commentChar.
    stripped = _git(root, 'stripspace', '--strip-comments', input=raw).stdout.decode('utf-8')
    violations = message_violations(stripped, strip_comments=False)
    return {'ok': not violations, 'violations': violations}


def _matches(paths, patterns):
    return any(fnmatch.fnmatchcase(path, pattern) for path in paths for pattern in patterns)


def check_pre_commit(workspace):
    root = _root(workspace)
    policy = load_policy(root)['pre_commit']
    staged = [os.fsdecode(path) for path in _git(root, 'diff', '--cached', '--name-only', '-z').stdout.split(b'\0') if path]
    deleted = {os.fsdecode(path) for path in _git(root, 'diff', '--cached', '--name-only', '--diff-filter=D', '-z').stdout.split(b'\0') if path}
    warnings = [rule['name'] for rule in policy['documentation']
                if _matches(staged, rule['sources']) and not _matches(set(staged) - deleted, rule['docs'])]
    checks = []
    if policy['whitespace'] and staged:
        code = _git(root, 'diff', '--cached', '--check', allowed=(0, 1, 2)).returncode
        checks.append({'name': 'git-whitespace', 'ok': code == 0})
    selected = [rule for rule in policy['checks'] if _matches(staged, rule['paths'])]
    if selected:
        # A check running against the working tree must not certify different
        # staged contents. Refuse partial working-tree changes explicitly.
        if _git(root, 'diff', '--quiet', allowed=(0, 1)).returncode:
            raise ValueError('Les contrôles configurés exigent que les changements suivis soient tous indexés')
        env = {key: value for key, value in os.environ.items()
               if key in {'PATH', 'HOME', 'LANG', 'LC_ALL', 'SYSTEMROOT', 'WINDIR', 'TMPDIR', 'TEMP', 'TMP', 'VIRTUAL_ENV'}}
        env.update(PYTHONNOUSERSITE='1', PIP_NO_INDEX='1')
        for rule in selected:
            try:
                result = subprocess.run(rule['argv'], cwd=root, env=env, timeout=rule['timeout'],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                checks.append({'name': rule['name'], 'ok': result.returncode == 0, 'exit_code': result.returncode})
            except (OSError, subprocess.TimeoutExpired):
                checks.append({'name': rule['name'], 'ok': False, 'error': 'check_unavailable_or_timed_out'})
    return {'ok': all(check['ok'] for check in checks), 'checks': checks, 'documentation_warnings': warnings,
            'project_checks_configured': bool(policy['checks']),
            'documentation_mappings_configured': bool(policy['documentation'])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True, type=Path)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('activate', 'status', 'pre-commit'):
        commands.add_parser(name)
    message = commands.add_parser('commit-msg')
    message.add_argument('path', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'activate':
            result = activate(args.workspace)
        elif args.command == 'status':
            result = status(args.workspace)
        elif args.command == 'pre-commit':
            result = check_pre_commit(args.workspace)
        else:
            result = check_commit_message(args.workspace, args.path)
        if args.command in ('activate', 'status'):
            print(json.dumps(result, ensure_ascii=False))
        else:
            for name in result.get('documentation_warnings', []):
                print(f'pre-commit : vérifier la documentation du module {name} (avertissement).', file=sys.stderr)
            if not result['ok']:
                print('Commit refusé par la politique locale de Data Explorer.', file=sys.stderr)
                for label in result.get('violations', []):
                    print(f'  - {label}', file=sys.stderr)
                for check in result.get('checks', []):
                    if not check['ok']:
                        print(f"  - contrôle échoué : {check['name']}", file=sys.stderr)
        return 0 if result.get('ok', True) else 1
    except (ValueError, OSError, UnicodeError, subprocess.SubprocessError) as exc:
        print(f'Hook Git non exécuté correctement ({type(exc).__name__}) ; commit non validé.', file=sys.stderr)
        if type(exc) is ValueError:
            # These are our static diagnostics, never command output or payloads.
            print(str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
