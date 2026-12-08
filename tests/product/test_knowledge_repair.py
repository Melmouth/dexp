"""Operator repair changes only exact certified empty audiences, with recovery."""
from dataclasses import asdict, replace
import json

import pytest

from harness.knowledge import KnowledgeError
from harness.product.knowledge_repair import apply_targets, preview_targets, repair_audiences, validate_plan
from harness.product.store import ProductError
from test_knowledge_authority import system, proposal, accepted  # noqa: F401


def certified_empty(authority, binding):
    service = authority.service('space')
    item = accepted(authority, proposal(authority, binding))
    item = service.certify(item['id'], expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key='certified-repair', context=authority.context('steward', 'space'))
    return service.change_policy(item['id'], policy={'consult': [], 'exploit': []},
        expected_revision=item['state_revision'], version_id=item['version_id'], idempotency_key='empty-repair',
        context=authority.context('steward', 'space'))


def plan_for(item):
    return validate_plan({'targets': [{key: item[key] for key in ('id', 'version_id', 'state_revision')}],
        'policy': {'consult': ['*'], 'exploit': []}})


def test_repair_preview_is_read_only_and_apply_replays_without_recertifying(system):
    authority, _, data, binding = system
    item = certified_empty(authority, binding)
    service, context = authority.service('space'), authority.context('steward', 'space')
    plan = plan_for(item)
    with service._db(context) as db:
        before = {table: db.execute('SELECT count(*) FROM '+table).fetchone()[0] for table in
            ('knowledge_events', 'knowledge_receipts', 'knowledge_versions', 'knowledge_policies')}
    assert preview_targets(service, context, plan, 'repair')[0]['action'] == 'change_policy'
    with service._db(context) as db:
        assert before == {table: db.execute('SELECT count(*) FROM '+table).fetchone()[0] for table in before}
    result = apply_targets(service, context, plan, 'repair')
    assert result[0]['state_revision'] == item['state_revision']+1
    current = service.get(item['id'], context=authority.context('viewer', 'space'))
    assert current['version_id'] == item['version_id'] and current['certification_status'] == 'certified'
    assert current['policy'] == {'consult': ['*'], 'exploit': []}
    assert apply_targets(service, context, plan, 'repair') == [{'id': item['id'], 'replayed': True}]
    with service._db(context) as db:
        assert db.execute('SELECT count(*) FROM knowledge_versions').fetchone()[0] == before['knowledge_versions']
        assert db.execute('SELECT count(*) FROM knowledge_policies').fetchone()[0] == before['knowledge_policies']+1
        assert db.execute('SELECT count(*) FROM knowledge_events').fetchone()[0] == before['knowledge_events']+1
    changed_plan = dict(plan, policy={'consult': ['*'], 'exploit': ['*']})
    with pytest.raises(KnowledgeError) as error:
        preview_targets(service, context, changed_plan, 'repair')
    assert error.value.code == 'idempotency_conflict'
    with pytest.raises(KnowledgeError):
        service.get(item['id'], purpose='exploit', context=authority.context('bob', 'space'))


def test_repair_rejects_wrong_version_unaccepted_nonempty_and_revoked_sources(system):
    authority, store, _, binding = system
    item = certified_empty(authority, binding)
    service, context = authority.service('space'), authority.context('steward', 'space')
    plan = plan_for(item)
    wrong = dict(plan, targets=[dict(plan['targets'][0], version_id='0'*32)])
    with pytest.raises(KnowledgeError):
        preview_targets(service, context, wrong)
    wrong = dict(plan, targets=[dict(plan['targets'][0], state_revision=item['state_revision']-1)])
    with pytest.raises(ProductError):
        preview_targets(service, context, wrong)
    with pytest.raises(KnowledgeError):
        preview_targets(service, authority.context('bob', 'space'), plan)
    store.set_member('space', 'alice', 'steward', 'curator', sources=[], expected_revision=1)
    with pytest.raises(KnowledgeError):
        preview_targets(service, context, plan)


def test_repair_validates_every_target_before_any_change_and_refuses_changed_replay(system):
    authority, _, _, binding = system
    item = certified_empty(authority, binding)
    service, context = authority.service('space'), authority.context('steward', 'space')
    plan = plan_for(item)
    invalid = dict(plan, targets=[*plan['targets'], {'id': 'f'*32, 'version_id': 'f'*32, 'state_revision': 1}])
    with pytest.raises(KnowledgeError):
        apply_targets(service, context, invalid, 'repair')
    assert service.get(item['id'], purpose='review', context=context)['policy'] == {'consult': [], 'exploit': []}
    result = apply_targets(service, context, plan, 'repair')[0]
    service.change_policy(item['id'], policy={'consult': ['steward'], 'exploit': []},
        expected_revision=result['state_revision'], version_id=item['version_id'], idempotency_key='later', context=context)
    with pytest.raises(ProductError) as changed:
        preview_targets(service, context, plan, 'repair')
    assert changed.value.code == 'knowledge_repair_target_conflict'


