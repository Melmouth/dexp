"""Presentation of measured usage and sourced pricing."""
from __future__ import annotations
from datetime import datetime
from typing import Any, Iterable, Optional
from harness.telemetry.cost_registry import TOKEN_KINDS
NBSP = '\xa0'
TOP_TITLES = {'cost': 'Sessions les plus coûteuses', 'tokens': 'Sessions les plus volumineuses', 'calls': 'Sessions les plus actives'}
TOP_CRITERIA = {'cost': 'coût', 'tokens': 'tokens', 'calls': 'appels'}
KIND_LABELS = {'input': 'Entrée', 'cache_write_5m': 'Écriture cache 5 min', 'cache_write_1h': 'Écriture cache 1 h', 'cache_read': 'Lecture cache', 'output': 'Sortie'}

def fmt_int(value: int | float | None) -> str:
    if value is None:
        return '—'
    return f'{int(value):,}'.replace(',', NBSP)

def fmt_usd(value: float | None, decimals: int=2) -> str:
    if value is None:
        return '—'
    return f'{value:,.{decimals}f} $'.replace(',', NBSP).replace('.', ',')

def fmt_pct(value: float | None, decimals: int=1) -> str:
    if value is None:
        return '—'
    return f'{value:.{decimals}f} %'.replace('.', ',')

def fmt_num(value: float | None) -> str:
    """Nombre nu en notation française, sans zéros décoratifs."""
    if value is None:
        return '—'
    return f'{value:g}'.replace('.', ',')

def fmt_tokens(value: int | float | None) -> str:
    """Volume de tokens en unité lisible : 39,8 M plutôt que 39 795 449.

    Le séparateur de milliers s'applique aussi à la mantisse : au-delà du
    milliard, « 1229,6 M » se lisait sans le groupement que tout le reste du
    rapport emploie, et un lecteur pressé y voyait 122 millions.
    """
    if value is None:
        return '—'
    value = float(value)
    if abs(value) >= 1000000:
        return f'{value / 1000000:,.1f} M'.replace(',', NBSP).replace('.', ',')
    if abs(value) >= 1000:
        return f'{value / 1000:,.1f} k'.replace(',', NBSP).replace('.', ',')
    return fmt_int(value)

def fmt_ts(value: Optional[datetime]) -> str:
    if value is None:
        return '—'
    return value.astimezone().strftime('%Y-%m-%d %H:%M')

