"""The real provider bootstrap prepares legacy hooks before either native driver."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from harness.persistence.revisions import HEAD
from harness.product.native_policy import worker_home
from harness.product.providers import ProviderAccount, ProviderManager


@pytest.mark.parametrize('provider', ['codex', 'claude'])
def test_native_bootstrap_upgrades_private_journal_and_exports_governance_before_driver(tmp_path, monkeypatch, provider):
    root=tmp_path/'workers';root.mkdir(mode=0o700)
    binding={'user_id':'alice','workspace_id':'space','provider':provider,'account_id':'personal',
        'session_id':'session','task_id':'task','execution_path':'remote','knowledge_workflow':'governed',
        'permissions':['knowledge.propose'],'welcome_managed':True}
    home=worker_home(root,binding)
    journal=home/'workspace/.harness/clients/hooks.sqlite3';journal.parent.mkdir(parents=True)
    with sqlite3.connect(journal) as db:
        db.executescript('''CREATE TABLE sessions(client TEXT NOT NULL,session TEXT NOT NULL,state TEXT NOT NULL,
            PRIMARY KEY(client,session)); CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT,
            client TEXT NOT NULL,session TEXT NOT NULL,event TEXT NOT NULL,status TEXT NOT NULL,created_at REAL NOT NULL);''')
        db.execute('INSERT INTO sessions VALUES(?,?,?)',(provider,'old-session','{"preserve":true}'))
    credential=home/'.codex/auth.json';credential.write_text('{"operator_fixture":"preserve"}')
    original_credential=credential.read_bytes()
    profile=SimpleNamespace(state='pilot_authorized')
    account=ProviderAccount('alice','space',provider,'personal','Fixture','a'*64,
        connection_status='connected',native_host_id='fixture-host')
    manager=ProviderManager(profiles={provider:profile},accounts=[account],workers_root=root,
        mcp_url='http://127.0.0.1:9/mcp',mcp_identity=lambda _: 'fixture-mcp-token',
        workspace_admission=lambda _: None,native_host_id='fixture-host')
    monkeypatch.setattr(manager,'_prepare_turn',lambda _: (account,profile))
    class Driver:
        def __init__(self,*args,**kwargs):
            with sqlite3.connect(journal.as_uri()+'?mode=ro',uri=True) as db:
                assert db.execute('SELECT version_num FROM alembic_version').fetchone()[0]==HEAD
                assert db.execute('SELECT state FROM sessions WHERE session=?',('old-session',)).fetchone()[0]=='{"preserve":true}'
            marker=json.loads((home/'workspace/.harness-hooks/governance.json').read_text())
            assert marker['welcome_managed'] is True
            instructions=(home/'workspace'/('AGENTS.md' if provider=='codex' else 'CLAUDE.md')).read_text()
            assert 'Exemple insuffisant — aucun dépôt' in instructions
            assert 'risque démontré' in instructions
            assert 'announce Data Explorer in French' not in instructions
            assert credential.read_bytes()==original_credential
        async def send(self,*args):return {'ok':True}
        async def close(self):pass
    if provider=='codex':
        import harness.product.native_codex as native
        monkeypatch.setattr(native,'CodexDriver',Driver)
    else:
        import harness.product.native_claude as native
        monkeypatch.setattr(native,'ClaudeDriver',Driver)
    async def scenario():
        try:
            assert (await manager.send(binding,'Question',lambda *_: None))['ok']
        finally:await manager.close()
    asyncio.run(scenario())
