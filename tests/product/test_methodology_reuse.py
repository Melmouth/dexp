"""A synthesis reuses authorized observations; it never manufactures freshness."""

import asyncio
from copy import deepcopy

import pytest

from harness.core import Capability, Result, Runtime, StoreError
from harness.core.semantics import CapabilitySemantics
from harness.product.context_history import build_anchor
from harness.product.methodology_continuation import review_candidate
from harness.product.methodology_intent import classify_intent
from harness.product.methodology_reuse import AUTHORITY
from harness.product.methodology_review import MethodologyReview
from test_context_broker import binding_context, create_broker, register_receipt, rig  # noqa: F401
from test_methodology_review import MemoryStore, TOOLS, record, statement

SUMMARY = "Les commandes de juin représentent 95 : 50 + 45. Une jointure incomplète les porte à 195 ; ce risque de double comptage impose les conditions complètes."
QUESTION = "Résume les conséquences pour le reporting, sur le même périmètre."


def prior(value):
    return {
        **deepcopy(value),
        "reuse_context": {"schema_version": 1, "authority": AUTHORITY, "source_reexecuted": False},
    }


def june():
    return prior(
        statement(
            "SELECT SUM(amount) FROM main.orders WHERE order_date>='2026-06-01' AND order_date<'2026-07-01'"
        )
    )


def review(question, records):
    return MethodologyReview(
        MemoryStore(), {"session_id": "session", "task_id": "task", "user_id": "alice"}, question
    ).evaluate(records, available_tools=TOOLS, candidate=SUMMARY)


@pytest.mark.parametrize(
    "question",
    [
        QUESTION,
        "Récapitule les constats sur le même périmètre.",
        "Reformule les conclusions précédentes.",
        "Fais une synthèse sur la même portée.",
        "Summarize the reporting consequences, on the same scope.",
        "Restate the previous findings.",
        "Rephrase the established conclusions.",
    ],
)
def test_synthesis_keeps_existing_figures_and_does_not_demand_new_measurements(question):
    intent = classify_intent(question)
    assert intent["reuse_requested"] and not intent["empirical_required"]
    value = review(question, [june()])
    assert value["decision"] == "complete", value
    assert not value["state"]["empirical_required"]
    assert value["state"]["reuse_of_prior_findings"]["satisfied"]
    assert not value["state"]["reuse_of_prior_findings"]["new_measurement"]
    assert not value["pending"]

    async def scenario():
        verdict = await review_candidate({"review_final": lambda text: review(question, [june()])}, SUMMARY)
        assert verdict["decision"] == "complete"  # The native/API repair loop must preserve this candidate.

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "question",
    [
        "Résume les conséquences sur le même périmètre pour juillet 2026.",
        "Summarize the consequences on the same scope for July 2026.",
        "Résume les conséquences, mais combien de commandes restent impayées ?",
        "Résume et actualise les montants sur le même périmètre.",
        "Summarize and recalculate the amounts for the same scope.",
        "Résume le montant moyen sur le même périmètre.",
    ],
)
def test_new_window_metric_or_fresh_check_cannot_reuse_an_inapplicable_sum(question):
    value = review(question, [june()])
    assert value["decision"] != "complete", value
    assert value["state"]["empirical_required"]


def test_same_explicit_period_can_reuse_its_real_measure_without_a_new_query():
    value = review("Résume les montants déjà vérifiés en juin 2026.", [june()])
    assert value["decision"] == "complete" and not value["state"]["empirical_required"]


def test_documentary_synthesis_retains_its_explicit_no_measurement_boundary():
    question="Résume le SQL déjà consulté en juin 2026, SQL uniquement."
    observed=prior(record('etl_get_sql',data={'sql':'SELECT amount FROM main.orders'}))
    value=MethodologyReview(MemoryStore(),{'session_id':'s','task_id':'t','user_id':'alice'},question).evaluate(
        [observed],available_tools=TOOLS,candidate='Le SQL consulté déclare la lecture des montants des commandes.')
    assert value['decision']=='complete' and not value['state']['empirical_required']


