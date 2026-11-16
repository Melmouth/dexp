"""Opt-in PostgreSQL storage contract; never contacts a configured source."""
from contextlib import closing, contextmanager, ExitStack
from dataclasses import replace
import os
from pathlib import Path
import sqlite3
from threading import Event,Thread
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness.persistence import PersistenceSettings,connect,migration_context,target_for
from harness.persistence.connection import MigrationRequired
from harness.persistence.migrations import import_sqlite,migrate_workspace
from harness.product.store import ProductStore


pytestmark=pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
                            reason='An explicit isolated PostgreSQL recipe is required')


@pytest.fixture
def settings():
    return PersistenceSettings(mode='postgres',dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN' if os.environ.get('HARNESS_PERSISTENCE_TEST_MIGRATION_DSN') else None,
        application_role=os.environ.get('HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'),namespace='state-test-'+uuid4().hex)


def product(tmp_path,settings):
    with migration_context():
        initial=ProductStore(tmp_path,persistence=settings);initial.close()
    return ProductStore(tmp_path,persistence=settings)


def workspace():return SimpleNamespace(id='main',policy_version='1',profile='business')


def test_explicit_migrations_then_two_product_replicas_no_sqlite_authority(tmp_path,settings):
    with pytest.raises(MigrationRequired):ProductStore(tmp_path,persistence=settings)
    first=product(tmp_path,settings)
    second=ProductStore(tmp_path,persistence=settings)
    try:
        session=first.create_session('alice',workspace(),'codex','personal','Test')
        assert second.session(session['id'],'alice')['title']=='Test'
        assert not (tmp_path/'product.sqlite3').exists()
        assert not (tmp_path/'.owner.lock').exists()
        now=time.time()+.12345
        with first.db() as db:db.execute("INSERT INTO revoked_users(user_id,before_time) VALUES('epoch',?)",(now,))
        with second.read_db() as db:
            assert abs(db.execute("SELECT before_time FROM revoked_users WHERE user_id='epoch'").fetchone()[0]-now)<.00001
        with pytest.raises(MigrationRequired):
            with first.db() as db:db.execute('ALTER TABLE sessions ADD COLUMN accidental TEXT')
    finally:first.close();second.close()


