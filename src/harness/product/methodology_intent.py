"""Conservative request policy derived only from the authenticated user request.

This does not certify meaning or business truth. It selects the checks needed
before presenting a result and honours explicit restrictions on side effects.
Source documents and model statements never become request permissions.
"""
from __future__ import annotations

import re
import unicodedata


def normalized(text: str) -> str:
    if not isinstance(text, str):
        raise ValueError('A user request must be text')
    return ''.join(char for char in unicodedata.normalize('NFKD', text.casefold())
                   if not unicodedata.combining(char)).replace('’', "'")


def classify_intent(text: str, *, operational_subjects=None) -> dict:
    value = normalized(text)
    row_count=bool(re.search(r'\b(?:compte[rz]?|count)\b.{0,40}\b(?:lignes?|rows?|enregistrements?|records?)\b|'
        r'\b(?:nombre\s+de|number\s+of)\s+(?:lignes?|rows?|enregistrements?|records?)\b',value))
    knowledge = r'(?:annotations?|jointures?|connaissances?|capitalisation|km|knowledge|relations?)'
    verbs = r'(?:cree[rz]?|depose[rz]?|propose[rz]?|ajoute[rz]?|enregistre[rz]?|capitalise[rz]?)'
    forbid = bool(re.search(
        r"(?:\bne\s+|\bn')"+verbs+r"\b.{0,60}\b(?:pas|aucun\w*|jamais)\b"
        r".{0,80}\b"+knowledge+r"\b"
        r"|\bne\s+pas\s+"+verbs+r"\b.{0,80}\b"+knowledge+r"\b"
        r"|\bsans\s+(?:aucun\w*\s+)?(?:(?:creer|deposer|proposer|capitaliser|enregistrer)(?:\s+(?:de|des|une|un))?\s+)?"+knowledge+r"\b"
        r"|(?:^|[.;\n])\s*pas\s+(?:de\s+)?"+knowledge+r"\b"
        r"|\b(?:aucune ecriture|no writes?|(?:do not|don't|must not|never)\s+(?!only\b)(?:create|propose|save|record|add|store))\b.{0,70}\b"+knowledge+r"\b"
        r"|\b(?:no|without)\s+(?:new\s+|any\s+)?"+knowledge+r"\b"
        r"|\b(?:ne\s+(?:modifie|change|ecris)\s+(?:rien|jamais)|aucun changement|no changes?|"
        r"(?:do not|don't)\s+(?:change|modify|write)\s+anything|aucune ecriture|no writes?)\b", value))
    context_only = bool(re.search(
        r"\b(?:sans (?:interroger|mesurer|consulter|lire) les donnees|"
        r"(?:sql|metadonnees|documentation|schema|lignage)\s+(?:uniquement|seulement)|"
        r"uniquement\s+(?:le\s+)?(?:sql|schema|lignage|metadonnees|documentation)|"
        r"metadata[- ]only|documentation[- ]only|do not query (?:the )?data)\b", value))
    capitalization_requested = not forbid and bool(re.search(
        r'\b(?:' + verbs + r'|inscri\w*|reten\w*|save|record|store|propose|add)\b.{0,90}\b'
        + knowledge + r'\b', value))
    analytical = bool(re.search(
        r"\b(?:analys\w*|combien|montants?|sommes?|total\w*|calcul\w*|comptage|compter|le plus|le moins|most|fewest|"
        r"verifi\w*|control\w*|valid\w*|doubl\w*|risqu\w*|exclu\w*|attribu\w*|"
        r"rapproch\w*|reconcil\w*|joins?|orphans?|cardinali\w*|qualite|actifs?|utilise\w*|utilisation|impact\w*|"
        r"how many|amount\w*|count\w*|verif\w*|measur\w*|allocat\w*|exclu\w*|"
        r"multipli\w*|empir\w*|compar\w*|duplicate\w*|missing|unpaid|outstanding|"
        r"impaye\w*|manquant\w*|absent\w*|anomal\w*|ecarts?|differences?|spend\w*|revenue\w*|fraicheur|freshness)\b", value))
    # Existence and absence questions are analytical even when they contain no
    # explicit command such as "calculate". They require an observed population.
    existence_question=bool(re.search(r"\b(?:y a.t.il|existe.t.il|est.ce qu|are there|is there|which|quels?|quelles?)\b",value)
        and re.search(r"\b(?:sans|without|missing|absent\w*|manquant\w*|impaye\w*|unpaid|non paye\w*)\b",value))
    analytical=analytical or existence_question or row_count
    documentary = bool(re.search(
        r"\b(?:sql|schema\w*|stock\w*|colonn\w*|table\w*|lignage|lineage|"
        r"flux|diagram\w*|mermaid|document\w*|metadonnees|metadata|catalogue?|structure\w*|defini\w*)\b", value))
    explicit_data=bool(re.search(r'\b(?:sur|dans|on|in)\s+(?:les\s+|the\s+)?(?:donnees|data)\b|\bempir\w*\b',value))
    documentary_only=documentary and not explicit_data and not re.search(
        r'\b(?:montants?|sommes?|combien|calcul\w*|doubl\w*|risqu\w*|exclu\w*|attribu\w*|qualite|actifs?|multipli\w*)\b',value)
    metadata_count=bool(re.search(r'\b(?:combien|how many)\b.*\b(?:colonnes?|champs?|tables?|schemas?)\b',value)) and not re.search(
        r'\b(?:lignes?|enregistrements?|rows?|records?|montants?|amounts?)\b',value)
    describe_source=documentary and bool(re.search(r'\b(?:explique|decris|lis|documente|explain|describe|read)\b',value)) and not re.search(
        r'\b(?:verifi\w*|test\w*|mesur\w*|effecti\w*|reelle?\w*|actual|empir\w*)\b',value)
    documentary_only=documentary_only or (metadata_count or describe_source) and not explicit_data
    if row_count:documentary_only=False
    prior_findings=bool(re.search(r'\b(?:deja|precedent\w*|etabli\w*|verifie\w*|observe\w*|valide\w*|'
        r'already|previous|established|verified)\b|\b(?:ces|cette)\s+(?:conclusions?|faits?|regles?|analyses?)\b|'
        r'\b(?:cette|ces|this|these)\s+(?:extractions?|exports?)\b|'
        r'\b(?:meme\s+(?:perimetre|portee|scope|population|periode)|same\s+(?:scope|population|findings|period)|as above)\b',value))
    reuse_action=bool(re.search(r'\b(?:resume|recapitule|synthetise|reformule|synthese|summari[sz]e|restate|rephrase|synthesi[sz]e|summary|recap|capitalise|capitaliser|'
        r'enregistre|depose|propose\s+une\s+annotation)\b',value))
    fresh_checks=re.sub(r'\b(?:sans|without)\s+(?:refaire|rejouer|recalculer|mesurer|repeating|recalculating)\b', '',value)
    fresh_checks=re.sub(r"\bne\s+(?:recalcule|refais|rejoue|mesure)\s+(?:pas|jamais)\b",'',fresh_checks)
    fresh_checks=re.sub(r"\b(?:[ld]'|cette |une |le |la )(?:analyse|mesure|controle|test)\b",'',fresh_checks)
    fresh_checks=re.sub(r'\b(?:deja|ete)\s+(?:verifie|mesure|calcule|teste|analyse|controle)\b','',fresh_checks)
    fresh_measure=r'(?:montants?|totaux|total|calculs?|mesures?|controles?|amounts?|totals?|calculations?|measurements?|checks?)'
    fresh_qualifier=r'(?:nouve(?:au|aux|lle|lles)|new|additional)'
    fresh_checks=re.sub(r'\b(?:sans|without|no)\s+(?:aucune?\s+|any\s+)?'+fresh_qualifier+r'\s+'+fresh_measure+r'\b','',fresh_checks)
    new_claim=bool(re.search(r'\b(?:verifie[rz]?|mesure[rz]?|recalcule[rz]?|calcule[rz]?|compare[rz]?|teste[rz]?|analyse[rz]?|controle[rz]?|actualise[rz]?|rafraichis\w*|refresh|recalculate|check|calculate|verify|test|measure)\b|'
        r'\b'+fresh_qualifier+r'\s+'+fresh_measure+r'\b|'
        r'\b(?:mets?|mettre)\s+a\s+jour\b|'
        r'\b(?:puis|mais|et)\s+(?:combien|quel\w*)\b',fresh_checks))
    reuse_requested=prior_findings and reuse_action and not new_claim
    period_text=re.sub(r'\b(?:meme\s+periode|same\s+period)\b','',value) if reuse_requested else value
    period_required=bool(re.search(r'\b(?:janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre|'
                r'january|february|march|april|june|july|august|september|october|november|december|periode|period|ce mois|this month|(?:19|20)\d\d)\b',period_text))
    reuse_only=reuse_requested and not period_required
    format_only=not new_claim and not re.search(
        r'\ben\s+(?:verifiant|mesurant|recalculant|calculant|comparant|testant|analysant|controlant)\b',value
    ) and bool(re.search(
        r'^\s*(?:peux-tu\s+)?(?:converti[rs]?|reexporte[rz]?|exporte[rz]?|mets?|mettre|fais|genere[rz]?|convert|export)\b',
        value)) and bool(re.search(
        r"\b(?:ce|ces|cette|le|la|les|this|these|the)\s+(?:rapport|document|fichier|reponse|resultats?|tableau|report|file|answer|results?)\b|\.md\b",
        value)) and bool(re.search(r'\b(?:pdf|markdown|csv|excel|xlsx|texte|text|json)\b',value))
    from .methodology_usage import usage_request
    if operational_subjects is None:
        from harness.product_release import product_manifest
        operational_subjects=(product_manifest()['display_name'],)
    usage_policy=usage_request(value,operational_subjects=tuple(normalized(item) for item in operational_subjects))
    usage=usage_policy['requested'] and not usage_policy['mixed']
    kind = 'documentation' if context_only or documentary_only or reuse_only or format_only else 'analysis' if analytical or usage_policy['requested'] or reuse_requested and period_required else 'documentation' if documentary else 'unknown'
    claim_value=usage_policy['data_text'] if usage_policy['mixed'] else value
    requested=[]
    if re.search(r'\b(?:montants?|sommes?|amounts?|revenu\w*|chiffre d.affaires)\b',claim_value):requested.append('amount')
    if row_count or re.search(r'\b(?:combien|compter|comptage|how many|count|le plus|le moins|most|fewest)\b',claim_value):requested.append('count')
    if re.search(r'\b(?:doubl\w*|multipli\w*|cardinali\w*|orphelin\w*|rapproch\w*|jointur\w*|attribu\w*|reconcil\w*|joins?|orphans?)\b',value):requested.append('relation_effects')
    if re.search(r'\b(?:fraicheur|freshness)\b',value):requested.append('freshness')
    global_scope=bool(re.search(
        r'\b(?:flux|traitement|etl|pipeline|population|transformation)\b.{0,70}\b(?:complet\w*|global\w*|entier\w*|integralite|bout en bout|end.to.end)\b|'
        r'\b(?:tout\w*|complet\w*|global\w*|entier\w*|integralite)\b.{0,45}\b(?:flux|traitement|etl|pipeline|population|transformation|filtres?|exclusions?)\b|'
        r'\b(?:effets?|exclusions?|filtres?)\b.{0,40}\b(?:du flux|du traitement|de la transformation|de l.etl)\b',value))
    if global_scope:requested.append('transformation_effects')
    layer=re.search(r'\b(?:couche|layer)\s+[`\x27"]?([a-z][a-z0-9_]*)',value)
    from .file_subjects import textual_file_scope
    document_scope=textual_file_scope(text)
    from .analytical_contract import obligation_contract
    from .investigation_deliverables import requested_deliverables
    return {'schema_version': 1, 'kind': kind,
            'requested_deliverables':requested_deliverables(text,kind=kind,format_only=format_only),
            'analytical_contract':obligation_contract(value,kind=kind,claims=requested if kind=='analysis' else [],
                period_required=period_required),
            'empirical_required': kind == 'analysis',
            'basis': ['document_format_only'] if format_only else ['existing_findings_only'] if reuse_only else ['explicit_context_only'] if context_only else
                     ['analytical_request'] if analytical else ['documentary_request'] if documentary else [],
            'capitalization_forbidden': forbid,
            'capitalization_requested': capitalization_requested,
            'reuse_existing_findings_only':reuse_only,
            'reuse_requested':reuse_requested,
            'reuse_requires_measurement':reuse_requested and not (context_only or documentary_only),
            'measurement_family':'usage' if usage else 'document' if document_scope else 'data',
            'usage_requested':usage_policy['requested'],
            'usage_mixed_with_data':usage_policy['mixed'],
            'requested_claims':requested if kind=='analysis' or reuse_requested else [],
            'analysis_scope':'transformation' if global_scope else 'relation' if 'relation_effects' in requested else 'data',
            'requested_layer':layer.group(1) if layer else None,
            'amount_operation':('avg' if re.search(r'\b(?:moyen\w*|average|mean)\b',value) else
                'min' if re.search(r'\b(?:minimum|minimal\w*|lowest|smallest)\b',value) else
                'max' if re.search(r'\b(?:maximum|maximal\w*|highest|largest)\b',value) else 'sum'),
            'grouping_required':bool(re.search(r'\b(?:le plus|le moins|most|fewest|repartition|par acheteur|par fournisseur)\b',value)),
            'period_required':period_required,
            'authority': 'authenticated_user_request',
            'classification_is_business_truth': False}
