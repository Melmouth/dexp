"""Fleet usage reporting from operator-selected exports and persisted rates."""
from __future__ import annotations
import html
import json
from pathlib import Path
from typing import Any, Optional
from harness.telemetry.fleet_cost_report import BASCULE_BASE_MIN, ESCALATION_BASE_MIN_PCT, GLOBAL_USER, RECENT_CONCENTRATION, RECENT_DAYS, RECENT_DIVERGENCE, RECONCILIATION_TOLERANCE_PCT, RUN_RATE_DAYS, SWITCHOVER_MIN_CALLS, TOP_ACTIVITIES, TOP_HARNESS_TOOLS, TOP_SESSIONS, ReportView, _pluriel, activity_records, annexe_reserves, build_sections, daily_records, host_bucket_stats, session_records
from harness.telemetry.legends import TITRE_LEGENDE
from harness.telemetry.legends import payload as legendes_payload
ASSETS = Path(__file__).resolve().parent / 'assets'

def section_titles(view: ReportView) -> list[tuple[str, str]]:
    """Les ancres et les titres des dix sections, lus dans le markdown.

    Relus plutôt que recopiés : un titre retouché dans ``_section_*`` suit
    jusqu'au dashboard, et la table des matières ne peut pas dériver du
    document qu'elle indexe.
    """
    out: list[tuple[str, str]] = []
    for index, section in enumerate(build_sections(view), start=1):
        titre = next((ligne[3:].strip() for ligne in section if ligne.startswith('## ')), f'Section {index}')
        out.append((f's{index}', titre))
    return out

def inline_html(text: str) -> str:
    """``**gras**`` et ``` `code` ``` d'une phrase markdown, en HTML.

    L'échappement vient d'abord : un libellé de modèle contenant ``<script>``
    doit s'afficher, pas s'exécuter. Les deux marques reconnues sont les seules
    que le rapport emploie dans ses phrases.
    """
    out = html.escape(text, quote=False)
    parts = out.split('`')
    out = ''.join((part if index % 2 == 0 else f'<code>{part}</code>' for index, part in enumerate(parts)))
    morceaux = out.split('**')
    if len(morceaux) > 1:
        out = ''.join((morceau if index % 2 == 0 else f'<b>{morceau}</b>' for index, morceau in enumerate(morceaux)))
    return out

def _rows_payload(view: ReportView) -> list[dict[str, Any]]:
    """Une entrée par couple (compte, modèle), coût déjà revalorisé.

    ``cache_ok`` et ``cache_saved`` sont pré-calculés ici parce que l'économie
    de cache se mesure en interrogeant le référentiel — ce que le navigateur ne
    peut pas faire, et ne doit pas faire.
    """
    registry = view.registry
    out: list[dict[str, Any]] = []
    for row in view.report.rows:
        cache_ok = False
        cache_saved = 0.0
        volume = row.tokens.get('cache_read', 0)
        if row.priced and volume:
            try:
                reel = registry.estimate_cost(row.model_key, {'cache_read': volume})
                brut = registry.estimate_cost(row.model_key, {'input': volume})
            except Exception:
                reel = brut = None
            if reel is not None and brut is not None and reel.priced and brut.priced:
                cache_ok = True
                cache_saved = brut.total - reel.total
        out.append({'u': row.user, 'key': row.model_key or row.model_label, 'label': row.model_label, 'priced': row.priced, 'reason': row.reason, 'internal': row.internal_cost, 'codeburn': row.codeburn_cost, 'calls': row.api_calls, 'total_tokens': row.total_tokens, 'tokens': {'input': row.tokens.get('input', 0), 'cache_read': row.tokens.get('cache_read', 0), 'cache_write_5m': row.tokens.get('cache_write_5m', 0)}, 'cache_ok': cache_ok, 'cache_saved': cache_saved, 'global': row.user == GLOBAL_USER})
    return out

def _harness_payload(view: ReportView) -> Optional[dict[str, Any]]:
    """Volumes d'appels par compte, sans coût — la source n'en porte pas.

    Seuls des **noms d'outils** et des compteurs sortent d'ici : ni requêtes,
    ni contenus de messages, ni résultats. C'est cette extraction appauvrie qui
    rend la lecture cross-comptes acceptable, et elle ne vaut que pour elle.
    """
    usage = view.usage
    if usage is None:
        return None
    comptes = []
    for user in sorted(usage.accounts):
        account = usage.accounts[user]
        comptes.append({'user': user, 'harness': account.harness_calls, 'legacy': account.legacy_sql_calls, 'other_mcp': account.other_mcp_calls, 'native': account.native_calls, 'capitalisation': account.capitalisation_calls, 'batch': account.batch_calls, 'sql_sessions': account.sql_sessions, 'compliant_sessions': account.compliant_sessions, 'depth': account.depth, 'last_seen': account.last_seen.strftime('%Y-%m-%d') if account.last_seen else '', 'monthly': {mois: {'harnais': counts.get('harnais', 0), 'postgres_direct': counts.get('postgres_direct', 0)} for mois, counts in sorted(account.monthly.items())}, 'families': {f: n for f, n in sorted(account.families.items())}, 'tools': {t: n for t, n in sorted(account.tools.items())}})
    return {'accounts': comptes}

