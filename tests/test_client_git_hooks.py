"""Real temporary repositories; no source database, model or user Git setting."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from harness.clients import git_hooks as hooks


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    root = tmp_path / 'project with spaces'
    root.mkdir()
    assert git(root, 'init', '-q').returncode == 0
    assert git(root, 'config', 'user.name', 'Local Tester').returncode == 0
    assert git(root, 'config', 'user.email', 'tester@example.invalid').returncode == 0
    return root


def export(root):
    for name, (kind, text) in hooks.profile_files(root, sys.executable).items():
        assert kind == 'full'
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o600)


def policy(root, *, checks=(), docs=(), reject=True):
    value = deepcopy(hooks.DEFAULT_POLICY)
    value['commit_message']['reject_ai_attribution'] = reject
    value['pre_commit']['checks'] = list(checks)
    value['pre_commit']['documentation'] = list(docs)
    (root / hooks.POLICY_FILE).write_text(json.dumps(value))


def stage(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    assert git(root, 'add', '--', name).returncode == 0


@pytest.mark.parametrize('message', [
    'Fix CLAUDE.md and .claude/settings.json', 'Document api.anthropic.com',
    'Support OpenAI and Codex adapters', 'Co-Authored-By: Alice <alice@example.invalid>',
    'Fix hooks\n# Co-Authored-By: Claude <noreply@anthropic.com>',
])
def test_commit_policy_allows_project_names_paths_and_human_attribution(message):
    assert hooks.message_violations(message) == []


@pytest.mark.parametrize('message', [
    'Co-Authored-By: Claude <noreply@anthropic.com>', 'Signed-off-by: Codex',
    'Generated with [ChatGPT]', 'Generated with Codex', 'Claude-Session: abc',
    'https://claude.ai/code/session/abc', 'Fix 🐱 and 🤖',
])
def test_commit_policy_rejects_attribution_markers(message):
    assert hooks.message_violations(message)


def test_export_is_inactive_and_policy_remains_user_owned(repo):
    export(repo)
    assert hooks.status(repo) == {'repository': True, 'active': False, 'configured': False, 'exported': True}
    assert not (repo / hooks.POLICY_FILE).exists()
    assert git(repo, 'config', '--global', '--get', 'core.hooksPath').returncode == 1


def test_local_activation_real_git_rejects_attribution_and_accepts_normal_commit(repo):
    export(repo)
    assert hooks.activate(repo)['active']
    assert hooks.activate(repo)['active']
    stage(repo, 'example.txt', 'hello\n')
    rejected = git(repo, 'commit', '-m', 'Fix\n\nCo-Authored-By: Codex')
    assert rejected.returncode != 0 and 'Commit refusé' in rejected.stderr
    assert git(repo, 'rev-parse', '--verify', 'HEAD').returncode != 0
    accepted = git(repo, 'commit', '-m', 'Document CLAUDE.md and the Codex adapter')
    assert accepted.returncode == 0, accepted.stderr
    assert git(repo, 'config', '--global', '--get', 'core.hooksPath').returncode == 1


@pytest.mark.parametrize('existing', ['configured', 'active-file'])
def test_activation_preserves_existing_user_hooks(repo, existing):
    export(repo)
    path = repo / '.git/hooks/pre-push'
    path.write_text('#!/bin/sh\nexit 0\n')
    path.chmod(0o700)
    if existing == 'configured':
        assert git(repo, 'config', 'core.hooksPath', 'custom-hooks').returncode == 0
    before = path.read_bytes()
    with pytest.raises(ValueError):
        hooks.activate(repo)
    assert path.read_bytes() == before
    assert not os.access(repo / hooks.HOOK_DIRECTORY / 'pre-commit', os.X_OK)
    if existing == 'configured':
        assert git(repo, 'config', '--get', 'core.hooksPath').stdout.strip() == 'custom-hooks'
    else:
        assert git(repo, 'config', '--get', 'core.hooksPath').returncode == 1


def test_activation_refuses_symlink_and_subdirectory(repo, tmp_path):
    export(repo)
    target = repo / hooks.HOOK_DIRECTORY / 'pre-commit'
    target.unlink()
    target.symlink_to(tmp_path / 'external')
    with pytest.raises(ValueError):
        hooks.activate(repo)
    subdir = repo / 'subdir'
    subdir.mkdir()
    with pytest.raises(ValueError, match='racine'):
        hooks.activate(subdir)


def test_unreadable_commit_message_does_not_become_success(repo):
    assert hooks.main(['--workspace', str(repo), 'commit-msg', str(repo / 'missing')]) == 2


def test_comment_char_and_disabled_commit_policy(repo):
    assert git(repo, 'config', 'core.commentChar', ';').returncode == 0
    message = repo / 'message.txt'
    message.write_text('Fix\n; Co-Authored-By: Codex\n')
    assert hooks.check_commit_message(repo, message)['ok']
    policy(repo, reject=False)
    message.write_text('Co-Authored-By: Codex\n')
    assert hooks.check_commit_message(repo, message)['policy'] == 'disabled'


def test_precommit_blocks_staged_whitespace_and_includes_deleted_sources(repo):
    stage(repo, 'src/a.py', 'x=1\n')
    assert git(repo, 'commit', '-m', 'Initial').returncode == 0
    stage(repo, 'src/b.py', 'x=2 \n')
    assert not hooks.check_pre_commit(repo)['ok']
    stage(repo, 'src/b.py', 'x=2\n')
    policy(repo, docs=[{'name': 'core', 'sources': ['src/**'], 'docs': ['docs/core.md']}])
    assert git(repo, 'rm', 'src/a.py').returncode == 0
    result = hooks.check_pre_commit(repo)
    assert result['ok'] and result['documentation_warnings'] == ['core']
    stage(repo, 'docs/core.md', '# Core\n')
    assert not hooks.check_pre_commit(repo)['documentation_warnings']


def test_local_checks_are_path_selected_and_do_not_inherit_credentials(repo, monkeypatch):
    monkeypatch.setenv('PGPASSWORD', 'private-database-secret')
    monkeypatch.setenv('HARNESS_READER_DSN', 'private-connection-secret')
    monkeypatch.setenv('OPENAI_API_KEY', 'private-model-secret')
    command = [sys.executable, '-c', 'import os; assert not any(k in os.environ for k in '
               '("PGPASSWORD","HARNESS_READER_DSN","OPENAI_API_KEY"))']
    policy(repo, checks=[{'name': 'documentation', 'paths': ['src/**'], 'argv': command, 'timeout': 5}])
    stage(repo, 'notes.txt', 'unrelated\n')
    assert [c['name'] for c in hooks.check_pre_commit(repo)['checks']] == ['git-whitespace']
    stage(repo, 'src/item.py', 'x=1\n')
    result = hooks.check_pre_commit(repo)
    assert result['ok'] and result['checks'][-1] == {'name': 'documentation', 'ok': True, 'exit_code': 0}


def test_gate_failure_blocks_and_unstaged_changes_are_not_misrepresented(repo):
    policy(repo, checks=[{'name': 'docs', 'paths': ['src/**'],
                         'argv': [sys.executable, '-c', 'raise SystemExit(7)'], 'timeout': 5}])
    stage(repo, 'src/item.py', 'x=1\n')
    result = hooks.check_pre_commit(repo)
    assert not result['ok'] and result['checks'][-1]['exit_code'] == 7
    (repo / 'src/item.py').write_text('x=2\n')
    with pytest.raises(ValueError, match='indexés'):
        hooks.check_pre_commit(repo)


def test_bad_policy_is_not_silently_ignored(repo):
    value = deepcopy(hooks.DEFAULT_POLICY)
    value['pre_commit']['checks'] = [{'name': 'bad', 'paths': ['../other'], 'argv': ['true'], 'timeout': 5}]
    (repo / hooks.POLICY_FILE).write_text(json.dumps(value))
    with pytest.raises(ValueError):
        hooks.check_pre_commit(repo)
    assert hooks.main(['--workspace', str(repo), 'pre-commit']) == 2


def test_duplicate_policy_keys_cannot_silently_disable_a_check(repo):
    text = json.dumps(hooks.DEFAULT_POLICY).replace(
        '"reject_ai_attribution": true', '"reject_ai_attribution": true, "reject_ai_attribution": false')
    (repo / hooks.POLICY_FILE).write_text(text)
    with pytest.raises(ValueError, match='plusieurs fois'):
        hooks.load_policy(repo)


def test_linked_worktree_does_not_modify_shared_hooks_configuration(repo, tmp_path):
    stage(repo, 'first.txt', 'first\n')
    assert git(repo, 'commit', '-m', 'Initial').returncode == 0
    linked = tmp_path / 'linked'
    assert git(repo, 'worktree', 'add', '-b', 'linked', str(linked)).returncode == 0
    export(linked)
    with pytest.raises(ValueError, match='worktree'):
        hooks.activate(linked)
    assert git(repo, 'config', '--get', 'core.hooksPath').returncode == 1


def test_routing_is_agnostic_and_does_not_invent_unavailable_tools():
    from harness.clients.routing import context, profile_files
    text = context()
    assert 'harness_capabilities' in text and 'evidence_assess si annoncé' in text
    assert 'Une lecture de métadonnées ne demande aucune mesure SQL' in text and 'indisponible' in text
    assert 'data_investigate' not in text and 'etl_refresh_snapshot' in text
    assert profile_files()['.harness-hooks/routing.md'] == ('full', text)


def test_exported_routing_table_is_the_active_source_and_failure_falls_back(tmp_path):
    from harness.clients.routing import context
    path = tmp_path / '.harness-hooks/routing.md'
    assert 'PARCOURS INTÉGRÉS UTILISÉS' in context(tmp_path)
    path.parent.mkdir()
    path.write_text('Parcours choisi explicitement pour ce workspace.')
    assert context(tmp_path) == 'Parcours choisi explicitement pour ce workspace.'
    path.write_bytes(b'\xff\xfe')
    assert 'PARCOURS INTÉGRÉS UTILISÉS' in context(tmp_path)
    path.unlink()
    external = tmp_path / 'private.txt'
    external.write_text('private-content-not-to-read')
    path.symlink_to(external)
    assert 'private-content-not-to-read' not in context(tmp_path)