@pytest.mark.parametrize("records", [[], [statement("SELECT SUM(amount) FROM main.orders")]])
def test_plain_reference_or_unmarked_result_is_not_prior_observation_authority(records):
    value = review(QUESTION, records)
    assert value["decision"] != "complete"
    assert value["blocking_business"] is True
    assert any(item["kind"] == "prior_evidence" for item in value["pending"])
    assert not value["state"]["empirical_required"]


def test_post_restart_broker_reauthorizes_real_old_receipt_and_revocation_removes_support(rig):
    r = rig
    calls = []
    semantic = CapabilitySemantics(
        role="measurement",
        family="data",
        supports=("observation", "amount"),
        observation_adapter="structured",
        output_contract="fixture.amount@1",
    )

    def measured(arguments, context):
        calls.append(1)
        return Result(
            data={
                "observation": {
                    "schema_version": 1,
                    "measured": True,
                    "subjects": ["data://qa/main/orders"],
                    "measures": [{"kind": "amount", "value": 95, "operation": "sum"}],
                    "periods": [{"start": "2026-06-01", "end": "2026-07-01", "end_exclusive": True}],
                }
            },
            methodology={"phase": "observation", "capability_semantics": semantic.describe()},
        )

    r.runtime.registry.register(Capability("example.amount", "Measured sum", measured, semantics=semantic))
    receipt = register_receipt(
        r.store, r.config, r.runtime, r.binding, capability="example.amount", arguments={}
    )
    r.store.task_state(r.task["id"], "completed")
    task, _ = r.store.create_task(r.session, QUESTION, "summary", per_user=20, total=20)
    binding = binding_context(r.store, r.store.binding(task["binding_id"]) | {"task_id": task["id"]})
    binding.update(
        methodology_intent=classify_intent(QUESTION),
        current_user_request=QUESTION,
        context_anchor=build_anchor(
            [{"role": "user", "text": "Quel montant en juin 2026 ?"}, {"role": "assistant", "text": SUMMARY}],
            QUESTION,
        ),
    )
    registry = r.runtime.registry
    r.runtime.store.close()
    restored = Runtime(registry, r.tmp_path / "journal.sqlite3", grants=("read",))
    restored.data_service = r.runtime.data_service
    broker = create_broker(r.store, r.config, restored)

    async def scenario():
        try:
            await broker.prepare_model_context(binding)
            observations = broker.methodology_snapshot(binding)
            assert [item["call_id"] for item in observations if item.get("reuse_context")] == [
                receipt.call_id
            ]
            value = MethodologyReview(MemoryStore(), binding, QUESTION).evaluate(
                observations, available_tools=TOOLS, candidate=SUMMARY
            )
            assert value["decision"] == "complete", value
            assert value["state"]["reuse_of_prior_findings"]["references"][0]["call_id"] == receipt.call_id
            assert calls == [1]
            # An older reference outside the bounded anchor can be read by its
            # exact journal reference. That read does not become a new measure.
            binding["context_evidence_references"] = []
            token = broker.bindings[broker._key(binding)]
            scoped = broker.identities[token]["result_delivery"].runtime
            register_receipt(
                r.store,
                r.config,
                scoped,
                binding,
                capability="harness.read_result",
                arguments={"result_id": receipt.call_id, "path": "/data"},
            )
            reread = broker.methodology_snapshot(binding)
            assert review(QUESTION, reread)["decision"] == "complete"
            assert calls == [1]
            r.store.revoke("alice")
            with pytest.raises(StoreError) as denied:
                broker.methodology_snapshot(binding)
            assert denied.value.code == "identity_expired"
            assert calls == [1]
        finally:
            await broker.close()
            restored.store.close()

    asyncio.run(scenario())
