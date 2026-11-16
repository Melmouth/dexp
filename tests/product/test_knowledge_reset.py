"""Offline operator reset has a complete backup and preserves technical authority."""
from contextlib import closing
from dataclasses import replace
import gc
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from harness.compat.catalog_bridge import SharedCatalog
from harness.data import DataService, Source
from harness.knowledge import KnowledgeContext, install_schema
from harness.persistence import migration_context
from harness.product.config import ProductConfig, Workspace
from harness.product.knowledge_reset import reset_knowledge
from harness.product.store import ProductError, ProductStore
from harness.relations import RelationStore


@pytest.fixture
def reset_fixture(tmp_path, monkeypatch):
    workspace = tmp_path / 'business'
    workspace.mkdir()
    source = workspace / 'source.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER PRIMARY KEY)')
        db.execute('CREATE TABLE orders(id INTEGER PRIMARY KEY,supplier_id INTEGER REFERENCES suppliers(id))')
    path = workspace / 'harness.toml'
    path.write_text('[harness]\nstate=".harness"\ncompatibility=true\n'
        '[harness.authorization]\nmode="required"\n'
        '[sources.business]\ndriver="sqlite"\nlocation="source.sqlite3"\n')
    business_state = workspace / '.harness'
    with migration_context():
        data = DataService(business_state / 'data', [Source('business', 'sqlite', str(source))])
        SharedCatalog(data).install()
        with data._connect() as db:
            install_schema(db)
    data.refresh('business')
    config = ProductConfig(state=tmp_path / 'product', tenant_id='company',
        workspaces=(Workspace('atelier-achats', config_path=path, sources=('business',)),))
    store = ProductStore(config.state)
    session = store.create_session('alice', config.workspaces[0], 'codex', 'personal', 'Retained conversation')
    task, _ = store.create_task(session, 'Retained observation', 'original', per_user=2, total=10)
    store.task_state(task['id'], 'completed')
    context = KnowledgeContext('company', 'atelier-achats', 'alice', frozenset({'business'}),
        frozenset({'knowledge.propose', 'knowledge.consult'}), session['id'], task['id'], caller='model')
    item = data.knowledge.propose(kind='annotation', category='warning', content='Business rule to clear.',
        scope={'resource': 'data://business/main/orders'}, provenance='fixture local evidence',
        idempotency_key='original-rule', context=context)
    data.knowledge.set_workspace_policy(policy={'consult': ['alice'], 'exploit': ['alice']},
        expected_revision=0, idempotency_key='governance-policy', context=replace(context,
            permissions=context.permissions | {'knowledge.policy.manage'}, caller='human'))
    data.annotate('data://business/main/orders', text='Retained legacy note.', kind='warning', provenance='fixture')
    definition = {'schema_version': 1, 'name': 'Business relation', 'source': 'data://business/main/orders',
        'target': 'data://business/main/suppliers', 'keys': [{'source': 'supplier_id', 'target': 'id'}],
        'provenance': {'ref': 'fixture', 'method': 'declared'}}
    with data._connect() as db:
        RelationStore(db).put(definition, relation_id='business-rule')
        RelationStore(db).put(definition, relation_id='observation:fixture', status='observed')
    store.event(session['id'], 'assistant.message', {'text': 'Retained historical evidence.'}, task['id'])
    store.event(session['id'], 'knowledge.changed', {'id': item['id']}, audience='alice')
    with store.db() as db:
        db.execute('INSERT INTO frontend_commands VALUES(?,?,?,?,?,?)',
            ('alice', 'knowledge-inbox:atelier-achats', 'knowledge-object:fixture',
             'knowledge.inbox.projected', 'hash', '{}'))
        db.execute('INSERT INTO knowledge_verifications VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            ('verify', 'atelier-achats', item['id'], item['version_id'], 'alice', 'verify-key', 'hash',
             session['id'], task['id'], 'completed', 1))
        db.execute('INSERT INTO knowledge_verification_keys VALUES(?,?,?,?)', ('alice', 'verify-key', 'hash', 'verify'))
    extra = business_state / 'legacy' / 'join_catalog.db'
    extra.parent.mkdir(parents=True)
    with sqlite3.connect(extra) as db:
        db.execute('CREATE TABLE data_annotations(id INTEGER PRIMARY KEY,content TEXT)')
        db.execute("INSERT INTO data_annotations VALUES(1,'Old independent rule.')")
        db.execute('CREATE TABLE source_metadata(id INTEGER PRIMARY KEY,name TEXT)')
        db.execute("INSERT INTO source_metadata VALUES(1,'Retained cached metadata')")
    product_path = tmp_path / 'product.json'
    product_path.write_text(json.dumps({'state': str(config.state), 'tenant_id': 'company',
        'workspaces': [{'id': 'atelier-achats', 'config_path': str(path), 'sources': ['business']}]}))
    result = SimpleNamespace(config=config, path=product_path, data=data, store=store, source=source,
        session=session, task=task, item=item, extra=extra, tmp=tmp_path)
    # Local connector introspection can leave an unreachable native SQLite
    # handle until collection; the real CLI runs in a fresh stopped process.
    gc.collect()
    yield result
    store.close()