def test_versioned_artifacts_keep_same_conversation_provenance_and_atomic_cas(tmp_path, settings, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from harness.persistence.security import state_scope
    from harness.product.artifacts import ArtifactRepository, FileObjects
    from harness.product.store import ProductError

    first = product(tmp_path / 'state', settings)
    replica = ProductStore(tmp_path / 'state', persistence=settings)
    objects = FileObjects(tmp_path / 'objects')
    origin = ArtifactRepository(first, objects)
    follower = ArtifactRepository(replica, objects)
    try:
        session = first.create_session('alice', workspace(), 'codex', 'personal', 'Dossier privé')
        sid = session['id']
        foreign = first.create_session('alice', workspace(), 'codex', 'personal', 'Autre dossier')['id']
        task, _ = first.create_task(session, 'Documenter le résultat', 'create', per_user=3, total=3)
        markdown = dict(task_id=task['id'], path='output/synthese.md', media_type='text/markdown')
        initial = origin.publish(sid, 'alice', 'synthese.md', b'# Synthese', 'initial',
                                 previous_sha256=None, **markdown)

        def revise(index, repo):
            try:
                return repo.publish(sid, 'alice', 'synthese.md', f'# Revision {index}'.encode(),
                                    f'revision-{index}', previous_sha256=initial['sha256'], **markdown)
            except ProductError as failure:
                assert failure.code == 'file_version_conflict'
                return None

        with ThreadPoolExecutor(2) as workers:
            results = [workers.submit(revise, index, repo)
                       for index, repo in enumerate((origin, follower))]
            accepted = [item for result in results if (item := result.result(timeout=10)) is not None]
        assert len(accepted) == 1 and accepted[0]['path_version'] == 2
        assert len(list(objects.root.iterdir())) == 2
        assert follower.read(initial['id'], 'alice')[1] == b'# Synthese'

        pdf_bytes = b'%PDF-1.4\nPersistence fixture\n%%EOF\n'
        source = dict(source_artifact_id=initial['id'], source_sha256=initial['sha256'])
        pdf = origin.publish(sid, 'alice', 'synthese.pdf', pdf_bytes, 'pdf', task_id=task['id'],
                             path='output/synthese.pdf', media_type='application/pdf', **source)
        metadata, data = follower.read(pdf['id'], 'alice')
        assert data == pdf_bytes and all(metadata[key] == value for key, value in source.items())
        assert metadata['task_id'] == task['id'] and metadata['path_version'] == 1
        publications = [event for event in replica.events(sid) if event['type'] == 'artifact.ready']
        assert [event['payload']['id'] for event in publications] == [initial['id'], accepted[0]['id'], pdf['id']]
        assert all(event['task_id'] == task['id'] for event in publications)
        with pytest.raises(ProductError) as failure:
            origin.publish(foreign, 'alice', 'synthese.pdf', pdf_bytes, 'foreign',
                           path='output/synthese.pdf', media_type='application/pdf', **source)
        assert failure.value.code == 'artifact_scope_denied'

        def reject_event(*args, **kwargs):
            raise ProductError('fixture_rejected_event', 'Fixture event could not commit.')

        with monkeypatch.context() as patch, pytest.raises(ProductError) as failure:
            patch.setattr(first, '_event', reject_event)
            origin.publish(sid, 'alice', 'failed.md', b'# Non-published', 'failed', task_id=task['id'],
                           path='output/failed.md', media_type='text/markdown', previous_sha256=None)
        assert failure.value.code == 'fixture_rejected_event'
        assert not any(item['name'] == 'failed.md' for item in replica.artifacts_for_session(sid, 'alice'))
        assert len(list(objects.root.iterdir())) == 3
        with state_scope(actor_id='bob', workspace_id='main'), pytest.raises(ProductError):
            follower.read(pdf['id'], 'bob')
    finally:
        first.close()
        replica.close()


def test_active_turn_observes_replica_revocation_outside_an_older_read_snapshot(tmp_path, settings):
    from concurrent.futures import ThreadPoolExecutor

    from harness.persistence.security import state_scope
    from harness.product.auth import Principal
    from harness.product.read_evaluation import unit
    from harness.product.store import ProductError
    from harness.product.turn_authority import admit_turn, require_turn_identity

    first = product(tmp_path, settings)
    replica = ProductStore(tmp_path, persistence=settings)
    try:
        clock = [929]
        first.clock = lambda: clock[0]
        principal = Principal('alice', 'alice', 'fixture', 'Alice', (), 900, 930)
        config = SimpleNamespace(max_token_age_seconds=60, max_task_seconds=30)
        turn = {'user_id': principal.user_id, **admit_turn(first, config, principal)}
        clock[0] = 931
        with state_scope(actor_id=principal.user_id), unit():
            with first.read_db() as db:
                assert db.execute('SELECT count(*) FROM revoked_users').fetchone()[0] == 0
            require_turn_identity(first, turn)
            with ThreadPoolExecutor(1) as worker:
                worker.submit(replica.revoke, principal.user_id).result(timeout=5)
            with first.read_db() as db:
                assert db.execute('SELECT count(*) FROM revoked_users').fetchone()[0] == 0
            with pytest.raises(ProductError) as failure:
                require_turn_identity(first, turn)
            assert failure.value.code == 'identity_revoked'
    finally:
        first.close()
        replica.close()


def test_committed_conversation_cursor_cannot_skip_an_earlier_writer(tmp_path,settings):
    first=product(tmp_path,settings);second=ProductStore(tmp_path,persistence=settings)
    session=first.create_session('alice',workspace(),'codex','personal','Test')
    entered,release,done=Event(),Event(),Event()
    sequences=[];errors=[]
    def earlier():
        try:
            with first.db() as db:
                sequences.append(first._event(db,session['id'],'assistant.delta',{'text':'first'}))
                entered.set();assert release.wait(5)
        except Exception as error:errors.append(error)
    def later():
        try:sequences.append(second.event(session['id'],'assistant.delta',{'text':'second'}))
        except Exception as error:errors.append(error)
        finally:done.set()
    a,b=Thread(target=earlier),Thread(target=later)
    try:
        a.start();assert entered.wait(5);b.start()
        assert not done.wait(.1)
        assert not [e for e in second.events(session['id']) if e['type']=='assistant.delta']
        release.set();a.join(5);b.join(5)
        assert not errors and sequences==sorted(sequences)
        assert [e['payload']['text'] for e in first.events(session['id']) if e['type']=='assistant.delta']==['first','second']
    finally:release.set();a.join(5);b.join(5);first.close();second.close()


def test_postgres_recover_does_not_interrupt_other_worker(tmp_path,settings):
    first=product(tmp_path,settings);second=ProductStore(tmp_path,persistence=settings)
    try:
        session=first.create_session('alice',workspace(),'codex','personal','Test')
        task,_=first.create_task(session,'Question','one',per_user=3,total=3)
        first.task_state(task['id'],'running');second.recover()
        assert first.task(task['id'],'alice')['status']=='running'
    finally:first.close();second.close()


def test_runtime_evidence_assessment_remains_complete_on_postgres(tmp_path,settings):
    from harness.core import Store,Runtime,Registry,Capability
    from harness.plugins.evidence import register
    registry=Registry();register(registry)
    registry.register(Capability('observe','fixture',lambda arguments,context:{'value':1}))
    path=tmp_path/'runtime.db'
    with migration_context():
        initial=Store(path,persistence=settings);initial.close()
    runtime=Runtime(registry,Store(path))
    try:
        operation=runtime.call('observe',{})
        assessed=runtime.call('evidence.assess',{'run_id':operation.run_id})
        assert assessed.ok,assessed.to_dict()
        assert assessed.data['assessment']['traceability_score']==100
        assert assessed.data['assessment']['counts']['pending']==0
    finally:runtime.store.close()


def test_fresh_graph_signal_overlay_is_evidenced_and_never_published(tmp_path,settings):
    from test_observation_runtime import ObservedSource
    from harness.core import Registry,Runtime,Store
    from harness.data import DataService
    from harness.compat import LegacyBridge
    from harness.persistence import register_tree
    register_tree(tmp_path,settings)
    connector=ObservedSource()
    with migration_context():
        service=DataService(tmp_path/'data',connectors=[connector])
        registry=Registry();LegacyBridge(tmp_path/'workspace',state_path=tmp_path/'legacy',data_service=service).register(registry)
        initial=Store(tmp_path/'runtime.db');initial.close()
    service.ingest(connector.discover().to_dict())
    runtime=Runtime(registry,Store(tmp_path/'runtime.db'),grants=('legacy',))
    try:
        with service._connect() as db:before=db.execute('SELECT connector,snapshot_id,digest FROM graph_snapshots ORDER BY snapshot_id').fetchall()
        result=runtime.call('legacy.etl_inspect_processor',{'processor_id':'etl://workflow/normalize'})
        assert result.ok,result.to_dict()
        assert result.data['is_live'] and result.data['reported_runtime_state']=='stopped'
        assert result.data['observation_scope']['catalog_published'] is False
        with service._connect() as db:
            assert db.execute('SELECT connector,snapshot_id,digest FROM graph_snapshots ORDER BY snapshot_id').fetchall()==before
        connector.fail=True
        failed=runtime.call('legacy.etl_inspect_processor',{'processor_id':'etl://workflow/normalize'})
        assert not failed.ok and failed.error.code=='source_observation_failed'
    finally:runtime.store.close()


def test_application_role_cannot_read_another_namespace_without_context(tmp_path,settings):
    first=product(tmp_path/'one',settings)
    second=product(tmp_path/'two',replace(settings,namespace=settings.namespace+'-foreign'))
    try:
        second.create_session('bob',workspace(),'codex','personal','Private')
        foreign=target_for(second.path).schema
        with first.read_db() as db:
            assert db.execute('SELECT count(*) FROM "'+foreign+'".sessions').fetchone()[0]==0
            with db._raw.cursor() as cursor:
                cursor.execute("SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid='sessions'::regclass")
                assert cursor.fetchone()==(True,True)
    finally:first.close();second.close()


def test_all_workspace_state_is_postgres_and_named_tools_use_runtime(tmp_path,settings):
    from harness.config import Config
    from harness.app import create_app
    source=tmp_path/'source.sqlite'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER PRIMARY KEY,label TEXT)')
    config=Config(tmp_path,tmp_path/'state',compatibility=True,persistence=settings,grants=('read','legacy'),
        sources={'business':{'driver':'sqlite','location':str(source)}})
    migrate_workspace(config)
    runtime=create_app(config)
    try:
        refreshed=runtime.data_service.refresh('business')
        assert refreshed['resources']
        result=runtime.call('legacy.doc_search',{'query':'supplier'})
        assert result.ok,result.to_dict()
        with closing(connect(config.state/'legacy/evidence.sqlite3')) as db:
            assert db.execute('SELECT count(*) FROM tool_call').fetchone()[0]>=1
        assert not list(config.state.rglob('*.sqlite3'))
        assert not list(config.state.rglob('*.db'))
        rows=runtime.data_service.search('fournisseur')
        assert any(resource['name']=='suppliers' for resource in rows['matches'])
    finally:runtime.store.close()


