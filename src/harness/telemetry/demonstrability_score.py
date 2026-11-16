"""Scoped evidence assessment with explicit applicability and coverage."""
from __future__ import annotations
import dataclasses
import json
from dataclasses import dataclass
from typing import Optional
from harness.analysis.quality import DimensionScore, _compute_grade, _score_bar
import harness.telemetry.evidence_ledger as ledger

@dataclass(frozen=True)
class ProvenanceInput:
    """Combien de tables interrogées avaient été profilées au préalable.

    ``tables_queried`` compte les appels (pas les tables distinctes) à un
    outil de lecture de données portant un ``schema``/``table`` explicite ;
    ``tables_profiled`` ceux qui avaient été précédés, dans le même tour,
    d'un ``profile_table``/``describe_schema`` sur la même cible — c'est
    l'obligation « profile_table avant tout SQL » du CLAUDE.md, rendue
    mesurable plutôt que déclarative.
    """
    tables_queried: int = 0
    tables_profiled: int = 0

@dataclass(frozen=True)
class MeasurementQualityInput:
    """Agrégat des lignes ``measure`` du tour (triplet Measure, pas un nouveau)."""
    measures_total: int = 0
    measures_measured: int = 0
    measures_dangerous: int = 0

@dataclass(frozen=True)
class InformationLossInput:
    """Agrégat des lignes ``evidence`` du tour."""
    evidence_total: int = 0
    evidence_truncated: int = 0
    evidence_unknown_population: int = 0
    evidence_unknown_coverage: int = 0

@dataclass(frozen=True)
class SourceFreshnessInput:
    """Preuves catalogue des appels ; âges explicites conservés pour l'API pure historique."""
    column_index_age_hours: Optional[float] = None
    column_index_max_age_hours: float = 20.0
    etl_snapshot_age_hours: Optional[float] = None
    etl_snapshot_ttl_hours: float = 168.0
    catalog_evidence: Optional[tuple[dict, ...]] = None

@dataclass(frozen=True)
class ReproducibilityInput:
    """Échantillons sans graine, mesures approximées, registre dégradé."""
    samples_total: int = 0
    samples_unseeded: int = 0
    measures_total_for_approx: int = 0
    measures_approximate: int = 0
    registry_degraded: bool = False

@dataclass(frozen=True)
class DemonstrabilityReport:
    """Rapport de démontrabilité d'un tour d'analyse.

    Même convention que ``QualityReport`` : ``global_score`` vaut ``None``
    quand rien n'a pu être mesuré ou que la couverture est insuffisante —
    jamais un chiffre bâti sur un quart de preuve.
    """
    session_id: str
    global_score: Optional[float]
    grade: str
    dimensions: tuple[DimensionScore, ...]
    coverage: float = 0.0
    unmeasured: tuple[str, ...] = ()
    not_applicable: tuple[str, ...] = ()
    measured_score: Optional[float] = None
    anomalies: tuple[str, ...] = ()
    since_ts: str = ''
    since_call_id_resolved: bool = True
    calls_in_window: int = 0
    last_call_id: str = ''
WEIGHTS = {'provenance': 0.3, 'measurement_quality': 0.25, 'information_loss': 0.2, 'freshness': 0.15, 'reproducibility': 0.1}
MIN_GRADE_COVERAGE = 0.6
_PROFILING_TOOLS = frozenset({'profile_table', 'describe_schema'})
_DATA_ACCESS_TOOLS = frozenset({'check_duplicates', 'check_nulls', 'check_freshness', 'smart_sample', 'value_distribution', 'profile_column', 'audit_table', 'check_scd2_consistency', 'check_orphans', 'check_cardinality', 'validate_join', 'find_join_columns'})

def score_provenance(inp: ProvenanceInput) -> DimensionScore:
    if inp.tables_queried <= 0:
        return DimensionScore(name='provenance', score=0.0, weight=WEIGHTS['provenance'], verdict='N/A', details=('Aucun accès à cible explicite couvert par cette dimension dans ce tour ; execute_sql et execute_sql_batch ne sont pas évalués ici',), measured=True, applicable=False, reason='aucun appel de lecture de données portant une cible explicite dans ce tour')
    ratio = min(inp.tables_profiled / inp.tables_queried, 1.0)
    score = round(ratio * 100, 1)
    if ratio >= 0.9:
        verdict = 'OK'
    elif ratio >= 0.5:
        verdict = 'ALERTE'
    else:
        verdict = 'CRITIQUE'
    details = (f"{inp.tables_profiled}/{inp.tables_queried} accès précédés d'un profile_table/describe_schema sur la même cible",)
    return DimensionScore(name='provenance', score=score, weight=WEIGHTS['provenance'], verdict=verdict, details=details)