def command(fixture, **kwargs):
    options = {'operator_id': 'operator-local', 'idempotency_key': 'reset-once',
        'backup_output': fixture.tmp / 'backup', 'quiescent': True, 'confirm_reset_knowledge': True}
    options.update(kwargs)
    return reset_knowledge(fixture.path, 'atelier-achats', **options)


def rows(path, table):
    with closing(sqlite3.connect(path)) as db:
        return list(db.execute('SELECT * FROM "' + table + '"'))


def triggers(path):
    with closing(sqlite3.connect(path)) as db:
        return list(db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' ORDER BY name"))


def test_reset_clears_canonical_and_legacy_but_preserves_graph_source_history_and_triggers(reset_fixture):
    fixture = reset_fixture
    primary = fixture.config.state / 'product.sqlite3'
    protected = {table: rows(fixture.data.path, table) for table in
        ('resources', 'graph_nodes', 'graph_edges', 'graph_snapshots', 'relation_observations', 'knowledge_workspace_policies')}
    histories = {table: rows(primary, table) for table in
        ('sessions', 'tasks', 'bindings', 'provider_accounts', 'native_session_state', 'events', 'product_event_audiences')}
    guards = triggers(fixture.data.path), triggers(primary)
    source_bytes = fixture.source.read_bytes()
    fixture.store.close()
    result = command(fixture)
    assert result['status'] == 'completed'
    assert result['sources_contacted'] is False and result['source_copied'] is False and result['models_called'] == 0
    assert result['extra_backup_databases'] == 2
    assert fixture.source.read_bytes() == source_bytes
    assert {table: rows(fixture.data.path, table) for table in protected} == protected
    assert {table: rows(primary, table) for table in histories} == histories
    for table in ('knowledge_objects', 'knowledge_versions', 'knowledge_events', 'knowledge_receipts',
                  'knowledge_outbox', 'annotations', 'data_annotations', 'shared_annotation_map',
                  'join_catalog', 'shared_join_map'):
        assert rows(fixture.data.path, table) == []
    assert rows(fixture.extra, 'data_annotations') == []
    assert rows(fixture.extra, 'source_metadata') == [(1, 'Retained cached metadata')]
    definitions = rows(fixture.data.path, 'relation_definitions')
    assert definitions and all(row[0].startswith('observation:') for row in definitions)
    assert any(row[0] == 'observation:fixture' for row in definitions)
    for table in ('knowledge_verifications', 'knowledge_verification_keys', 'knowledge_dependencies', 'frontend_commands'):
        assert rows(primary, table) == []
    assert any(row[3] == 'assistant.message' for row in rows(primary, 'events'))
    assert any(row[3].startswith('knowledge.') for row in rows(primary, 'events'))
    assert (triggers(fixture.data.path), triggers(primary)) == guards
    assert (fixture.tmp / 'backup' / 'manifest.json').is_file()
    assert (fixture.tmp / 'backup' / 'knowledge-reset-extra' / 'manifest.json').is_file()
    assert not (fixture.config.state / '.harness-restore-in-progress').exists()
    fixture.data.annotate('data://business/main/orders', text='A new rule after reset.', kind='warning', provenance='fixture')
    assert command(fixture)['replayed'] is True
    assert len(rows(fixture.data.path, 'annotations')) == 1
    with pytest.raises(ProductError) as conflict:
        command(fixture, operator_id='another-operator')
    assert conflict.value.code == 'idempotency_conflict'


def test_reset_requires_stopped_owner_and_no_active_tasks(reset_fixture):
    fixture = reset_fixture
    with pytest.raises(ProductError) as active_server:
        command(fixture)
    assert active_server.value.code == 'knowledge_reset_busy'
    assert not (fixture.tmp / 'backup').exists()
    fixture.store.create_task(fixture.session, 'Still queued', 'queued', per_user=2, total=10)
    fixture.store.close()
    with pytest.raises(ProductError) as active_task:
        command(fixture)
    assert active_task.value.code == 'knowledge_reset_busy'
    assert not (fixture.tmp / 'backup').exists()


def test_reboot_script_previews_then_resets_only_named_workspace(reset_fixture):
    fixture=reset_fixture
    sid=fixture.session['id']
    foreign=fixture.store.create_session('alice',Workspace('other'),'codex','personal','Conserved')
    declared=json.loads(fixture.path.read_text())
    separate=fixture.tmp/'other-harness.toml'
    separate.write_text('[harness]\nstate="other-state"\n')
    from harness.app import create_app
    from harness.config import Config
    create_app(Config.load(separate)).store.close()
    declared['workspaces'].append({'id':'other','config_path':str(separate)})
    fixture.path.write_text(json.dumps(declared))
    with fixture.store.db() as db:
        db.execute('''INSERT INTO knowledge_dependencies
            (session_id,task_id,workspace_id,object_id,version_id,actor_id,catalog_schema,tenant_id)
            VALUES(?,?,?,?,?,?,?,?)''',
            (sid,fixture.task['id'],'atelier-achats',fixture.item['id'],fixture.item['version_id'],
             'alice','','company'))
    fixture.store.close()
    script=Path(__file__).resolve().parents[2]/'product/installers/reboot-harness.bsh'
    command=['bash',str(script),'--config',str(fixture.path),'--workspace','atelier-achats']
    executable=Path(sys.executable).with_name('harness-product')
    env=os.environ|{'HARNESS_PRODUCT_BIN':str(executable)}
    preview=subprocess.run(command,env=env,capture_output=True,text=True,check=True,timeout=30)
    assert json.loads(preview.stdout)['active_sessions']==1
    assert len(rows(fixture.data.path,'knowledge_objects'))==1
    observed=rows(fixture.data.path,'relation_observations')
    from harness.persistence.sqlite_core import dispose_sqlite_engines
    dispose_sqlite_engines()
    gc.collect()
    backup=fixture.tmp/'script-backup'
    result=subprocess.run([*command,'--apply','--operator','operator-local','--key','reboot-receipt',
        '--backup',str(backup)],env=env,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['status']=='completed'
    primary=fixture.config.state/'product.sqlite3'
    assert {row[0]:row[7] for row in rows(primary,'sessions')}=={sid:'deleted',foreign['id']:'active'}
    assert rows(primary,'knowledge_dependencies')==[]
    assert rows(fixture.data.path,'knowledge_objects')==[]
    assert rows(fixture.data.path,'relation_observations')==observed
    assert any(row[0]=='observation:fixture' for row in rows(fixture.data.path,'relation_definitions'))
    assert (backup/'manifest.json').is_file()


def test_reset_failure_rolls_back_every_database_and_blocks_restart(reset_fixture, monkeypatch):
    import harness.product.knowledge_reset as maintenance
    fixture = reset_fixture
    fixture.store.close()
    primary = fixture.config.state / 'product.sqlite3'
    before = rows(primary, 'knowledge_verifications'), rows(fixture.data.path, 'knowledge_objects')
    guards = triggers(fixture.data.path), triggers(primary)
    original = maintenance._catalogue

    def interrupted(*args, **kwargs):
        original(*args, **kwargs)
        raise ConnectionError('injected after catalogue deletion')

    monkeypatch.setattr(maintenance, '_catalogue', interrupted)
    with pytest.raises(ConnectionError):
        command(fixture)
    assert (rows(primary, 'knowledge_verifications'), rows(fixture.data.path, 'knowledge_objects')) == before
    assert (triggers(fixture.data.path), triggers(primary)) == guards
    assert (fixture.config.state / '.harness-restore-in-progress').is_file()
    with pytest.raises(ProductError) as unavailable:
        ProductStore(fixture.config.state)
    assert unavailable.value.code == 'restore_incomplete'
    with pytest.raises(ProductError) as recovery:
        command(fixture)
    assert recovery.value.code == 'knowledge_reset_recovery_required'


def test_reset_refuses_unconfirmed_existing_backup_and_remote_state(reset_fixture, monkeypatch):
    fixture = reset_fixture
    fixture.store.close()
    for options in ({'quiescent': False}, {'confirm_reset_knowledge': False}):
        with pytest.raises(ProductError) as unconfirmed:
            command(fixture, **options)
        assert unconfirmed.value.code == 'knowledge_reset_confirmation_required'
    (fixture.tmp / 'backup').mkdir()
    with pytest.raises(ProductError) as backup:
        command(fixture)
    assert backup.value.code == 'knowledge_reset_backup_required'
    monkeypatch.setattr(ProductConfig, 'load', lambda _: SimpleNamespace(persistence=SimpleNamespace(mode='postgres')))
    with pytest.raises(ProductError) as mode:
        command(fixture)
    assert mode.value.code == 'knowledge_reset_mode_unsupported'


def test_reset_cli_requires_new_backup_and_explicit_flags(reset_fixture, capsys):
    from harness.product_cli import main
    fixture = reset_fixture
    fixture.store.close()
    arguments = ['reset-knowledge', '--config', str(fixture.path), '--workspace-id', 'atelier-achats',
        '--operator-id', 'operator', '--idempotency-key', 'cli-once', '--backup-output', str(fixture.tmp / 'cli-backup'),
        '--quiescent', '--confirm-reset-knowledge']
    assert main(arguments) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'completed' and result['source_copied'] is False
    assert main(arguments) == 0
    assert json.loads(capsys.readouterr().out)['replayed'] is True


def test_reset_does_not_adopt_archived_database_copies(reset_fixture):
    import shutil
    fixture = reset_fixture
    fixture.store.close()
    archive = fixture.data.path.parent.parent / 'backups' / 'catalog.sqlite3'
    archive.parent.mkdir()
    with closing(sqlite3.connect(fixture.data.path)) as db, closing(sqlite3.connect(archive)) as destination:
        db.backup(destination)
    before = rows(archive, 'knowledge_objects')
    result = command(fixture)
    assert rows(archive, 'knowledge_objects') == before
    assert str(archive) not in result['changes']
    assert str(archive) not in result['inventory']


def test_reset_rejects_nested_workspace_authorities_before_backup(reset_fixture):
    fixture = reset_fixture
    fixture.store.close()
    configuration = json.loads(fixture.path.read_text())
    nested = fixture.data.path.parent.parent / 'other-workspace'
    nested.mkdir()
    other_config = fixture.tmp / 'nested.toml'
    other_config.write_text('[harness]\nstate=' + json.dumps(str(nested)) + '\n')
    configuration['workspaces'].append({'id': 'other', 'config_path': str(other_config)})
    fixture.path.write_text(json.dumps(configuration))
    with pytest.raises(ProductError) as overlap:
        command(fixture)
    assert overlap.value.code == 'knowledge_reset_shared_state'
    assert not (fixture.tmp / 'backup').exists()


def test_reset_rejects_source_inside_state_and_hardlinked_authority(reset_fixture):
    fixture = reset_fixture
    fixture.store.close()
    base_path = fixture.config.workspaces[0].config_path
    original = base_path.read_text()
    base_path.write_text(original.replace('location="source.sqlite3"',
        'location=".harness/data/catalog.sqlite3"'))
    with pytest.raises(ProductError) as source:
        command(fixture)
    assert source.value.code == 'knowledge_reset_source_overlap'
    assert not (fixture.tmp / 'backup').exists()
    base_path.write_text(original)
    alias = fixture.tmp / 'catalogue-copy.sqlite3'
    os.link(fixture.data.path, alias)
    with pytest.raises(ProductError) as hardlink:
        command(fixture)
    assert hardlink.value.code == 'knowledge_reset_unsafe_path'
    assert not (fixture.tmp / 'backup').exists()


def test_reset_refuses_to_remove_authority_for_existing_knowledge_histories(reset_fixture):
    fixture = reset_fixture
    with fixture.store.db() as db:
        db.execute('''INSERT INTO knowledge_dependencies
            (session_id,task_id,workspace_id,object_id,version_id,actor_id) VALUES(?,?,?,?,?,?)''',
            (fixture.session['id'], fixture.task['id'], 'atelier-achats', fixture.item['id'],
             fixture.item['version_id'], 'alice'))
    fixture.store.close()
    with pytest.raises(ProductError) as dependency:
        command(fixture)
    assert dependency.value.code == 'knowledge_reset_dependencies_present'
    assert not (fixture.tmp / 'backup').exists()
    assert rows(fixture.data.path, 'knowledge_objects')
    assert rows(fixture.config.state / 'product.sqlite3', 'knowledge_dependencies')


def test_explicit_legacy_database_adoption_is_relative_and_excludes_archives(reset_fixture):
    fixture = reset_fixture
    fixture.store.close()
    with pytest.raises(ProductError) as unsafe:
        command(fixture, legacy_databases=['backups/catalog.sqlite3'])
    assert unsafe.value.code == 'knowledge_reset_unsafe_path'
    adopted = fixture.data.path.parent.parent / 'old-custom' / 'retained.sqlite3'
    adopted.parent.mkdir()
    with closing(sqlite3.connect(adopted)) as db:
        db.execute('CREATE TABLE annotations(id TEXT PRIMARY KEY,resource TEXT,provenance TEXT)')
        db.execute("INSERT INTO annotations VALUES('one','data://business/main/orders','fixture')")
        db.commit()
    result = command(fixture, legacy_databases=['old-custom/retained.sqlite3'])
    assert rows(adopted, 'annotations') == []
    assert result['changes'][str(adopted)]['annotations'] == 1


def test_only_canonical_managed_product_parent_layout_is_admitted(tmp_path):
    import hashlib
    from harness.product.knowledge_reset import _separate_roots
    managed = tmp_path / 'managed-workspaces' / hashlib.sha256(b'managed').hexdigest()
    workspace = Workspace('managed', managed=True, config_path=managed / 'config' / 'harness.toml')
    config = SimpleNamespace(state=tmp_path)
    _separate_roots({'product': tmp_path, 'workspace:managed': managed / 'state'}, config, [workspace])
    with pytest.raises(ProductError) as wrong:
        _separate_roots({'product': tmp_path, 'workspace:managed': managed / 'different-state'}, config, [workspace])
    assert wrong.value.code == 'knowledge_reset_shared_state'


def test_reset_removes_note_search_tokens_and_preserves_metadata_index_and_restored_triggers(reset_fixture):
    fixture = reset_fixture
    resource = 'data://business/main/orders'
    with fixture.data._connect() as db:
        db.execute("UPDATE resources SET metadata_json=json_set(metadata_json,'$.properties.description',?) WHERE id=?",
            ('zqxdocretain', resource))
    fixture.data.annotate(resource, text='zqxkmclear', kind='warning', provenance='fixture', confirmed=True)
    assert fixture.data.search('zqxkmclear')['matches']
    for token in ('orders', 'supplier_id', 'zqxdocretain'):
        assert fixture.data.search(token)['matches']
    with closing(sqlite3.connect(fixture.data.path)) as db:
        before = list(db.execute('''SELECT rowid,resource_id,source,namespace,name,column_text,documentation
            FROM resource_search_fts ORDER BY rowid'''))
    guards = triggers(fixture.data.path)
    fixture.store.close()
    command(fixture)
    assert fixture.data.search('zqxkmclear')['matches'] == []
    for token in ('orders', 'supplier_id', 'zqxdocretain'):
        assert fixture.data.search(token)['matches']
    with closing(sqlite3.connect(fixture.data.path)) as db:
        after = list(db.execute('''SELECT rowid,resource_id,source,namespace,name,column_text,documentation
            FROM resource_search_fts ORDER BY rowid'''))
        assert db.execute("SELECT count(*) FROM resource_search_fts WHERE annotations<>''").fetchone()[0] == 0
    assert after == before and triggers(fixture.data.path) == guards
    fixture.data.annotate(resource, text='zqxkmnew', kind='warning', provenance='fixture', confirmed=True)
    assert fixture.data.search('zqxkmnew')['matches']
    assert fixture.data.search('zqxkmclear')['matches'] == []


def test_reset_preserves_pinned_knowledge_event_evidence(reset_fixture):
    fixture=reset_fixture
    primary=fixture.config.state/'product.sqlite3'
    with fixture.store.db() as db:
        sequence=db.execute("SELECT sequence FROM events WHERE type='knowledge.changed'").fetchone()[0]
        db.execute('INSERT INTO product_projection_receipts VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            ('reset-probe',fixture.session['id'],fixture.task['id'],'alice','consumer','run',1,0,'a'*64,sequence,1))
    events=rows(primary,'events');pins=rows(primary,'product_projection_receipts')
    assert pins
    fixture.store.close()
    result=command(fixture,reset_conversations=True)
    assert result['status']=='completed'
    assert rows(primary,'events')==events and rows(primary,'product_projection_receipts')==pins
    with closing(sqlite3.connect(primary)) as db:
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
    assert rows(fixture.data.path,'knowledge_objects')==[]


def failed_reset(fixture,monkeypatch):
    from harness.product import knowledge_reset as module
    fixture.store.close()
    def reject(*args,**kwargs):raise RuntimeError('Injected failure after the complete backup')
    with monkeypatch.context() as patch:
        patch.setattr(module,'_product',reject)
        with pytest.raises(RuntimeError,match='Injected failure'):command(fixture)
    assert (fixture.config.state/'.harness-restore-in-progress').is_file()


def test_failed_reset_recovery_proves_all_authorities_before_releasing_marker(reset_fixture,monkeypatch):
    from harness.product.knowledge_reset_recovery import recover_reset
    fixture=reset_fixture;failed_reset(fixture,monkeypatch)
    protected=fixture.source.read_bytes()
    monkeypatch.setattr(Source,'connect',lambda *a,**kw:pytest.fail('Recovery contacted a source'))
    result=recover_reset(fixture.path,'atelier-achats',idempotency_key='reset-once',operator_id='reviewer',
        quiescent=True,confirm_verified_rollback=True)
    assert result['status']=='rolled_back_verified' and not result['state_rewritten']
    assert result['authorities_verified']==3 and result['sources_contacted'] is False
    assert not (fixture.config.state/'.harness-restore-in-progress').exists()
    assert fixture.source.read_bytes()==protected
    assert len(rows(fixture.data.path,'knowledge_objects'))==1
    assert recover_reset(fixture.path,'atelier-achats',idempotency_key='reset-once',operator_id='reviewer',
        quiescent=True,confirm_verified_rollback=True)['replayed']
    assert command(fixture,idempotency_key='reset-after-review',backup_output=fixture.tmp/'second-backup')['status']=='completed'


def test_recovery_refuses_state_changed_after_failure_and_preserves_the_marker(reset_fixture,monkeypatch):
    from harness.product.knowledge_reset_recovery import recover_reset
    fixture=reset_fixture;failed_reset(fixture,monkeypatch)
    with closing(sqlite3.connect(fixture.data.path)) as db:db.execute('CREATE TABLE changed_after_failure(id INTEGER)')
    with pytest.raises(ProductError,match='diffère'):
        recover_reset(fixture.path,'atelier-achats',idempotency_key='reset-once',operator_id='reviewer',
            quiescent=True,confirm_verified_rollback=True)
    assert (fixture.config.state/'.harness-restore-in-progress').is_file()


def test_recovery_refuses_tampered_backup_without_releasing_the_marker(reset_fixture,monkeypatch):
    from harness.product.knowledge_reset_recovery import recover_reset
    fixture=reset_fixture;failed_reset(fixture,monkeypatch)
    with (fixture.tmp/'backup/databases/0.sqlite3').open('ab') as stream:stream.write(b'tampered')
    with pytest.raises(ProductError,match='sauvegarde a changé'):
        recover_reset(fixture.path,'atelier-achats',idempotency_key='reset-once',operator_id='reviewer',
            quiescent=True,confirm_verified_rollback=True)
    assert (fixture.config.state/'.harness-restore-in-progress').is_file()


def test_recovery_refuses_a_manifest_omitting_an_authority(reset_fixture,monkeypatch):
    from harness.product.knowledge_reset_recovery import recover_reset
    fixture=reset_fixture;failed_reset(fixture,monkeypatch)
    manifest=fixture.tmp/'backup/knowledge-reset-extra/manifest.json'
    value=json.loads(manifest.read_text());value['databases']=[entry for entry in value['databases'] if Path(entry['path'])!=fixture.extra]
    manifest.write_text(json.dumps(value))
    with closing(sqlite3.connect(fixture.extra)) as db:
        db.execute("UPDATE data_annotations SET content='Changed after failure'");db.commit()
    with pytest.raises(ProductError):
        recover_reset(fixture.path,'atelier-achats',idempotency_key='reset-once',operator_id='reviewer',
            quiescent=True,confirm_verified_rollback=True)
    assert (fixture.config.state/'.harness-restore-in-progress').is_file()


def test_recovery_refuses_a_new_authority_after_the_failed_reset(reset_fixture,monkeypatch):
    from harness.product.knowledge_reset_recovery import recover_reset
    fixture=reset_fixture;failed_reset(fixture,monkeypatch)
    with closing(sqlite3.connect(fixture.extra.parent.parent/'annotations.db')) as db:
        db.execute('CREATE TABLE data_annotations(id INTEGER PRIMARY KEY,content TEXT)')
        db.execute("INSERT INTO data_annotations VALUES(1,'New authority')");db.commit()
    with pytest.raises(ProductError):
        recover_reset(fixture.path,'atelier-achats',idempotency_key='reset-once',operator_id='reviewer',
            quiescent=True,confirm_verified_rollback=True)
    assert (fixture.config.state/'.harness-restore-in-progress').is_file()


def test_historical_unpinned_reset_requires_explicit_review_and_full_inventory(reset_fixture,monkeypatch):
    from harness.product.knowledge_reset_recovery import recover_reset
    from harness.product_release import digest
    import hashlib
    fixture=reset_fixture;failed_reset(fixture,monkeypatch)
    journal=fixture.config.state/'knowledge-reset-log'/(hashlib.sha256(b'reset-once').hexdigest()+'.json')
    value=json.loads(journal.read_text());value.pop('backup_manifest_sha256');value.pop('extra_manifest_sha256')
    journal.write_text(json.dumps(value))
    args=dict(idempotency_key='reset-once',operator_id='reviewer',quiescent=True,confirm_verified_rollback=True)
    with pytest.raises(ProductError,match='empreintes'):recover_reset(fixture.path,'atelier-achats',**args)
    result=recover_reset(fixture.path,'atelier-achats',**args,
        reviewed_backup_manifest_sha256=digest(fixture.tmp/'backup/manifest.json'),
        reviewed_extra_manifest_sha256=digest(fixture.tmp/'backup/knowledge-reset-extra/manifest.json'))
    assert result['status']=='rolled_back_verified' and result['historical_receipt_reviewed']


def test_recovery_never_overrides_a_partially_pinned_receipt(reset_fixture,monkeypatch):
    from harness.product.knowledge_reset_recovery import recover_reset
    from harness.product_release import digest
    fixture=reset_fixture;failed_reset(fixture,monkeypatch)
    journal=next((fixture.config.state/'knowledge-reset-log').glob('*.json'))
    saved=json.loads(journal.read_text());saved.pop('extra_manifest_sha256')
    journal.write_text(json.dumps(saved))
    manifest=fixture.tmp/'backup/manifest.json'
    value=json.loads(manifest.read_text());value['changed_after_failure']=True
    manifest.write_text(json.dumps(value))
    with pytest.raises(ProductError,match='incomplètes'):
        recover_reset(fixture.path,'atelier-achats',idempotency_key='reset-once',operator_id='reviewer',
            quiescent=True,confirm_verified_rollback=True,
            reviewed_backup_manifest_sha256=digest(manifest),
            reviewed_extra_manifest_sha256=digest(fixture.tmp/'backup/knowledge-reset-extra/manifest.json'))
    assert (fixture.config.state/'.harness-restore-in-progress').is_file()


def test_historical_manifest_review_cannot_omit_a_catalogue(reset_fixture,monkeypatch):
    from harness.product.knowledge_reset_recovery import recover_reset
    from harness.product_release import digest
    fixture=reset_fixture;failed_reset(fixture,monkeypatch)
    journal=next((fixture.config.state/'knowledge-reset-log').glob('*.json'))
    saved=json.loads(journal.read_text())
    for field in ('backup_manifest_sha256','extra_manifest_sha256','catalogue_authorities'):
        saved.pop(field,None)
    journal.write_text(json.dumps(saved))
    manifest=fixture.tmp/'backup/knowledge-reset-extra/manifest.json'
    value=json.loads(manifest.read_text())
    value['databases']=[item for item in value['databases'] if Path(item['path'])!=fixture.extra]
    manifest.write_text(json.dumps(value))
    with pytest.raises(ProductError,match='inventaire'):
        recover_reset(fixture.path,'atelier-achats',idempotency_key='reset-once',operator_id='reviewer',
            quiescent=True,confirm_verified_rollback=True,
            reviewed_backup_manifest_sha256=digest(fixture.tmp/'backup/manifest.json'),
            reviewed_extra_manifest_sha256=digest(manifest))
    assert (fixture.config.state/'.harness-restore-in-progress').is_file()


def test_recovery_by_exact_journal_id_preserves_all_key_based_guards(reset_fixture,monkeypatch):
    from harness.product.knowledge_reset_recovery import recover_reset
    import hashlib
    fixture=reset_fixture;failed_reset(fixture,monkeypatch)
    args=dict(operator_id='reviewer',quiescent=True,confirm_verified_rollback=True)
    for journal_id in ('../receipt','A'*64,'a'*63):
        with pytest.raises(ProductError):recover_reset(fixture.path,'atelier-achats',journal_id=journal_id,**args)
        assert (fixture.config.state/'.harness-restore-in-progress').is_file()
    with pytest.raises(ProductError):
        recover_reset(fixture.path,'atelier-achats',journal_id='a'*64,idempotency_key='reset-once',**args)
    journal_id=hashlib.sha256(b'reset-once').hexdigest()
    result=recover_reset(fixture.path,'atelier-achats',journal_id=journal_id,**args)
    assert result['status']=='rolled_back_verified' and not result['state_rewritten']
    assert recover_reset(fixture.path,'atelier-achats',journal_id=journal_id,**args)['replayed']
