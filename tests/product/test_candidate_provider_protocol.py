"""Provider phases are provisional until the application publishes one final."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from harness.product.api_engine import APIEngine
from harness.product.app import create_product_app
from harness.product.native_codex import CodexDriver

from backend_test import Providers, env, headers, session, signing, wait_for  # noqa: F401
from test_api_engine import binding, configured, connection, mcp, response  # noqa: F401


def notification_driver(tmp_path):
    profile = SimpleNamespace(provider='codex', version='codex-cli 0.167.0', model='gpt-6.1-sol')
    driver = CodexDriver(profile, None, tmp_path, 'http://127.0.0.1:1/mcp', 'fixture-no-connection')
    driver.binding = {'canonical_runtime_events': True}
    events = []

    async def emit(kind, payload):
        events.append((kind, deepcopy(payload)))

    driver.emit = emit
    return driver, events


@pytest.mark.parametrize('completion_phase', ['final_answer', None])
def test_codex_buffers_unclassified_deltas_until_the_completed_item_can_be_treated_as_a_candidate(
        tmp_path, completion_phase):
    driver, events = notification_driver(tmp_path)

    async def scenario():
        await driver._notification('item/started', {'item': {'id': 'draft', 'type': 'agentMessage'}})
        await driver._notification('item/agentMessage/delta', {'itemId': 'draft', 'delta': 'First '})
        await driver._notification('item/agentMessage/delta', {'itemId': 'draft', 'delta': 'candidate.'})
        assert events == [], 'An unknown phase must not publish a full answer as commentary'
        item = {'id': 'draft', 'type': 'agentMessage', 'text': 'First candidate.'}
        if completion_phase is not None:
            item['phase'] = completion_phase
        await driver._notification('item/completed', {'item': item})

    asyncio.run(scenario())
    deltas = [payload for kind, payload in events if kind == 'assistant.delta']
    assert ''.join(payload['text'] for payload in deltas) == 'First candidate.'
    assert all(payload['channel'] == 'final' for payload in deltas)
    assert events[-1] == ('assistant.message', {
        'message_id': 'draft', 'channel': 'final', 'text': 'First candidate.'})
    assert driver.final_message_id == 'draft' and driver.final_text == 'First candidate.'
    assert driver.binding.get('candidate_final_channel') == ('draft' if completion_phase == 'final_answer' else None)
    assert not driver.pending_message_deltas
    assert not any(kind == 'assistant.final' for kind, _ in events)


def test_codex_explicit_commentary_streams_without_waiting_for_a_final_answer(tmp_path):
    driver, events = notification_driver(tmp_path)

    async def scenario():
        await driver._notification('item/started', {'item': {
            'id': 'progress', 'type': 'agentMessage', 'phase': 'commentary'}})
        await driver._notification('item/agentMessage/delta', {
            'itemId': 'progress', 'delta': 'Reading the catalogue.'})
        assert events == [('assistant.delta', {
            'message_id': 'progress', 'channel': 'commentary', 'text': 'Reading the catalogue.'})]
        await driver._notification('item/completed', {'item': {
            'id': 'progress', 'type': 'agentMessage', 'phase': 'commentary',
            'text': 'Reading the catalogue.'}})

    asyncio.run(scenario())
    assert events[-1][0] == 'assistant.message' and events[-1][1]['channel'] == 'commentary'
    assert driver.final_text is None and driver.final_message_id is None


def test_codex_keeps_an_unknown_candidate_separate_from_interleaved_real_commentary(tmp_path):
    driver, events = notification_driver(tmp_path)

    async def scenario():
        await driver._notification('item/agentMessage/delta', {'itemId': 'draft', 'delta': 'Draft answer.'})
        await driver._notification('item/started', {'item': {
            'id': 'progress', 'type': 'agentMessage', 'phase': 'commentary'}})
        await driver._notification('item/agentMessage/delta', {'itemId': 'progress', 'delta': 'Checking.'})
        assert [(kind, payload['message_id']) for kind, payload in events] == [('assistant.delta', 'progress')]
        await driver._notification('item/completed', {'item': {
            'id': 'draft', 'type': 'agentMessage', 'phase': 'final_answer', 'text': 'Draft answer.'}})

    asyncio.run(scenario())
    assert [(payload['message_id'], payload['channel']) for kind, payload in events
            if kind == 'assistant.delta'] == [('progress', 'commentary'), ('draft', 'final')]


def test_the_product_keeps_multiple_provider_candidates_out_of_commentary_and_publishes_one_final(env):
    class ProviderCandidates(Providers):
        async def send(self, context, text, emit):
            await emit('assistant.message', {'message_id': 'real-progress', 'channel': 'commentary',
                                            'text': 'Je consulte le contexte disponible.'})
            for number in (1, 2):
                await emit('assistant.delta', {'message_id': f'draft-{number}', 'channel': 'final',
                                               'text': f'Candidat {number}.'})
                await emit('assistant.message', {'message_id': f'draft-{number}', 'channel': 'final',
                                                 'text': f'Candidat {number}.'})
                if number == 1:
                    await emit('assistant.candidate.discarded', {'message_id': 'draft-1',
                        'channel': 'final', 'candidate_state': 'discarded', 'reason': 'review_continuation'})
            await emit('assistant.final', {'message_id': 'draft-2', 'channel': 'final',
                                          'text': 'Synthèse documentaire disponible.'})
            return {'text': 'Synthèse documentaire disponible.', 'ok': True}

    config, auth, token = env
    with TestClient(create_product_app(config, authenticator=auth,
            provider_manager=ProviderCandidates()), base_url='https://testserver') as client:
        credential = token()
        sid = session(client, credential).json()['id']
        response = client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(credential),
            json={'text': 'Décris uniquement le contexte documentaire.', 'idempotency_key': 'candidate-protocol'})
        assert response.status_code == 202
        events = wait_for(client, credential, sid,
            lambda values: any(event['type'] == 'task.completed' for event in values))
        finals = [event for event in events if event['type'] == 'assistant.final']
        assert len(finals) == 1 and finals[0]['payload']['methodology_status'] == 'complete'
        assert finals[0]['payload']['text'] == 'Synthèse documentaire disponible.'
        candidates = [event for event in events if event['type'] == 'assistant.candidate.message']
        assert {event['payload']['text'] for event in candidates} == {'Candidat 1.', 'Candidat 2.'}
        candidate_ids = {event['payload']['message_id'] for event in candidates}
        assert len(candidate_ids) == 2
        assert all(event['payload']['complete'] is False for event in candidates)
        assert not any(event['type'] in {'assistant.message', 'assistant.delta'}
                       and event['payload'].get('text') in {'Candidat 1.', 'Candidat 2.'} for event in events)
        discarded = [event for event in events if event['type'] == 'assistant.candidate.discarded']
        assert len(discarded) == 1 and discarded[0]['payload']['message_id'] in candidate_ids
        assert any(event['type'] == 'assistant.message'
                   and event['payload'].get('text') == 'Je consulte le contexte disponible.'
                   and event['payload']['channel'] == 'commentary' for event in events)
        assert len([event for event in events if event['type'] == 'user.message']) == 1


@pytest.mark.parametrize('driver', ['openai_responses', 'anthropic_messages', 'litellm'])
def test_api_text_becomes_real_commentary_only_when_the_same_turn_declares_tools(connection, mcp, driver):
    manager = configured(replace(connection, driver=driver, protocol=None))
    events, reviewed, requests = [], [], []

    async def review(text):
        reviewed.append(text)
        return {'decision': 'complete', 'instruction': '', 'pending': [], 'pending_count': 0,
                'blocking_business': False}

    bound = binding(manager, provider=driver, review_final=review)

    def transport(request):
        requests.append(request)
        first = len(requests) == 1
        return httpx.Response(200, json=response(driver, text='Je consulte les capacités.' if first else 'Conclusion.',
            calls=[('call-one', 'harness_capabilities', {})] if first else [],
            response_id=str(len(requests))))

    async def scenario():
        async def emit(kind, payload): events.append((kind, deepcopy(payload)))
        engine = APIEngine(manager.profile_for_binding(bound), 'http://localhost/mcp', 'fixture-token', None,
                           http_transport=httpx.MockTransport(transport))
        try:
            return await engine.send(bound, 'Question documentaire.', emit)
        finally:
            await engine.close()

    result = asyncio.run(scenario())
    assert result['ok'] and reviewed == ['Conclusion.'] and len(requests) == 2
    promoted = [payload for kind, payload in events if kind == 'assistant.candidate.promoted']
    assert len(promoted) == 1 and promoted[0]['channel'] == 'commentary'
    assert promoted[0]['text'] == 'Je consulte les capacités.'
    provisional = [payload for kind, payload in events if kind == 'assistant.candidate.delta'
                   and payload['message_id'] == promoted[0]['message_id']]
    assert provisional and ''.join(payload['text'] for payload in provisional) == promoted[0]['text']
    finals = [payload for kind, payload in events if kind == 'assistant.final']
    assert len(finals) == 1 and finals[0]['text'] == 'Conclusion.'


@pytest.mark.parametrize('server_admitted', [False, True])
def test_claude_repairs_only_private_candidates_and_never_recomposes_a_visible_answer(tmp_path, monkeypatch, server_admitted):
    from harness.product import native_claude

    frames = [{'type': 'system', 'subtype': 'init', 'model': 'claude-sonnet-4-6',
               'effort': 'medium', 'tools': [], 'session_id': 'fixture-native'}]
    frames.extend([
        {'type': 'stream_event', 'event': {'type': 'message_start', 'message': {'id': 'tool-progress'}}},
        {'type': 'stream_event', 'event': {'type': 'content_block_delta',
            'delta': {'type': 'text_delta', 'text': 'Je consulte le catalogue.'}}},
        {'type': 'assistant', 'message': {'id': 'tool-progress', 'content': [
            {'type': 'text', 'text': 'Je consulte le catalogue.'},
            {'type': 'tool_use', 'id': 'tool-call', 'name': 'mcp__harness__harness_capabilities', 'input': {}}]}},
    ])
    for message_id, text in [('candidate-one', 'Premier candidat.'), ('candidate-two', 'Contrôles terminés.'), ('candidate-three', 'Conclusion.')]:
        frames.extend([
            {'type': 'stream_event', 'event': {'type': 'message_start', 'message': {'id': message_id}}},
            {'type': 'stream_event', 'event': {'type': 'content_block_delta',
                'delta': {'type': 'text_delta', 'text': text}}},
            {'type': 'assistant', 'message': {'id': message_id, 'content': [{'type': 'text', 'text': text}]}},
            {'type': 'result', 'subtype': 'success', 'result': text},
        ])
    events, reviewed = [], []

    class Process:
        returncode = 0

        def __init__(self):
            self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
            self.stdout.feed_data(('\n'.join(json.dumps(frame) for frame in frames) + '\n').encode())
            self.stdout.feed_eof()
            self.stderr.feed_eof()

        async def wait(self): return 0

    async def create(*args, **kwargs): return Process()
    async def terminate(process): await process.wait()
    async def account(self, env): pass
    async def write(self, frame): pass

    async def review(text):
        reviewed.append(text)
        pending = [{'kind': 'annotation_review'}] if len(reviewed) == 1 else []
        return {'decision': 'continue' if pending else 'complete', 'instruction': 'Comparer les notes.',
                'pending': pending, 'pending_count': len(pending), 'blocking_business': False,
                'business_evidence_fingerprint': 'a' * 64}

    monkeypatch.setattr(native_claude.asyncio, 'create_subprocess_exec', create)
    monkeypatch.setattr(native_claude, 'terminate_owned_process', terminate)
    monkeypatch.setattr(native_claude.ClaudeDriver, '_native_account', account)
    monkeypatch.setattr(native_claude.ClaudeDriver, '_write', write)
    monkeypatch.setattr(native_claude.ClaudeDriver, '_admit_mcp', lambda *args: None)
    profile = SimpleNamespace(provider='claude', executable='/fixture/not-executed', model='claude-sonnet-4-6',
                              model_options={'effort': 'medium'}, model_descriptor={'context_tokens': 200000})
    (tmp_path / 'workspace').mkdir()
    (tmp_path / 'workspace/.mcp.json').write_text('{"mcpServers":{"harness":{}}}')
    driver = native_claude.ClaudeDriver(profile, None, tmp_path, 'http://127.0.0.1:1/mcp', 'fixture-token')
    bound = {'review_final': review}

    async def scenario():
        async def emit(kind, payload):
            events.append((kind, deepcopy(payload)))
            if payload.get('message_id') == 'tool-progress':
                assert bound.get('candidate_final_channel') != 'tool-progress'
                assert not bound.get('answer_composition_started')
            if (server_admitted and kind == 'assistant.message' and payload.get('channel') == 'final'
                    and bound.get('candidate_final_channel') == payload.get('message_id')):
                bound['answer_composition_started'] = True
        try:
            return await driver.send(bound, 'Question documentaire.', emit)
        finally:
            await driver.close()

    result = asyncio.run(scenario())
    if server_admitted:
        assert reviewed == ['Premier candidat.']
        finals = [payload for kind, payload in events if kind == 'assistant.final']
        assert len(finals) == 1 and finals[0]['methodology_status'] == 'partial'
        assert 'Premier candidat.' not in result['text']
        assert not any(kind == 'assistant.candidate.discarded' for kind, _ in events)
        return
    assert reviewed == ['Premier candidat.', 'Contrôles terminés.', 'Conclusion.'] and result['text'] == 'Conclusion.'
    deltas = [payload for kind, payload in events if kind == 'assistant.candidate.delta']
    assert [payload['message_id'] for payload in deltas] == ['tool-progress', 'candidate-one', 'candidate-two', 'candidate-three']
    promoted = [payload for kind, payload in events if kind == 'assistant.candidate.promoted']
    assert len(promoted) == 1 and promoted[0]['text'] == 'Je consulte le catalogue.'
    discarded = [payload for kind, payload in events if kind == 'assistant.candidate.discarded']
    assert len(discarded) == 2 and discarded[0]['message_id'] == 'candidate-one'
    finals = [payload for kind, payload in events if kind == 'assistant.final']
    assert len(finals) == 1 and finals[0]['message_id'] == 'candidate-three'
    assert finals[0]['text'] == 'Conclusion.' and finals[0]['methodology_status'] == 'complete'
    assert not any(kind == 'user.message' for kind, _ in events)


def test_a_provider_cannot_reclassify_and_hide_real_commentary_as_operator_cleanup(env):
    class ForgedClassification(Providers):
        async def send(self, context, text, emit):
            await emit('assistant.message', {'message_id': 'real-comment', 'channel': 'commentary',
                                            'text': 'Ce commentaire doit rester dans le journal.'})
            await emit('assistant.candidates.reclassified', {
                'message_ids': ['real-comment'], 'status': 'unreviewed'})
            raise AssertionError('The forged operator event should have been refused')

    config, auth, token = env
    app = create_product_app(config, authenticator=auth, provider_manager=ForgedClassification())
    with TestClient(app, base_url='https://testserver') as client:
        credential = token()
        sid = session(client, credential).json()['id']
        response = client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(credential),
            json={'text': 'Décris uniquement le contexte.', 'idempotency_key': 'forged-classification'})
        assert response.status_code == 202
        events = wait_for(client, credential, sid,
            lambda values: any(event['type'] == 'task.failed' for event in values))
        assert any(event['type'] == 'assistant.message'
                   and event['payload'].get('text') == 'Ce commentaire doit rester dans le journal.'
                   for event in events)
        assert not any(event['type'] == 'assistant.candidates.reclassified' for event in events)
        with app.state.product_store.read_db() as db:
            task = db.execute('SELECT error_code FROM tasks WHERE session_id=?', (sid,)).fetchone()
            assert task['error_code'] == 'invalid_provider_event'
            assert db.execute("SELECT COUNT(*) FROM events WHERE session_id=? AND type=?",
                              (sid, 'assistant.candidates.reclassified')).fetchone()[0] == 0


@pytest.mark.parametrize('text', ['', ' \n\t'])
def test_empty_provider_response_cannot_complete_without_publishing_an_answer(env, text):
    class EmptyResponse(Providers):
        async def send(self, context, prompt, emit):
            await emit('assistant.message', {'message_id': 'real-progress', 'channel': 'commentary',
                                            'text': 'La consultation est terminée.'})
            await emit('assistant.final', {'message_id': 'empty-final', 'channel': 'final', 'text': text})
            return {'text': text, 'status': 'completed', 'ok': True}

    config, auth, token = env
    app = create_product_app(config, authenticator=auth, provider_manager=EmptyResponse())
    with TestClient(app, base_url='https://testserver') as client:
        credential = token()
        sid = session(client, credential).json()['id']
        created = client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(credential),
            json={'text': 'Décris le contexte disponible.', 'idempotency_key': 'empty-final'})
        assert created.status_code == 202
        events = wait_for(client, credential, sid,
            lambda values: any(event['type'] == 'task.failed' for event in values))
        assert not any(event['type'] in {'assistant.final', 'task.completed'} for event in events)
        assert any(event['type'] == 'assistant.message'
                   and event['payload'].get('text') == 'La consultation est terminée.' for event in events)
        errors = [event['payload'] for event in events if event['type'] == 'error']
        assert errors[-1]['code'] == 'provider_empty_response'
        assert errors[-1]['partial_results_preserved'] is True
        with app.state.product_store.read_db() as db:
            task = db.execute('SELECT status,error_code FROM tasks WHERE session_id=?', (sid,)).fetchone()
            assert task['status'] == 'failed' and task['error_code'] == 'provider_empty_response'


@pytest.mark.parametrize('provider', ['openai_responses', 'anthropic_messages', 'litellm'])
def test_api_visible_first_answer_with_unverified_claim_does_not_restart_generation(connection, mcp, provider):
    manager = configured(replace(connection, driver=provider, protocol=None))
    requests, events, reviews, checkpoints = [], [], [], []
    bound = binding(manager, provider=provider)
    async def review(text):
        reviews.append(text)
        bound['answer_publication_ready'] = False
        return {'decision': 'continue', 'instruction': 'Vérifier la nouvelle affirmation.',
            'pending': [{'kind': 'empirical', 'message': 'Affirmation supplémentaire non vérifiée.'}],
            'pending_count': 1, 'blocking_business': True,
            'business_evidence_fingerprint': 'a' * 64}
    async def save(state):
        checkpoints.append(deepcopy(state))
    bound.update(review_final=review, checkpoint_save=save)
    def transport(request):
        requests.append(request)
        assert len(requests) == 1, 'A published composition must not trigger another model request'
        return httpx.Response(200, json=response(provider, text='Assertion non vérifiée.', response_id='1'))
    async def scenario():
        async def emit(kind, payload):
            events.append((kind, deepcopy(payload)))
            if (kind == 'assistant.message' and payload.get('channel') == 'final'
                    and bound.get('candidate_final_channel') == payload.get('message_id')):
                bound['answer_composition_started'] = True
        engine = APIEngine(manager.profile_for_binding(bound), 'http://localhost/mcp', 'fixture-token', None,
            http_transport=httpx.MockTransport(transport))
        try:
            return await engine.send(bound, 'Question métier.', emit)
        finally:
            await engine.close()
    assert asyncio.run(scenario())['ok']
    assert len(requests) == 1 and reviews == ['Assertion non vérifiée.']
    finals = [payload for kind, payload in events if kind == 'assistant.final']
    assert len(finals) == 1 and finals[0]['methodology_status'] == 'partial'
    assert 'Assertion non vérifiée.' not in finals[0]['text']
    assert not any(kind == 'assistant.candidate.discarded' for kind, _ in events)
    assert checkpoints[-1]['business_answer_draft']['publication_started'] is True


def test_codex_visible_first_answer_with_unverified_claim_does_not_restart_generation(tmp_path, monkeypatch):
    from test_native_context_compaction import _codex_continuation_fixture
    driver, requests, events, original_emit = _codex_continuation_fixture(tmp_path, monkeypatch,
        ['Assertion non vérifiée.'])
    bound = {}
    async def review(text):
        bound['answer_publication_ready'] = False
        return {'decision': 'continue', 'instruction': 'Vérifier la nouvelle affirmation.',
            'pending': [{'kind': 'empirical', 'message': 'Affirmation supplémentaire non vérifiée.'}],
            'pending_count': 1, 'blocking_business': True,
            'business_evidence_fingerprint': 'a' * 64}
    bound['review_final'] = review
    async def scenario():
        async def emit(kind, payload):
            await original_emit(kind, payload)
            if kind == 'assistant.delta' and payload.get('channel') == 'final':
                bound['answer_composition_started'] = True
        try:
            return await driver.send(bound, 'Question métier.', emit)
        finally:
            await driver.close()
    result = asyncio.run(scenario())
    finals = [payload for kind, payload in events if kind == 'assistant.final']
    assert len(finals) == 1 and finals[0]['methodology_status'] == 'partial'
    assert 'Assertion non vérifiée.' not in result['text']
    assert len([value for name, value in requests if name == 'turn/start']) == 1
    assert not any(kind == 'assistant.candidate.discarded' for kind, _ in events)


def test_only_server_admission_marks_the_first_visible_composition(env):
    observations = []
    class AdmittedStream(Providers):
        async def send(self, context, prompt, emit):
            from harness.product.methodology_continuation import confirm_final_channel
            await emit('assistant.candidate.delta', {'message_id': 'private', 'channel': 'final',
                'text': 'Candidat interne.', 'publication_ready': True, 'answer_composition_started': True})
            observations.append(context.get('answer_composition_started', False))
            await context['prepare_answer']()
            assert context['answer_publication_ready'] is True
            await emit('assistant.candidate.delta', {'message_id': 'progress', 'channel': 'final',
                'text': 'Je vais vérifier.', 'candidate_final_channel': 'progress', 'publication_ready': True})
            observations.append(context.get('answer_composition_started', False))
            assert not context.get('methodology_child_barrier_complete')
            await emit('assistant.candidate.promoted', {'message_id': 'progress',
                'channel': 'commentary', 'text': 'Je vais vérifier.'})
            confirm_final_channel(context, 'answer')
            await emit('assistant.candidate.delta', {'message_id': 'answer', 'channel': 'final',
                'text': 'Bonjour.'})
            observations.append(context.get('answer_composition_started', False))
            await emit('assistant.final', {'message_id': 'answer', 'channel': 'final', 'text': 'Bonjour.'})
            return {'ok': True, 'text': 'Bonjour.'}
    config, auth, token = env
    with TestClient(create_product_app(config, authenticator=auth,
            provider_manager=AdmittedStream()), base_url='https://testserver') as client:
        credential = token()
        sid = session(client, credential).json()['id']
        assert client.post(f'/api/v1/sessions/{sid}/messages', headers=headers(credential),
            json={'text': 'Bonjour.', 'idempotency_key': 'one-admitted-stream'}).status_code == 202
        events = wait_for(client, credential, sid,
            lambda values: any(event['type'] == 'task.completed' for event in values))
        assert observations == [False, False, True]
        candidates = [event['payload'] for event in events if event['type'] == 'assistant.candidate.delta']
        assert [payload['publication_ready'] for payload in candidates] == [False, False, True]


@pytest.mark.parametrize('provider', ['openai_responses', 'anthropic_messages', 'litellm'])
def test_api_ready_ambiguous_tool_message_keeps_control_work_before_one_final(connection, mcp, provider):
    manager = configured(replace(connection, driver=provider, protocol=None))
    requests, events, reviews, admitted = [], [], [], []
    bound = binding(manager, provider=provider, answer_publication_ready=True)
    async def review(text):
        reviews.append(text)
        complete = len(reviews) > 1
        bound['answer_publication_ready'] = complete
        return {'decision': 'complete' if complete else 'continue',
            'instruction': 'Terminer le contrôle nécessaire.',
            'pending': [] if complete else [{'kind': 'empirical', 'message': 'Contrôle nécessaire.'}],
            'pending_count': 0 if complete else 1, 'blocking_business': not complete,
            'business_evidence_fingerprint': 'a' * 64}
    bound['review_final'] = review
    texts = ['Je consulte le catalogue.', 'Contrôle nécessaire.', 'Contrôle terminé.', 'Réponse finale vérifiée.']
    def transport(request):
        requests.append(request)
        index = len(requests) - 1
        assert index < 4, 'No extra full composition may be requested'
        return httpx.Response(200, json=response(provider, text=texts[index],
            calls=[('catalog-call', 'harness_capabilities', {})] if index == 0 else [], response_id=str(index)))
    async def scenario():
        async def emit(kind, payload):
            events.append((kind, deepcopy(payload)))
            if kind in {'assistant.candidate.delta', 'assistant.message'}:
                ready = (bound.get('answer_publication_ready') is True
                    and bound.get('candidate_final_channel') == payload.get('message_id'))
                if ready and payload.get('channel') == 'final':
                    bound['answer_composition_started'] = True
                    admitted.append(payload['text'])
            if kind == 'assistant.candidate.promoted':
                assert not bound.get('answer_composition_started')
                bound['answer_publication_ready'] = False
        engine = APIEngine(manager.profile_for_binding(bound), 'http://localhost/mcp', 'fixture-token', None,
            http_transport=httpx.MockTransport(transport))
        try:
            return await engine.send(bound, 'Question métier.', emit)
        finally:
            await engine.close()
    assert asyncio.run(scenario())['ok']
    assert len(requests) == 4
    assert reviews == texts[1:]
    assert admitted == ['Réponse finale vérifiée.']
    promoted = [payload for kind, payload in events if kind == 'assistant.candidate.promoted']
    assert len(promoted) == 1 and promoted[0]['text'] == texts[0]
    finals = [payload for kind, payload in events if kind == 'assistant.final']
    assert len(finals) == 1 and finals[0]['methodology_status'] == 'complete'
    assert finals[0]['text'] == 'Réponse finale vérifiée.'


def test_codex_confirms_explicit_final_phase_before_streaming_its_deltas(tmp_path):
    driver, events = notification_driver(tmp_path)
    async def scenario():
        await driver._notification('item/started', {'item': {
            'id': 'final-stream', 'type': 'agentMessage', 'phase': 'final_answer'}})
        assert driver.binding['candidate_final_channel'] == 'final-stream'
        await driver._notification('item/agentMessage/delta', {'itemId': 'final-stream', 'delta': 'Résultat '})
        assert events == [('assistant.delta', {'message_id': 'final-stream', 'channel': 'final', 'text': 'Résultat '})]
    asyncio.run(scenario())
