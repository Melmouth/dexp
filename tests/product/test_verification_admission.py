"""Real provider admission for requester-owned verification, without inference."""
from fastapi.testclient import TestClient
import pytest

from backend_test import env as env, signing as signing
from harness.product.app import create_product_app
from harness.product.providers import ProviderAccount, ProviderManager, ProviderProfile
from harness.product.store import ProductError


@pytest.mark.parametrize('case', ['one', 'foreign', 'disconnected', 'ambiguous', 'original', 'origin-profile',
    'origin-disconnected', 'deleted-original', 'deleted-origin-profile', 'deleted-origin-disconnected'])
def test_configured_native_verification_uses_only_requesters_connected_account(env, tmp_path, monkeypatch, case):
    deleted = case.startswith('deleted-')
    case = case.removeprefix('deleted-')
    config, authenticator, token = env
    user = authenticator.authenticate(token())
    profile = ProviderProfile('codex', tmp_path / 'unused-native', 'a' * 64,
        'fixture', 'fixture-model', qualification_sha256='b' * 64)
    own = ProviderAccount(user.user_id, 'main', 'codex', 'personal', 'Personal', None,
        connection_status='disconnected' if case in ('disconnected', 'origin-disconnected') else 'connected', native_host_id='requester-host')
    foreign = ProviderAccount('someone-else', 'main', 'codex', 'admin-account', 'Another user', None,
        connection_status='connected')
    accounts = [foreign] if case == 'foreign' else [foreign, own]
    if case in ('ambiguous', 'original'):
        accounts.append(ProviderAccount(user.user_id, 'main', 'codex', 'second', 'Second', None,
            connection_status='connected'))
    manager = ProviderManager(profiles={'codex': profile}, accounts=accounts)
    # Only profile qualification is injected. The actual manager, account
    # registry, actor matching and execution_path guard remain in use.
    monkeypatch.setattr(manager, '_verify_profile', lambda _: {})
    app = create_product_app(config, authenticator=authenticator, provider_manager=manager)
    app.state.admin.observe(user)
    monkeypatch.setattr(app.state.admin, 'verification_profile', lambda _: None if case in ('origin-profile', 'origin-disconnected') else {
        'provider': 'codex', 'provider_instance_id': 'codex', 'model_id': 'fixture-model', 'model_options': {}})
    with TestClient(app, base_url='https://testserver'):
        item = {'task_id': ''}
        if case in ('original', 'origin-profile', 'origin-disconnected'):
            store = app.state.product_store
            session = store.create_session(user.user_id, config.workspace('main'), 'codex', 'personal', 'Origin')
            task, _ = store.create_task(session, 'Origin observation', 'origin', per_user=2, total=10)
            item['task_id'] = task['id']
            if deleted:
                store.task_state(task['id'], 'completed')
                store.delete_session(session['id'], user.user_id)
        if case in ('one', 'original', 'origin-profile'):
            admitted = app.state.verifications.admit(user, config.workspace('main'), item)
            assert admitted['account_id'] == 'personal'
            assert admitted['selection']['model_id'] == 'fixture-model'
            assert admitted['selection']['native_host_id'] == 'requester-host'
            assert admitted['dispatch_context'] is None
        else:
            with pytest.raises(ProductError) as refused:
                app.state.verifications.admit(user, config.workspace('main'), item)
            assert refused.value.code == ('verification_account_ambiguous' if case == 'ambiguous'
                else 'verification_account_unavailable' if case == 'origin-disconnected' else 'verification_account_required')
            assert refused.value.status == 409


@pytest.mark.parametrize('driver,protocol', [
    ('openai_responses', 'responses'), ('anthropic_messages', 'messages'),
    ('litellm', 'responses'), ('litellm', 'chat_completions')])
def test_configured_api_verification_uses_explicit_connection_without_native_account(env, monkeypatch, driver, protocol):
    from harness.product.api_connections import APIConnection
    config, authenticator, token = env
    user = authenticator.authenticate(token())
    monkeypatch.setenv('HARNESS_VERIFICATION_FIXTURE_KEY', 'local-qualification-only')
    connection = APIConnection(id='verification-api', driver=driver, protocol=protocol,
        endpoint='http://127.0.0.1:9/v1/' + protocol, api_key_env='HARNESS_VERIFICATION_FIXTURE_KEY',
        workspace_ids=('main',), models=('fixture-model',), state='qualification_only', allow_insecure_loopback=True)
    manager = ProviderManager(api_connections=[connection], api_allowed_endpoints=[connection.endpoint])
    app = create_product_app(config, authenticator=authenticator, provider_manager=manager)
    app.state.admin.observe(user)
    monkeypatch.setattr(app.state.admin, 'verification_profile', lambda _: {
        'provider': driver, 'provider_instance_id': connection.id, 'connection_id': connection.id,
        'model_id': 'fixture-model', 'model_options': {}})
    with TestClient(app, base_url='https://testserver'):
        admitted = app.state.verifications.admit(user, config.workspace('main'), {'task_id': ''})
        assert admitted['provider'] == driver and admitted['account_id'] == ''
        assert admitted['selection']['connection_id'] == connection.id
        assert admitted['selection']['connection_mode'] == 'enterprise_api'
        assert admitted['selection']['model_id'] == 'fixture-model'

