"""Closed annotation vocabulary shared by native and historical interfaces.

``note`` was an early native spelling of the historical ``tip`` category. It is
no longer accepted for new annotations. Existing rows are reported unchanged
until an operator explicitly normalizes that spelling; no business text, scope,
provenance, confirmation or identifier is inferred by that operation.
"""
from __future__ import annotations


ANNOTATION_CATEGORIES = ('alias', 'correction', 'deprecation', 'rule', 'tip', 'warning')


def validate_category(value: str) -> None:
    if value not in ANNOTATION_CATEGORIES:
        raise ValueError('Annotation category must be one of: ' + ', '.join(ANNOTATION_CATEGORIES))


def install_category_guards(connection) -> None:
    """Constrain future writes without rewriting an existing catalog."""
    choices = ','.join("'" + value + "'" for value in ANNOTATION_CATEGORIES)
    connection.execute(f'''CREATE TRIGGER IF NOT EXISTS annotation_category_insert
        BEFORE INSERT ON annotations WHEN NEW.kind NOT IN ({choices})
        BEGIN SELECT RAISE(ABORT, 'Unsupported annotation category'); END''')
    connection.execute(f'''CREATE TRIGGER IF NOT EXISTS annotation_category_update
        BEFORE UPDATE OF kind ON annotations
        WHEN NEW.kind IS NOT OLD.kind AND NEW.kind NOT IN ({choices})
        BEGIN SELECT RAISE(ABORT, 'Unsupported annotation category'); END''')


def category_audit(connection) -> dict:
    counts = dict(connection.execute('SELECT kind,count(*) FROM annotations GROUP BY kind ORDER BY kind'))
    return {'allowed': list(ANNOTATION_CATEGORIES), 'counts': counts,
            'noncanonical': {key: count for key, count in counts.items() if key not in ANNOTATION_CATEGORIES}}


def normalize_note_categories(connection) -> dict:
    """Explicit, transactional upgrade of the previous native spelling only.

    The caller owns authorization and the surrounding transaction. Historical
    projection triggers are suspended during the relabel so that their approval
    metadata and update dates remain intact. Unknown categories are never guessed.
    """
    connection.execute('SAVEPOINT annotation_category_normalization')
    guarded = False
    try:
        shared = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shared_annotation_map'").fetchone()
        if shared:
            mismatch = connection.execute('''SELECT 1 FROM annotations a
                JOIN shared_annotation_map m ON m.native_id=a.id
                JOIN data_annotations l ON l.id=m.legacy_id
                WHERE a.kind='note' AND l.category<>'tip' LIMIT 1''').fetchone()
            if mismatch:
                raise ValueError('Conflicting annotation categories require an explicit business review')
            if not connection.execute('SELECT 1 FROM shared_catalog_guard').fetchone():
                connection.execute('INSERT INTO shared_catalog_guard VALUES(1)')
                guarded = True
        changed = connection.execute("UPDATE annotations SET kind='tip' WHERE kind='note'").rowcount
        if guarded:
            connection.execute('DELETE FROM shared_catalog_guard')
        result = {'normalized_note_to_tip': changed, 'categories': category_audit(connection)}
        connection.execute('RELEASE annotation_category_normalization')
        return result
    except Exception:
        connection.execute('ROLLBACK TO annotation_category_normalization')
        connection.execute('RELEASE annotation_category_normalization')
        raise