def _median(values: list[float]) -> float:
    """Médiane vraie : moyenne des deux valeurs centrales sur effectif pair.

    Prendre l'élément d'indice ``n // 2`` renvoie la valeur centrale haute et
    surestime la médiane dès que l'effectif est pair — ce qui relève d'autant
    le seuil de détection de dérive, qui en est un multiple.
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    milieu = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[milieu]
    return (ordered[milieu - 1] + ordered[milieu]) / 2

def table(headers: list[str], rows: list[list[str]]) -> str:
    """Tableau markdown simple. Vide si aucune ligne."""
    if not rows:
        return ''
    out = ['| ' + ' | '.join(headers) + ' |', '|' + '|'.join(('---' for _ in headers)) + '|']
    out.extend(('| ' + ' | '.join(row) + ' |' for row in rows))
    return '\n'.join(out)

def token_table(agg: Any) -> str:
    rows = [[KIND_LABELS[kind], fmt_tokens(agg.tokens.get(kind, 0)), fmt_int(agg.tokens.get(kind, 0))] for kind in TOKEN_KINDS if agg.tokens.get(kind, 0)]
    rows.append(['**Total**', f'**{fmt_tokens(agg.total_tokens)}**', f'**{fmt_int(agg.total_tokens)}**'])
    return table(['Catégorie', 'Volume', 'Tokens'], rows)

def model_table(models: dict[str, Any]) -> str:
    rows = []
    for key, sub in sorted(models.items(), key=lambda kv: -kv[1].cost_usd):
        cost = fmt_usd(sub.cost_usd) if sub.priced_calls else 'non tarifé'
        rows.append([key, fmt_int(sub.api_calls), fmt_tokens(sub.total_tokens), cost])
    return table(['Modèle', 'Appels', 'Tokens', 'Coût'], rows)

def caveats(agg: Any, extra: Iterable[str]=()) -> list[str]:
    """Réserves à afficher sous un rapport. Vide si tout est net."""
    notes: list[str] = []
    if agg.unpriced_calls:
        detail = ', '.join((f'{name} ({fmt_int(count)} appels)' for name, count in sorted(agg.unpriced_models.items(), key=lambda kv: -kv[1])))
        notes.append(f'{fmt_int(agg.unpriced_calls)} appels non valorisés — modèle sans tarif au référentiel : {detail}. Ils sont exclus du coût, pas comptés à zéro.')
    if agg.fallback_pricing:
        notes.append('Coût établi avec la grille Anthropic premier parti alors que le trafic est routé par un partenaire (Vertex). Les grilles partenaires ne sont pas publiées sous forme exploitable : le montant est un ordre de grandeur, pas une facture.')
    notes.extend(extra)
    return notes

def non_billable_note(agg: Any) -> str:
    """Mention des entrées locales écartées du décompte. Vide s'il n'y en a pas.

    Ce n'est pas une réserve : rien n'est incertain, ces lignes n'ont
    simplement pas donné lieu à un appel API. Mais leur nombre doit être
    visible, sinon le total d'appels paraît manquer des entrées présentes dans
    le transcript.
    """
    count = getattr(agg, 'non_billable_calls', 0)
    if not count:
        return ''
    return f"Hors décompte : {fmt_int(count)} entrées écrites localement par le client (`<synthetic>`), sans appel API ni tokens. Les compter fausserait toute moyenne rapportée à l'appel."

def render_caveats(notes: list[str]) -> str:
    if not notes:
        return ''
    return '\n'.join(['', '**Réserves**'] + [f'- {n}' for n in notes])

def render_session(agg: Any, session_id: str, method: str, user: str) -> str:
    """Coût d'une session."""
    if not session_id:
        return f'=== Coût de session ===\n\nAucune session identifiée ({method}).'
    if not agg.api_calls:
        head = ['=== Coût de session ===', '', f'Session `{session_id}` — utilisateur `{user}`', f'Résolution : {method}', '']
        if getattr(agg, 'non_billable_calls', 0):
            head.append(f'Aucun appel API facturé sur cette session — seulement {fmt_int(agg.non_billable_calls)} entrées écrites localement par le client (`<synthetic>`). Coût nul, et mesuré comme tel.')
        else:
            head.append("Aucun appel trouvé sous cet identifiant : ni transcript à ce nom, ni appel s'y rattachant dans les autres transcripts de l'utilisateur. Le coût n'est pas nul, il est inconnu — vérifier l'identifiant, ou que la session appartient bien à ce compte.")
        return '\n'.join(head)
    lines = ['=== Coût de session ===', '', f'Session `{session_id}` — utilisateur `{user}`', f'Résolution : {method}', '', f'**{fmt_usd(agg.cost_usd, 3)}** pour {fmt_int(agg.api_calls)} appels et {fmt_tokens(agg.total_tokens)} tokens']
    if agg.first_seen or agg.last_seen:
        lines.append(f'Période : {fmt_ts(agg.first_seen)} → {fmt_ts(agg.last_seen)}')
    if agg.sidechain_calls:
        lines.append(f'Dont {fmt_int(agg.sidechain_calls)} appels de sous-agents')
    lines += ['', token_table(agg)]
    if agg.tokens.get('cache_read'):
        lines += ['', f"Cache : {fmt_pct(agg.cache_read_share * 100)} des tokens d'entrée servis en lecture de cache, soit {fmt_usd(agg.cache_savings_usd)} évités par rapport au tarif d'entrée plein."]
    if agg.thinking_tokens:
        lines.append(f'Raisonnement : {fmt_tokens(agg.thinking_tokens)} tokens de réflexion (inclus dans la sortie).')
    if agg.web_search_requests:
        lines.append(f'Recherches web : {fmt_int(agg.web_search_requests)} (facturées 10 $ / 1 000).')
    if len(agg.models) > 1:
        lines += ['', '**Par modèle**', '', model_table(agg.models)]
    note = non_billable_note(agg)
    if note:
        lines += ['', note]
    extra = []
    if method == 'transcript le plus récemment modifié':
        extra.append('Session déduite du transcript modifié en dernier : exact sauf si plusieurs sessions tournent en parallèle.')
    lines.append(render_caveats(caveats(agg, extra)))
    return '\n'.join((l for l in lines if l is not None))

