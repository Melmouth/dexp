"""One authorized, transactional comparison path for every KM proposal alias."""
from __future__ import annotations

import json

from .context import KnowledgeError
from .identity import comparison_version, identity_hash, relation_resemblance, resemblance, scope_hash


def has_index(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_identity_index'").fetchone() is not None


def index_version(db, row, version):
    if not has_index(db):
        return
    content, scope = json.loads(version['content_json']), json.loads(version['scope_json'])
    try:
        fingerprint = identity_hash(row['kind'], content, scope, version['category'])
        scope_key = scope_hash(row['kind'], content, scope)
    except (ValueError, KeyError, TypeError):
        # Incomplete immutable legacy definitions remain available for review.
        return
    db.execute('''INSERT INTO knowledge_identity_index
        (tenant_id,workspace_id,object_id,actor_id,kind,identity_version,identity_hash,version_id,updated_at,scope_hash)
        VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(tenant_id,workspace_id,object_id,version_id)
        DO UPDATE SET identity_version=excluded.identity_version,identity_hash=excluded.identity_hash,
          scope_hash=excluded.scope_hash,updated_at=excluded.updated_at''',
        (row['tenant_id'], row['workspace_id'], row['id'], row['requester_id'], row['kind'], comparison_version(row['kind']),
         fingerprint, version['id'], row['updated_at'], scope_key))


def candidates(service, db, ctx, value, *, update_index=False, limit=8):
    wanted = identity_hash(value['kind'], value['content'], value['scope'], value['category'])
    scope_key = scope_hash(value['kind'], value['content'], value['scope'])
    # Only the requester's own heads and currently published knowledge enter
    # this path. A steward's review permission cannot expose another draft.
    sql = '''SELECT o.* FROM knowledge_objects o WHERE o.tenant_id=? AND o.workspace_id=?
        AND o.kind=? AND (o.requester_id=? OR o.published_version_id IS NOT NULL)'''
    args = [ctx.tenant_id, ctx.workspace_id, value['kind'], ctx.actor_id]
    if has_index(db):
        revision = comparison_version(value['kind'])
        # A v1 role-specific relation bucket cannot rule out a physical-key
        # neighbour. Read only the old/unindexed heads for these exact physical
        # endpoints; do not hydrate every object in every authorized source.
        # A normal proposal lazily refreshes its authorized personal heads.
        if value['kind'] == 'relation':
            sql += ''' AND (EXISTS(SELECT 1 FROM knowledge_identity_index i WHERE i.object_id=o.id
                AND i.tenant_id=o.tenant_id AND i.workspace_id=o.workspace_id AND i.identity_version=?
                AND i.scope_hash=? AND (i.version_id=o.published_version_id
                    OR (o.requester_id=? AND i.version_id IN(o.latest_version_id,o.personal_version_id))))
                OR EXISTS(SELECT 1 FROM knowledge_versions v WHERE v.object_id=o.id
                    AND (v.id=o.published_version_id
                        OR (o.requester_id=? AND v.id IN(o.latest_version_id,o.personal_version_id)))
                    AND ((json_extract(v.content_json,'$.source')=?
                        AND json_extract(v.content_json,'$.target')=?)
                        OR (json_extract(v.content_json,'$.source')=?
                        AND json_extract(v.content_json,'$.target')=?))
                    AND NOT EXISTS(SELECT 1 FROM knowledge_identity_index i WHERE i.object_id=o.id
                        AND i.tenant_id=o.tenant_id AND i.workspace_id=o.workspace_id
                        AND i.version_id=v.id AND i.identity_version=?)))'''
            args += [revision, scope_key, ctx.actor_id, ctx.actor_id,
                     value['content']['source'], value['content']['target'],
                     value['content']['target'], value['content']['source'], revision]
        else:
            # Existing annotation heads retain their original comparison
            # interpretation, including unindexed immutable definitions.
            sql += ''' AND (EXISTS(SELECT 1 FROM knowledge_identity_index i WHERE i.object_id=o.id
                AND i.tenant_id=o.tenant_id AND i.workspace_id=o.workspace_id AND i.identity_version=?
                AND i.scope_hash=? AND i.version_id IN(o.latest_version_id,o.personal_version_id,o.published_version_id))
                OR NOT EXISTS(SELECT 1 FROM knowledge_identity_index i WHERE i.object_id=o.id AND i.identity_version=?
                    AND i.version_id=CASE WHEN o.requester_id=? THEN o.latest_version_id ELSE o.published_version_id END)
                OR (o.requester_id=? AND o.personal_version_id IS NOT NULL AND NOT EXISTS(
                    SELECT 1 FROM knowledge_identity_index i WHERE i.object_id=o.id AND i.identity_version=?
                    AND i.version_id=o.personal_version_id)))'''
            args += [revision, scope_key, revision, ctx.actor_id, ctx.actor_id, revision]
    sql += ' ORDER BY o.created_at DESC,o.id'
    exact, similar = [], []
    for raw in db.execute(sql, args).fetchall():
        row = dict(raw)
        heads = ([row['latest_version_id'], row['personal_version_id']] if row['requester_id'] == ctx.actor_id else [])
        heads.append(row['published_version_id'])
        for head in dict.fromkeys(heads):
            if not head:
                continue
            try:
                version = service._version(db, head)
                item = service._dto(db, row, version, ctx)
            except KnowledgeError as error:
                if error.code == 'knowledge_not_found':
                    continue
                raise
            if update_index and row['requester_id'] == ctx.actor_id:
                index_version(db, row, version)
            try:
                other_scope = scope_hash(row['kind'], item['content'], item['scope'])
                other = identity_hash(row['kind'], item['content'], item['scope'], item['category'])
            except (ValueError, KeyError, TypeError):
                continue
            if other_scope != scope_key:
                continue
            if other == wanted:
                exact.append(item)
            elif value['kind'] == 'annotation' and item['category'] == value['category']:
                score = resemblance(value['content'], item['content'])
                if score >= 0.5:
                    similar.append((score, item))
            elif value['kind'] == 'relation':
                score = relation_resemblance(value['content'], item['content'])
                if score:
                    similar.append((score, item))
    similar.sort(key=lambda pair: pair[0], reverse=True)
    return exact, [item for _, item in similar[:limit]]


def discovery_item(item, ctx):
    """Discovery is explicitly separate from exploitation of an accepted rule."""
    result = {key: item[key] for key in ('id', 'version_id', 'kind', 'status', 'scope', 'category')}
    if ctx.shared:
        from .scopes import scope_discovery_metadata
        result['scope'] = scope_discovery_metadata(item['scope'])
    result.update(usage='duplicate_prevention_only', business_acceptance=False,
                  exploitable=False, human_review_required=item['status'] == 'proposed')
    if not ctx.shared:
        result.update(title=item.get('title', ''), summary=item.get('summary') or (
            item['content'][:800] if item['kind'] == 'annotation' else item['content'].get('description', '')[:800]))
        if item['kind'] == 'relation':
            result['definition'] = item['content']
    return result


def existing_result(item, ctx):
    if ctx.shared:
        result = discovery_item(item, ctx)
    else:
        result = dict(item)
    return dict(result, outcome='already_exists', created=False,
        deduplication={'schema_version': 1, 'exact_match': True, 'new_object': False,
                       'new_version': False, 'new_notification': False,
                       'human_decision_unchanged': True},
        methodology={'schema_version': 1, 'phase': 'existing_knowledge',
                     'next_actions': [], 'human_decision_unchanged': True})
