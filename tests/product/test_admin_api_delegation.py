"""Offline API admission for explicitly delegated, newly materialized spaces."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness.product.admin_service import AdminService
from harness.product.api_connections import APIConnection
from harness.product.auth import Principal
from harness.product.config import ProductConfig, Workspace
from harness.product.frontend_catalog import validate_session_selection
from harness.product.native_policy import ProviderAdmissionError
from harness.product.providers import ProviderManager
from harness.product.store import ProductError, ProductStore


ALICE, OPERATOR = 'a' * 64, 'f' * 64


@pytest.fixture
def delegated(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_OFFLINE_API_FIXTURE', 'local-fixture-only')
    directory = tmp_path / 'template'
    directory.mkdir()
    path = directory / 'harness.toml'
    path.write_text('[harness]\nstate="state"\ncompatibility=true\ngrants=["read","legacy"]\n'
                    '[sources.business]\ndriver="sqlite"\nlocation="source.sqlite3"\n')
    workspace = Workspace('main', config_path=path, managed=True, owner_users=(ALICE,),
        sources=('business',), exposed_root=directory / 'public',
        conversation_files_root=directory / 'conversations')
    config = ProductConfig(tmp_path / 'product', issuer='https://id.example.invalid', workspaces=(workspace,))
    connection = APIConnection(id='team-api', driver='openai_responses',
        endpoint='http://127.0.0.1:9/v1/responses', api_key_env='HARNESS_OFFLINE_API_FIXTURE',
        workspace_ids=('main',), user_ids=(ALICE,), tenant_id=config.tenant_id,
        models=('offline-model',), state='qualification_only', allow_insecure_loopback=True)
    unrelated = APIConnection(id='unrelated-api', driver='openai_responses', endpoint=connection.endpoint,
        api_key_env=connection.api_key_env, workspace_ids=('outside',), user_ids=(ALICE,),
        tenant_id=config.tenant_id, models=('offline-model',),
        state='qualification_only', allow_insecure_loopback=True)
    manager = ProviderManager(api_connections=[connection, unrelated], api_allowed_endpoints=[connection.endpoint])
    manager.tenant_id = config.tenant_id
    store = ProductStore(config.state)
    store.ensure_workspace('main', config.tenant_id, ALICE, sources=('business',), connections=('team-api',))
    auth = SimpleNamespace(is_operator=lambda user: 'operators' in user.groups, can_access=lambda *_: False)
    service = AdminService(store, config, auth, manager)
    store.admin = service
    manager.set_connection_scope(service.connection_in_scope)
    manager.set_connection_admission(lambda binding, value:
        store.can_use_connection(binding['user_id'], binding['workspace_id'], value.id))
    alice = Principal(ALICE, ALICE, config.issuer, 'Alice', (), 1, 9999999999)
    operator = Principal(OPERATOR, OPERATOR, config.issuer, 'Operator', ('operators',), 1, 9999999999)
    service.observe(operator)
    yield service, manager, store, config, connection, alice, operator
    store.close()


def command(service, user, action, identity, **body):
    with service.store.read_db() as db:
        revision = db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]
    return service.mutate(user, action, identity,
        dict(body, expected_revision=revision, idempotency_key=uuid4().hex))


def create(service, alice, *, connections=('team-api',)):
    command(service, alice, 'workspace', 'new-space', label='New space', template_workspace_id='main',
            sources=['business'], connections=list(connections), owner_user_id=ALICE)


def selected(manager, service, config, alice):
    selection = validate_session_selection(manager, service.workspace('new-space'), alice, connection_id='team-api')
    return {'user_id': ALICE, 'tenant_id': config.tenant_id, 'workspace_id': 'new-space',
            'provider': 'openai_responses', 'account_id': '', 'connection_id': 'team-api',
            'execution_path': 'remote', 'selection': selection}


def test_explicit_template_connection_is_usable_without_global_scope_mutation(delegated):
    service, manager, _, config, connection, alice, _ = delegated
    create(service, alice)
    assert service.effective(ALICE, 'new-space')['connections'] == ('team-api',)
    assert [row['connection_id'] for row in manager.model_catalog(ALICE, 'new-space')['instances']] == ['team-api']
    assert [row['connection_id'] for row in manager.public_connections(ALICE, 'new-space')['connections']] == ['team-api']
    binding = selected(manager, service, config, alice)
    assert manager.authorize_binding(binding) is connection
    assert connection.workspace_ids == ('main',)
    assert set(manager.api_connections) == {'team-api', 'unrelated-api'}


def test_delegation_retains_actor_tenant_and_persisted_template_ceiling(delegated):
    service, manager, _, config, connection, alice, _ = delegated
    with pytest.raises(ProductError) as denied:
        create(service, alice, connections=('unrelated-api',))
    assert denied.value.code == 'workspace_scope_denied'
    create(service, alice)
    binding = selected(manager, service, config, alice)
    for changes in ({'user_id': OPERATOR}, {'tenant_id': 'another-tenant'},
                    {'workspace_id': 'outside', 'template_workspace_id': 'main'},
                    {'connection_id': 'unrelated-api', 'template_workspace_id': 'main'}):
        with pytest.raises(ProviderAdmissionError) as denied:
            manager.authorize_binding(dict(binding, **changes))
        assert denied.value.code == 'api_connection_denied'
    # A deployment without the trusted server resolver keeps the original strict boundary.
    manager.set_connection_scope(None)
    assert manager.model_catalog(ALICE, 'new-space')['instances'] == []
    with pytest.raises(ProviderAdmissionError):
        manager.authorize_binding(binding)
    assert connection.workspace_ids == ('main',)


def test_assignment_and_template_connection_revocation_apply_to_existing_binding(delegated):
    service, manager, _, config, _, alice, operator = delegated
    create(service, alice)
    binding = selected(manager, service, config, alice)
    command(service, operator, 'assignment', ALICE, workspace_id='new-space',
            profile_ids=['admin'], sources=['business'], connections=[])
    assert manager.model_catalog(ALICE, 'new-space')['instances'] == []
    with pytest.raises(ProviderAdmissionError):
        manager.authorize_binding(binding)
    command(service, operator, 'assignment', ALICE, workspace_id='new-space',
            profile_ids=['admin'], sources=['business'], connections=['team-api'])
    assert manager.authorize_binding(binding).id == 'team-api'
    command(service, operator, 'workspace', 'main', label='Reduced parent',
            template_workspace_id='main', sources=['business'], connections=[])
    assert service.effective(ALICE, 'new-space')['connections'] == ()
    assert manager.model_catalog(ALICE, 'new-space')['instances'] == []
    with pytest.raises(ProviderAdmissionError):
        manager.authorize_binding(binding)


def test_new_space_admin_catalog_retains_delegated_connection_without_parent_administration(delegated):
    service, manager, _, config, _, alice, operator = delegated
    create(service, alice)
    command(service, operator, 'user', 'prepared-parent-admin', subject='bob', display_name='Bob',
            workspace_id='main', profile_ids=['admin'], sources=['business'], connections=[])
    command(service, operator, 'assignment', ALICE, workspace_id='main',
            profile_ids=['viewer'], sources=['business'], connections=[])
    state = service.state(alice)
    assert [row['id'] for row in state['workspaces']] == ['new-space']
    assert [row['id'] for row in state['connection_catalog']] == ['team-api']
    assert manager.authorize_binding(selected(manager, service, config, alice)).id == 'team-api'
