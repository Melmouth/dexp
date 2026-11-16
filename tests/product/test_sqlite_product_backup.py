"""Complete SQLite recovery uses real product authorities and private objects."""
from dataclasses import replace
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from harness.config import Config
from harness.data import DataService
from harness.knowledge import KnowledgeContext
from harness.persistence import PersistenceSettings
from harness.persistence.backup import backup_sqlite_product,restore_sqlite_product,RESTORE_MARKER
from harness.persistence.migrations import migrate_product,migrate_workspace
from harness.product.admin_service import AdminService
from harness.product.artifacts import ArtifactRepository,FileObjects,ObjectStorageConfig,filesystem_identity
from harness.product.auth import Principal
from harness.product.background_jobs import ProductJobs
from harness.product.config import ProductConfig,Workspace
from harness.product.documents import DocumentRepository,DocumentProcessor,parse_document
from harness.product.store import ProductStore,ProductError
from harness.product.task_leases import execution_lease
from harness.product_release import restore_state,ProductReleaseError


@pytest.fixture(params=[True,False],ids=['explicit-settings','default-settings'])
def full_archive(tmp_path,request):
    actor='a'*64
    path=tmp_path/'harness.toml'
    path.write_text('[harness]\nstate="template-state"\ncompatibility=true\ngrants=["read","legacy"]\n'
                    '[harness.persistence]\nmode="sqlite"\nnamespace="standalone-only"\n'
                    '[sources.business]\ndriver="sqlite"\nlocation="never-contacted.sqlite3"\n')
    state=tmp_path/'product'
    workspace=Workspace('main',config_path=path,managed=True,owner_users=(actor,),sources=('business',),
                        exposed_root=state/'public',documents_root=state/'common')
    config=ProductConfig(state,issuer='https://identity.example.invalid',persistence=PersistenceSettings() if request.param else None,
                         workspaces=(workspace,),object_storage=ObjectStorageConfig(root=str(tmp_path/'objects')))
    migrate_product(config)
    store=ProductStore(config.state,persistence=config.persistence.scoped(config.tenant_id) if config.persistence else None)
    store.ensure_workspace('main',config.tenant_id,actor,sources=('business',))
    auth=SimpleNamespace(is_operator=lambda _:False,can_access=lambda *_:False)
    admin=AdminService(store,config,auth);store.admin=admin
    user=Principal(actor,actor,config.issuer,'Administrator',(),int(time.time()),int(time.time())+3600)
    admin.mutate(user,'workspace','managed',{'label':'Managed','template_workspace_id':'main','sources':['business'],
        'connections':[],'owner_user_id':actor,'expected_revision':admin.state(user)['revision'],'idempotency_key':'create'})
    dynamic=admin.workspace('managed')
    core=replace(Config.load(dynamic.config_path),persistence=config.persistence.scoped(config.tenant_id+'/managed') if config.persistence else None)
    migrate_workspace(core)
    object.__setattr__(config,'workspace',admin.workspace)
    session=store.create_session(actor,dynamic,'codex','personal','Historical conversation')
    backend=FileObjects(tmp_path/'objects');artifacts=ArtifactRepository(store,backend)
    store.admit_storage_location('objects',filesystem_identity(backend.root))
    jobs=ProductJobs(store,config)
    documents=DocumentRepository(config,store,artifacts,create_job=jobs.create,
        authorize_action=lambda user,ws,permission,**_:admin.require(user.user_id,ws,permission))
    uploaded=documents.upload(session['id'],actor,'input.md',b'# Kept input\nOriginal bytes','upload')
    claimed=store.claim_dispatch('backup-worker','host-a')
    with execution_lease(store,claimed['task']['id'],'backup-worker',claimed['generation']):
        assert DocumentProcessor(documents,parser=parse_document).handle(claimed['context']['payload'])['status']=='ready'
        jobs.finish(claimed['task']['id'],'completed')
    store.finish_dispatch(claimed['task']['id'],'backup-worker',claimed['generation'])
    published=artifacts.publish(session['id'],actor,'output.csv',b'id,value\n1,retained\n','output')
    (dynamic.documents_root/'shared.md').write_text('Shared retained document')
    workspace.exposed_root.mkdir();(workspace.exposed_root/'business.md').write_text('Client common file')
    data=DataService(core.state/'data');data.knowledge.resource_resolver=None
    context=KnowledgeContext(tenant_id=config.tenant_id,workspace_id='managed',actor_id=actor,sources={'business'},
        permissions={'knowledge.propose','knowledge.accept','knowledge.consult','knowledge.exploit.personal'},
        session_id=session['id'],task_id='knowledge-job',caller='model')
    note=data.knowledge.propose(kind='annotation',content='Preserved knowledge',category='tip',
        scope={'resource':'data://business/main/table'},provenance='operator test',idempotency_key='proposal',context=context)
    data.knowledge.decide(note['id'],decision='accept',expected_revision=note['state_revision'],version_id=note['version_id'],
        idempotency_key='accept',context=replace(context,caller='human'))
    pending=jobs.create(session_id=session['id'],actor_user_id=actor,job_kind='document.extract',
        payload={'document_id':uploaded['id'],'user_id':actor,'session_id':session['id']},idempotency_key='pending')
    store.close()
    archive=tmp_path/'archive'
    saved=backup_sqlite_product(config,archive,quiescent=True)
    assert saved['managed_workspaces']==1 and saved['objects']==2
    target_path=tmp_path/'target-harness.toml'
    target_path.write_text(path.read_text().replace('template-state','target-template-state'))
    target=replace(config,state=tmp_path/'restored-product',
        workspaces=(replace(workspace,config_path=target_path,exposed_root=tmp_path/'restored-product'/'public',
                            documents_root=tmp_path/'restored-product'/'common'),),
        object_storage=ObjectStorageConfig(root=str(tmp_path/'restored-objects')))
    return SimpleNamespace(config=config,target=target,archive=archive,actor=actor,auth=auth,uploaded=uploaded,
                           published=published,note=note,context=context,pending=pending,core=core)