def score_measurement_quality(inp: MeasurementQualityInput) -> DimensionScore:
    if inp.measures_total <= 0:
        return DimensionScore(name='measurement_quality', score=0.0, weight=WEIGHTS['measurement_quality'], verdict='N/A', details=('Aucune mesure enregistrée dans evidence.db pour ce tour',), measured=False, reason="aucun outil à verdict calculé (validate_join, check_duplicates, value_distribution, check_freshness, km_healthcheck) n'a été appelé dans cette fenêtre")
    ratio = inp.measures_measured / inp.measures_total
    score = ratio * 100
    if inp.measures_dangerous > 0:
        verdict = 'CRITIQUE'
        score = min(score, 30.0)
    elif ratio >= 0.8:
        verdict = 'OK'
    else:
        verdict = 'ALERTE'
    details = (f'{inp.measures_measured}/{inp.measures_total} mesures effectivement mesurées et applicables',)
    if inp.measures_dangerous:
        details += (f'{inp.measures_dangerous} verdict(s) DANGEREUX',)
    return DimensionScore(name='measurement_quality', score=round(score, 1), weight=WEIGHTS['measurement_quality'], verdict=verdict, details=details)

def score_information_loss(inp: InformationLossInput) -> DimensionScore:
    if inp.evidence_total <= 0:
        return DimensionScore(name='information_loss', score=0.0, weight=WEIGHTS['information_loss'], verdict='N/A', details=('Aucune preuve SQL enregistrée dans evidence.db pour ce tour',), measured=False, reason="aucune preuve SQL enregistrée dans cette fenêtre ; cette absence ne prouve pas qu'aucune requête n'a été exécutée")
    if inp.evidence_unknown_coverage:
        return DimensionScore(name='information_loss', score=0.0, weight=WEIGHTS['information_loss'], verdict='N/A', measured=False, details=(f'Couverture non observée pour {inp.evidence_unknown_coverage}/{inp.evidence_total} preuve(s) SQL : retour et troncature ne sont pas établis',), reason='la présence du texte SQL ne prouve pas sa couverture de restitution')
    intact_ratio = (inp.evidence_total - inp.evidence_truncated) / inp.evidence_total
    penalty = inp.evidence_unknown_population / inp.evidence_total * 10.0
    score = max(0.0, min(100.0, intact_ratio * 100 - penalty))
    if inp.evidence_truncated == 0 and inp.evidence_unknown_population == 0:
        verdict = 'OK'
    elif intact_ratio >= 0.8:
        verdict = 'ALERTE'
    else:
        verdict = 'CRITIQUE'
    details = (f'{inp.evidence_truncated}/{inp.evidence_total} requêtes tronquées, {inp.evidence_unknown_population} sans dénominateur (population) connu',)
    return DimensionScore(name='information_loss', score=round(score, 1), weight=WEIGHTS['information_loss'], verdict=verdict, details=details)

def _age_score(age_hours: Optional[float], max_age_hours: float) -> Optional[float]:
    """100 à âge nul, 0 à `max_age_hours` et au-delà. `None` si âge inconnu."""
    if age_hours is None or max_age_hours <= 0:
        return None
    return max(0.0, min(100.0, 100.0 - 100.0 * age_hours / max_age_hours))