def render_report(agg: Any, user: str, period_label: str, by_day: Optional[dict[str, Any]]=None, by_project: Optional[dict[str, Any]]=None, top_days: int=10) -> str:
    """Rapport d'usage d'un utilisateur sur une période."""
    lines = ['=== Rapport de consommation ===', '', f'Utilisateur `{user}` — {period_label}', '', f'**{fmt_usd(agg.cost_usd)}** · {fmt_int(agg.api_calls)} appels · {fmt_tokens(agg.total_tokens)} tokens · {fmt_int(len(agg.sessions))} sessions']
    if agg.first_seen or agg.last_seen:
        lines.append(f'Période observée : {fmt_ts(agg.first_seen)} → {fmt_ts(agg.last_seen)}')
    if agg.api_calls:
        lines.append(f'Moyenne : {fmt_usd(agg.cost_usd / agg.api_calls, 4)} par appel')
    if agg.sessions:
        lines.append(f'Moyenne : {fmt_usd(agg.cost_usd / len(agg.sessions), 2)} par session')
    lines += ['', '**Par catégorie de tokens**', '', token_table(agg)]
    lines += ['', '**Par modèle**', '', model_table(agg.models)]
    if agg.tokens.get('cache_read'):
        lines += ['', f"**Cache** — {fmt_pct(agg.cache_read_share * 100)} des tokens d'entrée viennent du cache, {fmt_usd(agg.cache_savings_usd)} évités au tarif d'entrée plein. Sans cache, la même activité coûterait environ {fmt_usd(agg.cost_usd + agg.cache_savings_usd)}."]
    if by_day:
        recent = list(by_day.items())[-top_days:]
        rows = [[day, fmt_int(d.api_calls), fmt_tokens(d.total_tokens), fmt_usd(d.cost_usd)] for day, d in recent]
        lines += ['', f'**Par jour** ({len(recent)} derniers)', '', table(['Jour', 'Appels', 'Tokens', 'Coût'], rows)]
    if by_project is not None:
        if len(by_project) > 1:
            rows = [[name, fmt_int(p.api_calls), fmt_tokens(p.total_tokens), fmt_usd(p.cost_usd)] for name, p in sorted(by_project.items(), key=lambda kv: -kv[1].cost_usd)]
            lines += ['', '**Par projet**', '', table(['Projet', 'Appels', 'Tokens', 'Coût'], rows)]
        elif by_project:
            seul = next(iter(by_project))
            lines += ['', f'**Par projet** — un seul projet sur la période (`{seul}`) : la ventilation recopierait le total.']
    note = non_billable_note(agg)
    if note:
        lines += ['', note]
    lines.append(render_caveats(caveats(agg)))
    return '\n'.join(lines)