def test_full_sqlite_archive_restores_documents_knowledge_dynamic_spaces_and_interrupts_jobs(full_archive):
    item=full_archive
    result=restore_sqlite_product(item.target,item.archive)
    assert result['managed_workspaces']==1 and result['objects']==2 and result['requires_explicit_readmission']
    assert not result['requires_explicit_migration']
    assert not (item.target.state/RESTORE_MARKER).exists()
    store=ProductStore(item.target.state,persistence=item.target.persistence.scoped(item.target.tenant_id) if item.target.persistence else None)
    try:
        admin=AdminService(store,item.target,item.auth);store.admin=admin
        recovered=admin.workspace('managed')
        object.__setattr__(item.target,'workspace',admin.workspace)
        assert Config.load(recovered.config_path).state!=item.core.state
        assert (recovered.documents_root/'shared.md').read_text()=='Shared retained document'
        assert (item.target.workspaces[0].exposed_root/'business.md').read_text()=='Client common file'
        artifacts=ArtifactRepository(store,FileObjects(item.target.object_storage.root))
        documents=DocumentRepository(item.target,store,artifacts,
            authorize_action=lambda user,ws,permission,**_:admin.require(user.user_id,ws,permission))
        assert documents.content(item.uploaded['id'],item.actor)[1]==b'# Kept input\nOriginal bytes'
        assert documents.extraction(item.uploaded['id'],item.actor)['segments'][1]['text']=='Original bytes'
        from harness.product.file_scope import conversation_directory
        private=conversation_directory(recovered.conversation_files_root,'managed',store.file_session_scope(item.uploaded['session_id'],item.actor))
        assert (private/item.uploaded['path']).stat().st_mode&0o222==0
        assert artifacts.read(item.published['id'],item.actor)[1]==b'id,value\n1,retained\n'
        core=Config.load(recovered.config_path)
        from harness.persistence import register_tree
        register_tree(core.state,item.target.persistence.scoped(item.target.tenant_id+'/managed') if item.target.persistence else PersistenceSettings())
        data=DataService(core.state/'data');data.knowledge.resource_resolver=None
        assert data.knowledge.get(item.note['id'],context=replace(item.context,caller='human'))['content']=='Preserved knowledge'
        with store.read_db() as db:
            assert db.execute('SELECT status,error_code FROM tasks WHERE id=?',(item.pending['task_id'],)).fetchone()[:]==('interrupted','restore_requires_reconciliation')
            assert db.execute('SELECT status FROM task_dispatch WHERE task_id=?',(item.pending['task_id'],)).fetchone()[0]=='interrupted'
    finally:store.close()
    with pytest.raises(ValueError,match='absent'):
        restore_sqlite_product(item.target,item.archive)