def score_freshness(inp: SourceFreshnessInput) -> DimensionScore:
    if inp.catalog_evidence is not None:
        states = [item.get('state') for item in inp.catalog_evidence]
        if not states or any((state not in ('verified', 'stale') for state in states)):
            return DimensionScore(name='freshness', score=0.0, weight=WEIGHTS['freshness'], verdict='N/A', measured=False, reason='garantie catalogue absente ou incomplète dans la fenêtre évaluée', details=('Catalogue historique ou non confirmé : seules les preuves serveur des appels sélectionnés font autorité.',))
        stale = states.count('stale')
        return DimensionScore(name='freshness', score=0.0 if stale else 100.0, weight=WEIGHTS['freshness'], verdict='CRITIQUE' if stale else 'OK', details=(f'Garantie catalogue à la date des appels : {len(states) - stale}/{len(states)} contrôles dans leur durée autorisée.', 'La fraîcheur des données source n’est pas mesurée par cette garantie catalogue.'))
    col_score = _age_score(inp.column_index_age_hours, inp.column_index_max_age_hours)
    etl_score = _age_score(inp.etl_snapshot_age_hours, inp.etl_snapshot_ttl_hours)
    scores = [s for s in (col_score, etl_score) if s is not None]
    if not scores:
        return DimensionScore(name='freshness', score=0.0, weight=WEIGHTS['freshness'], verdict='N/A', details=('Aucun âge de source fourni',), measured=False, reason='column_index_age_hours et etl_snapshot_age_hours non transmis à score_session')
    score = round(sum(scores) / len(scores), 1)
    verdict = 'OK' if score >= 80 else 'ALERTE' if score >= 40 else 'CRITIQUE'
    details: list[str] = []
    if inp.column_index_age_hours is not None:
        details.append(f'Index colonnes : {inp.column_index_age_hours:.1f}h (seuil {inp.column_index_max_age_hours:.0f}h)')
    if inp.etl_snapshot_age_hours is not None:
        details.append(f'Snapshot ETL : {inp.etl_snapshot_age_hours:.1f}h (TTL {inp.etl_snapshot_ttl_hours:.0f}h)')
    return DimensionScore(name='freshness', score=score, weight=WEIGHTS['freshness'], verdict=verdict, details=tuple(details))

def score_reproducibility(inp: ReproducibilityInput) -> DimensionScore:
    has_samples = inp.samples_total > 0
    has_approx = inp.measures_total_for_approx > 0
    if not has_samples and (not has_approx) and (not inp.registry_degraded):
        return DimensionScore(name='reproducibility', score=0.0, weight=WEIGHTS['reproducibility'], verdict='N/A', details=('Aucune donnée de reproductibilité pour ce tour',), measured=False, reason='ni échantillon, ni mesure approximée, ni registre dégradé observés dans ce tour')
    score = 100.0
    details: list[str] = []
    if has_samples:
        ratio_unseeded = inp.samples_unseeded / inp.samples_total
        score -= ratio_unseeded * 40.0
        details.append(f'{inp.samples_unseeded}/{inp.samples_total} échantillons sans graine explicite')
    if has_approx:
        ratio_approx = inp.measures_approximate / inp.measures_total_for_approx
        score -= ratio_approx * 30.0
        details.append(f'{inp.measures_approximate}/{inp.measures_total_for_approx} mesures marquées approximatives')
    if inp.registry_degraded:
        score -= 50.0
        details.append('registre de preuves dégradé pendant ce tour — traçage incomplet')
    score = max(0.0, min(100.0, score))
    verdict = 'OK' if score >= 80 else 'ALERTE' if score >= 40 else 'CRITIQUE'
    return DimensionScore(name='reproducibility', score=round(score, 1), weight=WEIGHTS['reproducibility'], verdict=verdict, details=tuple(details))

