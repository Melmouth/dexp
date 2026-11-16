"""Keyword retrieval over the canonical catalog, without source access.

The source export used SQLite FTS5/BM25 and abbreviation expansion, not vector
embeddings. This index preserves those mechanisms for shared connector metadata;
it does not import historical database priorities or infer keys from names.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata


_GROUPS = (
    ("id", "identifiant", "identifier"),
    ("desc", "description"),
    ("lbl", "label", "libelle"),
    ("amt", "amount", "amounts", "montant", "montants"),
    ("dt", "date"),
    ("nb", "num", "number", "nombre", "numero"),
    ("pct", "percent", "pourcentage"),
    ("org", "orga", "organization", "organisation"),
    ("est", "estimated", "estime"),
    ("niv", "niveau", "level"),
    ("ref", "reference"),
    ("eval", "evaluation"),
    ("ctr", "contrat", "contrats", "contract", "contracts"),
    ("proc", "procedure"),
    ("frs", "fournisseur", "fournisseurs", "supplier", "suppliers", "vendor", "vendors"),
    ("cat", "categorie", "category"),
    ("grp", "groupe", "group"),
    ("addr", "adresse", "adresses", "address", "addresses"),
    ("tel", "telephone", "phone"),
    ("qty", "quantite", "quantity"),
    ("curr", "currency", "devise"),
    ("hdr", "header"),
    ("dtl", "detail"),
    ("src", "source"),
    ("tgt", "target", "cible"),
    ("flg", "flag", "indicateur"),
    ("sts", "status", "statut"),
    ("typ", "type"),
    ("invoice", "invoices", "facture", "factures"),
    ("customer", "customers", "client", "clients"),
)
_EXPANSIONS = {word: group for group in _GROUPS for word in group}
_STOP_WORDS = frozenset(
    (
        "a",
        "au",
        "aux",
        "avec",
        "ce",
        "ces",
        "dans",
        "de",
        "des",
        "du",
        "en",
        "et",
        "la",
        "le",
        "les",
        "ou",
        "par",
        "pour",
        "sur",
        "un",
        "une",
        "the",
        "an",
        "and",
        "for",
        "from",
        "of",
        "on",
        "or",
        "to",
        "with",
    )
)


def terms(query: str) -> tuple[list[str], list[str]]:
    """Generate quoted prefix terms; user punctuation cannot become FTS syntax."""
    normalized = "".join(
        character
        for character in unicodedata.normalize("NFKD", query.casefold())
        if not unicodedata.combining(character)
    )
    words = list(dict.fromkeys(re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)))
    if len(words) > 64:
        raise ValueError("Search query must contain at most 64 terms")
    meaningful = [word for word in words if word not in _STOP_WORDS]
    words = meaningful or words
    expanded = list(dict.fromkeys(alias for word in words for alias in _EXPANSIONS.get(word, (word,))))
    return words, expanded


def ensure_index(db: sqlite3.Connection) -> None:
    """Create a disposable search projection, maintained in canonical transactions.

    Only an absent index is initially populated. All subsequent resource and
    confirmed-annotation changes update it through SQLite triggers, including
    changes made by another process. No startup discovery or business seeding.
    """
    existed = db.execute("SELECT 1 FROM sqlite_master WHERE name='resource_search_fts'").fetchone()
    db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS resource_search_fts USING fts5(
        resource_id UNINDEXED, source, namespace, name, column_text, documentation, annotations,
        tokenize='unicode61 remove_diacritics 2', prefix='2 3 4')""")
    annotation = "COALESCE((SELECT group_concat(text, ' ') FROM annotations WHERE resource=NEW.id AND status='confirmed'), '')"
    values = (
        "NEW.rowid, NEW.id, NEW.source, NEW.namespace, NEW.name, "
        "COALESCE((SELECT group_concat(value, ' ') FROM json_tree(NEW.columns_json) WHERE type='text'), ''), "
        "COALESCE((SELECT group_concat(value, ' ') FROM json_tree(NEW.metadata_json, '$.properties') "
        "WHERE type='text'), ''), " + annotation
    )
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS resource_search_insert AFTER INSERT ON resources BEGIN
        INSERT INTO resource_search_fts(rowid,resource_id,source,namespace,name,column_text,documentation,annotations)
        VALUES({values}); END""")
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS resource_search_update AFTER UPDATE ON resources BEGIN
        DELETE FROM resource_search_fts WHERE rowid=OLD.rowid;
        INSERT INTO resource_search_fts(rowid,resource_id,source,namespace,name,column_text,documentation,annotations)
        VALUES({values}); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS resource_search_delete AFTER DELETE ON resources BEGIN
        DELETE FROM resource_search_fts WHERE rowid=OLD.rowid; END""")
    for event, identifiers in (("INSERT", ("NEW",)), ("DELETE", ("OLD",)), ("UPDATE", ("OLD", "NEW"))):
        statements = "".join(
            f"UPDATE resource_search_fts SET annotations=COALESCE((SELECT group_concat(text, ' ') "
            f"FROM annotations WHERE resource={identifier}.resource AND status='confirmed'), '') "
            f"WHERE resource_id={identifier}.resource;"
            for identifier in identifiers
        )
        db.execute(
            f"CREATE TRIGGER IF NOT EXISTS resource_search_annotation_{event.lower()} "
            f"AFTER {event} ON annotations BEGIN {statements} END"
        )
    if not existed:
        db.execute("""INSERT INTO resource_search_fts
            (rowid,resource_id,source,namespace,name,column_text,documentation,annotations)
            SELECT r.rowid,r.id,r.source,r.namespace,r.name,
                COALESCE((SELECT group_concat(value, ' ') FROM json_tree(r.columns_json) WHERE type='text'), ''),
                COALESCE((SELECT group_concat(value, ' ') FROM json_tree(r.metadata_json, '$.properties') WHERE type='text'), ''),
                COALESCE((SELECT group_concat(a.text, ' ') FROM annotations a
                    WHERE a.resource=r.id AND a.status='confirmed'), '')
            FROM resources r""")


