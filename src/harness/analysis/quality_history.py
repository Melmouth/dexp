"""Authorized historical relationship observations, distinct from current measures."""

from __future__ import annotations

from dataclasses import asdict

from .quality import ReferentialInput


def relationship_history(service, resource, engine, *, limit=100):
    """Read existing evidence without triggering new checks or assuming freshness."""
    records, truncated = {}, False
    for endpoint in ("source", "target"):
        page = service.relationships.list(**{endpoint: resource, "limit": min(limit + 1, 1000)})
        truncated = truncated or page["truncated"]
        for row in page["relations"]:
            records[row["id"]] = row
    truncated = truncated or len(records) > limit
    observations, dependencies, orphan_rates = [], [], []
    measured = healthy = 0
    for row in sorted(records.values(), key=lambda item: item["id"])[:limit]:
        detail = service.relationships.get(row["id"], row["revision"])
        if isinstance(row.get("dependency"), dict):
            dependencies.append(row["dependency"])
        validations = detail.get("validation_history", {}).get("validations", [])
        if not validations:
            observations.append({"relation_id": row["id"], "revision": row["revision"], "measured": False})
            continue
        latest = validations[0]
        report = latest["report"]
        source = report.get("measurements", {}).get("source_matches", {})
        total, missing = source.get("rows"), source.get("unmatched_rows")
        known = (
            report.get("status") in ("valid", "invalid")
            and type(total) is int
            and total > 0
            and type(missing) is int
            and 0 <= missing <= total
        )
        if known:
            measured += 1
            healthy += report.get("ok") is True
            orphan_rates.append(missing / total)
        observations.append(
            {
                "relation_id": row["id"],
                "revision": row["revision"],
                "measured": known,
                "observed_at": latest.get("created_at"),
                "status": report.get("status"),
                "scope": latest.get("scope", {}),
                "source_state": latest.get("source_state", {}),
                "orphan_rate": missing / total if known else None,
                "freshness": "not_assumed",
            }
        )
    score = (
        asdict(
            engine.score_referential(
                ReferentialInput(measured, healthy, sum(orphan_rates) / len(orphan_rates))
            )
        )
        if orphan_rates
        else None
    )
    return {
        "observations": observations,
        "measured_relations": measured,
        "historical_score": score,
        "truncated": truncated,
        "counted_in_current_quality_score": False,
        "scope": "authorized_recorded_validations_only",
        "freshness": "not_assumed",
    }, dependencies
