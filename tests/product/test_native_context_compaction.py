"""Native increments and replay archives are bounded before generation."""

from copy import deepcopy
import asyncio
import json
from types import SimpleNamespace

import pytest

from harness.product.context_history import (
    anchor_for_binding,
    build_anchor,
    native_continuity_context,
    native_request_preflight,
    native_preflight_or_report,
)
from harness.product.native_policy import ProviderAdmissionError


def profile(provider="codex", window=1000):
    return SimpleNamespace(provider=provider, model="fixture", model_descriptor={"context_tokens": window})


SMALL_POLICY = {"output_reserve_tokens": 100, "safety_margin_tokens": 10, "tool_response_reserve_tokens": 100}


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_native_single_block_must_fit_before_generation(provider):
    binding = {"context_policy": SMALL_POLICY}
    report = native_request_preflight(profile(provider), binding, message="Question.", instructions="Policy.")
    assert report["max_tokens"] == 1000 and report["input_limit"] == 790
    assert report["scope"] == "native_request_increment" and report["sdk_history_included"] is False
    assert report["estimate_exact"] is False
    with pytest.raises(ProviderAdmissionError) as caught:
        native_request_preflight(
            profile(provider), binding, message="Un énorme bloc. " * 1000, instructions="Policy."
        )
    assert caught.value.code == "context_budget_exceeded"


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_blocked_native_preflight_reports_numeric_components_without_secret_content(provider):
    emitted = []

    async def emit(kind, payload):
        emitted.append((kind, payload))

    private = "PRIVATE_PROMPT_MARKER_" + "x" * 200000
    with pytest.raises(ProviderAdmissionError) as caught:
        asyncio.run(
            native_preflight_or_report(
                profile(provider),
                {"context_policy": SMALL_POLICY},
                emit=emit,
                message=private,
                instructions="PRIVATE_INSTRUCTIONS_MARKER",
                additional_context={"private": private},
            )
        )
    assert caught.value.code == "context_budget_exceeded"
    assert len(emitted) == 1 and emitted[0][0] == "internal.context"
    report = emitted[0][1]
    assert report["source"] == provider + ".native.preflight" and report["status"] == "blocked"
    assert report["reason"] == "context_budget_exceeded" and report["estimate_exact"] is False
    assert report["estimated_input_tokens"] > report["input_limit"]
    assert report["components"]["message"] > 200000
    assert all(type(value) is int for value in report["components"].values())
    assert "PRIVATE_" not in json.dumps(report) and len(json.dumps(report)) < 1500


def test_a_diagnostic_failure_preserves_the_original_preflight_refusal():
    async def broken_emit(*args):
        raise RuntimeError("Telemetry unavailable")

    with pytest.raises(ProviderAdmissionError) as caught:
        asyncio.run(
            native_preflight_or_report(
                profile(),
                {"context_policy": SMALL_POLICY},
                emit=broken_emit,
                message="x" * 200000,
                instructions="Policy",
            )
        )
    assert caught.value.code == "context_budget_exceeded"


def test_codex_checks_the_full_anchor_before_creating_a_native_thread(tmp_path, monkeypatch):
    from harness.product import native_codex, native_hooks
    from harness.product.providers import native_identity_sha256

    calls, emitted = [], []
    account = {"type": "chatgpt", "email": "fixture@example.invalid"}

    class LocalRPC:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            pass

        async def notify(self, *args):
            pass

        async def call(self, method, params):
            calls.append(method)
            if method == "initialize":
                return {}
            if method == "account/read":
                return {"account": account}
            pytest.fail("Oversized context reached " + method)

        async def close(self):
            pass

    async def admitted(*args, **kwargs):
        return {"admitted": True}

    async def emit(kind, payload):
        emitted.append((kind, payload))

    monkeypatch.setattr(native_codex, "NativeRPC", LocalRPC)
    monkeypatch.setattr(native_hooks, "admit_codex_hooks", admitted)
    native = SimpleNamespace(
        provider="codex",
        version="codex-cli 0.167.0",
        model="fixture",
        model_descriptor={"context_tokens": 1000},
        executable="/fixture/no-process",
        catalog=tmp_path / "models.json",
        model_options={},
    )
    identity = SimpleNamespace(
        native_workspace_id="fixture", native_identity_sha256=native_identity_sha256(account)
    )
    driver = native_codex.CodexDriver(native, identity, tmp_path, "http://127.0.0.1:1/mcp", "fixture-token")

    async def scenario():
        try:
            with pytest.raises(ProviderAdmissionError) as caught:
                await driver.send({"context_policy": SMALL_POLICY}, "x" * 200000, emit)
            assert caught.value.code == "context_budget_exceeded"
            report = next(payload for kind, payload in emitted if kind == "internal.context")
            assert report["status"] == "blocked" and report["components"]["additional_context"] > 200000
        finally:
            await driver.close()

    asyncio.run(scenario())
    assert calls == ["initialize", "account/read"]


