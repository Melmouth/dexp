"""Adversarial IAM scope, escalation, atomic revision and workspace isolation."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness.config import Config
from harness.product.admin_service import AdminService
from harness.product.auth import Principal, user_identifier
from harness.product.config import ProductConfig, Workspace
from harness.product.industrial_permissions import TEMPLATES
from harness.product.store import ProductError, ProductStore


A, B, O = 'a' * 64, 'b' * 64, 'f' * 64


def principal(identity, *, operator=False):
    return Principal(identity, identity, 'https://id.example.invalid', identity[:12],
                     ('operators',) if operator else (), 100, 9999999999)


@pytest.fixture
def iam(tmp_path):
    workspaces = []
    for name, owner in [('main', A), ('other', B)]:
        directory = tmp_path / name
        directory.mkdir()
        path = directory / 'harness.toml'
        path.write_text('[harness]\nstate="state"\ncompatibility=true\ngrants=["read","legacy"]\n'
                        '[sources.business]\ndriver="sqlite"\nlocation="source.sqlite3"\n'
                        '[sources.restricted]\ndriver="sqlite"\nlocation="restricted.sqlite3"\n')
        workspaces.append(Workspace(name, config_path=path, exposed_root=directory / 'public', managed=True,
                                    owner_users=(owner,), sources=('business', 'restricted'),
                                    conversation_files_root=directory / 'conversations'))
    config = ProductConfig(tmp_path / 'product', issuer='https://id.example.invalid', workspaces=tuple(workspaces))
    store = ProductStore(config.state)
    store.ensure_workspace('main', config.tenant_id, A, sources=('business', 'restricted'))
    store.ensure_workspace('other', config.tenant_id, B, sources=('business', 'restricted'))
    auth = SimpleNamespace(is_operator=lambda user: 'operators' in user.groups, can_access=lambda *_: False)
    service = AdminService(store, config, auth)
    service.observe(principal(O, operator=True))
    yield service, store, config, principal(A), principal(B), principal(O, operator=True)
    store.close()


def command(service, user, action, identity, **values):
    with service.store.read_db() as db:
        revision = db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]
    return service.mutate(user, action, identity, dict(values, expected_revision=revision, idempotency_key=uuid4().hex))


def assign(service, operator, target, workspace, profiles, *, sources=('business',), active=True):
    return command(service, operator, 'assignment', target, workspace_id=workspace,
                   profile_ids=profiles, sources=list(sources), connections=[], active=active)


def test_admin_is_scoped_and_unknown_identity_is_not_a_user(iam):
    service, _, _, alice, _, _ = iam
    state = service.state(alice)
    assert [workspace['id'] for workspace in state['workspaces']] == ['main']
    assert {user['id'] for user in state['users']} == {A}
    assert not state['workspaces'][0]['can_manage_policy']
    with pytest.raises(ProductError):
        service.require('unobserved', 'main', 'conversation.execute')
    with pytest.raises(ProductError) as error:
        assign(service, alice, B, 'other', ['viewer'])
    assert error.value.code == 'administration_scope_denied'


def test_direct_and_indirect_self_escalation_are_denied(iam):
    service, _, _, alice, _, operator = iam
    with pytest.raises(ProductError) as error:
        assign(service, alice, A, 'main', ['admin', 'steward'])
    assert error.value.code == 'self_escalation_denied'
    command(service, operator, 'profile', 'custom-admin', label='Custom', permissions=sorted(TEMPLATES['admin'][1]))
    assign(service, operator, A, 'main', ['custom-admin'])
    with pytest.raises(ProductError) as error:
        command(service, alice, 'profile', 'custom-admin', label='Escalation',
                permissions=sorted(TEMPLATES['admin'][1] | TEMPLATES['steward'][1]))
    assert error.value.code == 'self_escalation_denied'
    assert 'knowledge.certify' not in service.effective(A, 'main')['permissions']


def test_self_source_escalation_and_unknown_grants_are_denied(iam):
    service, _, _, alice, _, operator = iam
    assign(service, operator, A, 'main', ['admin'], sources=('business',))
    with pytest.raises(ProductError) as error:
        assign(service, alice, A, 'main', ['admin'], sources=('business', 'restricted'))
    assert error.value.code == 'self_escalation_denied'
    with pytest.raises(ProductError):
        assign(service, alice, B, 'main', ['viewer'], sources=('outside',))
    with pytest.raises(ProductError):
        assign(service, alice, B, 'main', ['invented-profile'])


def test_operator_cannot_remove_last_admin_even_via_custom_profile_update(iam):
    service, _, _, _, _, operator = iam
    with pytest.raises(ProductError) as error:
        assign(service, operator, A, 'main', ['viewer'])
    assert error.value.code == 'last_administrator'
    command(service, operator, 'profile', 'custom-admin', label='Custom', permissions=sorted(TEMPLATES['admin'][1]))
    assign(service, operator, A, 'main', ['custom-admin'])
    with pytest.raises(ProductError) as error:
        command(service, operator, 'profile', 'custom-admin', label='Removed', permissions=['conversation.read'])
    assert error.value.code == 'last_administrator'
    assert 'identity.manage' in service.effective(A, 'main')['permissions']


def test_disable_only_workspace_assignment_preserves_global_account_and_other_grant(iam):
    service, store, _, alice, _, operator = iam
    assign(service, operator, B, 'main', ['viewer'])
    command(service, alice, 'assignment', B, workspace_id='main', active=False)
    with store.read_db() as db:
        assert db.execute('SELECT status FROM authz_users WHERE id=?', (B,)).fetchone()[0] == 'active'
        main = db.execute('SELECT * FROM authz_assignments WHERE workspace_id=? AND user_id=?', ('main', B)).fetchone()
        assert main['status'] == 'revoked' and json.loads(main['profile_ids']) == ['viewer']
    with pytest.raises(ProductError):
        service.effective(B, 'main')
    assert 'product.admin' in service.effective(B, 'other')['permissions']


def test_shared_profile_mutation_requires_every_affected_workspace(iam):
    service, _, _, alice, _, operator = iam
    command(service, operator, 'profile', 'shared', label='Shared', permissions=['conversation.read'])
    assign(service, operator, B, 'main', ['shared'])
    # Add the shared profile alongside the existing other-space administrator.
    assign(service, operator, B, 'other', ['admin', 'shared'])
    with pytest.raises(ProductError) as error:
        command(service, alice, 'profile', 'shared', label='Changed', permissions=['conversation.read', 'document.read'])
    assert error.value.code == 'administration_scope_denied'


def test_cas_and_idempotency_use_current_permissions_and_single_atomic_revision(iam):
    service, _, _, alice, _, _ = iam
    revision = service.state(alice)['revision']
    body = {'label': 'Analyst', 'permissions': ['conversation.read'], 'expected_revision': revision,
            'idempotency_key': 'one'}
    first = service.mutate(alice, 'profile', 'analyst-custom', body)
    assert service.mutate(alice, 'profile', 'analyst-custom', body) == first
    with pytest.raises(ProductError) as error:
        service.mutate(alice, 'profile', 'analyst-custom', dict(body, label='Other'))
    assert error.value.code == 'idempotency_conflict'
    revision = service.state(alice)['revision']

    def write(index):
        try:
            return service.mutate(alice, 'profile', 'concurrent-' + str(index),
                {'label': 'Concurrent', 'permissions': ['conversation.read'], 'expected_revision': revision,
                 'idempotency_key': 'concurrent-' + str(index)})['status']
        except ProductError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(write, range(2))) == ['administration_conflict', 'applied']


def test_policy_uses_canonical_callback_and_requires_steward_not_admin(iam):
    service, _, _, alice, _, operator = iam
    calls = []
    service.policy_reader = lambda user, workspace: {'consult': ['*'], 'exploit': ['*'], 'revision': 7}
    service.policy_writer = lambda user, workspace, body: calls.append((user, workspace, body)) or {'revision': 8}
    with pytest.raises(ProductError):
        command(service, alice, 'knowledge-policy', 'main', consult=['*'], exploit=['*'], policy_expected_revision=7)
    assert not calls
    assign(service, operator, A, 'main', ['admin', 'steward'])
    assert service.state(alice)['policies'][0]['revision'] == 7
    result = command(service, alice, 'knowledge-policy', 'main', consult=['*'], exploit=['*'], policy_expected_revision=7)
    assert result['revision'] == 8 and calls[0][2]['expected_revision'] == 7
    assert calls[0][2]['idempotency_key'].startswith('admin-policy:' + A + ':')


def test_steward_directory_is_scoped_minimal_and_hides_revoked_assignments(iam):
    service,_,_,alice,bob,operator=iam
    assign(service,operator,B,'main',['user','steward'])
    entries=service.directory(bob,'main')
    assert {entry['user_id'] for entry in entries}=={A,B}
    assert all(set(entry)=={'user_id','display_name','status'} and entry['status']=='active' for entry in entries)
    assign(service,operator,B,'main',['viewer'])
    with pytest.raises(ProductError):service.directory(bob,'main')
    command(service,alice,'assignment',B,workspace_id='main',active=False)
    assert {entry['user_id'] for entry in service.directory(alice,'main')}=={A}
    with pytest.raises(ProductError):service.directory(alice,'other')


def test_observing_unchanged_identity_is_read_only_and_never_reactivates_assignment(iam,monkeypatch):
    from contextlib import contextmanager
    service,store,_,_,bob,operator=iam
    assign(service,operator,B,'main',['viewer'],active=False)
    original=service._db;writes=[]
    @contextmanager
    def observe_db(*,write=False):
        writes.append(write)
        with original(write=write) as db:yield db
    monkeypatch.setattr(service,'_db',observe_db)
    service.observe(bob)
    assert writes and not any(writes)
    with store.read_db() as db:
        assert db.execute('SELECT status FROM authz_assignments WHERE workspace_id=? AND user_id=?',('main',B)).fetchone()[0]=='revoked'


def test_new_workspace_has_real_distinct_config_state_and_all_private_roots(iam):
    service, store, config, alice, _, _ = iam
    command(service, alice, 'workspace', 'new-space', label='New', template_workspace_id='main',
            sources=['business'], connections=[], owner_user_id=A)
    created = service.workspace('new-space')
    template = service.workspace('main')
    generated = Config.load(created.config_path)
    assert created.config_path != template.config_path
    assert created.exposed_root != template.exposed_root
    assert created.conversation_files_root != template.conversation_files_root
    assert generated.state != Config.load(template.config_path).state
    assert set(generated.sources) == {'business'}
    assert not generated.bootstrap_catalog
    assert list(created.exposed_root.iterdir()) == [] and list(generated.state.iterdir()) == []
    assert created.documents_root.is_dir() and created.conversation_files_root.is_dir()
    assert store.authorize_workspace('new-space', A)['role'] == 'owner'
    assert {workspace.id for workspace in service.workspaces_for(alice)} == {'main', 'new-space'}
    # Dynamic resolver installation must not recurse through the captured config.
    object.__setattr__(config, 'workspace', service.workspace)
    assert config.workspace('new-space').config_path == created.config_path


def test_generated_workspace_is_admitted_by_real_runtime_bridge_boundaries(iam):
    from harness.product.runtime_bridge import RuntimeBridge
    service,store,config,alice,_,_=iam
    command(service,alice,'workspace','runtime-proof',label='Runtime proof',template_workspace_id='main',
            sources=['business'],connections=[],owner_user_id=A)
    created=service.workspace('runtime-proof')
    base,public,_,_=RuntimeBridge(config,store).inspect_scope(created)
    assert base.state!=Config.load(service.workspace('main').config_path).state
    assert public==created.exposed_root


def _monitoring_template(service, *, target='restricted', source='restricted'):
    path=service.workspace('main').config_path
    path.write_text('[harness]\nstate="state"\ncompatibility=true\ngrants=["read","legacy"]\n'
        f'[harness.quality_monitoring.{target}]\nsource="{source}"\nschema="ops"\ntable="quality"\n'
        'columns={object_name="object_name",updated_at="updated_at",row_count="row_count"}\n'
        'filters={status="active"}\n'
        '[sources.business]\ndriver="postgres"\nlocation="WORKSPACE_BUSINESS_DSN"\n'
        '[sources.restricted]\ndriver="postgres"\nlocation="WORKSPACE_RESTRICTED_DSN"\n')
    return Config.load(path)


@pytest.mark.parametrize('target', ['restricted','business'])
def test_workspace_subset_drops_only_excluded_quality_targets_and_preserves_retained_mapping(iam,monkeypatch,target):
    from harness.data.sources import Source
    service,store,_,alice,_,_=iam
    before=_monitoring_template(service,target=target,source=target)
    def no_source_access(*args,**kwargs):
        pytest.fail('Workspace configuration must not connect to a source')
    monkeypatch.setattr(Source,'connect',no_source_access)
    command(service,alice,'workspace','quality-subset',label='Quality subset',template_workspace_id='main',
            sources=['business'],connections=[],owner_user_id=A)
    created=service.workspace('quality-subset')
    generated=Config.load(created.config_path,connector_registry=service.connector_registry)
    assert set(generated.sources)=={'business'}
    assert generated.sources['business']==before.sources['business']
    assert generated.quality_monitoring==({'business':before.quality_monitoring['business']} if target=='business' else {})
    assert store.authorize_workspace('quality-subset',A)['role']=='owner'
    assert service.effective(A,'quality-subset')['sources']==('business',)
    assert list(generated.state.iterdir())==[]


def test_retained_monitoring_target_cannot_lose_its_dependency_or_create_partial_state(iam,monkeypatch):
    from harness.data.sources import Source
    service,store,config,alice,_,_=iam
    _monitoring_template(service,target='business',source='restricted')
    monkeypatch.setattr(Source,'connect',lambda *args,**kwargs:pytest.fail('No source access was authorized'))
    with store.read_db() as db:
        revision=db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]
    with pytest.raises(ProductError) as failed:
        command(service,alice,'workspace','incomplete-quality',label='Incomplete',template_workspace_id='main',
                sources=['business'],connections=[],owner_user_id=A)
    assert failed.value.code=='workspace_monitoring_source_incomplete'
    with store.read_db() as db:
        assert db.execute('SELECT 1 FROM authz_workspaces WHERE id=?',('incomplete-quality',)).fetchone() is None
        assert db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]==revision
    assert not (config.state/'managed-workspaces').exists()


def test_quality_monitoring_template_does_not_expand_the_creators_source_rights(iam,monkeypatch):
    from harness.data.sources import Source
    service,store,config,alice,_,operator=iam
    _monitoring_template(service,target='business',source='business')
    assign(service,operator,A,'main',['admin'],sources=('business',))
    monkeypatch.setattr(Source,'connect',lambda *args,**kwargs:pytest.fail('No source access was authorized'))
    with pytest.raises(ProductError) as failed:
        command(service,alice,'workspace','forbidden-quality',label='Forbidden',template_workspace_id='main',
                sources=['business','restricted'],connections=[],owner_user_id=A)
    assert failed.value.code=='self_escalation_denied'
    with store.read_db() as db:
        assert db.execute('SELECT 1 FROM authz_workspaces WHERE id=?',('forbidden-quality',)).fetchone() is None
    assert not (config.state/'managed-workspaces').exists()


@pytest.mark.parametrize('change', [{'approved': True}, {'permissions': ['invented']}, {'permissions': [False]},
                                   {'permissions': ['conversation.read', 'conversation.read']}, {'expected_revision': True}])
def test_unknown_fields_permissions_and_loosely_typed_revision_are_rejected(iam, change):
    service, _, _, alice, _, _ = iam
    body = {'label': 'Bad', 'permissions': ['conversation.read'], 'expected_revision': service.state(alice)['revision'],
            'idempotency_key': uuid4().hex}
    with pytest.raises(ProductError):
        service.mutate(alice, 'profile', 'bad', dict(body, **change))


def test_verification_profile_never_accepts_another_users_native_account(iam):
    service, _, _, alice, _, _ = iam
    service.providers = SimpleNamespace(api_connections={})
    with pytest.raises(ProductError) as error:
        command(service, alice, 'verification-profile', 'main', provider='codex', account_id='other-user-account', model_id='model')
    assert error.value.code == 'verification_account_forbidden'


def test_admin_without_steward_can_open_iam_even_when_policy_reader_forbids_it(iam):
    service, _, _, alice, _, _ = iam
    service.policy_reader=lambda *_: (_ for _ in ()).throw(PermissionError('No stewardship'))
    state=service.state(alice)
    assert state['workspaces'][0]['id']=='main'
    assert state['policies'][0]['accessible'] is False


def test_source_acl_reduction_keeps_canonical_runtime_and_cannot_self_expand(iam):
    from harness.product.runtime_bridge import RuntimeBridge
    service, store, config, alice, _, _ = iam
    command(service,alice,'workspace','main',label='Reduced',sources=['business'],connections=[])
    assert service.effective(A,'main')['sources']==('business',)
    assert set(service.workspace('main').sources)=={'business','restricted'}
    object.__setattr__(config,'workspace',service.workspace)
    bridge=RuntimeBridge(config,store)
    try:
        runtime=bridge.runtime(config.workspace('main'))
        assert set(runtime.data_service.sources)=={'business','restricted'}
        with pytest.raises(ProductError) as error:
            command(service,alice,'workspace','main',label='Escalation',sources=['business','restricted'],connections=[])
        assert error.value.code=='self_escalation_denied'
    finally:bridge.close()


def test_pure_workspace_resolver_never_repairs_missing_private_volume(iam):
    from harness.product.admin_service import resolve_persisted_workspace
    service,store,config,alice,_,_=iam
    command(service,alice,'workspace','new-space',label='New',template_workspace_id='main',sources=['business'],connections=[])
    created=service.workspace('new-space')
    with store.read_db() as db:row=dict(db.execute('SELECT * FROM authz_workspaces WHERE id=?',('new-space',)).fetchone())
    created.documents_root.rmdir()
    with pytest.raises(ProductError) as error:resolve_persisted_workspace(config,row)
    assert error.value.code=='workspace_materialization_missing'
    assert not created.documents_root.exists()


def test_admin_http_rejects_extra_fields_and_coercions_without_effect(iam):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from harness.product.admin_routes import mount_admin_routes
    service,_,_,alice,_,_=iam
    app=FastAPI()
    @app.exception_handler(ProductError)
    async def fail(_request,error):return JSONResponse({'detail':{'code':error.code}},status_code=error.status)
    mount_admin_routes(app,service,lambda:alice)
    with TestClient(app) as client:
        state=client.get('/api/v1/admin/state').json();revision=state['revision']
        path='/api/v1/admin/profiles/strict'
        base={'label':'Strict','permissions':['conversation.read'],'expected_revision':revision,'idempotency_key':'one'}
        assert client.put(path,json=dict(base,approved=True)).status_code==422
        assert client.put(path,json=dict(base,expected_revision=True)).status_code==422
        assert client.put(path,json=dict(base,permissions='conversation.read')).status_code==422
        assert client.put(path,json=dict(base,permissions=['unrecognized'])).status_code==400
        assert client.get('/api/v1/admin/state').json()['revision']==revision


def test_managed_workspace_definition_roundtrip_relocates_state_without_copying_template_data(iam,tmp_path):
    from harness.persistence.backup import _backup_workspace_definitions,_workspace_restore_plan,_restore_workspace_definitions
    from harness.product.admin_service import resolve_persisted_workspace
    service,store,config,alice,_,_=iam
    command(service,alice,'workspace','new-space',label='New',template_workspace_id='main',sources=['business'],connections=[])
    workspace=service.workspace('new-space')
    (workspace.documents_root/'common.md').write_text('Preserve common document')
    (workspace.exposed_root/'note.md').write_text('Preserve public deliverable')
    with store.read_db() as db:records=[dict(row) for row in db.execute('SELECT * FROM authz_workspaces ORDER BY id')]
    archive=tmp_path/'workspace-archive';archive.mkdir()
    definitions=_backup_workspace_definitions(config,(*config.workspaces,workspace),records,archive)
    target=replace(config,state=tmp_path/'new-product-root')
    planned,plan,restored_records=_workspace_restore_plan(target,archive,definitions)
    assert not target.state.exists()
    _restore_workspace_definitions(target,archive,plan)
    restored=resolve_persisted_workspace(target,restored_records['new-space'])
    assert Config.load(restored.config_path).state!=Config.load(workspace.config_path).state
    assert (restored.documents_root/'common.md').read_text()=='Preserve common document'
    assert (restored.exposed_root/'note.md').read_text()=='Preserve public deliverable'
    assert {item.id for item in planned}=={'main','other','new-space'}
    assert (workspace.documents_root/'common.md').read_text()=='Preserve common document'


def test_managed_workspace_archive_corruption_is_refused_before_target_creation(iam,tmp_path):
    from harness.persistence.backup import _backup_workspace_definitions,_workspace_restore_plan
    service,store,config,alice,_,_=iam
    command(service,alice,'workspace','new-space',label='New',template_workspace_id='main',sources=['business'],connections=[])
    workspace=service.workspace('new-space')
    with store.read_db() as db:records=[dict(row) for row in db.execute('SELECT * FROM authz_workspaces ORDER BY id')]
    archive=tmp_path/'workspace-archive';archive.mkdir()
    definitions=_backup_workspace_definitions(config,(*config.workspaces,workspace),records,archive)
    config_entry=next(item for item in definitions['managed'][0]['files'] if item['path']=='config/harness.toml')
    (archive/config_entry['archive']).write_text('corrupted')
    target=replace(config,state=tmp_path/'new-product-root')
    with pytest.raises(ValueError,match='integrity'):_workspace_restore_plan(target,archive,definitions)
    assert not target.state.exists()
