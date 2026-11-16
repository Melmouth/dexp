"""One read model for catalog knowledge, including persisted scope projections.

The catalog owns annotation reads. Compatibility writers may install their
optional scope projection in the same database; reading its existing rows must
not require importing or starting those writers, including after a restart.
This module neither creates a projection nor changes historical knowledge.
"""
from __future__ import annotations

import sqlite3


def annotations_for_resources(connection, resources):
    """Include projected column notes with datasets, retaining approval metadata."""
    from harness.knowledge import peek_context, KnowledgeService
    actor = peek_context()
    if actor is not None:
        service = KnowledgeService(None)
        items = service.visible_in_db(connection, kind='annotation', resources=set(resources), context=actor)
        return [dict(item, resource=item['scope'].get('resource'), kind=item['category'], text=item['content'])
                for item in items]
    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    present = cursor.execute("SELECT 1 FROM sqlite_master WHERE name='shared_annotation_map'").fetchone()
    result = {}
    for offset in range(0, len(resources), 400):
        batch = resources[offset:offset+400]
        marks = ','.join('?' for _ in batch)
        if not batch:
            continue
        if present:
            rows = cursor.execute(f'''SELECT a.*,m.legacy_id AS legacy_annotation_id,
                l.scope,l.column_name,l.confirmations,l.confirmed_by,l.created_by
                FROM annotations a LEFT JOIN shared_annotation_map m ON m.native_id=a.id
                LEFT JOIN data_annotations l ON l.id=m.legacy_id
                LEFT JOIN shared_resource_scope r ON r.id=a.resource
                WHERE a.resource IN ({marks}) OR r.dataset_id IN ({marks})''', batch+batch)
        else:
            rows = cursor.execute(f'SELECT * FROM annotations WHERE resource IN ({marks})', batch)
        for row in rows:
            result[row['id']] = dict(row)
    cursor.close()
    return sorted(result.values(), key=lambda row: (row['created_at'], row['id']))