def test_partial_repair_replays_committed_target_and_completes_remaining_target(system, monkeypatch):
    authority, _, _, binding = system
    first = certified_empty(authority, binding)
    service, context = authority.service('space'), authority.context('steward', 'space')
    second = service.propose(kind='annotation', content='Row identifiers remain stable within one warehouse.',
        scope={'resource': 'data://business/main/orders', 'column': 'id'}, category='rule',
        provenance='identifier contract', idempotency_key='second-rule',
        context=authority.context('alice', 'space', binding['session_id'], binding['task_id'], 'model'))
    second = service.decide(second['id'], decision='accept', version_id=second['version_id'],
        expected_revision=second['state_revision'], idempotency_key='accept-second', context=authority.context('alice', 'space'))
    second = service.certify(second['id'], version_id=second['version_id'], expected_revision=second['state_revision'],
        idempotency_key='certify-second', context=context)
    second = service.change_policy(second['id'], policy={'consult': [], 'exploit': []}, version_id=second['version_id'],
        expected_revision=second['state_revision'], idempotency_key='empty-second', context=context)
    plan = validate_plan({'targets': [*plan_for(first)['targets'], *plan_for(second)['targets']],
        'policy': {'consult': ['*'], 'exploit': []}})
    original = service.change_policy
    def fail_second(item_id, **kwargs):
        if item_id == plan['targets'][1]['id']:
            raise ProductError('temporary_failure', 'Temporary test failure.', 503)
        return original(item_id, **kwargs)
    monkeypatch.setattr(service, 'change_policy', fail_second)
    with pytest.raises(ProductError):
        apply_targets(service, context, plan, 'batch')
    assert [item['action'] for item in preview_targets(service, context, plan, 'batch')] == ['replayed', 'change_policy']
    monkeypatch.setattr(service, 'change_policy', original)
    results = apply_targets(service, context, plan, 'batch')
    assert [item['replayed'] for item in results] == [True, False]
    with service._db(context) as db:
        assert db.execute("SELECT count(*) FROM knowledge_receipts WHERE idempotency_key LIKE 'repair-audience:%'").fetchone()[0] == 2
        assert db.execute('SELECT count(*) FROM knowledge_workspace_policies').fetchone()[0] == 1


@pytest.mark.parametrize('payload', [{}, {'targets': [], 'policy': {'consult': ['*'], 'exploit': []}},
    {'targets': [{'id': 'a'*32, 'version_id': 'b'*32, 'state_revision': True}], 'policy': {'consult': ['*'], 'exploit': []}},
    {'targets': [{'id': 'a'*32, 'version_id': 'b'*32, 'state_revision': 1}], 'policy': {'consult': [], 'exploit': []}}])
def test_repair_plan_requires_explicit_bounded_scope(payload):
    with pytest.raises(ValueError):
        validate_plan(payload)


def test_repair_cli_default_preview_and_apply_requires_operator_backup(tmp_path, monkeypatch, capsys):
    from harness.product_cli import main
    import harness.product.knowledge_repair as repair
    path = tmp_path/'repair.json'
    plan = {'targets': [{'id': 'a'*32, 'version_id': 'b'*32, 'state_revision': 1}],
        'policy': {'consult': ['*'], 'exploit': []}}
    path.write_text(json.dumps(plan))
    seen = []
    monkeypatch.setattr(repair, 'repair_audiences', lambda *args, **kwargs: seen.append(kwargs) or {'status': 'dry_run'})
    assert main(['repair-knowledge-audiences', '--config', str(tmp_path/'config.json'),
        '--workspace-id', 'space', '--actor-user-id', 'steward', '--plan', str(path)]) == 0
    assert not seen[0]['apply'] and seen[0]['plan'] == plan
    capsys.readouterr()
    with pytest.raises(ProductError) as error:
        repair_audiences(tmp_path/'missing', 'space', actor_id='steward', plan=plan, apply=True)
    assert error.value.code == 'maintenance_required'


