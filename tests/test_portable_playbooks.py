"""The retained user entrypoints survive export, upgrades and rollback."""
from pathlib import Path

import pytest

from harness.clients import ExportConflict, export_profiles, rollback_profiles


from tools.compatibility_baseline import manifest

NAMES = set(manifest()['workflow_names'])


@pytest.mark.parametrize('client', ['codex', 'claude', 'both'])
def test_every_original_workflow_is_discoverable_without_a_second_mcp(tmp_path, client):
    workspace = tmp_path / 'client'
    result = export_profiles(workspace, client=client)
    assert result['ok']
    providers = ('codex', 'claude') if client == 'both' else (client,)
    for provider in providers:
        directory = '.agents' if provider == 'codex' else '.claude'
        for name in NAMES:
            content = (workspace / directory / 'skills' / name / 'SKILL.md').read_text()
            frontmatter, body = content.split('---', 2)[1:]
            assert f'name: {name}\n' in frontmatter
            assert 'description: ' in frontmatter
            assert body.strip()
        # A command with the same slash name would compete with the exported skill.
        assert not (workspace / directory / 'commands').exists()
    assert not (workspace / '.harness').exists()
    assert export_profiles(workspace, client=client)['changed'] == []


def test_workflow_upgrade_detects_user_edits_before_any_write(tmp_path):
    export_profiles(tmp_path)
    custom = tmp_path / '.agents/skills/recette/SKILL.md'
    custom.write_text(custom.read_text() + '\nCritère métier ajouté par l’utilisateur.\n')
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    with pytest.raises(ExportConflict):
        export_profiles(tmp_path, mcp_url='http://127.0.0.1:8123/mcp')
    assert {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()} == before


def test_rollback_removes_exported_workflows_and_preserves_user_skill(tmp_path):
    workspace = tmp_path / 'client'
    user_skill = workspace / '.agents/skills/user-owned/SKILL.md'
    user_skill.parent.mkdir(parents=True)
    user_skill.write_bytes(b'User content.\r\n')
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    snapshot = private / 'rollback.json'
    export_profiles(workspace, rollback_snapshot=snapshot)
    rollback_profiles(workspace, snapshot)
    assert user_skill.read_bytes() == b'User content.\r\n'
    assert not any((workspace / '.agents/skills' / name / 'SKILL.md').exists() for name in NAMES)
    assert not any((workspace / '.claude/skills' / name / 'SKILL.md').exists() for name in NAMES)
