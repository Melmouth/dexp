"""Product usage never scans operator transcripts or another actor's billing."""
import json

import pytest

from harness.access import SourceAccessPolicy
from harness.app import create_app
from harness.compat import LegacyBridge
from harness.config import Config
from harness.core import Registry, Runtime
from harness.product.config import Workspace
from harness.product.frontend_usage import usage_summary
from harness.product.store import ProductStore
from harness.product.usage_capabilities import usage_capability_overrides


@pytest.fixture
def usage(tmp_path):
    clock = [1000.0]
    store = ProductStore(tmp_path / 'product', clock=lambda: clock[0])
    session = store.create_session('alice', Workspace('main'), 'codex', 'mine', 'Usage')
    other = store.create_session('alice', Workspace('main'), 'codex', 'mine', 'Secret conversation')
    task, _ = store.create_task(session, 'Analyse', 'first', per_user=4, total=4)
    base = create_app(Config(tmp_path, tmp_path / 'runtime', compatibility=True,
                             grants=('read', 'legacy', 'legacy.write'), authorization={'mode': 'trusted'}))
    binding = store.binding(session['binding_id']) | {'task_id': task['id']}
    overrides = usage_capability_overrides(base, store, binding)
    registry = Registry()
    for descriptor in base.registry.describe():
        name = descriptor['name']
        registry.register(overrides.get(name, base.registry.get(name)))
    runtime = Runtime(registry, base.store, grants=base.grants, authorization=base.authorization)
    yield store, runtime, base, binding, session, other, task, clock
    base.store.close()
    store.close()


def sample(store, session_id, task_id, *, amount=1, input_tokens=100, source='fixture', mode='delta'):
    store.event(session_id, 'usage.sample', {'source': source, 'sample_id': str(store.clock()),
        'meter_id': 'meter', 'mode': mode, 'scope': 'conversation' if mode == 'cumulative' else 'task',
        'input_tokens': input_tokens, 'output_tokens': 10,
        'cost': {'status': 'estimated', 'amount': amount, 'currency': 'USD'}}, task_id)


def test_private_usage_reports_preserve_full_personal_activity_without_other_users_or_legacy_scan(usage, monkeypatch):
    store, runtime, base, _, session, other, task, clock = usage
    sample(store, session['id'], task['id'], amount=2)
    clock[0] += 1
    sample(store, other['id'], None, amount=999, input_tokens=99999)
    foreign = store.create_session('bob', Workspace('main'), 'codex', 'bobs', 'Other user private')
    clock[0] += 1
    sample(store, foreign['id'], None, amount=555555, input_tokens=999999)
    def forbidden(*args, **kwargs):
        raise AssertionError('An operator/global transcript reader was invoked')
    monkeypatch.setattr(base.legacy_bridge, '_invoke', forbidden)
    for name in ('usage_session_cost', 'usage_report', 'usage_top_sessions', 'usage_refresh_cache'):
        result = runtime.call('legacy.' + name, {}, idempotency_key='refresh' if name == 'usage_refresh_cache' else None)
        assert result.ok, result.to_dict()
        if name == 'usage_session_cost':
            assert result.data['usage']['input_tokens'] == 100 and result.data['cost']['amount'] == 2
            assert result.data['scope']['session_id'] == session['id']
        else:
            assert result.data['usage']['input_tokens'] == 100099 and result.data['cost']['amount'] == 1001
            assert result.data['scope']['session_id'] is None
        if name == 'usage_top_sessions':
            assert result.data['sessions'][0]['session_id'] == other['id']
            assert len(result.data['sessions']) == 2
            assert all(item['inference_calls'] is None for item in result.data['sessions'])
        assert foreign['id'] not in json.dumps(result.data) and '555555' not in json.dumps(result.data)
    compare = runtime.call('legacy.usage_compare_codeburn', {})
    assert not compare.ok and compare.error.code == 'independent_usage_collector_unavailable'


