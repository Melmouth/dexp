"""One resource visibility rule for description, retrieval and graph adjacency."""

from __future__ import annotations

import json


def resource_allowed(row, actor):
    if row["source"]:
        return row["source"] in actor.sources
    metadata = json.loads(row["metadata_json"])
    producers = {item["connector"] for item in metadata.get("observations", [])}
    return bool(producers) and producers <= actor.sources


def resource_predicate(actor, *, alias="r"):
    if alias not in ("r", "resources"):
        raise ValueError("Resource query alias must be a trusted constant")
    sources = sorted(actor.sources)
    if not sources:
        return "0=1", []
    marks = ",".join("?" for _ in sources)
    return (
        f"({alias}.source IN ({marks}) OR ({alias}.source='' AND "
        f"EXISTS(SELECT 1 FROM json_each({alias}.metadata_json,'$.observations') vg) AND "
        f"NOT EXISTS(SELECT 1 FROM json_each({alias}.metadata_json,'$.observations') vd "
        f"WHERE json_extract(vd.value,'$.connector') IS NULL OR "
        f"json_extract(vd.value,'$.connector') NOT IN ({marks}))))",
        [*sources, *sources],
    )


def authorized_ids(db, identifiers, actor):
    identifiers = sorted(set(identifiers))
    if actor is None:
        return set(identifiers)
    predicate, parameters = resource_predicate(actor)
    result = set()
    for offset in range(0, len(identifiers), 300):
        batch = identifiers[offset : offset + 300]
        marks = ",".join("?" for _ in batch)
        result.update(
            row[0]
            for row in db.execute(
                f"SELECT r.id FROM resources r WHERE r.id IN ({marks}) AND {predicate}", [*batch, *parameters]
            )
        )
    return result