@pytest.mark.parametrize('part',['object','working','database','credential_flag'])
def test_full_archive_corruption_refused_before_target_authority_is_created(full_archive,part):
    item=full_archive;manifest=json.loads((item.archive/'manifest.json').read_text())
    if part=='credential_flag':
        manifest['native_credentials_included']=True
        (item.archive/'manifest.json').write_text(json.dumps(manifest))
    else:
        entry=manifest[{'object':'objects','working':'working_files','database':'databases'}[part]][0]
        relative='objects/'+entry['key'] if part=='object' else entry['archive']
        (item.archive/relative).write_bytes(b'corrupted')
    with pytest.raises(ValueError):restore_sqlite_product(item.target,item.archive)
    assert not item.target.state.exists()


def test_full_archive_never_claims_legacy_database_only_restore(full_archive,tmp_path):
    with pytest.raises(ProductReleaseError,match='restore-state --config'):
        restore_state(full_archive.archive,tmp_path/'inspection')


def test_failed_restore_blocks_start_and_can_retry_exact_archive(full_archive,monkeypatch):
    from harness.persistence import backup
    item=full_archive;copy=backup._copy_exclusive
    def fail(archived,target):
        if target.name=='product.sqlite3':raise OSError('injected authority publication failure')
        return copy(archived,target)
    monkeypatch.setattr(backup,'_copy_exclusive',fail)
    with pytest.raises(OSError,match='injected'):restore_sqlite_product(item.target,item.archive)
    assert (item.target.state/RESTORE_MARKER).is_file()
    assert not (item.target.state/'product.sqlite3').exists()
    with pytest.raises(ProductError) as error:ProductStore(item.target.state)
    assert error.value.code=='restore_incomplete'
    with pytest.raises(ValueError,match='unfinished'):
        backup_sqlite_product(item.target,item.archive.parent/'invalid-backup',quiescent=True)
    monkeypatch.setattr(backup,'_copy_exclusive',copy)
    assert restore_sqlite_product(item.target,item.archive)['status']=='restored'
    assert not (item.target.state/RESTORE_MARKER).exists()


def test_inactive_workspace_authority_and_documents_remain_in_complete_backup(full_archive):
    from harness.persistence.revisions import HEAD
    from harness.product.admin_service import resolve_persisted_workspace
    item=full_archive
    with sqlite3.connect(item.config.state/'product.sqlite3') as db:
        db.create_function('harness_writer_revision',0,lambda:HEAD)
        db.execute("UPDATE authz_workspaces SET status='inactive' WHERE id='managed'")
    archive=item.archive.parent/'inactive-archive'
    assert backup_sqlite_product(item.config,archive,quiescent=True)['managed_workspaces']==1
    assert restore_sqlite_product(item.target,archive)['managed_workspaces']==1
    with sqlite3.connect(item.target.state/'product.sqlite3') as db:
        db.row_factory=sqlite3.Row
        record=dict(db.execute("SELECT * FROM authz_workspaces WHERE id='managed'").fetchone())
    assert record['status']=='inactive'
    assert resolve_persisted_workspace(item.target,record) is None
    workspace=resolve_persisted_workspace(item.target,dict(record,status='active'))
    assert (workspace.documents_root/'shared.md').read_text()=='Shared retained document'
    assert (Config.load(workspace.config_path).state/'data/catalog.sqlite3').is_file()