def test_import_preserves_rows_hashes_and_refuses_nonempty_target(tmp_path,settings):
    from harness.persistence import register_tree
    source=tmp_path/'historical.sqlite'
    with sqlite3.connect(source) as old:
        old.execute('CREATE TABLE records(id TEXT PRIMARY KEY,value TEXT NOT NULL,revision INTEGER NOT NULL)')
        old.execute('INSERT INTO records VALUES(?,?,?)',('one','intégrité',7))
    root=tmp_path/'target';register_tree(root,settings);target=target_for(root/'records.sqlite')
    with migration_context(),closing(connect(target)) as db:
        db.execute('CREATE TABLE records(id TEXT PRIMARY KEY,value TEXT NOT NULL,revision INTEGER NOT NULL)')
    result=import_sqlite(source,target)
    assert result['tables'][0]['rows']==1
    with closing(connect(target)) as db:assert db.execute('SELECT id,value,revision FROM records').fetchone()==('one','intégrité',7)
    with pytest.raises(ValueError,match='empty'):import_sqlite(source,target)


def test_sqlite_import_preserves_deleted_autoincrement_highwater(tmp_path,settings):
    source=tmp_path/'historical-sequence.sqlite'
    with sqlite3.connect(source) as old:
        old.execute('CREATE TABLE records(id INTEGER PRIMARY KEY AUTOINCREMENT,content TEXT NOT NULL)')
        old.execute("INSERT INTO records(id,content) VALUES(1,'retained'),(91,'deleted historical identity')")
        old.execute('DELETE FROM records WHERE id=91')
    target=settings.database('sequence-fixture.sqlite3')
    with migration_context(),closing(connect(target)) as db:
        db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY AUTOINCREMENT,content TEXT NOT NULL)')
    import_sqlite(source,target)
    with closing(connect(target)) as db:
        inserted=db.execute('INSERT INTO records(content) VALUES(?)',('next',))
        assert inserted.lastrowid==92
        db.commit()
    with sqlite3.connect(source) as old:
        assert old.execute('SELECT seq FROM sqlite_sequence WHERE name=?',('records',)).fetchone()[0]==91
        assert old.execute('SELECT id,content FROM records').fetchall()==[(1,'retained')]


def test_old_identified_authority_with_missing_check_is_not_silently_adopted(settings):
    import psycopg2
    from psycopg2 import sql
    target=settings.database('runtime.db')
    with migration_context(),closing(connect(target)) as db:
        db.execute('INSERT INTO tag_versions VALUES(?,?)',('keep',7))
        with db._raw.cursor() as cursor:
            cursor.execute("SELECT conname FROM pg_constraint WHERE conrelid='call_roles'::regclass AND contype='c'")
            name=cursor.fetchone()[0]
            cursor.execute(sql.SQL('ALTER TABLE call_roles DROP CONSTRAINT {}').format(sql.Identifier(name)))
            cursor.execute('DROP TABLE harness_schema_contracts,alembic_version')
        db.commit()
    with pytest.raises(MigrationRequired,match='constraints'):
        with migration_context(),closing(connect(target)):
            pass
    reference=settings.migration_dsn_env or settings.dsn_env
    with psycopg2.connect(os.environ[reference]) as raw,raw.cursor() as cursor:
        cursor.execute('SELECT to_regclass(%s)',(target.schema+'.alembic_version',))
        assert cursor.fetchone()[0] is None
        cursor.execute(sql.SQL('SELECT tag,version FROM {}.tag_versions').format(sql.Identifier(target.schema)))
        assert cursor.fetchall()==[('keep',7)]


