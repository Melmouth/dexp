"""Observe business knowledge decisions without interrupting the conversation.

The hook stores receipts and object scopes, never inferred business assertions.
Recognizing a proposed note or a justified absence of candidates is a UX receipt,
not a semantic validation or permission to write. Human authorization stays in
the conversation; runtime permissions and idempotency remain authoritative.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata

from harness.transports.tool_names import is_public_capability, tool_name


MAX_RECEIPTS = 100
MAX_TEXT = 65536
_ID = re.compile(r'[a-f0-9]{32}\Z')
def _analysis_semantics(name, result=None):
    from harness.compat.semantics import resolve
    semantic=resolve(name,(result.get('methodology') or {}).get('capability_semantics') if isinstance(result,dict) else None)
    return semantic


def _is_analysis(name, result=None):
    semantic=_analysis_semantics(name,result)
    return (semantic.family in {'data','document'} and semantic.role in {'metadata','measurement','artifact'}
        and not semantic.discovery_only)


_WRITES = frozenset({'data.annotate', 'data.confirm', 'legacy.doc_add', 'legacy.doc_confirm',
                     'legacy.doc_delete'})

_CATEGORY_LABELS = {
    'warning': 'avertissement ou piège',
    'rule': 'règle métier ou temporelle',
    'deprecation': 'dépréciation',
    'alias': 'glossaire ou correspondance de noms',
    'tip': 'conseil d’utilisation',
    'correction': 'correction documentée',
}


def category_guidance(capabilities, name=None):
    """Explain business labels without inventing a new storage category.

    This is guidance only: schemas/runtime remain authoritative, and no tool
    arguments or previously approved note content are rewritten by the hook.
    """
    capabilities = {key: value for key, value in capabilities.items()
                    if is_public_capability(key, capabilities)}
    if name is None:
        name = 'legacy.doc_add' if 'legacy.doc_add' in capabilities else 'data.annotate'
    if name not in capabilities:
        return ''
    if name in {'legacy.doc_add', 'data.annotate'}:
        field = 'category' if name == 'legacy.doc_add' else 'kind'
        metadata = capabilities.get(name)
        schema = metadata.get('input_schema', {}) if isinstance(metadata, dict) else {}
        category = schema.get('properties', {}).get(field, {})
        announced = category.get('enum') if isinstance(category, dict) else None
        if not isinstance(announced, (list, tuple)):
            # Compact capability discovery omits schemas; use the exact same
            # finite contract that builds the named MCP tool's input schema.
            if name == 'legacy.doc_add':
                from harness.compat.contracts import FINITE_CHOICES
                announced = FINITE_CHOICES[('doc_add', 'category')]
            else:
                from harness.data.annotations import ANNOTATION_CATEGORIES
                announced = ANNOTATION_CATEGORIES
        allowed = [key for key in _CATEGORY_LABELS if key in announced]
        mapping = '; '.join(f'{_CATEGORY_LABELS[key]} → {key}' for key in allowed)
        return ('Présente la catégorie fixe et son libellé métier dans le bandeau de PERSONALITY.md. '
                f'Pour {tool_name(name)}, correspondances du champ {field} : {mapping}. '
                'Utilise seulement une valeur admise par le schéma de cet outil ; '
                'un libellé métier libre ne devient pas une nouvelle valeur technique. ')
    return ''


def _plain(value):
    text = value[:MAX_TEXT] if isinstance(value, str) else ''
    return ''.join(char for char in unicodedata.normalize('NFD', text.casefold())
                   if not unicodedata.combining(char)).replace('’', "'")


def _state(state):
    return state.setdefault('knowledge', {'analyses': [], 'checks': [], 'writes': [],
        'requested': False, 'opt_out': False, 'declined': False,
        'status': 'idle', 'overflow': False})


def _knowledge_request(text):
    """Recognize a positive request without clearing opt-out for a negated verb.

    This only resumes suggestion guidance. It never grants permission to write.
    Negation inside the fact to remember is distinct from negating the request.
    """
    pattern = (r"\b(?:retiens|memorise|rappelle-toi|note que)\b|\bremember (?:that|this)\b"
               r"|\b(?:propose|suggere|enregistre|ajoute|cree|confirme)\b[^.\n]{0,80}"
               r"\b(?:annotations?|proposition)\b")
    for match in re.finditer(pattern, text):
        prefix = re.split(r'[.!?;\n]', text[:match.start()])[-1][-120:]
        if re.search(r"\b(?:ne|pas|sans|jamais|aucune?|not|no)\b|\bn'|\bdon't\b", prefix):
            continue
        if re.search(r"\b(?:pas|sans|jamais|aucune?|rien|not|no)\b|\bn'", match.group()):
            continue
        if re.match(r"\s+(?:pas|plus|jamais|rien|not)\b", text[match.end():]):
            continue
        return True
    return False


def begin_turn(state, prompt):
    """Reset observations, retaining an explicit opt-out until the user revises it.

    Refusal recognition only suppresses suggestions. It never grants consent,
    including when a user answers yes to a previous message.
    """
    previous = _state(state)
    text = _plain(prompt)
    requested = _knowledge_request(text)
    refusal = bool(re.search(
        r"\b(?:sans|pas d[eu']?\s*)\s*(?:nouvelles?\s+)?(?:annotations?|capitalisation)\b"
        r"|\b(?:ne |n')?(?:propose|suggere|enregistre|ajoute|cree|confirme)\b[^.\n]{0,25}\b(?:pas|aucune|jamais|plus)\b[^.\n]{0,60}\bannotation"
        r"|\bne capitalise (?:pas|plus|jamais|rien)\b"
        r"|\b(?:don't|do not)\s+(?:want|suggest|propose|save|write)\s+(?:any\s+)?(?:new\s+)?annotations?\b"
        r"|\b(?:without|no)\s+(?:new\s+)?annotations?\b",
        text))
    declined = (previous.get('status') == 'proposed' or previous.get('proposal_visible')) and bool(re.match(
        r"^\s*(?:non\b|no\b|ignore\b|refuse\b|laisse tomber\b)", text))
    opt_out = bool(previous.get('opt_out'))
    if requested and not refusal:
        opt_out = False
    if refusal:
        opt_out = True
    unreported_writes = [] if previous.get('writes_reported') else previous['writes']
    state['knowledge'] = {'analyses': [], 'checks': [], 'writes': unreported_writes,
        'writes_reported': False, 'requested': requested and not refusal,
        'opt_out': opt_out, 'declined': declined,
        'status': 'declined' if declined or opt_out else 'idle', 'overflow': False}


def _receipt(result):
    if not isinstance(result, dict) or result.get('ok') is not True:
        return None
    data = result.get('data')
    if isinstance(data, dict) and (data.get('ok') is False or data.get('error')):
        return None
    if not all(isinstance(result.get(key), str) and _ID.fullmatch(result[key])
               for key in ('run_id', 'call_id')):
        return None
    evidence = result.get('evidence_ids')
    if not isinstance(evidence, list) or not evidence or not all(
            isinstance(value, str) and _ID.fullmatch(value) for value in evidence):
        return None
    return {key: result[key] for key in ('run_id', 'call_id', 'evidence_ids')} | {
        'cached': result.get('cached') is True, 'replayed': result.get('replayed') is True}


def _scope(arguments):
    result = {}
    for key, aliases in {'db': ('db',), 'schema': ('schema', 'schema_name'),
                         'table': ('table', 'table_name'), 'column': ('column', 'column_name'),
                         'resource': ('resource',)}.items():
        value = next((arguments[name] for name in aliases if isinstance(arguments.get(name), str)
                      and arguments[name]), None)
        if value is not None:
            result[key] = value[:4096]
    return result


def _append(knowledge, collection, item):
    records = knowledge[collection]
    if any(record['call_id'] == item['call_id'] for record in records):
        return False
    if len(records) >= MAX_RECEIPTS:
        knowledge['overflow'] = True
        return False
    records.append(item)
    return True


def observe(state, name, arguments, result):
    """Observe decoded runtime receipts, with no source access or business parsing."""
    receipt = _receipt(result)
    if receipt is None:
        return ''
    knowledge = _state(state)
    arguments = arguments if isinstance(arguments, dict) else {}
    item = {**receipt, 'name': name, 'scope': _scope(arguments)}
    data = result.get('data') if isinstance(result.get('data'), dict) else {}
    from harness.core.observations import result_observation_view
    typed = result_observation_view(data)
    if data.get('format') == 'tool_result' and typed is None:
        return ''
    payload = typed['payload'] if typed is not None else data
    if _is_analysis(name,result):
        item['capability_semantics']=_analysis_semantics(name,result).describe()
        _append(knowledge, 'analyses', item)
        if not knowledge['opt_out'] and not knowledge['declined']:
            knowledge['status'] = 'analysis_observed'
    check = name in {'legacy.doc_search', 'legacy.doc_search_batch', 'legacy.doc_lookup'}
    if check and typed is not None:
        check = typed['status'] == 'completed'
    if check and data.get('format') == 'legacy_text':
        text = _plain(data.get('text', ''))
        if 'index fts5 non construit' in text or text.startswith(('erreur', '❌')):
            check = False
    # Native search indexes confirmed notes only. Investigate actually returns
    # all scoped notes, including proposals, so it can support de-duplication.
    if name == 'data.investigate' and isinstance(data.get('annotations'), list):
        check = True
    if check:
        coverage = typed['coverage'] if typed is not None else {}
        _append(knowledge, 'checks', {**item, 'truncated': data.get('truncated') is True
            or payload.get('truncated') is True
            or isinstance(coverage, dict) and coverage.get('truncated') is True})
    if name in _WRITES:
        item['effect'] = ('confirm' if name in {'data.confirm', 'legacy.doc_confirm'} else
                          'delete' if name == 'legacy.doc_delete' else 'add')
        if name == 'legacy.doc_add' and _plain(data.get('text', '')).startswith('annotation deja existante'):
            item['effect'] = 'already_exists'
        if payload.get('outcome') == 'already_exists':
            item['effect'] = 'already_exists'
        if name == 'data.annotate' and data.get('status') == 'proposed':
            item['stored_status'] = 'proposed'
        if _append(knowledge, 'writes', item):
            knowledge['writes_reported'] = False
            knowledge['status'] = 'write_observed'
    return knowledge['status']


def _lookup(capabilities):
    if 'legacy.doc_search' in capabilities:
        return tool_name('legacy.doc_search')
    if 'legacy.doc_lookup' in capabilities:
        return tool_name('legacy.doc_lookup') + ' sur l’objet concerné'
    if 'data.investigate' in capabilities and is_public_capability('data.investigate', capabilities):
        return tool_name('data.investigate') + ' avec measure="never" sur la ressource concernée'
    return ''


def prefinal_guidance(state, capabilities):
    """Return internal, pre-answer advice without consuming or inventing a receipt.

    Eligibility records an opportunity to review business knowledge, not the
    existence of a valid candidate. The model must still check content, scope and
    provenance. A repeated read neither requests a continuation nor marks that
    review complete; Stop remains a passive observer for knowledge decisions.
    """
    knowledge = state.get('knowledge')
    if not isinstance(knowledge, dict):
        return ''
    if (knowledge.get('opt_out') or knowledge.get('declined')
            or knowledge.get('proposal_visible') or knowledge.get('writes')
            or knowledge.get('status') in {'proposed', 'proposal_unchecked',
                                          'no_candidate_reported'}):
        return ''
    eligible = any(
        isinstance(item, dict) and not item.get('cached') and not item.get('replayed')
        and not _analysis_semantics(item.get('name'),{'methodology':{'capability_semantics':item.get('capability_semantics')}}).discovery_only
        and _is_analysis(item.get('name'),{'methodology':{'capability_semantics':item.get('capability_semantics')}})
        for item in knowledge.get('analyses', [])
    )
    if not eligible and not knowledge.get('requested'):
        return ''
    public = {key: value for key, value in capabilities.items()
              if is_public_capability(key, capabilities)}
    if not any(name in public for name in ('legacy.doc_add', 'data.annotate')):
        return ''
    lookup = _lookup(public)
    verification = (
        f'Avant une proposition, consulte {lookup} si nécessaire et compare les annotations '
        'déjà consultées au contenu et à la portée exacts de la découverte. '
        'Une recherche vide, ancienne, partielle ou portant sur un autre objet ne prouve pas '
        'l’absence de doublon. Une note équivalente ne doit pas être proposée comme nouvelle. '
        if lookup else
        'La vérification des doublons n’est pas disponible ; indique cette limite si une '
        'proposition est utile, sans affirmer que la connaissance est nouvelle. '
    )
    return (
        'Avant la réponse finale, examine les observations de cette demande pour repérer '
        'une connaissance métier réutilisable : règle, piège d’interprétation, condition '
        'd’utilisation, terminologie ou correction documentée. Un résultat chiffré peut '
        'révéler une précaution durable ; le volume ponctuel, à lui seul, ne constitue pas '
        'une annotation. Vérifie sa portée et ses fondements : ne généralise pas une '
        'observation à tout le système ni une transformation déclarée à des données non vérifiées. '
        + verification +
        'Si un apport utile est étayé, intègre une proposition courte à la réponse métier sous '
        'le bandeau 💾 ANNOTATION MÉTIER — À VALIDER, avec objet concerné, catégorie fixe, '
        'énoncé autonome, fondement et limites. ' + category_guidance(public) +
        'La proposition reste non enregistrée sans accord explicite applicable. Ne répète '
        'pas une offre refusée ou déjà présentée, et ne redemande pas un accord déjà donné. '
        'Si aucune connaissance durable n’est établie, omets cette rubrique sans formule '
        'rituelle. Ce rappel est un contexte de travail interne : ne le cite pas et ne '
        'le présente pas comme une demande utilisateur.'
    )


def _proposal(text):
    proposed = bool(re.search(
        r"\bproposition d'annotation\b|\bannotation metier\b|\ba capitaliser\b"
        r"|\bje propose (?:de |d')?(?:retenir|consigner|enregistrer|documenter|confirmer)\b", text))
    pending = bool(re.search(
        r"\ba valider\b|\ben attente (?:de validation|de votre accord|de ton accord)\b"
        r"|\bsi (?:tu|vous) (?:le |la )?valid|\bsous reserve de (?:ton|votre) accord\b", text))
    # This acknowledges visible wording only. Neither its truth nor user consent
    # can be established by a phrase recognizer.
    return proposed and pending and len(text.strip()) >= 80


def _no_candidate(text):
    return bool(re.search(
        r"\b(?:pas de|aucune) (?:nouvelle )?(?:connaissance|observation) (?:metier )?durable"
        r"[^\n]{0,80}(?::|car\b|parce que\b)[^\n]{16,}"
        r"|\b(?:pas d'|aucune )annotation[^\n]{0,80}(?::|car\b|parce que\b)[^\n]{16,}", text))


def _writes_reported(knowledge, text):
    """Recognize a factual write summary before any still-pending proposal.

    This checks wording and operation kinds only. It does not associate a new
    proposal with a stored note, infer consent, or certify business correctness.
    """
    prefix = re.split(
        r"\bproposition d'annotation\b|\bannotation metier\b[^\n]{0,40}\ba valider\b"
        r"|\ba capitaliser\b|\bje propose\b", text, maxsplit=1)[0]
    # A negative or prospective clause is not a receipt of a completed action.
    # Dots inside schema.table and resource names are not sentence boundaries.
    clauses = [clause for clause in re.split(r'(?<=[.!?])\s+|[\n;,]', prefix)
               if not re.search(r"\b(?:pas|non|aucune?s?|jamais|rien|sans|ni)\b|\bn['’]", clause)]
    patterns = {
        'add': r'\b(?:enregistre(?:e?s?)?|ajoute(?:e?s?)?|cree(?:e?s?)?)\b',
        'confirm': r'\bconfirme(?:e?s?)?\b',
        'delete': r'\bsupprime(?:e?s?)?\b',
        'already_exists': r'\b(?:existe|existante?)\b[^\n]{0,20}\bdeja\b|\bdeja existante?\b',
    }
    for item in knowledge['writes']:
        if item.get('cached') or item.get('replayed'):
            if not any(re.search(r'\b(?:recu|appel|operation)\b[^\n]{0,60}\b(?:rejoue|historique)', clause)
                       for clause in clauses):
                return False
            continue
        effect = item.get('effect') or ('confirm' if item['name'] in {'data.confirm', 'legacy.doc_confirm'}
                                       else 'delete' if item['name'] == 'legacy.doc_delete' else 'add')
        if not any(re.search(r'\b(?:annotations?|notes?|connaissances?)\b', clause)
                   and re.search(patterns[effect], clause) for clause in clauses):
            return False
        if item.get('stored_status') == 'proposed' and not re.search(
                r'\bstatut\b[^\n]{0,30}\bpropose|\ben attente de (?:confirmation|validation)\b', prefix):
            return False
    return True


def observe_final(state, capabilities, last_assistant_message):
    """Observe a visible decision even during a Stop continuation; never prompt."""
    knowledge = _state(state)
    text = _plain(last_assistant_message)
    if knowledge['writes']:
        knowledge['writes_reported'] = _writes_reported(knowledge, text)
        if not knowledge['writes_reported']:
            knowledge['status'] = 'write_summary_needed'
            # Visibility is independent of whether the write summary was honest
            # or complete, so a subsequent refusal still applies to this offer.
            knowledge['proposal_visible'] = _proposal(text)
            return knowledge['status']
    if knowledge['opt_out'] or knowledge['declined'] or not (
            knowledge['analyses'] or knowledge['requested']):
        if knowledge['writes']:
            knowledge['status'] = 'write_reported'
        return knowledge['status']
    if _no_candidate(text):
        knowledge['status'] = 'no_candidate_reported'
        knowledge['proposal_visible'] = False
    elif _proposal(text):
        knowledge['status'] = 'proposed' if knowledge['checks'] or not _lookup(capabilities) else 'proposal_unchecked'
        knowledge['proposal_visible'] = True
        knowledge['proposal_digest'] = hashlib.sha256(text.encode()).hexdigest()
    elif knowledge['writes']:
        knowledge['status'] = 'write_reported'
        knowledge['proposal_visible'] = False
    return knowledge['status']


def before_write(state, name, arguments, capabilities):
    """Guide an attempted write without manufacturing authorization from text."""
    if name not in _WRITES:
        return ''
    knowledge = _state(state)
    if knowledge['opt_out'] or knowledge['declined']:
        return ('L’utilisateur a refusé la capitalisation ou cette proposition. Annule cette écriture '
                'sauf instruction explicite ultérieure qui l’autorise ; ne transforme pas le refus en demande de confirmation.')
    lookup = _lookup(capabilities)
    verification = ''
    if not knowledge['checks']:
        verification = (f'Aucune vérification de doublon n’est observée dans ce tour ; consulte {lookup} '
                        'sur le contenu et la portée avant cette écriture. ' if lookup else
                        'La recherche de doublons est indisponible ; signale cette limite avant toute écriture. ')
    exact_content = ('Pour un ajout approuvé, conserve exactement le contenu et la portée validés, '
        'y compris leurs réserves et leur statut non mesuré ; une correction du champ de catégorie '
        'ne permet pas d’enrichir ou de reformuler silencieusement la note. Si une modification métier '
        'nouvelle est nécessaire, présente-la séparément et attends un accord portant sur cette modification. '
        if name in {'legacy.doc_add', 'data.annotate'} else '')
    return (verification + category_guidance(capabilities, name) + exact_content +
        'Vérifie l’accord explicite déjà présent dans la conversation pour cet objet, '
        'ce contenu et cette opération ; une permission technique ou une proposition affichée ne vaut pas accord métier. '
        'N’interprète pas le statut proposé comme un droit d’enregistrer automatiquement. '
        'Conserve la provenance et les reçus en interne, respecte la permission distincte et '
        'runtime_context.idempotency_key. Ne redemande pas un accord déjà donné ; sinon présente la '
        'proposition concrète et attends la décision utilisateur.')