def score_session(session_id: str, *, provenance: Optional[ProvenanceInput]=None, measurement_quality: Optional[MeasurementQualityInput]=None, information_loss: Optional[InformationLossInput]=None, freshness: Optional[SourceFreshnessInput]=None, reproducibility: Optional[ReproducibilityInput]=None) -> DemonstrabilityReport:
    """Calcule le score de démontrabilité d'un tour d'analyse.

    Une dimension **non fournie** est non mesurée — exclue de la
    pondération, jamais créditée. Reprend sans variante l'algorithme à
    plancher garanti de ``quality_engine.score_table`` : le numérateur ne
    compte que les dimensions mesurées, le dénominateur ne compte que les
    dimensions applicables, ce qui rend le score monotone (perdre une
    mesure ne peut que le faire baisser ou le laisser stable, jamais
    monter).
    """
    dims: list[DimensionScore] = [score_provenance(provenance) if provenance is not None else _unmeasured('provenance', 'dimension non collectée'), score_measurement_quality(measurement_quality) if measurement_quality is not None else _unmeasured('measurement_quality', 'dimension non collectée'), score_information_loss(information_loss) if information_loss is not None else _unmeasured('information_loss', 'dimension non collectée'), score_freshness(freshness) if freshness is not None else _unmeasured('freshness', 'dimension non collectée'), score_reproducibility(reproducibility) if reproducibility is not None else _unmeasured('reproducibility', 'dimension non collectée')]
    counted = [d for d in dims if d.counts]
    counted_weight = sum((d.weight for d in counted))
    applicable_weight = sum((d.weight for d in dims if d.applicable))
    coverage = counted_weight / applicable_weight if applicable_weight else 0.0
    measured_score = round(sum((d.score * d.weight for d in counted)) / counted_weight, 1) if counted_weight > 0 else None
    if counted_weight > 0 and coverage >= MIN_GRADE_COVERAGE:
        global_score: Optional[float] = round(sum((d.score * d.weight for d in counted)) / applicable_weight, 1)
        grade = _compute_grade(global_score)
    else:
        global_score = None
        grade = '?'
    unmeasured = tuple((f"{d.name} : {d.reason or 'non mesurée'}" for d in dims if not d.measured))
    not_applicable = tuple((f"{d.name} : {d.reason or 'sans objet'}" for d in dims if d.measured and (not d.applicable)))
    anomalies: list[str] = [f'{d.name} : CRITIQUE' for d in dims if d.verdict == 'CRITIQUE']
    if coverage < MIN_GRADE_COVERAGE:
        anomalies.append(f'couverture insuffisante : {coverage:.0%} du poids applicable mesuré (minimum {MIN_GRADE_COVERAGE:.0%} pour un grade)')
    elif unmeasured:
        anomalies.append(f'couverture partielle : {coverage:.0%} du poids applicable mesuré — {len(unmeasured)} dimension(s) non mesurée(s)')
    return DemonstrabilityReport(session_id=session_id, global_score=global_score, grade=grade, dimensions=tuple(dims), coverage=round(coverage, 4), unmeasured=unmeasured, not_applicable=not_applicable, measured_score=measured_score, anomalies=tuple(anomalies))

def _unmeasured(name: str, reason: str) -> DimensionScore:
    return DimensionScore(name=name, score=0.0, weight=WEIGHTS[name], verdict='N/A', details=(f'Non mesurée — {reason}',), measured=False, reason=reason)

def collect_provenance(session_id: str, since_ts: Optional[str]=None) -> ProvenanceInput:
    """Reconstruit la provenance depuis les ``tool_call`` d'une session.

    Parcourt TOUS les appels de la session dans l'ordre d'enregistrement —
    pas seulement ceux de la fenêtre — pour mémoriser chaque cible
    ``(schema, table)`` vue sur un outil de profilage : une table profilée
    au tour 1 reste profilée au tour 3, même si le score ne porte que sur
    ce qui suit un ``since_call_id`` donné. Seules les requêtes DE LA
    FENÊTRE comptent au dénominateur — c'est elles, pas le profilage
    antérieur, que `since_ts` restreint lorsqu'il est explicitement fourni.
    Le parcours par curseur réutilise plutôt sa capture et ses identifiants via
    `_provenance_from_rows`, afin que toutes les dimensions portent sur les
    mêmes appels malgré une correction d'horloge ou un ajout concurrent.
    """
    return _provenance_from_rows(ledger.calls_for_session(session_id), since_ts=since_ts)