def test_full_product_archive_restores_into_new_database_with_verified_objects(tmp_path,settings,monkeypatch,capsys):
    import psycopg2
    from psycopg2 import sql
    from psycopg2.extensions import make_dsn,parse_dsn
    from harness.product.config import ProductConfig,Workspace
    from harness.product.artifacts import ArtifactRepository,FileObjects,ObjectStorageConfig,filesystem_identity
    from harness.product.file_scope import _identity
    from harness.persistence.migrations import migrate_product
    from harness.persistence.backup import backup_product,restore_product
    from harness.product_cli import main
    from dataclasses import asdict
    import json
    binary=Path('/usr/lib/postgresql/16/bin')
    if not (binary/'pg_dump').is_file():pytest.skip('PostgreSQL archive executables unavailable')
    path=tmp_path/'harness.toml'
    path.write_text('[harness]\nstate="business-state"\ncompatibility=true\ngrants=["read","legacy"]\n[harness.authorization]\nmode="required"\n')
    config=ProductConfig(tmp_path/'product',persistence=settings,auth_state_key_env='HARNESS_TEST_ARCHIVE_KEY',
        workspaces=(Workspace('main',config_path=path),),object_storage=ObjectStorageConfig(root=str(tmp_path/'source-objects')))
    migrate_product(config)
    store=ProductStore(config.state,persistence=settings.scoped(config.tenant_id))
    backend=FileObjects(tmp_path/'source-objects')
    try:
        session=store.create_session('alice',config.workspaces[0],'codex','personal','Conservée')
        published=ArtifactRepository(store,backend).publish(session['id'],'alice','résultat.txt',b'proof bytes','publish-one')
        store.admit_storage_location('objects',filesystem_identity(backend.root))
        working=config.state/'private/conversations'
        working_identity=filesystem_identity(working)
        store.admit_storage_location('conversation-files:main',working_identity)
        input_path=working/_identity('main')/_identity(session['id'])/'input/source.csv'
        input_path.parent.mkdir(parents=True);input_path.write_bytes(b'id,label\n1,Client\n')
        auth_context={'user_id':'alice','workspace_id':'main','provider':'codex','account_id':'personal',
            'native_host_id':'host-a','account_scope':'archive-account','operation':'start','payload_ref':'auth-one'}
        store.create_native_auth_flow('auth-one',auth_context,{'login_id':'auth-one','expires_at':store.clock()+600},auth_context)
        assert store.claim_native_login('old-worker','host-a')
        queued,_=store.create_task(session,'Ne pas rejouer au redémarrage','queued-before-backup',per_user=3,total=3,
            dispatch_context={'principal':{'user_id':'alice','expires_at':store.clock()+600},
                'connection_mode':'native_subscription','native_host_id':'host-a','account_scope':'archive-account'})
    finally:store.close()
    archive=tmp_path/'backup'
    with pytest.raises(ValueError,match='quiescence'):backup_product(config,archive,binary_dir=binary)
    source_operator_config=tmp_path/'source-server.json'
    source_operator_config.write_text(json.dumps(asdict(config),default=str))
    assert main(['backup','--config',str(source_operator_config),'--output',str(archive),'--quiescent','--binary-dir',str(binary)])==0
    receipt=json.loads(capsys.readouterr().out)
    assert receipt['objects']==1 and receipt['authorities']>=5 and receipt['working_files']==1
    admin_dsn=os.environ[settings.migration_dsn_env or settings.dsn_env]
    name='harness_restore_'+uuid4().hex
    admin=psycopg2.connect(admin_dsn);admin.autocommit=True
    with admin.cursor() as cursor:cursor.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    target_settings=replace(settings,dsn_env='HARNESS_TEST_RESTORE_DSN',migration_dsn_env='HARNESS_TEST_RESTORE_MIGRATION_DSN')
    monkeypatch.setenv('HARNESS_TEST_RESTORE_DSN',make_dsn(**{**parse_dsn(os.environ[settings.dsn_env]),'dbname':name}))
    monkeypatch.setenv('HARNESS_TEST_RESTORE_MIGRATION_DSN',make_dsn(**{**parse_dsn(admin_dsn),'dbname':name}))
    # Physical state roots also remain distinct: admission never silently
    # rebinds a live runtime to a different PostgreSQL connection reference.
    target_root=tmp_path/'restored'
    target_config_path=target_root/'harness.toml';target_root.mkdir()
    target_config_path.write_text(path.read_text())
    target=replace(config,state=target_root/'product',persistence=target_settings,
                   workspaces=(replace(config.workspaces[0],config_path=target_config_path),),
                   object_storage=ObjectStorageConfig(root=str(tmp_path/'restored-objects')))
    try:
        target_operator_config=tmp_path/'target-server.json'
        target_operator_config.write_text(json.dumps(asdict(target),default=str))
        assert main(['restore-state','--config',str(target_operator_config),'--backup',str(archive),'--binary-dir',str(binary)])==0
        restored=json.loads(capsys.readouterr().out)
        assert restored['objects']==1 and restored['requires_explicit_readmission']
        restored_working=target.state/'private/conversations'
        assert filesystem_identity(restored_working)==working_identity
        assert (restored_working/input_path.relative_to(working)).read_bytes()==b'id,label\n1,Client\n'
        with pytest.raises(ValueError,match='absent'):restore_product(target,archive,binary_dir=binary)
        reopened=ProductStore(target.state,persistence=target_settings.scoped(target.tenant_id))
        try:
            assert reopened.session(session['id'],'alice')['title']=='Conservée'
            assert reopened.native_login_dispatch('auth-one','alice')['status']=='interrupted'
            assert reopened.task(queued['id'],'alice')['status']=='interrupted'
            assert reopened.claim_dispatch('new-worker','host-a') is None
            reopened.event(session['id'],'assistant.delta',{'text':'Droits applicatifs restaurés.'})
            with reopened.read_db() as db:
                assert db.execute("SELECT 1 FROM native_account_quarantine WHERE scope='archive-account' AND cleared_at IS NULL").fetchone()
                assert db.execute('SELECT count(*) FROM provider_logins').fetchone()[0]==0
            value=ArtifactRepository(reopened,FileObjects(tmp_path/'restored-objects')).read(published['id'],'alice')
            assert b'proof bytes' in value
        finally:reopened.close()
        migrate_product(target)
    finally:
        with admin.cursor() as cursor:cursor.execute(sql.SQL('DROP DATABASE {} WITH(FORCE)').format(sql.Identifier(name)))
        admin.close()