def test_explicit_own_session_allowed_privately_but_foreign_workspace_or_owner_is_refused(usage):
    store, runtime, _, _, _, other, _, _ = usage
    result = runtime.call('legacy.usage_session_cost', {'session_id': other['id']})
    assert result.ok and result.data['scope']['session_id'] == other['id']
    elsewhere = store.create_session('alice', Workspace('elsewhere'), 'codex', 'mine', 'Other client')
    result = runtime.call('legacy.usage_session_cost', {'session_id': elsewhere['id']})
    assert not result.ok and result.error.code == 'usage_session_scope_denied'


def test_shared_threads_bound_reports_and_explicit_sessions_to_current_conversation(usage):
    store, runtime, _, _, session, other, task, clock = usage
    store.ensure_workspace('main', 'client', 'alice')
    store.set_member('main', 'alice', 'bob', 'analyst', sources=())
    store.share_session(session['id'], 'alice', 'bob', 'reader')
    sample(store, session['id'], task['id'], amount=2)
    clock[0] += 1
    sample(store, other['id'], None, amount=999, input_tokens=99999)
    for name in ('usage_report', 'usage_top_sessions'):
        result = runtime.call('legacy.' + name, {})
        assert result.ok and result.data['usage']['input_tokens'] == 100
        assert result.data['cost']['amount'] == 2
        assert result.data['scope_policy'] == 'current_actor_current_conversation'
        assert other['id'] not in json.dumps(result.data)
    foreign = runtime.call('legacy.usage_session_cost', {'session_id': other['id']})
    assert not foreign.ok and foreign.error.code == 'usage_session_scope_denied'


def test_new_share_during_personal_report_discards_broader_private_result(usage, monkeypatch):
    import harness.product.usage_capabilities as product_usage
    store, runtime, _, _, session, other, _, _ = usage
    store.ensure_workspace('main', 'client', 'alice')
    store.set_member('main', 'alice', 'bob', 'analyst', sources=())
    sample(store, other['id'], None, amount=999)
    original = product_usage.usage_summary
    def sharing(*args, **kwargs):
        result = original(*args, **kwargs)
        store.share_session(session['id'], 'alice', 'bob', 'reader')
        return result
    monkeypatch.setattr(product_usage, 'usage_summary', sharing)
    result = runtime.call('legacy.usage_report', {})
    assert not result.ok and result.data is None


def test_shared_parent_delegation_does_not_gain_personal_report_scope(usage):
    store, _, base, _, session, other, parent, _ = usage
    store.ensure_workspace('main', 'client', 'alice')
    store.set_member('main', 'alice', 'bob', 'analyst', sources=())
    store.share_session(session['id'], 'alice', 'bob', 'reader')
    sample(store, other['id'], None, amount=999)
    child, _ = store.delegate(parent, Workspace('main'), 'Lire', 'child', per_user=4, total=4)
    binding = store.binding(child['binding_id']) | {'task_id': child['id']}
    overrides = usage_capability_overrides(base, store, binding)
    result = overrides['legacy.usage_report'].handler({}, None)
    assert result.ok and result.data['scope_policy'] == 'current_actor_current_conversation'
    assert result.data['cost']['amount'] is None
    assert other['id'] not in json.dumps(result.data)


def test_top_sessions_use_measured_api_receipts_and_keep_different_currencies_separate(usage):
    store, runtime, _, _, session, other, task, clock = usage
    sample(store, session['id'], task['id'], amount=5, source='litellm.api')
    clock[0] += 1
    sample(store, session['id'], task['id'], amount=5, source='litellm.api')
    clock[0] += 1
    store.event(other['id'], 'usage.sample', {'source': 'native.fixture', 'sample_id': 'euro',
        'mode': 'delta', 'scope': 'task', 'input_tokens': 1000, 'output_tokens': 100,
        'cost': {'status': 'estimated', 'amount': 20, 'currency': 'EUR'}})
    calls = runtime.call('legacy.usage_top_sessions', {'sort_by': 'calls'})
    assert calls.ok and calls.data['sessions'][0]['session_id'] == session['id']
    assert calls.data['sessions'][0]['inference_calls'] == 2
    assert calls.data['sessions'][1]['inference_calls'] is None
    cost = runtime.call('legacy.usage_top_sessions', {'sort_by': 'cost'})
    assert cost.ok and set(cost.data['by_currency']) == {'USD', 'EUR'}
    assert cost.data['ranking_status'] == 'partial'


