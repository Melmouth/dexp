"""Historical support is reauthorized evidence, never a new source measurement."""

from __future__ import annotations

from harness.compat.semantics import resolve
from .analytical_contract import period_matches, period_windows, result_observation

AUTHORITY = "current_server_authorized_journal"


def is_prior_observation(record):
    context = record.get("reuse_context") if isinstance(record, dict) else None
    return (
        isinstance(context, dict)
        and context.get("schema_version") == 1
        and context.get("authority") == AUTHORITY
        and context.get("source_reexecuted") is False
    )


def prior_support(records, intent, statement_shape):
    """Match requested historical measure/window against canonical server facts.

    Plain assistant prose, a reference string and an unverified candidate are
    not observations. These records come from the broker's current ACL reader.
    They never enter this turn's empirical coverage or capitalization workflow.
    """
    facts = []
    references = []
    documentary = intent.get("reuse_requires_measurement") is False
    for record in records:
        if not is_prior_observation(record):
            continue
        result = record.get("result") or {}
        if result.get("ok") is not True or result.get("error"):
            continue
        metadata = result.get("methodology") or {}
        data = result.get("data")
        if isinstance(data, dict) and (data.get("executed") is False or data.get("error")):
            continue
        semantic = resolve(record["name"], metadata.get("capability_semantics"))
        before = len(facts)
        if documentary:
            if semantic.role in {"metadata", "knowledge_read", "measurement"} and not semantic.discovery_only:
                facts.append({"periods": [], "supports": {"observation"}})
        elif metadata.get("phase") == "observation" and "observation" in semantic.supports:
            if semantic.observation_adapter == "sql":
                for statement in (metadata.get("review") or {}).get("statement_observations", ()):
                    item = statement_shape(record, statement) if isinstance(statement, dict) else None
                    if item:
                        supported = {"observation"}
                        if intent.get("amount_operation", "sum") in item.get("column_aggregates", ()):
                            supported.add("amount")
                        if "count" in item.get("aggregates", ()):
                            supported.add("count")
                        if item.get("relational") and (item.get("aggregates") or item.get("has_null_test")):
                            supported.update(("relation_effects", "transformation_effects"))
                        facts.append({"periods": item["periods"], "supports": supported})
            elif semantic.observation_adapter in {"structured", "document"}:
                observed = result_observation(semantic, data)
                if observed.get("measured"):
                    supported = {"observation"}
                    for measure in observed.get("measures", ()):
                        kind = measure.get("kind")
                        if kind == "amount" and measure.get("operation") != intent.get(
                            "amount_operation", "sum"
                        ):
                            continue
                        if kind == "count" and measure.get("population_complete") is not True:
                            continue
                        supported.add(kind)
                    facts.append({"periods": observed.get("periods", []), "supports": supported})
            elif semantic.role == "measurement":
                # Profiling counts and freshness are observations, not sums.
                facts.append(
                    {
                        "periods": [],
                        "supports": {
                            "observation",
                            *(
                                claim
                                for claim in semantic.supports
                                if claim in {"count", "freshness", "quality"}
                            ),
                        },
                    }
                )
        if len(facts) > before:
            references.append(
                {
                    "call_id": record.get("call_id"),
                    "evidence_ids": result.get("evidence_ids", []),
                    "capability": record["name"],
                }
            )
    required = (
        {"observation", *(intent.get("requested_claims") or ())} if not documentary else {"observation"}
    )
    period = intent.get("analytical_contract", {}).get("period", {})
    windows = period_windows(period) if intent.get("period_required") and not documentary else [None]
    coverage = {
        claim: bool(windows)
        and all(
            any(
                claim in fact["supports"] and (window is None or period_matches(window, fact["periods"]))
                for fact in facts
            )
            for window in windows
        )
        for claim in required
    }
    return {
        "schema_version": 1,
        "available": bool(facts),
        "satisfied": bool(facts) and all(coverage.values()),
        "coverage": coverage,
        "references": references[:128],
        "authority": AUTHORITY,
        "source_reexecuted": False,
        "new_measurement": False,
        "freshness_rechecked": False,
    }