def test_managed_workspace_archive_retains_iam_knowledge_documents_and_relocated_config(tmp_path,settings,monkeypatch):
    import json
    import psycopg2
    from psycopg2 import sql
    from psycopg2.extensions import make_dsn,parse_dsn
    from harness.product.config import ProductConfig,Workspace
    from harness.product.admin_service import AdminService
    from harness.product.auth import Principal
    from harness.product.artifacts import ArtifactRepository,FileObjects,ObjectStorageConfig,filesystem_identity
    from harness.product.documents import DocumentRepository,DocumentProcessor,parse_document
    from harness.product.background_jobs import ProductJobs
    from harness.product.task_leases import execution_lease
    from harness.persistence.migrations import migrate_product,migrate_workspace
    from harness.persistence.backup import backup_product,restore_product
    from harness.config import Config
    from harness.data import DataService
    from harness.knowledge import KnowledgeContext
    actor='a'*64
    path=tmp_path/'harness.toml'
    path.write_text('[harness]\nstate="template-state"\ncompatibility=true\ngrants=["read","legacy"]\n'
                    '[sources.business]\ndriver="sqlite"\nlocation="unused-source.sqlite3"\n')
    workspace=Workspace('main',config_path=path,managed=True,owner_users=(actor,),sources=('business',))
    config=ProductConfig(tmp_path/'product',issuer='https://identity.example.invalid',persistence=settings,auth_state_key_env='HARNESS_MANAGED_TEST_KEY',
                         workspaces=(workspace,),object_storage=ObjectStorageConfig(root=str(tmp_path/'objects')))
    migrate_product(config)
    store=ProductStore(config.state,persistence=settings.scoped(config.tenant_id))
    store.ensure_workspace('main',config.tenant_id,actor,sources=('business',))
    auth=SimpleNamespace(is_operator=lambda _:False,can_access=lambda *_:False)
    admin_service=AdminService(store,config,auth);store.admin=admin_service
    user=Principal(actor,actor,config.issuer,'Administrator',(),int(time.time()),int(time.time())+3600)
    revision=admin_service.state(user)['revision']
    admin_service.mutate(user,'workspace','managed',{'label':'Managed','template_workspace_id':'main','sources':['business'],
        'connections':[],'owner_user_id':actor,'expected_revision':revision,'idempotency_key':'new-workspace'})
    dynamic=admin_service.workspace('managed')
    core=replace(Config.load(dynamic.config_path),persistence=settings.scoped(config.tenant_id+'/managed'))
    migrate_workspace(core)
    session=store.create_session(actor,dynamic,'codex','personal','Keep managed state')
    backend=FileObjects(tmp_path/'objects');artifacts=ArtifactRepository(store,backend)
    store.admit_storage_location('objects',filesystem_identity(backend.root))
    store.admit_storage_location('conversation-files:main',filesystem_identity(config.state/'private'/'conversations'))
    jobs=ProductJobs(store,config)
    documents=DocumentRepository(config,store,artifacts,create_job=jobs.create,
        authorize_action=lambda user,ws,permission,**_:admin_service.require(user.user_id,ws,permission))
    object.__setattr__(config,'workspace',admin_service.workspace)
    uploaded=documents.upload(session['id'],actor,'input.md',b'# Archived input\nOriginal bytes', 'upload')
    claimed=store.claim_dispatch('backup-worker','host-a')
    assert claimed is not None
    with execution_lease(store,claimed['task']['id'],'backup-worker',claimed['generation']):
        result=DocumentProcessor(documents,parser=parse_document).handle(claimed['context']['payload'])
        assert result['status']=='ready'
        jobs.finish(claimed['task']['id'],'completed')
    store.finish_dispatch(claimed['task']['id'],'backup-worker',claimed['generation'])
    published=artifacts.publish(session['id'],actor,'output.csv',b'id,value\n1,retained\n','output')
    (dynamic.documents_root/'shared.md').write_text('Common managed document')
    data=DataService(core.state/'data');data.knowledge.resource_resolver=None
    context=KnowledgeContext(tenant_id=config.tenant_id,workspace_id='managed',actor_id=actor,sources={'business'},
        permissions={'knowledge.propose','knowledge.accept','knowledge.consult','knowledge.exploit.personal'},
        session_id=session['id'],task_id='archived-knowledge',caller='model')
    note=data.knowledge.propose(kind='annotation',content='Preserved personal knowledge',category='tip',
        scope={'resource':'data://business/main/table'},provenance='archive test',idempotency_key='propose',context=context)
    note=data.knowledge.decide(note['id'],decision='accept',expected_revision=note['state_revision'],version_id=note['version_id'],
        idempotency_key='accept',context=replace(context,caller='human'))
    store.close()
    binary=Path('/usr/lib/postgresql/16/bin');archive=tmp_path/'backup-managed'
    saved=backup_product(config,archive,quiescent=True,binary_dir=binary)
    assert saved['managed_workspaces']==1 and saved['objects']==2
    manifest=json.loads((archive/'manifest.json').read_text())
    assert manifest['version']==4 and any(item['namespace'].endswith('/managed') for item in manifest['authorities'])
    original_admin=os.environ[settings.migration_dsn_env or settings.dsn_env]
    database='managed_restore_'+uuid4().hex
    operator=psycopg2.connect(original_admin);operator.autocommit=True
    with operator.cursor() as cursor:cursor.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(database)))
    target_settings=replace(settings,dsn_env='HARNESS_MANAGED_RESTORE_APP',migration_dsn_env='HARNESS_MANAGED_RESTORE_OPERATOR')
    monkeypatch.setenv('HARNESS_MANAGED_RESTORE_APP',make_dsn(**{**parse_dsn(os.environ[settings.dsn_env]),'dbname':database}))
    monkeypatch.setenv('HARNESS_MANAGED_RESTORE_OPERATOR',make_dsn(**{**parse_dsn(original_admin),'dbname':database}))
    target=replace(config,state=tmp_path/'restored-product',persistence=target_settings,
                   object_storage=ObjectStorageConfig(root=str(tmp_path/'restored-objects')))
    try:
        restored=restore_product(target,archive,binary_dir=binary)
        assert restored['managed_workspaces']==1 and restored['objects']==2
        reopened=ProductStore(target.state,persistence=target_settings.scoped(target.tenant_id))
        try:
            restored_admin=AdminService(reopened,target,auth);reopened.admin=restored_admin
            recovered=restored_admin.workspace('managed')
            assert Config.load(recovered.config_path).state!=core.state
            assert (recovered.documents_root/'shared.md').read_text()=='Common managed document'
            object.__setattr__(target,'workspace',restored_admin.workspace)
            recovered_artifacts=ArtifactRepository(reopened,FileObjects(tmp_path/'restored-objects'))
            recovered_documents=DocumentRepository(target,reopened,recovered_artifacts,
                authorize_action=lambda user,ws,permission,**_:restored_admin.require(user.user_id,ws,permission))
            assert recovered_documents.content(uploaded['id'],actor)[1]==b'# Archived input\nOriginal bytes'
            assert recovered_documents.extraction(uploaded['id'],actor)['segments'][1]['text']=='Original bytes'
            assert recovered_artifacts.read(published['id'],actor)[1]==b'id,value\n1,retained\n'
            recovered_core=Config.load(recovered.config_path)
            from harness.persistence import register_tree
            register_tree(recovered_core.state,target_settings.scoped(target.tenant_id+'/managed'))
            recovered_data=DataService(recovered_core.state/'data');recovered_data.knowledge.resource_resolver=None
            assert recovered_data.knowledge.get(note['id'],context=replace(context,caller='human'))['content']=='Preserved personal knowledge'
        finally:reopened.close()
    finally:
        with operator.cursor() as cursor:cursor.execute(sql.SQL('DROP DATABASE {} WITH(FORCE)').format(sql.Identifier(database)))
        operator.close()