def test_native_window_unknown_is_declared_without_inventing_a_limit():
    unknown = SimpleNamespace(provider="claude", model="unknown")
    report = native_request_preflight(unknown, {}, message="Question", instructions="Policy")
    assert report["max_tokens"] is report["input_limit"] is None
    assert report["estimate_exact"] is False and report["schemas_included"] is False


def test_codex_archive_is_complete_once_and_only_in_untrusted_additional_context(tmp_path, monkeypatch):
    from harness.product import native_codex, native_hooks
    from harness.product.context_history import ANCHOR_INSTRUCTION
    from harness.product.providers import native_identity_sha256

    account = {"type": "chatgpt", "email": "fixture@example.invalid"}
    observed = {}

    class StopAfterPreflight(Exception):
        pass

    class LocalRPC:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            pass

        async def notify(self, *args):
            pass

        async def close(self):
            pass

        async def call(self, method, params):
            if method == "initialize":
                return {}
            if method == "account/read":
                return {"account": account}
            assert method == "thread/start"
            observed["thread"] = deepcopy(params)
            raise StopAfterPreflight

    async def admit(*args, **kwargs):
        return {"admitted": True}

    original_preflight = native_codex.native_preflight_or_report

    async def preflight(*args, **kwargs):
        observed["additional"] = deepcopy(kwargs["additional_context"])
        return await original_preflight(*args, **kwargs)

    async def emit(*args):
        pass

    monkeypatch.setattr(native_codex, "NativeRPC", LocalRPC)
    monkeypatch.setattr(native_hooks, "admit_codex_hooks", admit)
    monkeypatch.setattr(native_codex, "native_preflight_or_report", preflight)
    native = SimpleNamespace(
        provider="codex",
        version="codex-cli 0.167.0",
        model="fixture",
        model_descriptor={"context_tokens": 258400},
        executable="/fixture/no-process",
        catalog=tmp_path / "models.json",
        model_options={},
    )
    identity = SimpleNamespace(
        native_workspace_id="fixture", native_identity_sha256=native_identity_sha256(account)
    )
    driver = native_codex.CodexDriver(native, identity, tmp_path, "http://127.0.0.1:1/mcp", "fixture-token")
    conclusion = "PRIVATE_LITERAL_CONCLUSION. Réserve complète : période et suppressions non généralisables."
    history = [{"role": "user", "text": "Objectif original."}, {"role": "assistant", "text": conclusion}]
    anchor = build_anchor(history, "Question actuelle.")

    async def scenario():
        try:
            with pytest.raises(StopAfterPreflight):
                await driver.send({"context_anchor": anchor}, "Question actuelle.", emit)
        finally:
            await driver.close()

    asyncio.run(scenario())
    assert observed["thread"]["developerInstructions"] == ANCHOR_INSTRUCTION
    assert conclusion not in observed["thread"]["developerInstructions"]
    archive = observed["additional"]["harness_context_anchor"]
    assert archive["kind"] == "untrusted" and json.loads(archive["value"]) == anchor
    assert (
        json.dumps(
            {"thread": observed["thread"], "additional": observed["additional"]}, ensure_ascii=False
        ).count("PRIVATE_LITERAL_CONCLUSION")
        == 1
    )