def render_top_sessions(sessions: dict[str, Any], user: str, period_label: str, limit: int, sort_by: str) -> str:
    """Sessions les plus consommatrices, avec détection de dérive."""
    titre = TOP_TITLES.get(sort_by, TOP_TITLES['cost'])
    if not sessions:
        return f'=== {titre} ===\n\nAucune session sur la période ({period_label}).'
    keys = {'cost': lambda a: a.cost_usd, 'tokens': lambda a: a.total_tokens, 'calls': lambda a: a.api_calls}
    keyfn = keys.get(sort_by, keys['cost'])
    ranked = sorted(sessions.items(), key=lambda kv: -keyfn(kv[1]))
    median = _median([a.cost_usd for a in sessions.values()])
    median_per_call = _median([a.cost_usd / a.api_calls for a in sessions.values() if a.api_calls])
    rows = []
    derives = 0
    for sid, agg in ranked[:limit]:
        ratio = f'×{agg.cost_usd / median:.1f}'.replace('.', ',') if median else '—'
        unit = agg.cost_usd / agg.api_calls if agg.api_calls else 0.0
        if median_per_call and unit > 3 * median_per_call:
            ratio += ' ⚠'
            derives += 1
        rows.append([sid[:8], fmt_ts(agg.first_seen), fmt_int(agg.api_calls), fmt_tokens(agg.total_tokens), fmt_usd(agg.cost_usd), fmt_usd(unit, 4), ratio])
    total = sum((a.cost_usd for a in sessions.values()))
    shown = sum((a.cost_usd for _, a in ranked[:limit]))
    critere = TOP_CRITERIA.get(sort_by, 'coût')
    if sort_by not in TOP_CRITERIA:
        critere += f' (valeur « {sort_by} » non reconnue)'
    lines = [f'=== {titre} ===', '', f'Utilisateur `{user}` — {period_label} — tri par {critere}', '', table(['Session', 'Début', 'Appels', 'Tokens', 'Coût', 'Par appel', 'vs médiane'], rows), '', f'{fmt_int(min(limit, len(ranked)))} sessions affichées sur {fmt_int(len(sessions))} — {fmt_usd(shown)} sur {fmt_usd(total)} ({fmt_pct(shown / total * 100 if total else 0)}).']
    mediane = f'Médianes : {fmt_usd(median)} par session, {fmt_usd(median_per_call, 4)} par appel.'
    if derives:
        mediane += " Le ⚠ marque un coût par appel au-delà de trois fois la médiane — une session chère parce qu'elle a duré n'est pas une dérive, une session chère à l'appel si."
    else:
        mediane += ' Aucune session affichée ne dépasse trois fois la médiane par appel : pas de dérive détectée.'
    lines.append(mediane)
    return '\n'.join(lines)

def render_price_table(prices: list[dict[str, Any]], stats: dict[str, Any]) -> str:
    """Grille tarifaire du référentiel."""
    rows = [[p['model_key'], p['platform'], fmt_num(p['input_per_mtok']), fmt_num(p['cache_write_5m_per_mtok']), fmt_num(p['cache_write_1h_per_mtok']), fmt_num(p['cache_read_per_mtok']), fmt_num(p['output_per_mtok']), p['currency']] for p in prices]
    lines = ['=== Référentiel tarifaire ===', '', f"Base : `{stats['db_path']}`", f"{fmt_int(stats['pricing_rows'])} lignes tarifaires · {fmt_int(stats['alias_rows'])} alias · {fmt_int(stats['rse_rows'])} facteurs RSE · {fmt_int(stats['carbon_rows'])} intensités carbone", '', 'Prix en unité monétaire par million de tokens.', '', table(['Modèle', 'Plateforme', 'Entrée', 'Cache 5 min', 'Cache 1 h', 'Lecture cache', 'Sortie', 'Devise'], rows), '', f"Source : {stats.get('pricing_source', '—')}"]
    if not stats.get('rse_rows'):
        lines += ['', '**Volet RSE** — aucun facteur renseigné. Anthropic ne publie pas la consommation énergétique par modèle ; le schéma attend une source que vous jugez recevable. Alimentation via `cost_set_rse_factor`, qui exige une référence.']
    return '\n'.join(lines)

