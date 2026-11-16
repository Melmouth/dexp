"""Stable identities for canonical and previously stored relationship rows.

Identity belongs to the relationship catalog, independently of the interface
that created a row. Complete predicates remain distinct; historical pair-only
identities are reused only when their recorded semantics actually match.
"""
from __future__ import annotations

import hashlib
import json

from .relation_compatibility import is_simple_pair


def relation_identity(kind, details):
    if kind == 'lineage':
        return ''
    if not is_simple_pair(details):
        return 'semantic:' + hashlib.sha256(json.dumps(details, sort_keys=True, separators=(',', ':'),
                                                       ensure_ascii=False).encode()).hexdigest()
    pair = details.get('columns')
    if pair is None and ('source_column' in details or 'target_column' in details):
        pair = [details.get('source_column', ''), details.get('target_column', '')]
    return hashlib.sha256(json.dumps(pair, sort_keys=True).encode()).hexdigest()


def relation_identity_for(connection, source, target, kind, details):
    """Reuse a semantically matching stored identity without changing its row."""
    identity = relation_identity(kind, details)
    if kind != 'join':
        return identity
    if not is_simple_pair(details):
        # Pre-upgrade complex rows may still carry the old pair-only hash.
        # Reuse only an exactly equal definition, never another predicate.
        for row in connection.execute("SELECT identity,details_json FROM relations WHERE source=? AND target=? AND kind='join'",
                                      (source, target)):
            if json.loads(row[1]) == details:
                return row[0]
        return identity
    pair = details.get('columns')
    if pair is None and ('source_column' in details or 'target_column' in details):
        pair = [details.get('source_column', ''), details.get('target_column', '')]
    for row in connection.execute("SELECT identity,details_json FROM relations WHERE source=? AND target=? AND kind='join'",
                                  (source, target)):
        previous = json.loads(row[1])
        previous_pair = previous.get('columns', [previous.get('source_column', ''), previous.get('target_column', '')])
        if is_simple_pair(previous) and pair == previous_pair:
            return row[0]
    return identity