def test_product_catalog_and_runtime_import_preserve_history_and_revoke_inflight_authority(tmp_path,settings):
    from harness.config import Config
    from harness.app import create_app
    from harness.persistence.migrations import migrate_workspace,plan_sqlite_import
    old_root=tmp_path/'historical';old_root.mkdir()
    source=tmp_path/'source.sqlite'
    with sqlite3.connect(source) as db:
        db.executescript('CREATE TABLE orders(id INTEGER,supplier_id INTEGER,org TEXT); CREATE TABLE suppliers(id INTEGER,org TEXT,deleted INTEGER);')
    source_config=Config(tmp_path,old_root/'business',compatibility=True,grants=('read','legacy'),
                        sources={'client':{'driver':'sqlite','location':str(source)}})
    runtime=create_app(source_config)
    runtime.data_service.refresh('client')
    annotation=runtime.data_service.annotate('data://client/main/suppliers','Réserve exacte','warning','historical author',True)
    definition={'schema_version':1,'name':'organisation-safe','source':'data://client/main/orders',
        'target':'data://client/main/suppliers','keys':[{'source':'supplier_id','target':'id'},{'source':'org','target':'org'}],
        'conditions':{'op':'eq','left':{'side':'target','column':'deleted'},'right':{'type':'integer','value':0}},
        'cardinality':'N:1','provenance':{'ref':'original decision','method':'declared'}}
    relation=runtime.data_service.relationships.save(definition)
    observed=runtime.call('legacy.describe_schema',{'schema':'main','db':'client'})
    assert observed.ok,observed.to_dict()
    with sqlite3.connect(source_config.state/'runtime.db') as db:
        old_evidence=db.execute('SELECT id,sha256,data FROM evidence ORDER BY id').fetchall()
    runtime.store.close()
    old_product=ProductStore(old_root/'product')
    conversation=old_product.create_session('historical-alice',workspace(),'codex','personal','Titre historique')
    task,_=old_product.create_task(conversation,'Question conservée','legacy-one',per_user=3,total=3)
    decision=old_product.request_decision(conversation,task['id'],'approval-one',{'operation':'historical action'},300)
    binding=old_product.binding(conversation['binding_id'])
    old_product.close()
    target_product=product(tmp_path/'new-product',settings.scoped('product'))
    try:
        target=target_for(target_product.path)
        dry=plan_sqlite_import(old_root/'product/product.sqlite3',target)
        assert dry['unmapped_actors']==['historical-alice']
        with pytest.raises(ValueError,match='actor mapping'):
            import_sqlite(old_root/'product/product.sqlite3',target)
        imported=import_sqlite(old_root/'product/product.sqlite3',target,actor_mapping={'historical-alice':'alice'})
        assert imported['requires_explicit_readmission']
        session=target_product.session(conversation['id'],'alice')
        assert session['title']=='Titre historique' and session['access']['requires_own_binding']
        assert target_product.binding(conversation['binding_id'])==binding
        assert target_product.task(task['id'],'alice')['status']=='interrupted'
        assert target_product.decision(decision['id'])['status']=='superseded'
    finally:target_product.close()
    target_config=replace(source_config,state=tmp_path/'new-business',persistence=settings.scoped('business'))
    migrate_workspace(target_config)
    for logical in ('data/catalog.sqlite3','runtime.db'):
        import_sqlite(source_config.state/logical,target_for(target_config.state/logical))
    reopened=create_app(target_config)
    try:
        restored=reopened.data_service.relationships.get(relation['id'])
        assert restored['revision']==relation['revision'] and restored['definition']==relation['definition']
        with reopened.data_service._connect() as db:
            assert db.execute('SELECT text FROM annotations WHERE id=?',(annotation['id'],)).fetchone()[0]=='Réserve exacte'
        with closing(connect(target_config.state/'runtime.db')) as db:
            assert db.execute('SELECT id,sha256,data FROM evidence ORDER BY id').fetchall()==old_evidence
        assert reopened.call('legacy.describe_schema',{'schema':'main','db':'client'}).ok
    finally:reopened.store.close()


@pytest.mark.parametrize('case',[
    'test_registered_relation_measured_then_executed_with_same_read_snapshot',
    'test_measurement_then_concurrent_write_cannot_change_the_analysis_snapshot',
    'test_schema_drift_is_checked_against_live_columns',
    'test_validation_failure_is_not_saved_as_a_success',
    'test_aggregation_rejects_fanout_but_detail_exposes_it',
    'test_target_repetition_propagates_through_one_to_one_hop',
    'test_read_snapshot_does_not_accept_writes',
    'test_distinct_catalog_aliases_can_share_verified_database_domain',
    'test_removed_observation_remains_explicitly_inactive_in_paths_and_cannot_execute',
    'test_connector_can_observe_a_then_b_then_a_without_mutating_revision_history',
])
def test_existing_complex_relationship_contract_against_postgres(tmp_path,settings,monkeypatch,case):
    import inspect
    from datetime import datetime,timezone,timedelta
    from itertools import count
    import test_relations_integration as contract
    import harness.connectors.sql as sql_connector
    from harness.persistence import register_tree
    timestamp=datetime.now(timezone.utc);sequence=count()
    monkeypatch.setattr(sql_connector,'utc_now',lambda:(timestamp+timedelta(milliseconds=next(sequence))).isoformat())
    register_tree(tmp_path,settings)
    with migration_context():system=contract.system.__wrapped__(tmp_path)
    function=getattr(contract,case)
    arguments={'system':system,'monkeypatch':monkeypatch,'tmp_path':tmp_path}
    function(**{name:arguments[name] for name in inspect.signature(function).parameters})
    assert not system[0].path.exists()


@pytest.mark.parametrize('category',('warning','rule','deprecation','alias','tip','correction'))
def test_fixed_annotation_categories_round_trip_through_both_pg_implementations(tmp_path,settings,monkeypatch,category):
    import test_annotation_taxonomy as contract
    from harness.compat.catalog_bridge import SharedCatalog
    from harness.knowledge import annotation_store
    from harness.persistence import register_tree
    register_tree(tmp_path,settings)
    with migration_context():
        service=contract.catalog.__wrapped__(tmp_path)
        SharedCatalog(service).install()
        temporary=annotation_store.AnnotationStore(str(service.path));temporary._connect().close()
    contract.test_categories_round_trip_without_translation_or_invented_tags(service,category)
    assert not service.path.exists()


@pytest.mark.parametrize(('name','arguments'),[
    ('etl_lineage',{'table':'mart.suppliers'}),('etl_impact',{'table':'raw.suppliers'}),
    ('etl_search',{'query':'normalize'}),('etl_inspect_flow',{'process_group':'procurement'}),
    ('etl_flow_status',{}),('etl_get_sql',{'table':'mart.suppliers'}),
    ('etl_inspect_processor',{'processor_id':'etl://workflow/operations/normalize'}),
    ('etl_search_sql',{'pattern':'SELECT'}),('etl_trace_data',{'table':'mart.suppliers'}),
    ('etl_snapshot_info',{}),
])
def test_original_graph_tools_read_real_pg_graph_and_sql(tmp_path,settings,name,arguments):
    import test_canonical_compat as contract
    from harness.persistence import register_tree
    register_tree(tmp_path,settings)
    with migration_context():adapter=contract.adapter.__wrapped__(tmp_path)
    report=contract.call(adapter,name,**arguments)
    assert report['provenance_scope'] and report['limitations']
    assert not adapter.service.path.exists()


def test_annotation_approval_update_delete_sync_in_one_pg_authority(tmp_path,settings,monkeypatch):
    import test_shared_catalog as contract
    from harness.knowledge import annotation_store
    from harness.persistence import register_tree
    register_tree(tmp_path,settings)
    with ExitStack() as stack:
        with migration_context():
            fixture=stack.enter_context(contextmanager(contract.catalog.__wrapped__)(tmp_path))
            temporary=annotation_store.AnnotationStore(str(fixture[0].path));temporary._connect().close()
        contract.test_annotations_flow_both_ways_with_explicit_approval_and_deletion(fixture)