def test_full_offline_repair_takes_real_backup_before_changing_audience(tmp_path, monkeypatch):
    from harness.config import Config
    from harness.data.sources import Source
    from harness.persistence.migrations import migrate_product
    from harness.product.config import ProductConfig, Workspace
    from harness.product.runtime_bridge import RuntimeBridge
    from harness.product.store import ProductStore
    from harness.product.knowledge_repair import _authority
    import sqlite3
    source = tmp_path/'business.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE orders(id INTEGER)')
    harness = tmp_path/'harness.toml'
    harness.write_text('[harness]\nstate="business-state"\ncompatibility=true\n'
        '[harness.authorization]\nmode="required"\n[sources.business]\ndriver="sqlite"\nlocation='+json.dumps(str(source))+'\n')
    workspace = Workspace('space', config_path=harness, sources=('business',), managed=True, owner_users=('alice',))
    config = ProductConfig(tmp_path/'product', tenant_id='company', authentication_mode='local', workspaces=(workspace,))
    path = tmp_path/'product.json'
    path.write_text(json.dumps(asdict(config), default=str))
    migrate_product(config)
    store = ProductStore(config.state)
    store.ensure_workspace('space', 'company', 'alice', sources=['business'])
    store.set_member('space', 'alice', 'steward', 'curator', sources=['business'])
    session = store.create_session('alice', workspace, 'codex', 'personal', 'Business rule')
    task, _ = store.create_task(session, 'Inspect orders', 'request', per_user=2, total=10)
    store.task_state(task['id'], 'completed')
    bridge = RuntimeBridge(config, store)
    data = bridge.runtime(workspace).data_service
    data.refresh('business')
    bridge.close()
    store.close()
    with _authority(config, 'space', 'steward', None) as (service, steward):
        model = replace(steward, actor_id='alice', permissions=frozenset({'knowledge.propose','knowledge.consult'}),
            session_id=session['id'], task_id=task['id'], caller='model')
        item = service.propose(kind='annotation', content='Invoice business rule.', category='rule',
            scope={'resource': 'data://business/main/orders'}, provenance='catalogue observation',
            idempotency_key='proposal', context=model)
        human = replace(model, caller='human')
        item = service.decide(item['id'], decision='accept', version_id=item['version_id'],
            expected_revision=item['state_revision'], idempotency_key='accept', context=human)
        item = service.certify(item['id'], policy={'consult': ['*'], 'exploit': []}, version_id=item['version_id'],
            expected_revision=item['state_revision'], idempotency_key='certify', context=steward)
        item = service.change_policy(item['id'], policy={'consult': [], 'exploit': []}, version_id=item['version_id'],
            expected_revision=item['state_revision'], idempotency_key='empty', context=steward)
    plan = plan_for(item)
    def forbidden(*args, **kwargs):
        pytest.fail('Repair contacted a source')
    monkeypatch.setattr(Source, 'connect', forbidden)
    options = dict(actor_id='steward', plan=plan, idempotency_key='repair')
    preview = repair_audiences(path, 'space', **options)
    assert preview['status'] == 'dry_run' and not (tmp_path/'backup').exists()
    with monkeypatch.context() as failed_backup:
        def refuse_backup(*args, **kwargs):
            raise ValueError('Backup unavailable')
        failed_backup.setattr('harness.persistence.backup.backup_sqlite_product', refuse_backup)
        with pytest.raises(ValueError, match='Backup unavailable'):
            repair_audiences(path, 'space', apply=True, quiescent=True, backup_output=tmp_path/'backup', **options)
    assert repair_audiences(path, 'space', **options)['targets'] == preview['targets']
    result = repair_audiences(path, 'space', apply=True, quiescent=True, backup_output=tmp_path/'backup', **options)
    assert result['status'] == 'applied'
    manifest = json.loads((tmp_path/'backup'/'manifest.json').read_text())
    receipt = json.loads((tmp_path/'backup'/'knowledge-audience-repair.json').read_text())
    assert receipt['plan'] == plan and manifest['kind'] == 'sqlite_product'
    catalog = next(row for row in manifest['databases'] if row['logical_name'] == 'data/catalog.sqlite3')
    with sqlite3.connect(tmp_path/'backup'/catalog['archive']) as db:
        saved = db.execute('SELECT policy_json FROM knowledge_policies WHERE object_id=? ORDER BY revision DESC', (item['id'],)).fetchone()
    assert json.loads(saved[0]) == {'consult': [], 'exploit': []}
    assert repair_audiences(path, 'space', apply=True, quiescent=True, backup_output=tmp_path/'backup', **options)['status'] == 'already_applied'
    assert Config.load(harness).state.exists()