def _rse_payload(view: ReportView) -> dict[str, Any]:
    try:
        facteurs = view.registry.list_rse()
        zones = view.registry.list_carbon_intensity()
    except Exception as exc:
        return {'error': str(exc), 'factors': [], 'zones': []}
    return {'error': '', 'factors': [{'model': f.get('model_key', ''), 'wh_in': f.get('wh_per_mtok_input', '—'), 'wh_out': f.get('wh_per_mtok_output', '—'), 'source': f.get('source', '—'), 'confidence': f.get('confidence', '—')} for f in facteurs], 'zones': [{'zone': z.get('zone', ''), 'gco2e': z.get('gco2e_per_kwh', '—'), 'source': z.get('source', '—')} for z in zones]}

def _meta_payload(view: ReportView, daily: list[dict[str, Any]]) -> dict[str, Any]:
    report = view.report
    data = report.data
    try:
        stats = view.registry.stats()
        nb_tarifs = int(stats.get('pricing_rows', 0))
        source_grille = stats.get('pricing_source') or 'source non déclarée'
    except Exception:
        nb_tarifs = 0
        source_grille = 'référentiel illisible'
    stamp = data.collected_at.strftime('%d/%m/%Y') if data.collected_at else ''
    fenetre_debut, fenetre_fin = data.measured_window
    return {'users': report.users, 'months': sorted({r['date'][:7] for r in daily if len(r['date']) >= 7}), 'run_rate_days': RUN_RATE_DAYS, 'recent_days': RECENT_DAYS, 'recent_divergence': RECENT_DIVERGENCE, 'recent_concentration': RECENT_CONCENTRATION, 'escalation_base_min': ESCALATION_BASE_MIN_PCT, 'host': host_bucket_stats(view.report), 'top_sessions': TOP_SESSIONS, 'top_activities': TOP_ACTIVITIES, 'top_harness_tools': TOP_HARNESS_TOOLS, 'switchover_min_calls': SWITCHOVER_MIN_CALLS, 'bascule_base_min': BASCULE_BASE_MIN, 'reconciliation_tolerance': RECONCILIATION_TOLERANCE_PCT, 'collapsed_models': list(report.collapsed_models), 'sessions_declared': report.sessions_by_user(), 'calls_declared': report.data.summary_calls_by_user(), 'csv_dir_name': data.csv_dir.name, 'pricing_rows': nb_tarifs, 'pricing_source': source_grille, 'period': data.period, 'window_days': data.window_days, 'window_from': fenetre_debut or '', 'window_to': fenetre_fin or '', 'collected': stamp, 'stale': data.stale, 'reserves': [inline_html(r) for r in annexe_reserves(report, view.usage)], 'rse': _rse_payload(view), 'legendes': {'titre': TITRE_LEGENDE, 'blocs': {cle: [[terme, inline_html(definition)] for terme, definition in bloc] for cle, bloc in legendes_payload().items()}}}

def build_payload(view: ReportView) -> dict[str, Any]:
    """Le jeu de données embarqué : une maille par grain filtrable.

    Chaque enregistrement porte son coût, calculé par la même arithmétique que
    la section correspondante du rapport. Les flottants sont sérialisés en
    pleine précision : le formatage n'intervient qu'à l'affichage.

    L'ordre des listes est celui du rapport, et il compte : deux additions
    flottantes dans le même ordre donnent le même bit.
    """
    daily = daily_records(view.report)
    return {'meta': _meta_payload(view, daily), 'rows': _rows_payload(view), 'daily': [{'u': r['user'], 'd': r['date'], 'tokens': r['tokens'], 'calls': r['calls'], 'sessions': r['sessions'], 'cost': r['cost']} for r in daily], 'activity': [{'u': r['user'], 'a': r['activity'], 'cost': r['cost'], 'turns': r['turns']} for r in activity_records(view.report)], 'sessions': [{'u': r['user'], 'd': r['started'], 'cost': r['cost'], 'calls': r['calls'], 'turns': r['turns']} for r in session_records(view.report)], 'harness': _harness_payload(view)}