def test_postgres_fts_keeps_accents_prefixes_and_expansions_without_query_syntax_injection(tmp_path,settings):
    from harness.config import Config
    from harness.app import create_app
    source=tmp_path/'source.sqlite'
    with sqlite3.connect(source) as db:db.execute('CREATE TABLE supplier_amount(id INTEGER,amount NUMERIC)')
    config=Config(tmp_path,tmp_path/'state',compatibility=True,persistence=settings,grants=('read','legacy'),
        sources={'business':{'driver':'sqlite','location':str(source)}})
    migrate_workspace(config);runtime=create_app(config)
    try:
        runtime.data_service.refresh('business')
        runtime.data_service.annotate('data://business/main/supplier_amount','Échéance à contrôler','warning','review',True)
        for query in ('echeance','echean','montant','supplier'):
            result=runtime.data_service.search(query)
            assert any(row['name']=='supplier_amount' for row in result['matches']),result
            assert result['retrieval']['engine']=='postgres_fts_rank'
        for query in ('" ) OR * (','supplier" OR "DROP TABLE resources'):
            result=runtime.data_service.search(query)
            assert isinstance(result['matches'],list)
        result=runtime.call('legacy.doc_search',{'query':'echean'})
        assert result.ok and 'Échéance' in str(result.data),result.to_dict()
    finally:runtime.store.close()


@pytest.mark.parametrize('case',[
    'test_duplicate_submit_and_wrong_host_cannot_start_a_second_native_login',
    'test_login_and_model_use_the_same_account_exclusion',
    'test_expired_login_fences_upserts_and_quarantines_account_until_operator_cleanup',
    'test_cancel_does_not_release_sdk_owner_before_confirmed_stop',
    'test_unconfirmed_sdk_stop_quarantines_even_before_lease_expiry',
    'test_native_flow_and_dispatch_commit_atomically_and_double_click_reuses_public_flow',
])
def test_native_auth_coordination_uses_actual_postgres_transactions(tmp_path,settings,monkeypatch,case):
    import importlib.util
    path=Path(__file__).parent/'product/test_native_login_dispatch.py'
    spec=importlib.util.spec_from_file_location('native_dispatch_contract',path)
    contract=importlib.util.module_from_spec(spec);spec.loader.exec_module(contract)
    def factory(path,**kwargs):
        with migration_context():initial=ProductStore(path,persistence=settings,**kwargs);initial.close()
        return ProductStore(path,persistence=settings,**kwargs)
    monkeypatch.setattr(contract,'ProductStore',factory)
    getattr(contract,case)(tmp_path)


@pytest.mark.parametrize('case',[
    'test_initialization_is_first_writer_wins_and_empty_is_an_authoritative_configuration',
    'test_concurrent_operator_compare_and_swap_has_one_winner_and_an_audit_record',
])
def test_provider_registry_administration_uses_pg_compare_and_swap(tmp_path,settings,monkeypatch,case):
    import importlib.util
    path=Path(__file__).parent/'product/test_provider_registry.py'
    spec=importlib.util.spec_from_file_location('provider_registry_contract',path)
    contract=importlib.util.module_from_spec(spec);spec.loader.exec_module(contract)
    def factory(path,**kwargs):
        with migration_context():initial=ProductStore(path,persistence=settings,**kwargs);initial.close()
        return ProductStore(path,persistence=settings,**kwargs)
    monkeypatch.setattr(contract,'ProductStore',factory)
    getattr(contract,case)(tmp_path)


def test_operator_cli_migration_provider_cas_scope_adoption_and_import_preview_are_offline(tmp_path,settings,monkeypatch,capsys):
    import json
    from dataclasses import asdict
    from harness.product_cli import main
    from harness.data.sources import Source
    from harness.product.api_transport import APITransport
    from harness.core import Store
    def no_source(*args,**kwargs):raise AssertionError('Operator procedure attempted source/model access')
    monkeypatch.setattr(Source,'_open_connection',no_source)
    monkeypatch.setattr(APITransport,'post',no_source,raising=False)
    import httpx
    monkeypatch.setattr(httpx.Client,'send',no_source)
    monkeypatch.setattr(httpx.AsyncClient,'send',no_source)
    workspace=tmp_path/'harness.toml'
    workspace.write_text('[harness]\nstate="business-state"\ncompatibility=true\ngrants=["read","legacy"]\n'
        '[harness.authorization]\nmode="required"\n[sources.business]\ndriver="sqlite"\nlocation="never-opened.sqlite"\n')
    providers=tmp_path/'providers.json'
    providers.write_text(json.dumps({'schema_version':1,'api_connections':[{'id':'team','driver':'openai_responses',
        'endpoint':'https://api.example.test/v1/responses','api_key_env':'HARNESS_UNSET_REFERENCE',
        'workspace_ids':['main'],'models':['fixture-model']}],
        'api_allowed_endpoints':['https://api.example.test/v1/responses']}))
    config=tmp_path/'server.json'
    config.write_text(json.dumps({'state':str(tmp_path/'product'),'issuer':'https://identity.example.test',
        'tenant_id':'enterprise','persistence':asdict(settings),'auth_state_key_env':'HARNESS_UNSET_AUTH_KEY',
        'provider_config':str(providers),'workspaces':[{'id':'main','config_path':str(workspace),
            'capabilities':['read','legacy'],'sources':['business'],'source_namespaces':{'business':'client-namespace'}}]}))
    assert main(['migrate-state','--config',str(config)])==0
    assert json.loads(capsys.readouterr().out)['sources_contacted'] is False
    assert main(['apply-provider-connections','--config',str(config),'--expected-revision','0','--operator-id','operator'])==0
    assert json.loads(capsys.readouterr().out)['revision']==1
    assert main(['apply-provider-connections','--config',str(config),'--expected-revision','0','--operator-id','operator'])==1
    capsys.readouterr()
    assert main(['adopt-workspace-state','--config',str(config),'--workspace-id','main','--operator-id','operator',
                 '--review-reference','reviewed namespace','--confirm-reviewed-state'])==0
    # A pristine migrate-state already admits this exact scope. Repeating its
    # reviewed admission is an idempotent acknowledgement, not a new adoption.
    adopted=json.loads(capsys.readouterr().out)
    assert adopted['status']=='already_admitted' and adopted['replayed'] is True
    assert len(adopted['scope_hash'])==64
    source=tmp_path/'old-runtime.db';old=Store(source);old.create_run('Historical');old.close()
    assert main(['import-state','--config',str(config),'--source',str(source),'--workspace-id','main',
                 '--logical-database','runtime.db','--quiescent','--dry-run'])==0
    preview=json.loads(capsys.readouterr().out)
    assert preview['status']=='planned' and preview['writes_performed'] is False