def find(db: sqlite3.Connection, query: str, limit: int):
    if not isinstance(query, str) or len(query) > 4096:
        raise ValueError("Search query must be a string of at most 4096 characters")
    if not query.strip():
        return (
            db.execute(
                "SELECT *, NULL AS search_rank FROM resources ORDER BY id LIMIT ?", (limit + 1,)
            ).fetchall(),
            [],
            [],
        )
    words, expanded = terms(query)
    if not expanded:
        raise ValueError("Search query contains no searchable term")
    expression = " OR ".join(f'"{word}"*' for word in expanded)
    rows = db.execute(
        """SELECT r.*, bm25(resource_search_fts,0,0.5,0.5,6,2,3,1) AS search_rank
        FROM resource_search_fts JOIN resources r ON r.rowid=resource_search_fts.rowid
        WHERE resource_search_fts MATCH ? ORDER BY search_rank,r.id LIMIT ?""",
        (expression, limit + 1),
    ).fetchall()
    return rows, words, expanded


def find_scoped(db, query, limit, service, actor):
    """Indexed candidates, with ranking based only on actor-visible text.

    The legacy FTS projection can contain global annotations. It is used only
    as a candidate superset: neither its score nor private text enters ranking.
    Current authorized KM adds candidates even when metadata itself lacks a term.
    """
    import json
    from .visibility import resource_predicate

    if not isinstance(query, str) or len(query) > 4096:
        raise ValueError("Search query must be a string of at most 4096 characters")
    words, expanded = terms(query)
    if query.strip() and not expanded:
        raise ValueError("Search query contains no searchable term")
    if not actor.sources:
        return [], words, expanded
    predicate, parameters = resource_predicate(actor)
    if not expanded:
        return (
            db.execute(
                f"SELECT r.*,NULL AS search_rank FROM resources r WHERE {predicate} ORDER BY r.id LIMIT ?",
                [*parameters, limit + 1],
            ).fetchall(),
            words,
            expanded,
        )
    visible_notes = service.visible_in_db(db, kind="annotation", purpose="exploit", context=actor)
    notes, schema_notes, source_notes = {}, {}, {}
    candidates = {}
    expression = " OR ".join(f'"{word}"*' for word in expanded)
    for row in db.execute(
        "SELECT r.* FROM resource_search_fts JOIN resources r "
        "ON r.rowid=resource_search_fts.rowid WHERE resource_search_fts MATCH ? AND " + predicate,
        [expression, *parameters],
    ):
        candidates[row["id"]] = dict(row)
    matchers = [re.compile(r"\b" + re.escape(term)) for term in expanded]

    def score(text):
        text = "".join(
            c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c)
        )
        return sum(len(pattern.findall(text)) for pattern in matchers)

    for item in visible_notes:
        scope = item["scope"]
        content = item["content"]
        resource = scope.get("resource")
        if resource:
            notes.setdefault(resource, []).append(content)
            condition, args = "r.id=?", [resource]
        elif scope.get("scope") == "schema":
            key = (scope["source"], scope["namespace"])
            schema_notes.setdefault(key, []).append(content)
            condition, args = "r.source=? AND r.namespace=?", list(key)
        elif scope.get("scope") == "source":
            source_notes.setdefault(scope["source"], []).append(content)
            condition, args = "r.source=?", [scope["source"]]
        else:
            continue
        if score(content):
            for row in db.execute(
                f"SELECT r.* FROM resources r WHERE ({condition}) AND {predicate}", [*args, *parameters]
            ):
                candidates[row["id"]] = dict(row)
    ranked = []
    for row in candidates.values():
        metadata = json.loads(row["metadata_json"])
        enrichment = (
            notes.get(row["id"], [])
            + schema_notes.get((row["source"], row["namespace"]), [])
            + source_notes.get(row["source"], [])
        )
        text = " ".join(
            (
                row["namespace"],
                row["name"],
                row["columns_json"],
                json.dumps(metadata.get("properties", {}), ensure_ascii=False),
                " ".join(enrichment),
            )
        )
        relevance = score(text)
        if relevance:
            row["search_rank"] = -relevance
            ranked.append(row)
    ranked.sort(key=lambda row: (row["search_rank"], row["id"]))
    return ranked[: limit + 1], words, expanded