def test_contributor_usage_and_context_belong_to_active_binding_actor(tmp_path):
    store = ProductStore(tmp_path)
    try:
        store.ensure_workspace('main', 'client', 'alice')
        store.set_member('main', 'alice', 'bob', 'analyst', sources=())
        session = store.create_session('alice', Workspace('main'), 'codex', 'mine', 'Shared')
        store.share_session(session['id'], 'alice', 'bob', 'contributor')
        current = store.revise(session, Workspace('main'), 'bobs', actor_user_id='bob')
        task, _ = store.create_task(current, 'Analyse', 'first', actor_user_id='bob', per_user=4, total=4)
        sample(store, session['id'], task['id'])
        store.event(session['id'], 'context.usage', {'source': 'fixture', 'status': 'reported',
            'used_tokens': 1000, 'max_tokens': 10000, 'scope': 'conversation'}, task['id'])
        alice = usage_summary(store, 'alice', 'main', session_id=session['id'])
        bob = usage_summary(store, 'bob', 'main', session_id=session['id'])
        assert alice['usage']['status'] == 'unavailable' and alice['context']['status'] == 'unavailable'
        assert bob['usage']['input_tokens'] == 100 and bob['context']['used_tokens'] == 1000
        with store.read_db() as db:
            assert {row['user_id'] for row in db.execute('SELECT user_id FROM frontend_usage_samples')} == {'bob'}
    finally:
        store.close()


def test_windowed_cumulative_counters_subtract_prior_baseline_and_do_not_invent_missing_baseline(usage):
    store, _, _, _, session, _, task, clock = usage
    sample(store, session['id'], task['id'], input_tokens=1000, mode='cumulative')
    clock[0] = 2000
    sample(store, session['id'], task['id'], input_tokens=1500, mode='cumulative')
    report = usage_summary(store, 'alice', 'main', session_id=session['id'], observed_after=1500)
    assert report['usage']['input_tokens'] == 500
    clock[0] = 3000
    # A different native meter has no earlier observation; its cumulative total
    # is not assumed to have been generated inside the requested period.
    sample(store, session['id'], task['id'], input_tokens=9000, source='second-meter', mode='cumulative')
    report = usage_summary(store, 'alice', 'main', session_id=session['id'], observed_after=2500)
    assert report['usage']['input_tokens'] is None
    assert report['usage']['status'] == 'partial'
    assert any('référence avant' in value for value in report['limits'])


def test_owned_services_never_spawn_a_reader_or_consult_operator_home(usage, monkeypatch, tmp_path):
    store, _, _, binding, _, _, _, _ = usage
    operator = tmp_path / 'operator'
    projects = operator / '.claude/projects/client'
    projects.mkdir(parents=True)
    secret = 'operator-private-session-DO-NOT-READ'
    (projects / '11111111-1111-1111-1111-111111111111.jsonl').write_text(json.dumps({
        'type':'assistant','timestamp':'2026-01-01T00:00:00Z','sessionId':secret,
        'message':{'id':'operator-message','model':'operator-private-model',
            'usage':{'input_tokens':987654321,'output_tokens':987654321}}})+'\n')
    for key in ('HOME','CODEX_HOME','CLAUDE_CONFIG_DIR'):
        monkeypatch.setenv(key, str(operator))
    monkeypatch.setenv('HARNESS_TEST_OPERATOR_SECRET','NEVER_READ')
    monkeypatch.setattr('subprocess.Popen', lambda *a,**kw: pytest.fail('No reader subprocess is required'))
    gate=SourceAccessPolicy()
    gate.require_actor_scope()
    bridge=LegacyBridge(tmp_path/'public',state_path=tmp_path/'legacy',access_policy=gate)
    with gate.actor_scope(store=store,workspace_id='main',user_id='alice',sources=(),expires_at=2000):
        costs=bridge.call('cost_lookup',{})
        usage_result=bridge.call('usage_report',{'days':0})
    assert costs.ok and costs.data['data']['prices']==[]
    assert not usage_result.ok and usage_result.error.code=='usage_unavailable'
    serialized=json.dumps([costs.to_dict(),usage_result.to_dict()])
    assert all(value not in serialized for value in ('987654321',secret,'operator-private-model','NEVER_READ'))