def _asset(name: str) -> str:
    """Contenu d'un asset, inliné verbatim.

    Les assets vivent dans des fichiers séparés pour rester relisibles,
    testables et diffables ; le HTML produit, lui, doit s'ouvrir hors ligne
    depuis un partage réseau. Pas d'étape de construction entre les deux.
    """
    return (ASSETS / name).read_text(encoding='utf-8').rstrip()

def _payload_json(payload: dict[str, Any]) -> str:
    """JSON prêt à être posé dans un ``<script type="application/json">``.

    Le contenu d'un élément ``script`` est du texte brut : les entités HTML n'y
    sont **pas** décodées, donc ``&lt;`` s'y afficherait tel quel. Le ``<`` est
    donc neutralisé par une échappée JSON — ``JSON.parse`` la rend telle
    quelle, et la séquence ``</script`` ne peut plus apparaître.
    """
    brut = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    return brut.replace('<', '\\u003c')

def _freshness(meta: dict[str, Any]) -> str:
    if not meta['collected']:
        return f"<b>Collecte introuvable</b> — aucun <code>all_summary.csv</code> dans <code>{html.escape(meta['csv_dir_name'])}/</code>."
    ligne = f"Collecte du <b>{html.escape(meta['collected'])}</b>"
    if meta['stale']:
        ligne += ' — <b>ces chiffres décrivent un état passé</b>'
    ligne += f" · fenêtre mesurée <code>{html.escape(meta['period'])}</code>"
    if meta.get('window_days'):
        jours = meta['window_days']
        ligne += f" ({jours} {_pluriel(jours, 'jour')})"
    return ligne

def render_html(view: ReportView) -> str:
    """La page complète : squelette, données, style et comportement.

    Le squelette ne contient aucun chiffre. Les dix sections sont rendues par
    le JavaScript, y compris à l'état non filtré : un seul chemin de code sert
    tous les états, donc l'état par défaut ne peut pas diverger des autres.
    """
    payload = build_payload(view)
    meta = payload['meta']
    titres = section_titles(view)

    def texte(valeur: str) -> str:
        return html.escape(valeur, quote=False)
    ancres = ''.join((f'<a href="#{cle}">{texte(titre)}</a>' for cle, titre in titres))
    sections = ''.join((f'<section id="{cle}"><h2>{texte(titre)}</h2><div class="body" id="{cle}-body"></div></section>' for cle, titre in titres))
    return f"""<!DOCTYPE html>\n<html lang="fr">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>Consommation de la flotte d'agents — collecte du {html.escape(meta['collected'] or '?')}</title>\n<style>\n{_asset('fleet_dashboard.css')}\n</style>\n</head>\n<body>\n<div class="wrap">\n\n<header class="masthead">\n<h1>Consommation de la flotte d'agents</h1>\n<p class="sub">Pilotage de la démarche · {_freshness(meta)}</p>\n</header>\n\n<noscript>\n<p class="empty">Ce dashboard rend ses sections en JavaScript, pour que l'état\nfiltré et l'état complet empruntent le même chemin de calcul. Sans JavaScript,\nc'est le PDF du même nom qui porte les mêmes chiffres.</p>\n</noscript>\n\n<div class="toolbar">\n  <div class="field">\n    <label for="f-users">Comptes</label>\n    <select id="f-users" multiple size="4"></select>\n  </div>\n  <div class="field">\n    <label for="f-period">Période</label>\n    <select id="f-period"></select>\n  </div>\n  <div class="field">\n    <label for="reset">&nbsp;</label>\n    <button type="button" id="reset">Tout afficher</button>\n  </div>\n  <div class="spacer"></div>\n  <div class="field">\n    <label for="theme">&nbsp;</label>\n    <button type="button" id="theme">Basculer le thème</button>\n  </div>\n  <div class="state" id="etat"></div>\n</div>\n\n<nav class="anchors">{ancres}</nav>\n\n{sections}\n\n<footer>\nDocument <b>nominatif</b> — il associe un identifiant de compte à un montant.\nProduit dans <code>output/</code>, répertoire exclu de git ; il n'a pas vocation\nà être versé au dépôt ni diffusé hors du pilotage de la démarche. Il ne contient\nni chemin de projet, ni identifiant de session, ni requête.\n</footer>\n\n</div>\n<div id="tip"></div>\n\n<script id="fleet-data" type="application/json">{_payload_json(payload)}</script>\n<script>\n{_asset('fleet_dashboard.js')}\n</script>\n</body>\n</html>\n"""