def coverage(db: sqlite3.Connection, discoverable: set[str], *, sources=None, actor=None) -> dict:
    """Report catalog readiness, not the absence of resources in live sources."""
    if actor is not None:
        from .visibility import resource_predicate

        predicate, parameters = resource_predicate(actor)
        count = db.execute("SELECT count(*) FROM resources r WHERE " + predicate, parameters).fetchone()[0]
    elif sources is not None and not sources:
        count = 0
    elif sources is not None:
        marks = ",".join("?" for _ in sources)
        count = db.execute(
            f"SELECT count(*) FROM resources WHERE source IN ({marks})", sorted(sources)
        ).fetchone()[0]
    else:
        count = db.execute("SELECT count(*) FROM resources").fetchone()[0]
    snapshots = db.execute("""SELECT connector,observed_at,complete FROM graph_snapshots current
        WHERE current.snapshot_id=(SELECT latest.snapshot_id FROM graph_snapshots latest
          WHERE latest.connector=current.connector
          ORDER BY latest.observed_at DESC,latest.applied_at DESC,latest.snapshot_id DESC LIMIT 1)""").fetchall()
    snapshots = [row for row in snapshots if sources is None or row["connector"] in sources]
    known = {row["connector"]: row for row in snapshots}
    complete = bool(discoverable) and all(name in known and known[name]["complete"] for name in discoverable)
    if complete:
        status = "ready"
    elif count or snapshots:
        status = "partial"
    else:
        status = "uninitialized" if discoverable else "unconfigured"
    relevant = [known[name]["observed_at"] for name in discoverable if name in known]
    return {
        "status": status,
        "resource_count": count,
        "oldest_source_observation": min(relevant, default=None),
        "latest_source_observation": max(relevant, default=None),
        "next_action": "refresh_catalog" if discoverable and not complete else None,
        "scope": "Recorded catalog observations; an empty or partial catalog does not establish absence in live sources.",
    }