def _provenance_from_rows(rows, *, since_ts=None, window_call_ids=None) -> ProvenanceInput:
    """Keep earlier profile context while counting only the captured window."""
    rows = sorted(rows, key=lambda row: row['id'])
    profiled: set[tuple[str, str, str]] = set()
    queried = 0
    queried_profiled = 0
    for row in rows:
        tool = row['tool']
        try:
            args = json.loads(row['args_json'])
        except (TypeError, ValueError):
            args = {}
        if not isinstance(args, dict):
            continue
        if tool == 'describe_schema' and row['status'] == 'ok':
            scope = args.get('_observed_scope', {})
            tables = scope.get('tables', []) if isinstance(scope, dict) else []
            if isinstance(tables, list):
                for target in tables:
                    if isinstance(target, dict) and all((isinstance(target.get(key), str) and target[key] for key in ('db', 'schema', 'table'))):
                        profiled.add((target['db'], target['schema'], target['table']))
            if '_observed_scope' in args:
                continue
        schema = args.get('schema')
        table = args.get('table')
        if not schema or not table:
            continue
        cle = (str(args.get('db') or 'dwh'), str(schema), str(table))
        if tool in _PROFILING_TOOLS and row['status'] == 'ok':
            profiled.add(cle)
        elif tool in _DATA_ACCESS_TOOLS:
            if window_call_ids is not None and row['call_id'] not in window_call_ids:
                continue
            if since_ts and row['ts'] <= since_ts:
                continue
            queried += 1
            if cle in profiled:
                queried_profiled += 1
    return ProvenanceInput(tables_queried=queried, tables_profiled=queried_profiled)

def collect_measurement_quality(call_ids: list[str]) -> MeasurementQualityInput:
    total = measured = dangerous = 0
    for cid in call_ids:
        for row in ledger.measures_for_call(cid):
            total += 1
            if row['measured'] and row['applicable']:
                measured += 1
            if row['verdict'] == 'DANGEREUX':
                dangerous += 1
    return MeasurementQualityInput(measures_total=total, measures_measured=measured, measures_dangerous=dangerous)

def collect_information_loss(call_ids: list[str]) -> InformationLossInput:
    total = truncated = unknown_pop = unknown_coverage = 0
    for cid in call_ids:
        for row in ledger.evidence_for_call(cid):
            if row['domain'] != 'sql':
                continue
            total += 1
            if row['truncated']:
                truncated += 1
            if row['population'] is None:
                unknown_pop += 1
            if not row['coverage_known']:
                unknown_coverage += 1
    return InformationLossInput(evidence_total=total, evidence_truncated=truncated, evidence_unknown_population=unknown_pop, evidence_unknown_coverage=unknown_coverage)

def collect_reproducibility(call_ids: list[str]) -> ReproducibilityInput:
    approx_total = approx_count = 0
    for cid in call_ids:
        for row in ledger.measures_for_call(cid):
            approx_total += 1
            if row['approximate']:
                approx_count += 1
    degraded, _reason = ledger.is_degraded()
    return ReproducibilityInput(measures_total_for_approx=approx_total, measures_approximate=approx_count, registry_degraded=degraded)

def collect_from_ledger(session_id: str, *, since_call_id: Optional[str]=None, column_index_age_hours: Optional[float]=None, etl_snapshot_age_hours: Optional[float]=None, catalog_freshness_provider=None) -> DemonstrabilityReport:
    """Construit les cinq entrées depuis ``evidence.db`` et calcule le score.

    Le fournisseur serveur reçoit la fenêtre capturée et ses preuves
    enregistrées. Sans preuve, la fraîcheur catalogue reste non mesurée ; les
    âges globaux historiques ne peuvent pas requalifier cette fenêtre.

    ``since_call_id`` fenêtre le score sur les appels enregistrés APRÈS cet
    appel (exclu), selon leur séquence persistante, plutôt que sur la session
    entière. Les horodatages égaux ou en recul ne retirent aucun de ces appels.
    Sans ça, demander le
    score après plusieurs analyses dans le même fil mélange toujours tout
    l'historique cumulé : une première analyse rigoureuse peut masquer un
    relâchement bien plus tard, et rien ne permet de noter isolément « ce
    que je viens de faire ». Le rapport renvoyé porte ``last_call_id`` —
    à repasser en ``since_call_id`` au prochain appel pour chaîner.

    Un ``since_call_id`` introuvable dans cette session (faute de frappe,
    identifiant d'une autre session) ne fait pas basculer silencieusement
    sur la session complète : `since_call_id_resolved=False` le signale
    dans le rapport, formaté en avertissement explicite par
    ``format_report`` — un fenêtrage qui échoue à se poser ne doit jamais
    se lire comme une session entière notée sans réserve.
    """
    with ledger.assessment_scope(session_id):
        all_rows = ledger.calls_for_session(session_id)
        since_ts: Optional[str] = None
        resolved = True
        rows = all_rows
        if since_call_id:
            cursor = next((row for row in all_rows if row['call_id'] == since_call_id), None)
            resolved = cursor is not None
            if cursor is not None:
                since_ts = cursor['ts']
                rows = [row for row in all_rows if row['id'] > cursor['id']]
        call_ids = [r['call_id'] for r in rows]
        try:
            catalog_evidence = tuple(catalog_freshness_provider(rows)) if resolved and catalog_freshness_provider is not None else ({'state': 'unknown'},)
        except Exception:
            catalog_evidence = ({'state': 'unknown'},)
        report = score_session(session_id, provenance=_provenance_from_rows(all_rows, window_call_ids=frozenset(call_ids)), measurement_quality=collect_measurement_quality(call_ids), information_loss=collect_information_loss(call_ids), freshness=SourceFreshnessInput(catalog_evidence=catalog_evidence), reproducibility=collect_reproducibility(call_ids))
        return dataclasses.replace(report, since_ts=since_ts or '', since_call_id_resolved=resolved, calls_in_window=len(rows), last_call_id=rows[0]['call_id'] if rows else '')