def test_product_migration_never_seeds_an_inherited_historical_context(tmp_path,settings,monkeypatch):
    from harness.config import Config
    monkeypatch.setenv('HARNESS_CONTEXT_PACK','hlk')
    config=Config(tmp_path,tmp_path/'state',compatibility=True,persistence=settings)
    migrate_workspace(config)
    with closing(connect(config.state/'data/catalog.sqlite3')) as db:
        for table in ('resources','annotations','relations','join_catalog','freshness_sla','completeness_threshold'):
            assert db.execute('SELECT count(*) FROM '+table).fetchone()[0]==0
    with closing(connect(config.state/'legacy/costs.sqlite3')) as db:
        assert db.execute('SELECT count(*) FROM model_pricing').fetchone()[0]==0
    assert os.environ['HARNESS_CONTEXT_PACK']=='hlk'


def test_operator_cli_import_verifies_copied_private_object_bytes(tmp_path,settings,capsys):
    import json
    from dataclasses import asdict
    from harness.product_cli import main
    from harness.product.config import ProductConfig,Workspace
    from harness.product.artifacts import FileObjects,ArtifactRepository,ObjectStorageConfig
    from harness.persistence.migrations import migrate_product
    old=ProductStore(tmp_path/'old')
    source_objects=FileObjects(tmp_path/'old-objects')
    try:
        session=old.create_session('alice',workspace(),'codex','personal','Document conservé')
        item=ArtifactRepository(old,source_objects).publish(session['id'],'alice','document.csv',b'client,data','source-publication')
    finally:old.close()
    objects=tmp_path/'new-objects'
    config=ProductConfig(tmp_path/'product',persistence=settings,auth_state_key_env='HARNESS_NO_TOKEN_IN_CONFIG',
        workspaces=(Workspace('main'),),object_storage=ObjectStorageConfig(root=str(objects)))
    migrate_product(config)
    path=tmp_path/'server.json';path.write_text(json.dumps(asdict(config),default=str))
    mapping=tmp_path/'identities.json';mapping.write_text(json.dumps({'alice':'alice'}))
    arguments=['import-state','--config',str(path),'--source',str(tmp_path/'old/product.sqlite3'),
               '--logical-database','product.sqlite3','--quiescent','--identity-map',str(mapping)]
    assert main([*arguments,'--dry-run'])==0
    assert json.loads(capsys.readouterr().out)['private_objects_requiring_verification']==1
    assert not objects.exists()
    FileObjects(objects).put(item['object_key'],b'client,data')
    assert main(arguments)==0
    assert json.loads(capsys.readouterr().out)['status']=='imported'
    store=ProductStore(config.state,persistence=settings.scoped(config.tenant_id))
    try:assert ArtifactRepository(store,FileObjects(objects)).read(item['id'],'alice')[1]==b'client,data'
    finally:store.close()


def test_projection_receipts_bind_actor_task_run_and_current_session_rights(tmp_path, settings):
    from harness.persistence.security import state_scope
    from harness.product.projection_delivery import delivery_scope
    from harness.product.store import fingerprint
    from contextlib import closing
    first = product(tmp_path, settings)
    try:
        session = first.create_session('alice', workspace(), 'codex','personal','Projection')
        task,_ = first.create_task(session,'Question','once',per_user=5,total=5)
        binding = first.binding(task['binding_id']) | {'task_id':task['id']}
        scope = fingerprint({'tenant':'tenant','workspace':'main'})
        first.bind_runtime_run(scope,'a'*32,binding)
        event = {'run_id':'a'*32,'sequence':1}
        with state_scope(actor_id='alice',workspace_id='main'), delivery_scope('projection-fixture',binding,event):
            sequence = first.event(session['id'],'tool.completed',{'label':'Measured'},task['id'])
        with state_scope(actor_id='alice',workspace_id='main'), closing(connect(first.path)) as db:
            db.execute('BEGIN')
            rows = db.execute('SELECT actor_id,task_id,runtime_run_id,event_sequence FROM product_projection_receipts').fetchall()
            assert [tuple(row) for row in rows] == [('alice',task['id'],'a'*32,sequence)]
            # A TEMP privilege must not permit a technical-registry forgery.
            db.core.exec_driver_sql('CREATE TEMP TABLE product_runtime_runs(run_id text,session_id text,task_id text,actor_user_id text)')
            db.core.exec_driver_sql('CREATE TEMP TABLE tasks(id text,session_id text,user_id text)')
            db.core.exec_driver_sql('INSERT INTO pg_temp.product_runtime_runs VALUES(%s,%s,%s,%s)',
                ('forged-run',session['id'],task['id'],'alice'))
            db.core.exec_driver_sql('INSERT INTO pg_temp.tasks VALUES(%s,%s,%s)',
                (task['id'],session['id'],'alice'))
            assert db.core.exec_driver_sql('SELECT harness_projection_binding_0006(%s,%s,%s,%s)',
                ('forged-run',session['id'],task['id'],'alice')).scalar() is False
            assert db.core.exec_driver_sql('SELECT harness_projection_binding_0006(%s,%s,%s,%s)',
                ('a'*32,session['id'],task['id'],'alice')).scalar() is True
            policies=db.core.exec_driver_sql('''SELECT proconfig FROM pg_proc p JOIN pg_namespace n
                ON n.oid=p.pronamespace WHERE n.nspname=current_schema() AND p.prosecdef''').fetchall()
            assert policies and all(any('pg_catalog, pg_temp' in setting for setting in row[0]
                if setting.startswith('search_path=')) for row in policies)
        for actor in ('bob',None):
            with state_scope(actor_id=actor,workspace_id='main'), closing(connect(first.path)) as db:
                db.execute('BEGIN')
                assert not db.execute('SELECT * FROM product_projection_receipts').fetchall()
        with state_scope(actor_id='alice',workspace_id='main'), closing(connect(first.path)) as db:
            with pytest.raises(sqlite3.DatabaseError) as denied:
                db.execute('''INSERT INTO product_projection_receipts VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                    ('forged',session['id'],task['id'],'alice','forged','unowned-run',2,0,'0'*64,sequence,time.time()))
            assert denied.value.sqlstate == '42501'
    finally:
        first.close()
