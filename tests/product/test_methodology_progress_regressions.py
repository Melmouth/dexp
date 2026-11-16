"""Progress is semantic work, not another page, clock tick or candidate answer."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from harness.product.methodology_continuation import BusinessAnswerDraft, business_evidence_fingerprint
from harness.product.methodology_intent import classify_intent
from harness.product.relational_opportunities import build_opportunities, current_catalogue

from test_methodology_review import (
    MemoryStore, MethodologyReview, TOOLS, record, relation, validated,
)
from test_relational_opportunities import candidate, freshness, receipt


def controller(request='Vérifie les jointures.', *, store=None, binding=None):
    return MethodologyReview(store or MemoryStore(), binding or {
        'session_id': 'session', 'task_id': 'task', 'user_id': 'alice', 'role': 'main',
    }, request)


def large_action():
    observed = relation()
    observed['definition']['description'] = 'Complete observed predicate. ' * 700
    observed['next_actions'][0]['arguments']['definition'] = deepcopy(observed['definition'])
    return validated(observed)


def read_page(reference, number, **changes):
    return {
        'call_id': f'{number:032x}', 'name': 'harness.read_result',
        'arguments': deepcopy(reference['arguments']),
        'result': {'ok': True, 'data': {
            'returned': 1, 'complete': True, 'view_sha256': 'c' * 64, **changes,
        }},
    }


def test_repeating_the_exact_referenced_page_is_not_fresh_methodology_progress():
    review = controller()
    records = [large_action()]
    first = review.evaluate(records, available_tools=TOOLS, candidate='orders suppliers')
    pending = next(item for item in first['pending'] if item['kind'] == 'relation_check')
    reference = pending['actions'][0]['_source_reference']
    records.append(read_page(reference, 1))
    inspected = review.evaluate(records, available_tools=TOOLS, candidate='orders suppliers')
    assert inspected['decision'] == 'continue'
    records.append(read_page(reference, 2))
    repeated = review.evaluate(records, available_tools=TOOLS, candidate='orders suppliers')
    assert repeated['state']['pending'] == inspected['state']['pending']
    assert repeated['state']['progress_fingerprint'] == inspected['state']['progress_fingerprint']
    assert repeated['decision'] == 'partial'
    assert not repeated['state']['empirical_observed']


def test_reading_a_new_referenced_page_can_advance_without_an_operation_quota():
    review = controller()
    records = [large_action()]
    first = review.evaluate(records, available_tools=TOOLS, candidate='orders suppliers')
    pending = next(item for item in first['pending'] if item['kind'] == 'relation_check')
    reference = pending['actions'][0]['_source_reference']
    records.append(read_page(reference, 1, complete=False))
    inspected = review.evaluate(records, available_tools=TOOLS, candidate='orders suppliers')
    next_page = read_page(reference, 2)
    next_page['arguments']['offset'] = 1
    records.append(next_page)
    advanced = review.evaluate(records, available_tools=TOOLS, candidate='orders suppliers')
    assert advanced['state']['pending'] == inspected['state']['pending']
    assert advanced['state']['progress_fingerprint'] != inspected['state']['progress_fingerprint']
    assert advanced['decision'] == 'continue'


def catalogued_record():
    proof = freshness()
    proof.update(schema_version=1, evaluated_at=datetime.now(timezone.utc).isoformat(),
                 maintenance_enabled=True, source_scope='result_source_references')
    observed = proof['sources'][0]['observations'][0]
    observed.update(successful_check_age_seconds=0, delivery_expires_at=(
        datetime.now(timezone.utc) + timedelta(seconds=900)).isoformat())
    return {'call_id': 'a' * 32, 'name': 'legacy.describe_schema',
            'arguments': {'db': 'business', 'table': 'events'},
            'result': {'ok': True, 'data': {'columns': [{'name': 'event_id', 'type': 'integer'}]},
                       'methodology': {'catalog_freshness': proof}}}


@pytest.mark.parametrize('field', ['evaluated_at', 'successful_check_age_seconds', 'age_seconds'])
def test_derived_catalogue_clock_ticks_do_not_replace_the_business_evidence(field):
    original = catalogued_record()
    changed = deepcopy(original)
    proof = changed['result']['methodology']['catalog_freshness']
    if field == 'evaluated_at':
        proof[field] = (datetime.fromisoformat(proof[field]) + timedelta(seconds=1)).isoformat()
    elif field == 'successful_check_age_seconds':
        proof['sources'][0]['observations'][0][field] = 1
    else:
        original['result']['methodology']['catalog_freshness'][field] = 0
        proof[field] = 1
    before = deepcopy((original, changed))
    assert current_catalogue(original['result']['methodology']['catalog_freshness'])
    assert current_catalogue(proof)
    assert business_evidence_fingerprint([original], {}, {'read'}) == business_evidence_fingerprint(
        [changed], {}, {'read'})
    assert (original, changed) == before


@pytest.mark.parametrize('change', [
    'snapshot', 'state', 'expiry', 'check_time', 'policy_ttl', 'permissions', 'business_data',
])
def test_real_catalogue_or_authority_changes_still_invalidate_the_business_seal(change):
    original = catalogued_record()
    changed = deepcopy(original)
    proof = changed['result']['methodology']['catalog_freshness']
    observed = proof['sources'][0]['observations'][0]
    permissions = {'read'}
    if change == 'snapshot':
        observed['snapshot_id'] = observed['content_version'] = 'v2'
    elif change == 'state':
        proof['state'] = proof['sources'][0]['state'] = observed['state'] = 'stale'
    elif change == 'expiry':
        observed['delivery_expires_at'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    elif change == 'check_time':
        observed['authoritative_checked_at'] = (datetime.fromisoformat(
            observed['authoritative_checked_at']) - timedelta(seconds=1)).isoformat()
    elif change == 'policy_ttl':
        observed['max_age_seconds'] = 600
    elif change == 'permissions':
        permissions = {'read', 'source.sample'}
    else:
        changed['result']['data']['columns'].append({'name': 'new_observed_key', 'type': 'integer'})
    assert business_evidence_fingerprint([original], {}, {'read'}) != business_evidence_fingerprint(
        [changed], {}, permissions)
    if change in {'state', 'expiry'}:
        assert not current_catalogue(proof)


@pytest.mark.parametrize('deadline', ['successful_check_ttl', 'delivery_expiry'])
def test_crossing_a_real_deadline_invalidates_the_same_immutable_evidence(deadline):
    original = catalogued_record()
    proof = original['result']['methodology']['catalog_freshness']
    observed = proof['sources'][0]['observations'][0]
    checked = datetime.fromisoformat(observed['authoritative_checked_at'])
    if deadline == 'successful_check_ttl':
        observed['max_age_seconds'] = 900
        observed['delivery_expires_at'] = (checked + timedelta(seconds=1800)).isoformat()
    else:
        observed['max_age_seconds'] = 1800
        observed['delivery_expires_at'] = (checked + timedelta(seconds=900)).isoformat()
    before = deepcopy(original)
    early, late = checked.timestamp() + 899, checked.timestamp() + 901
    assert current_catalogue(proof, clock=early)
    assert not current_catalogue(proof, clock=late)
    fresh = business_evidence_fingerprint([original], {}, {'read'}, clock=lambda: early)
    expired = business_evidence_fingerprint([original], {}, {'read'}, clock=lambda: late)
    assert fresh != expired
    assert expired == business_evidence_fingerprint([original], {}, {'read'}, clock=lambda: late + 1)
    assert original == before


@pytest.mark.parametrize('name', ['legacy.execute_sql', 'plugin.unknown'])
def test_business_payloads_named_like_clocks_remain_opaque(name):
    original = {'call_id': 'a' * 32, 'name': name, 'arguments': {},
                'result': {'ok': True, 'data': {'rows': [{'age_seconds': 2, 'evaluated_at': 'v1'}]}}}
    changed = deepcopy(original)
    changed['result']['data']['rows'][0]['age_seconds'] = 3
    assert business_evidence_fingerprint([original], {}, {'read'}) != business_evidence_fingerprint(
        [changed], {}, {'read'})


@pytest.mark.parametrize('limitation', ['unknown', 'incomplete'])
def test_unconfirmed_metadata_does_not_acquire_or_lose_clock_authority(limitation):
    original = catalogued_record()
    proof = original['result']['methodology']['catalog_freshness']
    if limitation == 'unknown':
        proof['state'] = 'unknown'
        proof['reason'] = 'source_scope_unresolved'
    else:
        proof['source_scope_complete'] = False
    observed = proof['sources'][0]['observations'][0]
    checked = datetime.fromisoformat(observed['authoritative_checked_at']).timestamp()
    before = deepcopy(original)
    early = business_evidence_fingerprint([original], {}, {'read'}, clock=lambda: checked + 1)
    expired = business_evidence_fingerprint([original], {}, {'read'}, clock=lambda: checked + 901)
    assert early == expired
    assert original == before
    changed = deepcopy(original)
    changed['result']['data']['columns'].append({'name': 'other_fact', 'type': 'text'})
    assert expired != business_evidence_fingerprint([changed], {}, {'read'}, clock=lambda: checked + 901)
    confirmed = deepcopy(original)
    confirmed['result']['methodology']['catalog_freshness'].update(state='verified', source_scope_complete=True)
    assert early != business_evidence_fingerprint([confirmed], {}, {'read'}, clock=lambda: checked + 1)


def scoped_world(anchor_name, relationships):
    anchor = 'data://business/main/' + anchor_name
    request = f'How is {anchor_name} modeled and linked to its related records? Show the schema.'
    observed = receipt(relationships[0])
    proof = observed['result']['methodology']['catalog_freshness']
    observed['result']['methodology']['review'].update(
        focus_subjects=[anchor], relations=relationships,
        relational_opportunities=build_opportunities(
            relationships, request=request, intent=classify_intent(request), focus=[anchor],
            freshness=proof, evidence=SimpleNamespace(measurement_support=lambda definition: None)),
    )
    return request, anchor, observed


@pytest.mark.parametrize(('source', 'anchor_name'), [
    ('encounters', 'patients'), ('loans', 'borrowers'), ('shipments', 'carriers'),
])
def test_investigation_scope_survives_resume_without_following_incidental_neighbours(source, anchor_name):
    wanted = candidate(source, anchor_name)
    unrelated = candidate(source, 'currencies')
    request, anchor, observed = scoped_world(anchor_name, [wanted, unrelated])
    store = MemoryStore()
    binding = {'session_id': 'session', 'task_id': 'task', 'user_id': 'alice', 'role': 'main'}
    review = controller(request, store=store, binding=binding)
    before = deepcopy(observed)
    first = review.evaluate([observed], permissions={'source.sample'},
                            available_tools={*TOOLS, 'km_list'})
    selected = first['state']['relational_opportunities']
    assert {item['predicate_key'] for item in selected} == {wanted['predicate_key']}
    scope = first['state']['relational_investigation_scope']
    assert scope['schema_version'] == 1 and scope['resources'] == [anchor] and scope['operations'] == []
    assert len(scope['request_sha256']) == 64
    completed = deepcopy(wanted)
    completed['status'] = 'validated'
    measured = validated(completed)
    measured['call_id'] = 'c' * 32
    # A measured predicate mentions its whole source domain. That does not expand the request.
    measured['result']['methodology']['review']['focus_subjects'] = [
        wanted['definition']['source'], anchor, unrelated['definition']['target']]
    restored = controller(request, store=store, binding=binding)
    result = restored.evaluate([observed, measured], permissions={'source.sample'},
                               available_tools={*TOOLS, 'km_list'})
    assert result['decision'] == 'complete' and result['pending'] == []
    assert result['state']['relational_investigation_scope'] == scope
    assert not result['state']['relational_opportunities']
    assert observed == before


@pytest.mark.parametrize('count', [3, 5])
def test_every_relationship_touching_the_requested_anchor_remains_possible_beyond_the_preview_window(count):
    relationships = [candidate('records_' + str(i), 'patients') for i in range(count)]
    request, anchor, observed = scoped_world('patients', relationships)
    store = MemoryStore()
    binding = {'session_id': 'session', 'task_id': 'task', 'user_id': 'alice', 'role': 'main'}
    records = [observed]
    resolved = set()
    first_scope = None
    for number in range(count):
        review = controller(request, store=store, binding=binding)
        result = review.evaluate(records, permissions={'source.sample'},
                                 available_tools={*TOOLS, 'km_list'})
        assert result['decision'] == 'complete' and result['advisory']
        selected = result['state']['relational_opportunities']
        assert selected and all(anchor in {item['source'], item['target']} for item in selected)
        scope = result['state']['relational_investigation_scope']
        if first_scope is None:
            first_scope = deepcopy(scope)
        assert scope == first_scope
        chosen = selected[0]['predicate_key']
        assert chosen not in resolved
        resolved.add(chosen)
        completed = deepcopy(next(item for item in relationships if item['predicate_key'] == chosen))
        completed['status'] = 'validated'
        measured = validated(completed)
        measured['call_id'] = f'{number + 1:032x}'
        records.append(measured)
    final = controller(request, store=store, binding=binding).evaluate(
        records, permissions={'source.sample'}, available_tools={*TOOLS, 'km_list'})
    assert len(resolved) == count and final['decision'] == 'complete'
    assert final['state']['relational_investigation_scope'] == first_scope


def test_a_literally_requested_opaque_operation_keeps_all_its_predicates_without_admitting_another_writer():
    operation = 'urn:process:requested-writer'
    request = f'How are the records related in {operation}? Show the schema.'
    wanted = [candidate('rows_' + str(i), 'entities_' + str(i)) for i in range(3)]
    for item in wanted:
        item['operation'] = operation
    unrelated = candidate('other_rows', 'other_entities')
    unrelated['operation'] = 'urn:process:another-writer'
    relationships = [*wanted, unrelated]
    observed = receipt(wanted[0])
    observed['result']['methodology']['review'].update(
        focus_subjects=[], relations=relationships,
        relational_opportunities=build_opportunities(
            relationships, request=request, intent=classify_intent(request), focus=[],
            focus_operations=[operation], freshness=observed['result']['methodology']['catalog_freshness'],
            evidence=SimpleNamespace(measurement_support=lambda definition: None)),
    )
    store = MemoryStore()
    records, resolved = [observed], set()
    for number in range(len(wanted)):
        result = controller(request, store=store).evaluate(
            records, permissions={'source.sample'}, available_tools={*TOOLS, 'km_list'})
        scope = result['state']['relational_investigation_scope']
        assert scope['resources'] == [] and scope['operations'] == [operation]
        selected = result['state']['relational_opportunities']
        assert selected and all(item['provenance']['operation'] == operation for item in selected)
        chosen = selected[0]['predicate_key']
        assert chosen not in resolved
        resolved.add(chosen)
        completed = deepcopy(next(item for item in wanted if item['predicate_key'] == chosen))
        completed['status'] = 'validated'
        measured = validated(completed)
        measured['call_id'] = f'{number + 1:032x}'
        records.append(measured)
    final = controller(request, store=store).evaluate(
        records, permissions={'source.sample'}, available_tools={*TOOLS, 'km_list'})
    assert final['decision'] == 'complete' and not final['pending']
    assert unrelated['predicate_key'] not in resolved


def test_advisory_exploration_never_requires_recomposition_of_a_documentary_answer():
    store = MemoryStore()
    binding = {'session_id': 'session', 'task_id': 'task', 'user_id': 'alice', 'role': 'main'}
    request = 'How are encounters related to patients? Show the schema.'
    records = [receipt(candidate('encounters', 'patients'))]
    draft = BusinessAnswerDraft()
    decisions = []
    for text in ['Premier brouillon documentaire.', 'Second brouillon documentaire.',
                 'Réponse documentaire autonome : le contrôle demeure non mesuré.']:
        # Each iteration restores the actual persisted review state, as a resume does.
        review = controller(request, store=store, binding=binding)
        verdict = review.evaluate(records, permissions={'source.sample'},
                                  available_tools={*TOOLS, 'km_list'}, candidate=text)
        verdict['business_evidence_fingerprint'] = business_evidence_fingerprint(
            records, {}, {'source.sample'})
        current = draft.observe(text, verdict)
        decisions.append((verdict['decision'], current['decision']))
        draft = BusinessAnswerDraft(draft.checkpoint())
    assert decisions == [('complete', 'complete')] * 3
    assert current['advisory'] and not current['pending']
    assert current['state']['empirical_observed'] is False
    assert draft.checkpoint() is None


def annotation_stages():
    """Canonical receipts for investigation, measured fact, comparison and deposit."""
    relationship = candidate('encounters', 'patients')
    observed = receipt(relationship)
    args = {'db': 'business', 'schema_name': 'main', 'table_name': 'encounters',
            'for_proposal': True}
    measured_relation = deepcopy(relationship)
    measured_relation['status'] = 'validated'
    measured = validated(measured_relation)
    measured['call_id'] = 'c' * 32
    measured['result']['methodology']['review']['annotation_review'] = {
        'eligible': True,
        'candidate': {'kind': 'temporal_attribution',
                      'scope': {'resource': relationship['definition']['source']},
                      'suggested_category': 'rule',
                      'conclusion': 'Une consultation retrouve la version du patient valide à sa date.',
                      'report': {'measurements': {'source_matches': {'rows': 3}}}},
        'next_actions': [{'name': 'doc_lookup', 'arguments': args}],
    }
    compared_relation = record('km_list', call='d' * 32, data={'items': []}, args={
        'source': relationship['definition']['source'],
        'target': relationship['definition']['target'], 'for_proposal': True})
    compared_note = record('doc_lookup', call='e' * 32, args=args, data={'items': []},
                           phase='knowledge_discovery')
    proposed_note = record('doc_add', call='f' * 32, phase='private_proposal', data={
        'id': 'retained-private-note', 'kind': 'annotation', 'status': 'proposed',
        'scope': {'resource': relationship['definition']['source']}, 'category': 'rule',
        'content': 'Une consultation retrouve la version du patient valide à sa date.'})
    return [[observed], [observed, compared_relation, measured],
            [observed, compared_relation, measured, compared_note],
            [observed, compared_relation, measured, compared_note, proposed_note]]


def test_real_annotation_phases_complete_without_reopening_old_business_work():
    review = controller('How are encounters related to patients? Show the schema.')
    stages = annotation_stages()
    before = deepcopy(stages)
    results = [review.evaluate(records, permissions={'source.sample', 'knowledge.propose'},
                              available_tools={*TOOLS, 'km_list'}) for records in stages]
    assert [value['decision'] for value in results] == ['complete'] * 4
    assert {item['kind'] for item in results[0]['advisory']} == {'relational_exploration'}
    assert {item['kind'] for item in results[1]['advisory']} == {'annotation_review'}
    assert {item['kind'] for item in results[2]['advisory']} == {'annotation_proposal'}
    assert results[-1]['state']['coverage']['observation'] is True
    assert results[-1]['pending'] == []
    assert results[-1]['state']['annotation_proposed_or_known'] is True
    assert results[-1]['state']['business_correctness_certified'] is False
    assert stages == before


def test_codex_uses_actual_multiphase_review_before_its_only_terminal_answer(tmp_path, monkeypatch):
    from harness.clients.security import business_approval_policy
    from harness.product import native_codex, native_hooks
    from harness.product.providers import native_identity_sha256

    stages = annotation_stages()
    original = deepcopy(stages)
    review = controller('How are encounters related to patients? Show the schema.')
    account = {'type': 'chatgpt', 'email': 'fixture@example.invalid'}
    calls, events, decisions = [], [], []
    draft_texts = ['Réponse autonome avec schéma, contrôle mesuré et proposition privée distincts.']
    driver = None

    class LocalRPC:
        def __init__(self, *args, **kwargs): pass
        async def start(self): pass
        async def notify(self, *args): pass
        async def close(self): pass

        async def call(self, method, params):
            calls.append((method, deepcopy(params)))
            if method == 'initialize': return {}
            if method == 'account/read': return {'account': account}
            if method == 'thread/start':
                return {'thread': {'id': 'native-thread'}, 'model': 'gpt-6.1-sol',
                        'reasoningEffort': 'medium', 'approvalPolicy': business_approval_policy(),
                        'approvalsReviewer': 'user', 'sandbox': {'type': 'readOnly', 'networkAccess': False}}
            if method == 'turn/start':
                number = sum(name == method for name, _ in calls) - 1
                assert number < len(draft_texts), 'Review requested another candidate without resolving new work'
                driver.final_text = draft_texts[number]
                driver.final_message_id = 'candidate-' + str(number)
                driver.finished.set_result(None)
                return {'turn': {'id': 'native-turn-' + str(number)}}
            raise AssertionError(method)

    async def admitted(*args, **kwargs): return {'admitted': True}
    async def mcp(self): self.admitted_schemas = {}

    async def review_current(text):
        records = stages[-1]
        verdict = review.evaluate(records, available_tools={*TOOLS, 'km_list'},
                                 permissions={'source.sample', 'knowledge.propose'}, candidate=text)
        verdict['business_evidence_fingerprint'] = business_evidence_fingerprint(
            records, {}, {'source.sample', 'knowledge.propose'})
        decisions.append(verdict['decision'])
        return verdict

    monkeypatch.setattr(native_codex, 'NativeRPC', LocalRPC)
    monkeypatch.setattr(native_hooks, 'admit_codex_hooks', admitted)
    monkeypatch.setattr(native_codex.CodexDriver, '_admit_mcp', mcp)
    profile = SimpleNamespace(provider='codex', version='codex-cli 0.167.0', model='gpt-6.1-sol',
        model_descriptor={'context_tokens': 272000}, executable='/fixture/no-process',
        catalog=tmp_path / 'catalog.json', model_options={'reasoning_effort': 'medium'})
    identity = SimpleNamespace(native_workspace_id='fixture',
                               native_identity_sha256=native_identity_sha256(account))
    driver = native_codex.CodexDriver(profile, identity, tmp_path, 'http://127.0.0.1:1/mcp', 'fixture-token')

    async def scenario():
        async def emit(kind, payload): events.append((kind, deepcopy(payload)))
        try:
            # Backend proactivity progresses on authoritative receipts before
            # the provider composes its only final answer.
            for records in stages:
                preflight = review.evaluate(records, available_tools={*TOOLS, 'km_list'},
                    permissions={'source.sample', 'knowledge.propose'}, preflight=True)
                assert preflight['decision']=='complete'
            assert not preflight['advisory']
            return await driver.send({'review_final': review_current},
                                     'How are encounters related to patients? Show the schema.', emit)
        finally:
            await driver.close()

    answer = asyncio.run(scenario())
    assert decisions == ['complete']
    finals = [payload for kind, payload in events if kind == 'assistant.final']
    assert len(finals) == 1 and finals[0]['methodology_status'] == 'complete'
    assert finals[0]['text'] == answer['text'] == draft_texts[-1]
    starts = [params for method, params in calls if method == 'turn/start']
    assert [len(params['input']) for params in starts] == [1]
    assert all(params['model'] == 'gpt-6.1-sol' and params['effort'] == 'medium' for params in starts)
    assert stages == original
