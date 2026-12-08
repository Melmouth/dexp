"""Server-owned investigation contracts, independent of providers and sources.

The contract records why work exists and whether it can delay a response. It is
not a second executor and does not turn a model's wording into evidence or a
permission. Authorized capability receipts remain the authority for outcomes.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json


CAPITALIZATION_KINDS = frozenset({
    "annotation_review", "annotation_proposal", "relation_proposal",
})
BUSINESS_KINDS = frozenset({
    "empirical", "population_control", "population_scope", "scope_claim",
    "prior_evidence", "file_scope", "data_observation", "usage_observation", "verification_target",
})


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def partition_work(work, *, capitalization_requested=False, relation_required=None):
    """Separate answer obligations from useful work without dropping either.

    Explicit requests to retain knowledge are deliverables. Otherwise a deposit
    or comparison is proactive work and cannot hold an already supported answer.
    A relationship repair is required only when it still conditions a claim.
    """
    required, advisory = [], []
    for item in work:
        value = deepcopy(item)
        kind = value["kind"]
        necessary = (kind in BUSINESS_KINDS
            or kind in CAPITALIZATION_KINDS and capitalization_requested
            or kind in {"relation_check", "grain_completion"}
            and (relation_required is None or relation_required(value)))
        value["priority"] = "required" if necessary else "useful"
        value["blocking_business"] = necessary and kind not in CAPITALIZATION_KINDS
        value["obligation_id"] = fingerprint([kind, value["key"]])
        value["basis"] = ("requested_knowledge_deliverable" if necessary and kind in CAPITALIZATION_KINDS
            else "required_claim_support" if necessary else "proactive_opportunity")
        (required if necessary else advisory).append(value)
    return required, advisory


def capitalization_state(*, allowed, forbidden, compared, known, work, records, attempts=()):
    """Report an observed disposition; absent offers are not invented novelty."""
    actions = [item for item in work if item["kind"] in CAPITALIZATION_KINDS]
    proposed = []
    failed = []
    for record in records:
        name = record.get("name", "").removeprefix("legacy.")
        if name not in {"doc_add", "km_add", "knowledge.propose", "data.annotate",
                "data.relate", "quality_set_spof"}:
            continue
        result = record.get("result") or {}
        data = result.get("data")
        if result.get("ok") is not True or result.get("error"):
            failed.append(record.get("call_id"))
        elif (isinstance(data, dict) and data.get("id")
                and data.get("status") in {"proposed", "personal", "certified"}):
            proposed.append({"call_id": record.get("call_id"), "id": data["id"],
                "kind": data.get("kind"), "status": data["status"]})
    # A gate may refuse before allocating a runtime call. Those durable attempts
    # are authoritative too; missing call IDs must never erase their outcome.
    by_call = {record.get('call_id'): record for record in records if record.get('call_id')}
    latest = {}
    for attempt in attempts:
        if (isinstance(attempt, dict) and attempt.get('kind') in CAPITALIZATION_KINDS
                and isinstance(attempt.get('key'), str)):
            latest[attempt['key']] = attempt
    dispositions = []
    for key, attempt in latest.items():
        call_id = attempt.get('call_id')
        record = by_call.get(call_id)
        if record is not None:
            # A retained execution receipt takes precedence over its failed
            # delivery. The operation must not be replayed as a failed write.
            result = record.get('result') or {}
            outcome = 'completed' if result.get('ok') is True and not result.get('error') else 'failed'
            data = result.get('data')
            if (outcome == 'completed' and isinstance(data, dict)
                    and 'comparison_required' in {data.get('status'), data.get('outcome')}):
                outcome = 'awaiting_comparison'
        elif attempt.get('status') == 'started':
            outcome = 'reconciliation_required'
        elif attempt.get('status') == 'failed':
            outcome = ('admission_refused' if attempt.get('handler_executed') is False
                else 'reconciliation_required')
        elif attempt.get('kind') in {'annotation_proposal', 'relation_proposal'}:
            # A coordinator completion alone cannot prove a retained mutation
            # after recovery or a change in evidence visibility.
            outcome = 'reconciliation_required'
        else:
            outcome = attempt.get('status')
        dispositions.append({'key': key, 'kind': attempt['kind'],
            'obligation': attempt.get('obligation'), 'status': outcome,
            'error_code': attempt.get('error_code') if outcome != 'completed' else None,
            'call_id': call_id or None, 'run_id': attempt.get('run_id') or None,
            'handler_executed': attempt.get('handler_executed'),
            'automatic_retry': False})
    outcomes = {item['status'] for item in dispositions}
    status = ("forbidden_by_request" if forbidden else "not_authorized" if not allowed
        else "reconciliation_required" if 'reconciliation_required' in outcomes
        else "failed" if failed or 'failed' in outcomes
        else "admission_refused" if 'admission_refused' in outcomes else
        "awaiting_comparison" if 'awaiting_comparison' in outcomes or any(item["kind"] == "annotation_review" for item in actions)
        else "prepared" if actions else "proposed" if proposed else "existing" if known
        else "no_durable_novelty" if compared else "not_applicable")
    return {"status": status, "comparison_observed": bool(compared),
        "proposals": proposed, "failed_call_ids": [value for value in failed if value],
        "attempts": dispositions,
        "pending_obligation_ids": [item["obligation_id"] for item in actions],
        "human_acceptance": False, "automatic_certification": False}


def build_plan(*, request, intent, scope, required, advisory, coverage, coverage_support,
               period_coverage, file_coverage, data_coverage, population_coverage,
               capitalization, decision, previous=None, records=(), candidate=""):
    """Build a stable, persistable projection of the current authoritative review.

    Repeated review and transport timestamps do not create a new plan revision.
    Changed coverage or source-backed work does. Complete means the request's
    declared obligations are discharged, not a certificate of business truth.
    """
    from .investigation_deliverables import deliverable_goals, prerequisite_graph
    inputs, dependencies = prerequisite_graph([*required, *advisory])
    def node(item):
        return {"id": item["obligation_id"], "kind": item["kind"], "key": item["key"],
            "priority": item["priority"], "basis": item["basis"],
            "status": "unavailable" if item["blocked"] else "pending",
            "blocking_business": item["blocking_business"],
            "reason_codes": list(item.get("reasons", ())),
            "actions": deepcopy(item.get("actions", ())),
            "available_tools": list(item.get("available_tools", ())),
            "requires_arguments": list(item.get("requires_arguments", ())),
            "candidate_reference": deepcopy(item.get("candidate_reference")),
            "scope": deepcopy(item.get("scope")),
            "dependencies": dependencies[item["obligation_id"]],
        }

    goals = [{"id": "claim:" + name, "kind": name,
        "status": "supported" if coverage.get(name) else "unresolved",
        "evidence": deepcopy(coverage_support.get(name, []))}
        for name in intent.get("requested_claims", ())]
    if intent.get("empirical_required") and not any(goal["kind"] == "observation" for goal in goals):
        goals.insert(0, {"id": "claim:observation", "kind": "observation",
            "status": "supported" if coverage.get("observation") else "unresolved",
            "evidence": deepcopy(coverage_support.get("observation", []))})
    goals.extend(deliverable_goals(intent, records, candidate))
    body = {
        "schema_version": 1,
        "request_sha256": hashlib.sha256(request.encode()).hexdigest(),
        "authority": "authenticated_request_and_authorized_receipts",
        "request": request,
        "kind": intent.get("kind", "unknown"),
        "scope": deepcopy(scope),
        "period": deepcopy((intent.get("analytical_contract") or {}).get("period", {})),
        "question": {"text": request, "authority": "authenticated_user_request",
            "semantic_decomposition": "orchestrator_responsibility",
            "semantic_completeness_certified": False},
        "goals": goals,
        "inputs": inputs,
        "deliverables_complete": bool(intent.get("requested_deliverables")) and all(
            goal["status"] in {"published", "source_material_observed", "present_in_candidate"}
            for goal in goals if goal["id"].startswith("deliverable:")),
        "required": [node(item) for item in required],
        "opportunities": [node(item) for item in advisory],
        "coverage": deepcopy(coverage),
        "period_coverage": deepcopy(period_coverage),
        "file_coverage": deepcopy(file_coverage),
        "data_coverage": deepcopy(data_coverage),
        "population_coverage": deepcopy(population_coverage),
        "capitalization": deepcopy(capitalization),
        "readiness_scope": "bounded_necessary_investigation",
        "readiness": "ready" if decision == "complete" else "limited" if decision == "partial" else "collecting",
        "answer_composition_allowed": decision in {"complete", "partial"},
        "business_correctness_certified": False,
    }
    digest = fingerprint(body)
    revision = 1
    if isinstance(previous, dict) and previous.get("request_sha256") == body["request_sha256"]:
        prior_revision = previous.get("revision")
        if type(prior_revision) is int and prior_revision > 0:
            revision = prior_revision + int(previous.get("fingerprint") != digest)
    return {**body, "revision": revision, "fingerprint": digest}
