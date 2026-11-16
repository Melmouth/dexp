"""Bounded business conclusions, kept separate from execution evidence."""
from __future__ import annotations

import json

from .context import KnowledgeError


MAX_SUMMARY_WORDS = 100
MAX_SUMMARY_CHARACTERS = 800
MAX_TITLE_CHARACTERS = 120
MAX_SUPPORT_BYTES = 49152


def conclusion(value, context, *, title=False):
    maximum = MAX_TITLE_CHARACTERS if title else MAX_SUMMARY_CHARACTERS
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise KnowledgeError('knowledge_business_text_invalid', 'Une conclusion métier explicite est nécessaire.')
    value = value.strip()
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise KnowledgeError('knowledge_business_text_invalid', 'La conclusion doit utiliser du texte Unicode valide.') from None
    if len(value) > maximum or not title and len(value.split()) > MAX_SUMMARY_WORDS:
        raise KnowledgeError('knowledge_business_text_too_long',
            'Reformulez la conclusion en trois phrases courtes ; placez les sources et contrôles dans evidence.')
    identifiers = [context.session_id, context.task_id]
    if context.verification_target is not None:
        target = context.verification_target
        identifiers.extend((target.object_id, target.version_id, target.revision))
    # Exact server-owned identifiers only. A customer's business identifier,
    # percentage or contractual threshold must never be rejected by a regex.
    if any(len(identifier) >= 16 and identifier in value for identifier in identifiers):
        raise KnowledgeError('knowledge_business_text_internal_reference',
            'Les identifiants d’exécution restent dans les preuves, hors de la conclusion métier.')
    return value


def business_text(kind, content, scope, category, context, *, title='', summary=None):
    if kind == 'annotation':
        text = conclusion(content, context)
        if summary is not None and (not isinstance(summary, str) or summary.strip() != text):
            raise KnowledgeError('knowledge_business_text_conflict',
                'Le contenu de l’annotation constitue sa conclusion métier.')
    else:
        # Never shorten, rewrite or replace a complete executable definition.
        # Old clients can omit the presentation summary without losing conditions.
        candidate = summary if summary is not None else content.get('description') or content['name']
        if summary is None and (len(candidate) > MAX_SUMMARY_CHARACTERS or len(candidate.split()) > MAX_SUMMARY_WORDS):
            candidate = content['name']
        text = conclusion(candidate, context)
    if title != '':
        heading = conclusion(title, context, title=True)
    elif kind == 'relation':
        heading = content['name']
        if len(heading) > MAX_TITLE_CHARACTERS:
            heading = 'Jointure'
    else:
        first_line = text.splitlines()[0]
        heading = first_line if len(first_line) <= MAX_TITLE_CHARACTERS else {
            'warning': 'Point de vigilance', 'rule': 'Règle métier', 'deprecation': 'Dépréciation',
            'alias': 'Alias', 'tip': 'Conseil', 'correction': 'Correction',
        }.get(category, 'Annotation')
    return {'title': conclusion(heading, context, title=True), 'summary': text}


def support(value):
    if not isinstance(value, (dict, list)) or not value:
        raise KnowledgeError('knowledge_evidence_invalid', 'Les sources et contrôles doivent être structurés.')
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (TypeError, ValueError, UnicodeError):
        raise KnowledgeError('knowledge_evidence_invalid', 'Les preuves doivent être du JSON portable.') from None
    if len(encoded) > MAX_SUPPORT_BYTES:
        raise KnowledgeError('knowledge_evidence_too_large', 'Référencez les observations utiles sans recopier les données.')
    # These are supporting declarations, never a server certification of prose.
    from harness.core.store import redact
    return redact(value)