_CAVEATS = ("Ce score mesure l'adossement aux preuves (ai-je mesuré ce dont je parle), pas la justesse du raisonnement. Une analyse qui répond à côté de la question peut obtenir un score élevé.", "Un score élevé ne vaut que pour les dimensions effectivement mesurées (voir couverture ci-dessus) — ce n'est pas une probabilité de justesse, et il ne doit jamais être lu comme tel.")

def format_report(report: DemonstrabilityReport) -> str:
    parts: list[str] = [f'=== Score de démontrabilité — session {report.session_id} ===', '']
    if not report.since_call_id_resolved:
        parts.append("⚠ since_call_id introuvable dans evidence.db pour cette session — score calculé sur LA SESSION COMPLÈTE par défaut, pas sur la fenêtre demandée. Vérifier l'identifiant transmis.")
    if report.since_ts:
        parts.append(f"Fenêtre : après l'appel repère, selon l'ordre du registre (horodatage du repère : {report.since_ts}) ({report.calls_in_window} appel(s) inclus)")
    else:
        parts.append(f'Fenêtre : session complète ({report.calls_in_window} appel(s) inclus)')
    if report.last_call_id:
        parts.append(f'  → Pour noter uniquement la suite de ce point : demonstrability_score(since_call_id="{report.last_call_id}")')
    parts.append('')
    if report.global_score is None:
        motif = 'aucune dimension mesurée' if report.coverage <= 0.0 else f'couverture de {report.coverage:.0%}, sous le seuil de {MIN_GRADE_COVERAGE:.0%} requis pour un grade'
        parts.append(f'Score global : non calculable — {motif}')
    else:
        parts.append(f'Score global : {report.global_score:.0f}/100 — Grade {report.grade}')
    parts.append(f'  Couverture : {report.coverage:.0%} du poids applicable effectivement mesuré')
    if report.global_score is not None and report.measured_score is not None and (report.coverage < 1.0):
        parts.append(f'  Sur le seul périmètre mesuré : {report.measured_score:.0f}/100 — indicatif, non comparable')
    parts.append('')
    parts.append('--- Dimensions ---')
    for d in report.dimensions:
        if d.counts:
            bar, valeur = (_score_bar(d.score), f'{d.score:5.1f}/100')
        else:
            bar, valeur = (_score_bar(None), '    —    ')
        parts.append(f'  {d.name:<20s} {bar} {valeur} [{d.verdict}] (poids {d.weight:.0%})')
        for detail in d.details:
            parts.append(f'    → {detail}')
    parts.append('')
    if report.unmeasured:
        parts.append('--- Non mesuré (exclu du score) ---')
        for u in report.unmeasured:
            parts.append(f'  ? {u}')
        parts.append('')
    if report.not_applicable:
        parts.append('--- Sans objet (exclu du score) ---')
        for n in report.not_applicable:
            parts.append(f'  – {n}')
        parts.append('')
    if report.anomalies:
        parts.append('--- Anomalies ---')
        for a in report.anomalies:
            parts.append(f'  🔴 {a}')
        parts.append('')
    parts.append('--- Limites de ce score ---')
    for c in _CAVEATS:
        parts.append(f'  ⚠ {c}')
    return '\n'.join(parts)