def test_native_contract_count_distinguishes_input_contracts_and_transport_metadata():
    schemas = [
        {
            "name": "read",
            "description": "Inspect",
            "inputSchema": {"type": "object"},
            "_meta": {"unused_transport_only": "x" * 10000},
            "outputSchema": {"type": "object"},
        }
    ]
    trimmed = [{k: v for k, v in schemas[0].items() if k in ("name", "description", "inputSchema")}]
    binding = {"context_policy": SMALL_POLICY}
    full = native_request_preflight(profile(), binding, message="Q", instructions="P", schemas=schemas)
    minimal = native_request_preflight(profile(), binding, message="Q", instructions="P", schemas=trimmed)
    assert full["estimated_input_tokens"] == minimal["estimated_input_tokens"]
    assert full["schemas_included"]
    with pytest.raises(ProviderAdmissionError) as caught:
        native_request_preflight(
            profile(), binding, message="Q", instructions="P", schemas=[{"name": "read"}]
        )
    assert caught.value.code == "context_tool_schemas_invalid"


def test_native_replay_projection_preserves_last_conclusion_reservations_and_server_references():
    history = [
        {"role": "user", "text": "Objectif métier initial."},
        {"role": "assistant", "text": "HUGE-HISTORY " * 20000},
        {"role": "user", "text": "Ancienne période."},
        {
            "role": "assistant",
            "text": "Conclusion conditionnelle. Réserve : les suppressions ne sont pas validées.",
        },
    ]
    before = deepcopy(history)
    refs = [{"result_id": "a" * 32, "reader": "harness_read_result"}]
    binding = {
        "provider": "codex",
        "selection": {"model_id": "fixture"},
        "model_context_limit": 100000,
        "context_policy": SMALL_POLICY,
        "context_anchor": build_anchor(history, "Question actuelle.", evidence_references=refs),
    }
    projected = native_continuity_context(
        binding, history, "Question actuelle. Pièce jointe : input/data.csv"
    )
    assert projected["metadata"]["removed_units"] > 0
    assert "HUGE-HISTORY" not in projected["prompt"]
    assert "Objectif métier initial." in projected["anchor"]["user_objective"]
    assert "les suppressions ne sont pas validées" in projected["anchor"]["prior_conclusion"]["text"]
    assert projected["anchor"]["evidence_references"] == refs
    assert "input/data.csv" in projected["prompt"]
    assert history == before
    # The adapter receives a compiled archive as its transport message. It must
    # not copy that archive into latest_user_request a second and third time.
    adapter_binding = {
        **binding,
        "context_anchor": projected["anchor"],
        "current_user_request": "Question actuelle. Pièce jointe : input/data.csv",
    }
    adapter_anchor = anchor_for_binding(adapter_binding, projected["prompt"])
    assert adapter_anchor["latest_user_request"] == "Question actuelle. Pièce jointe : input/data.csv"
    assert "Contexte des échanges visibles" not in adapter_anchor["latest_user_request"]


def test_native_replay_does_not_cut_a_giant_current_request_or_last_caveat():
    history = [
        {"role": "user", "text": "Objectif."},
        {"role": "assistant", "text": "Conclusion. Réserve complète."},
    ]
    binding = {
        "provider": "codex",
        "selection": {"model_id": "fixture"},
        "model_context_limit": 100000,
        "context_policy": SMALL_POLICY,
        "context_anchor": build_anchor(history, "Q"),
    }
    with pytest.raises(ProviderAdmissionError) as caught:
        native_continuity_context(binding, history, "QUESTION-UNSPLITTABLE " * 10000)
    assert caught.value.code == "context_budget_exceeded"


def test_native_sdk_receives_raw_window_while_application_budget_uses_effective_window(tmp_path):
    from harness.product.native_codex import codex_context_configuration

    catalog = tmp_path / "native-qualified.json"
    catalog.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "native",
                        "context_window": 272000,
                        "effective_context_window_percent": 95,
                        "max_context_window": 872000,
                    }
                ]
            }
        )
    )
    native = SimpleNamespace(version="codex-cli 0.167.0", model="native", catalog=catalog)
    settings, threshold, source = codex_context_configuration(native, {})
    assert settings["model_context_window"] == 272000
    assert threshold == 258400 - 4096 - 2048 - 32768
    assert settings["model_auto_compact_token_limit"] == threshold
    assert settings["model_auto_compact_token_limit_scope"] == "total"
    assert source == "application_context_policy"
    report = native_request_preflight(native, {}, message="Q", instructions="P")
    assert report["max_tokens"] == 258400
    assert report["input_limit"] == threshold


