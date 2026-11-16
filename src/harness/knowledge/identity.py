"""Versioned, conservative business identity; similarity never grants consent."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from difflib import SequenceMatcher


IDENTITY_VERSION = 1
# Materialized comparison buckets may evolve without changing exact business
# identity or any immutable definition/revision. The existing index column
# records this interpretation, not a new knowledge identity.
RELATION_COMPARISON_VERSION = 2


def normalized_text(value):
    # Case, punctuation, numbers and negations can carry business meaning.
    return ' '.join(unicodedata.normalize('NFC', value).split())


def scope_identity(scope):
    from harness.data.sources import parse_resource
    level = scope.get('scope') or ('column' if scope.get('column') else 'table')
    if level in ('source', 'schema'):
        return [level, scope.get('source'), scope.get('namespace') if level == 'schema' else '']
    source, namespace, table = parse_resource(scope['resource'])
    if level == 'data':
        from .scopes import normalize_annotation_scope
        value = normalize_annotation_scope(scope)
        return [level, source, namespace, table, value.get('column', ''),
            json.dumps(value['conditions'], sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)]
    return [level, source, namespace, table, scope.get('column', '')]


def business_identity(kind, content, scope, category=''):
    if kind == 'annotation':
        return {'version': IDENTITY_VERSION, 'kind': kind, 'scope': scope_identity(scope),
                'category': category, 'conclusion': normalized_text(content)}
    from harness.relations import validate_definition
    definition = validate_definition(content)
    # Presentation and observation receipts do not define the relation.
    semantic = {key: value for key, value in definition.items()
                if key not in ('name', 'description', 'provenance')}
    for key in ('source_grain', 'target_grain'):
        semantic[key] = sorted(semantic[key])
    return {'version': IDENTITY_VERSION, 'kind': kind, 'definition': semantic}


def identity_hash(kind, content, scope, category=''):
    value = business_identity(kind, content, scope, category)
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def scope_hash(kind, content, scope):
    value = scope_identity(scope) if kind == 'annotation' else [
        *sorted((content['source'], content['target']))]
    return hashlib.sha256(json.dumps([kind, value], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def comparison_version(kind):
    return RELATION_COMPARISON_VERSION if kind == 'relation' else IDENTITY_VERSION


def relation_resemblance(left, right):
    """Physical equality keys are a comparison cue, never role equivalence.

    Preserve the existing same-role comparison while also finding a generic
    role declaration that repeats the same physical key pairs, in either
    direction. Physical-key neighbours rank before role-only coincidences.
    Grains, conditions, time rules and cardinality remain exact-identity fields.
    """
    from harness.relations import validate_definition

    a, b = validate_definition(left), validate_definition(right)
    def physical_keys(value):
        return sorted(tuple(sorted(((value['source'], pair['source']), (value['target'], pair['target']))))
            for pair in value['keys'])
    if physical_keys(a) == physical_keys(b):
        return 2.0
    if ((a['source'], a['target'], a['source_role'], a['target_role'])
            == (b['source'], b['target'], b['source_role'], b['target_role'])):
        return 1.0
    return 0.0


def resemblance(left, right):
    """Advisory only: no paraphrase is automatically merged or accepted."""
    a, b = normalized_text(left).casefold(), normalized_text(right).casefold()
    words_a, words_b = set(re.findall(r'\w+', a)), set(re.findall(r'\w+', b))
    union = words_a | words_b
    overlap = len(words_a & words_b) / len(union) if union else 0
    return max(overlap, SequenceMatcher(None, a[:8000], b[:8000], autojunk=False).ratio())