def render_rse(factors: list[dict[str, Any]], intensities: list[dict[str, Any]]) -> str:
    """État du volet environnemental."""
    lines = ['=== Référentiel RSE ===', '']
    if not factors:
        lines += ['Aucun facteur environnemental enregistré.', '', "Le schéma prévoit, par modèle et par plateforme : énergie par million de tokens d'entrée et de sortie (Wh), eau (L), et un éventuel forfait carbone. L'empreinte carbone se déduit de l'énergie et de l'intensité carbone de la zone d'hébergement.", '', "Ces tables sont volontairement vides : remplir des facteurs sans source produirait des chiffres d'apparence sourcée mais indéfendables. `cost_set_rse_factor` refuse d'ailleurs une écriture sans référence."]
    else:
        rows = [[f['model_key'], f['platform'], str(f.get('wh_per_mtok_input') or '—'), str(f.get('wh_per_mtok_output') or '—'), str(f.get('water_l_per_mtok') or '—'), f.get('zone') or '—', f.get('confidence') or '—', (f.get('source') or '—')[:60]] for f in factors]
        lines += [table(['Modèle', 'Plateforme', 'Wh/Mtok in', 'Wh/Mtok out', 'L/Mtok', 'Zone', 'Confiance', 'Source'], rows)]
    if intensities:
        rows = [[i['zone'], fmt_num(i['gco2e_per_kwh']), str(i.get('year') or '—'), (i.get('source') or '—')[:60]] for i in intensities]
        lines += ['', '**Intensités carbone**', '', table(['Zone', 'gCO2e/kWh', 'Année', 'Source'], rows)]
    return '\n'.join(lines)

def render_comparison(rows: list[dict[str, Any]], internal_total: float, codeburn_result: Any, period_label: str) -> str:
    """Confrontation de la mesure interne à celle de codeburn."""
    if not codeburn_result.available:
        return f"=== Contrôle croisé codeburn ===\n\ncodeburn indisponible : {codeburn_result.reason}\n\nLa mesure interne reste valide — codeburn n'est qu'un second avis."
    summary = codeburn_result.summary
    external_total = float(summary.get('Cost (USD)') or 0.0)
    body = [[r['model_key'], fmt_usd(r['interne_cout']) if r['interne_cout'] is not None else '—', fmt_usd(r['codeburn_cout']) if r['codeburn_cout'] is not None else 'absent', fmt_usd(r['ecart_usd']) if r['ecart_usd'] is not None else '—'] for r in rows]
    blind = [r for r in rows if (r.get('interne_cout') or 0) > 0 and (not (r.get('codeburn_cout') or 0))]
    lines = ['=== Contrôle croisé codeburn ===', '', f'{period_label} — deux mesures indépendantes des mêmes transcripts.', '', f'Interne : **{fmt_usd(internal_total)}** · codeburn : **{fmt_usd(external_total)}** · écart : **{fmt_usd(internal_total - external_total)}**', '', table(['Modèle', 'Interne', 'codeburn', 'Écart'], body)]
    if blind:
        total_blind = sum((r['interne_cout'] for r in blind))
        detail = ', '.join((f"{r['model_key']} " + ('absent de sa ventilation' if r.get('codeburn_cout') is None else 'chiffré à 0 $') for r in blind))
        lines += ['', f"**Angle mort de codeburn** — {detail}. Soit {fmt_usd(total_blind)} de consommation réelle qu'il ne rapporte pas, faute de connaître ces modèles. Un modèle chiffré à zéro est le cas le plus trompeur : le montant a l'apparence d'une mesure. C'est ce que le référentiel corrige."]
    aligned = [r for r in rows if r.get('ecart_usd') is not None and abs(r['ecart_usd']) < 0.01 and ((r.get('interne_cout') or 0) > 0)]
    if aligned:
        noms = ', '.join((r['model_key'] for r in aligned))
        lines += ['', f'**Grille validée** — accord au cent près sur {noms}. Les deux mesures partent des mêmes tokens et retombent sur le même montant : la grille du référentiel est correcte pour ces modèles.']
    lines += ['', "Les deux fenêtres ne se recouvrent pas exactement : la mesure interne part de l'instant présent moins la durée demandée, codeburn part du début de la journée correspondante. Un écart de quelques pour cent sur un modèle par ailleurs aligné vient de là, pas de la grille."]
    return '\n'.join(lines)