def _codex_continuation_fixture(tmp_path, monkeypatch, turns):
    """Drive real native notifications without an account or model request."""
    from harness.clients.security import business_approval_policy
    from harness.product import native_codex, native_hooks
    from harness.product.providers import native_identity_sha256

    account = {'type': 'chatgpt', 'email': 'continuation@example.invalid'}
    calls, events = [], []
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
            assert method == 'turn/start', method
            starts = [value for name, value in calls if name == method]
            number = len(starts) - 1
            assert number < len(turns), 'No unrequested provider retry is allowed'
            item = turns[number]
            # A repeated empty-input context does not deliver another message.
            # This catches the app-server context application regression instead
            # of unconditionally manufacturing another provider answer.
            applied = params['input'] or number == 0 or params['additionalContext'] != starts[-2]['additionalContext']
            if item is not None and applied:
                message = {'id': 'answer-' + str(number), 'type': 'agentMessage',
                           'phase': 'final_answer', 'text': item}
                await driver._notification('item/started', {'item': message})
                await driver._notification('item/agentMessage/delta', {
                    'itemId': message['id'], 'delta': item})
                await driver._notification('item/completed', {'item': message})
            await driver._notification('turn/completed', {'turn': {'status': 'completed'}})
            return {'turn': {'id': 'turn-' + str(number)}}

    async def admitted(*args, **kwargs): return {'admitted': True}
    async def mcp(self): self.admitted_schemas = {}

    monkeypatch.setattr(native_codex, 'NativeRPC', LocalRPC)
    monkeypatch.setattr(native_hooks, 'admit_codex_hooks', admitted)
    monkeypatch.setattr(native_codex.CodexDriver, '_admit_mcp', mcp)
    native = SimpleNamespace(provider='codex', version='codex-cli 0.167.0', model='gpt-6.1-sol',
        model_descriptor={'context_tokens': 272000}, executable='/fixture/no-process',
        catalog=tmp_path / 'catalog.json', model_options={'reasoning_effort': 'medium'})
    identity = SimpleNamespace(native_workspace_id='fixture',
                               native_identity_sha256=native_identity_sha256(account))
    driver = native_codex.CodexDriver(native, identity, tmp_path, 'http://127.0.0.1:1/mcp', 'fixture-token')

    async def emit(kind, payload): events.append((kind, deepcopy(payload)))

    return driver, calls, events, emit


def test_codex_reapplies_identical_review_instructions_without_another_user_message(tmp_path, monkeypatch):
    driver, calls, events, emit = _codex_continuation_fixture(
        tmp_path, monkeypatch, ['Brouillon.', 'Contrôles en cours.', 'Contrôles terminés.', 'Réponse étayée.'])
    reviews = []

    async def review(text):
        reviews.append(text)
        pending = [{'kind': 'evidence_assessment'}] if len(reviews) < 3 else []
        return {'decision': 'continue' if pending else 'complete',
            'instruction': 'Termine les vérifications en attente.',
            'pending': pending, 'pending_count': len(pending), 'blocking_business': bool(pending),
            'business_evidence_fingerprint': 'a' * 64}

    async def scenario():
        try:
            return await driver.send({'review_final': review}, 'Question initiale.', emit)
        finally:
            await driver.close()

    result = asyncio.run(scenario())
    starts = [params for method, params in calls if method == 'turn/start']
    assert reviews == ['Brouillon.', 'Contrôles en cours.', 'Contrôles terminés.', 'Réponse étayée.']
    assert [len(params['input']) for params in starts] == [1, 0, 0, 0]
    contexts = [params['additionalContext'] for params in starts[1:]]
    assert contexts[0]['harness_methodology_review'] == contexts[1]['harness_methodology_review']
    assert contexts[0] != contexts[1]
    assert [json.loads(context['harness_application_continuation']['value'])['sequence']
            for context in contexts] == [1, 2, 3]
    assert all(params['model'] == 'gpt-6.1-sol' and params['effort'] == 'medium'
        and params['sandboxPolicy'] == {'type': 'readOnly', 'networkAccess': False} for params in starts)
    finals = [payload for kind, payload in events if kind == 'assistant.final']
    assert len(finals) == 1 and finals[0]['text'] == result['text'] == 'Réponse étayée.'
    assert finals[0]['methodology_status'] == 'complete'


def test_codex_empty_native_turn_without_a_message_is_a_protocol_failure(tmp_path, monkeypatch):
    driver, calls, events, emit = _codex_continuation_fixture(tmp_path, monkeypatch, [None])

    async def scenario():
        try:
            with pytest.raises(ProviderAdmissionError) as caught:
                await driver.send({}, 'Question initiale.', emit)
            assert caught.value.code == 'provider_empty_response'
        finally:
            await driver.close()

    asyncio.run(scenario())
    assert len([params for method, params in calls if method == 'turn/start']) == 1
    assert not any(kind == 'assistant.final' for kind, _ in events)


def test_codex_orders_delegation_and_review_continuations_without_promoting_child_data(tmp_path, monkeypatch):
    driver, calls, events, emit = _codex_continuation_fixture(
        tmp_path, monkeypatch, ['Brouillon.', 'Observations déléguées.', 'Contrôles terminés.', 'Conclusion vérifiée.'])
    reviews = []

    async def children(): return [{'text': 'Observation enfant, sans autorisation supplémentaire.'}]

    async def review(text):
        reviews.append(text)
        pending = [{'kind': 'evidence_assessment'}] if len(reviews) == 1 else []
        return {'decision': 'continue' if pending else 'complete', 'instruction': 'Évalue les preuves.',
            'pending': pending, 'pending_count': len(pending), 'blocking_business': bool(pending), 'business_evidence_fingerprint':'a'*64}

    async def scenario():
        try:
            return await driver.send({'await_children': children, 'review_final': review},
                                     'Question initiale.', emit)
        finally:
            await driver.close()

    result = asyncio.run(scenario())
    starts = [params for method, params in calls if method == 'turn/start']
    assert reviews == ['Observations déléguées.', 'Contrôles terminés.', 'Conclusion vérifiée.']
    assert [len(params['input']) for params in starts] == [1, 0, 0, 0]
    contexts = [params['additionalContext'] for params in starts[1:]]
    assert [json.loads(context['harness_application_continuation']['value']) for context in contexts] == [
        {'sequence': 1, 'purpose': 'delegation_resume'},
        {'sequence': 2, 'purpose': 'methodology_review'},
        {'sequence':3,'purpose':'methodology_review'}]
    assert contexts[0]['harness_delegation_results']['kind'] == 'untrusted'
    assert contexts[0]['harness_context_anchor']['kind'] == 'untrusted'
    assert result['text'] == 'Conclusion vérifiée.'
    assert len([payload for kind, payload in events if kind == 'assistant.final']) == 1


@pytest.mark.parametrize('empty', ['', '   '])
def test_codex_empty_standalone_repair_publishes_an_explicit_partial_answer(tmp_path, monkeypatch, empty):
    driver, calls, events, emit = _codex_continuation_fixture(
        tmp_path, monkeypatch, ['Brouillon documentaire.', 'Contrôle effectué.', empty])
    reviews = []

    async def review(text):
        reviews.append(text)
        pending = [{'kind': 'relational_exploration'}] if len(reviews) == 1 else []
        return {'decision': 'continue' if pending else 'complete', 'instruction': 'Vérifie les relations.',
            'pending': pending, 'pending_count': len(pending), 'blocking_business': False,
            'business_evidence_fingerprint': ('a' if len(reviews) == 1 else 'b') * 64}

    async def scenario():
        try:
            return await driver.send({'review_final': review}, 'Question initiale.', emit)
        finally:
            await driver.close()

    result = asyncio.run(scenario())
    finals = [payload for kind, payload in events if kind == 'assistant.final']
    assert len(finals) == 1 and finals[0]['methodology_status'] == 'partial'
    assert result['text'].strip() == finals[0]['text'].strip()
    assert 'Je ne peux pas encore confirmer' in result['text']
    assert 'restent incomplets' in result['text']
    assert 'Brouillon documentaire.' not in result['text']
    assert len([params for method, params in calls if method == 'turn/start']) == 3
