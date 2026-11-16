"""Deterministic quality scoring over explicit observations and injected policy.

This module performs no source or persistence access. Missing dimensions remain
unmeasured and cannot improve a quality score. The settings reader is supplied
by the caller under its existing authority and transaction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from typing import Protocol
from .measure import Measure


class QualitySettings(Protocol):
    def get_freshness_override(self, db: str, schema: str, table: str) -> dict | None: ...
    def get_freshness_sla(self, frequency: str) -> dict | None: ...
    def get_freshness_schema_default(self, db: str, schema: str) -> dict | None: ...
    def get_completeness_thresholds(self, db: str, schema: str, table: str) -> list[dict]: ...
    def get_spof(self, db: str, schema: str, table: str) -> dict | None: ...


class QualityMonitoringUnavailable(ValueError):
    """No explicitly configured observation source for overview freshness."""

    code = "quality_monitoring_unavailable"


# ── Structures d'entrée ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class FreshnessInput:
    """Métriques de fraîcheur pour une table."""
    delay_hours: float          # Délai en heures depuis le dernier update
    frequency: str = ""         # Fréquence DMT (Multi-quotidien, Quotidien, etc.)
    dmt_verdict: str = ""       # Verdict DMT brut (OK / Anomalie)


@dataclass(frozen=True)
class CompletenessInput:
    """Métriques de complétude."""
    fill_rates: dict[str, float] = field(default_factory=dict)
    # {column_name: fill_pct} — ex: {"contract_code": 100.0, "contract_amount": 4.2}
    #: Nombre total de colonnes éligibles de la table, quand `fill_rates`
    #: n'en couvre qu'une partie (plafond de collecte sur une table large).
    #: 0 = pas de sous-ensemble, `fill_rates` est exhaustif. Exposer ce
    #: dénominateur évite qu'une mesure sur 30 colonnes parmi 120 se lise
    #: comme une mesure sur toute la table.
    columns_total: int = 0


@dataclass(frozen=True)
class ConsistencyInput:
    """Métriques de cohérence SCD2.

    ``duplicates_checked`` et ``dates_checked`` disent si le contrôle
    correspondant a réellement été exécuté. Sans eux, un compteur à zéro
    était indiscernable d'un contrôle non fait, et la dimension sortait à
    100/OK sans qu'aucune requête ait été émise.
    """
    total_rows: int = 0
    active_duplicates: int = 0   # Nombre de clés avec doublons actifs
    incoherent_dates: int = 0    # Nombre de lignes start_date > end_date
    is_scd2: bool = False
    duplicates_checked: bool = False
    dates_checked: bool = False
    #: L'absence d'historisation a-t-elle été CONSTATÉE en base, ou
    #: seulement supposée ? Déclarer la dimension « sans objet » retire son
    #: poids du dénominateur et fait donc **monter** le score : c'est le
    #: traitement le plus favorable, et il ne doit jamais être accordé sur
    #: une supposition. `is_scd2` vient en pratique de l'index de colonnes,
    #: où un faux peut signifier « je ne sais pas ». Par défaut à faux : le
    #: chemin sûr est celui qu'on obtient sans rien déclarer.
    scd2_confirmed: bool = False


@dataclass(frozen=True)
class ReferentialInput:
    """Métriques d'intégrité référentielle (depuis le KM)."""
    total_joins: int = 0
    healthy_joins: int = 0
    avg_orphan_rate: float = 0.0  # Moyenne des taux d'orphelins


@dataclass(frozen=True)
class VolumeInput:
    """Métriques de volumétrie."""
    current_rows: int = 0
    previous_rows: int = 0       # Volume J-1 (0 si indisponible)
    reference_label: str = 'J-1'  # Explicit comparable reference; historical default preserved.


# ── Structures de sortie ─────────────────────────────────────────────────────

@dataclass(frozen=True)
class DimensionScore:
    """Score d'une dimension de qualité.

    ``measured`` et ``applicable`` distinguent trois états que le verdict
    ``N/A`` confondait — reprise du triplet de ``CostBreakdown`` (domaine
    coût), où « mesuré à zéro » ne doit jamais se lire comme « non
    mesurable » :

    - ``measured=True,  applicable=True``  → la dimension a été mesurée ;
      son score compte dans la pondération.
    - ``measured=True,  applicable=False`` → il n'y a rien à mesurer et on
      le sait (table non-SCD2, aucune jointure KM). Exclue du calcul.
    - ``measured=False``                   → on ne sait rien (collecteur en
      échec, entrée non fournie). Exclue du calcul, et comptée comme un
      trou de couverture.

    ``score`` reste renseigné dans les trois cas pour ne pas casser les
    appelants, mais il n'est **pris en compte dans le score global que si
    la dimension est à la fois mesurée et applicable**.
    """
    name: str               # freshness, completeness, consistency, referential, volume
    score: float            # 0-100
    weight: float           # Pondération (0.0-1.0)
    verdict: str            # OK / ALERTE / CRITIQUE / N/A
    details: tuple[str, ...] = ()  # Détails explicatifs
    measured: bool = True   # A-t-on su mesurer cette dimension ?
    applicable: bool = True # Y avait-il quelque chose à mesurer ?
    reason: str = ""        # Obligatoire dès que measured ou applicable est faux

    def __post_init__(self) -> None:
        # Le triplet measured/applicable/reason n'est plus une deuxième
        # implémentation indépendante du même invariant que `Measure` :
        # il est validé par `Measure` elle-même, pour que les deux ne
        # puissent jamais diverger. `score` garde sa convention propre
        # (toujours un nombre, 0.0 par défense quand la dimension ne
        # compte pas) — c'est une donnée d'affichage, distincte de
        # `Measure.value`, qui lui vaut None dès que la dimension ne
        # compte pas.
        valeur = self.score if (self.measured and self.applicable) else None
        object.__setattr__(
            self, "_mesure",
            Measure(value=valeur, measured=self.measured,
                   applicable=self.applicable, reason=self.reason))

    @property
    def mesure(self) -> Measure:
        """Représentation canonique de l'état de mesure de cette dimension.

        Pour tout consommateur qui veut la brique `Measure` plutôt que
        les trois champs épars — c'est ce que lira le score de
        démontrabilité, qui ne doit pas réinventer un quatrième triplet.
        """
        return self._mesure

    @property
    def counts(self) -> bool:
        """La dimension pèse-t-elle dans le score global ?"""
        return self._mesure.counts


@dataclass(frozen=True)
class QualityReport:
    """Rapport qualité complet pour une table.

    ``global_score`` vaut ``None`` quand **aucune** dimension n'a pu être
    mesurée : un score non calculable ne s'affiche jamais comme un chiffre,
    de la même façon qu'un coût non calculable ne s'affiche jamais à 0 $.
    ``grade`` vaut alors ``"?"``, de même que lorsque la couverture passe
    sous ``MIN_GRADE_COVERAGE`` — une lettre engage trop pour être posée
    sur un quart de mesure.
    """
    db: str
    schema: str
    table: str
    global_score: Optional[float]           # 0-100, ou None si rien n'a été mesuré
    grade: str                              # A / B / C / D / F / ?
    dimensions: tuple[DimensionScore, ...]  # 5 dimensions
    is_spof: bool = False
    spof_impact: str = ""
    anomalies: tuple[str, ...] = ()         # Anomalies détectées
    coverage: float = 1.0                   # Part du poids APPLICABLE mesurée (0.0-1.0)
    unmeasured: tuple[str, ...] = ()        # Dimensions non mesurées (nom : raison)
    not_applicable: tuple[str, ...] = ()    # Dimensions sans objet (nom : raison)
    #: Moyenne sur le seul périmètre mesuré. Indicateur SECONDAIRE : il
    #: n'est pas monotone (perdre une mauvaise mesure le fait monter) et
    #: n'est pas comparable d'une table à l'autre si les couvertures
    #: diffèrent. Ne jamais l'utiliser pour noter, trier ou alerter.
    measured_score: Optional[float] = None


# ── Constantes ────────────────────────────────────────────────────────────────

WEIGHTS = {
    "freshness": 0.25,
    "completeness": 0.25,
    "consistency": 0.20,
    "referential": 0.15,
    "volume": 0.15,
}

#: Couverture minimale pour qu'un score ET un grade soient émis. En deçà, le
#: rapport n'affiche ni chiffre ni lettre, seulement la couverture atteinte et
#: la liste de ce qui manque.
#:
#: Le seuil ne protège pas seulement contre l'excès de confiance : il est ce
#: qui empêche la non-monotonie d'une moyenne partielle de devenir exploitable
#: (voir le commentaire dans ``score_table``). Deux scores calculés sur des
#: couvertures différentes ne sont pas comparables ; n'en publier aucun sous le
#: seuil est la seule façon d'empêcher qu'on les compare quand même.
MIN_GRADE_COVERAGE = 0.60

_GRADE_THRESHOLDS = [
    (90, "A"),
    (75, "B"),
    (60, "C"),
    (40, "D"),
    (0, "F"),
]


def _compute_grade(score: float) -> str:
    """Convertit un score 0-100 en grade A-F."""
    for threshold, grade in _GRADE_THRESHOLDS:
        if score >= threshold:
            return grade
    return "F"


# ── Moteur de scoring ────────────────────────────────────────────────────────

class QualityEngine:
    """Moteur de scoring qualité déterministe.

    Toutes les méthodes ``score_*`` sont des fonctions pures :
    même entrée → même sortie, sans effet de bord.
    """

    def __init__(self, registry: QualitySettings) -> None:
        self._registry = registry

    # ── Scorers par dimension ─────────────────────────────────────────────

    def score_freshness(self, inp: FreshnessInput,
                        db: str = "dwh", schema: str = "",
                        table: str = "") -> DimensionScore:
        """Score de fraîcheur.

        Chaîne de résolution (premier trouvé gagne) :
        1. Override table-spécifique dans le registre
        2. SLA de la fréquence DMT
        3. Fréquence par défaut du schéma (fallback)
        4. Pas de seuil → N/A (score 50)
        """
        details: list[str] = []
        alert_h: Optional[float] = None
        critical_h: Optional[float] = None

        # 1. Override table-spécifique ?
        if schema and table:
            override = self._registry.get_freshness_override(db, schema, table)
            if override:
                alert_h = override["alert_hours"]
                critical_h = override["critical_hours"]
                details.append(f"Override : alerte {alert_h}h, critique {critical_h}h")

        # 2. SLA par fréquence DMT
        if alert_h is None and inp.frequency:
            sla = self._registry.get_freshness_sla(inp.frequency)
            if sla:
                alert_h = sla["alert_hours"]
                critical_h = sla["critical_hours"]
                details.append(f"SLA '{inp.frequency}' : alerte {alert_h}h, critique {critical_h}h")

        # 3. Fallback : fréquence par défaut du schéma
        if alert_h is None and schema:
            schema_default = self._registry.get_freshness_schema_default(db, schema)
            if schema_default:
                alert_h = schema_default["alert_hours"]
                critical_h = schema_default["critical_hours"]
                freq = schema_default["frequency"]
                details.append(f"SLA schéma '{schema}' → '{freq}' : "
                               f"alerte {alert_h}h, critique {critical_h}h")

        # 4. Pas de seuil → N/A
        if alert_h is None or critical_h is None:
            details.append(f"Délai : {inp.delay_hours:.1f}h — aucun SLA défini")
            if inp.dmt_verdict:
                details.append(f"Verdict DMT : {inp.dmt_verdict}")
            return DimensionScore(
                name="freshness", score=50.0, weight=WEIGHTS["freshness"],
                verdict="N/A", details=tuple(details),
                measured=False,
                reason=("aucun SLA de fraîcheur défini pour cette table — le "
                        "délai est connu mais rien ne permet de le juger"),
            )

        # 4. Calcul du score
        details.append(f"Délai : {inp.delay_hours:.1f}h")
        if inp.delay_hours <= alert_h:
            score, verdict = 100.0, "OK"
        elif inp.delay_hours <= critical_h:
            # Interpolation linéaire entre alert et critical
            ratio = (inp.delay_hours - alert_h) / (critical_h - alert_h)
            score = 100.0 - (ratio * 50.0)
            verdict = "ALERTE"
            details.append(f"Entre seuil alerte ({alert_h}h) et critique ({critical_h}h)")
        else:
            score = 0.0
            verdict = "CRITIQUE"
            details.append(f"Dépasse le seuil critique ({critical_h}h)")

        if inp.dmt_verdict:
            details.append(f"Verdict DMT : {inp.dmt_verdict}")

        return DimensionScore(
            name="freshness", score=round(score, 1),
            weight=WEIGHTS["freshness"], verdict=verdict,
            details=tuple(details),
        )

    def score_completeness(self, inp: CompletenessInput,
                           db: str = "dwh", schema: str = "",
                           table: str = "") -> DimensionScore:
        """Score de complétude.

        Pour chaque colonne ayant un seuil dans le registre :
        ratio = min(fill_pct / threshold, 1.0) × 100
        Score = moyenne des ratios.
        """
        details: list[str] = []

        if not inp.fill_rates:
            return DimensionScore(
                name="completeness", score=100.0, weight=WEIGHTS["completeness"],
                verdict="N/A", details=("Aucune colonne à vérifier",),
                measured=False,
                reason="aucun taux de remplissage fourni — complétude non mesurée",
            )

        thresholds = {}
        if schema and table:
            for t in self._registry.get_completeness_thresholds(db, schema, table):
                thresholds[t["column_name"]] = t["min_fill_pct"]

        if not thresholds:
            # Pas de seuils définis → évaluer avec un seuil par défaut de 80%
            scores = []
            for col, pct in inp.fill_rates.items():
                ratio = min(pct / 80.0, 1.0) * 100.0
                scores.append(ratio)
                if pct < 80.0:
                    details.append(f"{col} : {pct}% (seuil par défaut 80%)")
            avg = sum(scores) / len(scores) if scores else 100.0
        else:
            scores = []
            for col, threshold in thresholds.items():
                pct = inp.fill_rates.get(col)
                if pct is None:
                    continue  # Colonne non mesurée
                ratio = min(pct / threshold, 1.0) * 100.0
                scores.append(ratio)
                if pct < threshold:
                    details.append(f"{col} : {pct}% < seuil {threshold}%")
                else:
                    details.append(f"{col} : {pct}% ✓")
            if not scores:
                # Des seuils existent, mais aucune des colonnes seuillées
                # n'a de taux de remplissage : rien n'a été comparé. Le
                # `else 100.0` d'origine créditait ici un sans-faute sans
                # avoir rien vérifié — exactement le défaut que ce module
                # corrige, mais survenant à l'intérieur d'une dimension.
                #
                # Le cas n'est pas théorique : `_audit_quality_score`
                # (server.py) reconstruit `fill_rates` par une regex
                # `(\w+)_pct` sur du texte tabulé, et ces noms n'ont aucune
                # raison de coïncider avec les `column_name` du registre.
                return DimensionScore(
                    name="completeness", score=0.0,
                    weight=WEIGHTS["completeness"], verdict="N/A",
                    details=(f"{len(thresholds)} colonne(s) seuillée(s), "
                             f"aucune mesurée",),
                    measured=False,
                    reason=("aucune colonne seuillée ne figure dans les taux "
                            "de remplissage fournis — rien n'a été comparé"),
                )
            avg = sum(scores) / len(scores)

        # Dire sur combien de colonnes la mesure porte réellement.
        if inp.columns_total and inp.columns_total > len(inp.fill_rates):
            details.append(
                f"Mesure portant sur {len(inp.fill_rates)} colonne(s) "
                f"sur {inp.columns_total} éligibles")

        # Verdict
        if avg >= 90:
            verdict = "OK"
        elif avg >= 60:
            verdict = "ALERTE"
        else:
            verdict = "CRITIQUE"

        return DimensionScore(
            name="completeness", score=round(avg, 1),
            weight=WEIGHTS["completeness"], verdict=verdict,
            details=tuple(details),
        )

    def score_consistency(self, inp: ConsistencyInput) -> DimensionScore:
        """Score de cohérence SCD2.

        Si non-SCD2 → 100 (pas applicable).
        Sinon : pénalité pour doublons actifs et dates incohérentes.
        """
        if not inp.is_scd2:
            if not inp.scd2_confirmed:
                # Absence d'historisation supposée, pas constatée : on ne
                # retire pas son poids du dénominateur, ce qui reviendrait
                # à récompenser une table pour une information qu'on n'a
                # pas vérifiée.
                return DimensionScore(
                    name="consistency", score=0.0,
                    weight=WEIGHTS["consistency"], verdict="N/A",
                    details=("Historisation SCD2 non confirmée",),
                    measured=False,
                    reason=("absence d'historisation supposée mais non "
                            "constatée en base — dimension non évaluée"),
                )
            return DimensionScore(
                name="consistency", score=100.0, weight=WEIGHTS["consistency"],
                verdict="N/A", details=("Table non-SCD2 — vérification non applicable",),
                applicable=False,
                reason="table non-SCD2 — aucune cohérence d'historisation à vérifier",
            )

        # Une table SCD2 sur laquelle aucun contrôle n'a été exécuté n'est
        # pas « cohérente » : elle est non évaluée.
        #
        # L'appel `ConsistencyInput(is_scd2=True)` — celui que faisaient
        # `quality_score` et `audit_table` — portait des compteurs à zéro
        # par défaut et sortait donc à 100/OK, `measured=True`, à plein
        # poids, sans qu'une seule requête ait été émise. Cette dimension
        # fabriquée suffisait à elle seule à faire franchir le seuil de
        # couverture et à débloquer un grade.
        #
        # Les DEUX contrôles sont exigés, pas un seul. Une note partielle
        # ne peut pas être monotone : le score étant `100 − pénalités`,
        # perdre un contrôle supprime sa pénalité et fait MONTER la note.
        # Mesuré, 1 doublon et 1 date incohérente sur 100 lignes donnent
        # 80 (ALERTE) ; en perdant le contrôle des dates, la même table
        # sort à 90 (OK). Le verdict s'améliore parce qu'on a cessé de
        # regarder.
        #
        # Compter la pénalité manquante à son maximum serait l'erreur
        # symétrique — supposer le pire d'une chose non observée. Reste
        # donc à ne pas publier la dimension tant qu'elle n'est pas
        # complète, exactement comme le score global sous son seuil de
        # couverture.
        if not (inp.duplicates_checked and inp.dates_checked):
            manquants = []
            if not inp.duplicates_checked:
                manquants.append("doublons de versions courantes")
            if not inp.dates_checked:
                manquants.append("incohérences de dates")
            return DimensionScore(
                name="consistency", score=0.0, weight=WEIGHTS["consistency"],
                verdict="N/A",
                details=("Contrôle d'historisation incomplet : "
                         + ", ".join(manquants) + " non vérifiés",),
                measured=False,
                reason=("cohérence SCD2 partiellement vérifiée — "
                        + ", ".join(manquants) + " non contrôlés"),
            )

        # Les pénalités se calculent en proportion du volume. Sans lui, un
        # décompte d'anomalies n'est pas interprétable : mieux vaut le dire
        # que de renvoyer 100 faute de dénominateur.
        if inp.total_rows <= 0:
            return DimensionScore(
                name="consistency", score=0.0, weight=WEIGHTS["consistency"],
                verdict="N/A",
                details=("Volume de référence inconnu",),
                measured=False,
                reason=("nombre de lignes inconnu — une anomalie ne peut pas "
                        "être rapportée au volume"),
            )

        details: list[str] = []
        score = 100.0

        # Ici, les deux contrôles ont nécessairement été exécutés (le cas
        # partiel est sorti plus haut) : les drapeaux ne sont pas retestés.

        # Pénalité doublons actifs
        if inp.active_duplicates > 0 and inp.total_rows > 0:
            dup_pct = (inp.active_duplicates / inp.total_rows) * 100.0
            penalty = min(dup_pct * 10, 50.0)  # Max 50 points de pénalité
            score -= penalty
            details.append(
                f"{inp.active_duplicates} doublons actifs "
                f"({dup_pct:.2f}%) → −{penalty:.0f} pts"
            )

        # Pénalité dates incohérentes
        if inp.incoherent_dates > 0 and inp.total_rows > 0:
            inco_pct = (inp.incoherent_dates / inp.total_rows) * 100.0
            penalty = min(inco_pct * 10, 50.0)
            score -= penalty
            details.append(
                f"{inp.incoherent_dates} dates incohérentes "
                f"({inco_pct:.2f}%) → −{penalty:.0f} pts"
            )

        score = max(score, 0.0)

        if not details:
            details.append("SCD2 cohérent — aucune anomalie")

        if score >= 90:
            verdict = "OK"
        elif score >= 60:
            verdict = "ALERTE"
        else:
            verdict = "CRITIQUE"

        return DimensionScore(
            name="consistency", score=round(score, 1),
            weight=WEIGHTS["consistency"], verdict=verdict,
            details=tuple(details),
        )

    def score_referential(self, inp: ReferentialInput) -> DimensionScore:
        """Score d'intégrité référentielle (basé sur le KM).

        Score = 100 − (avg_orphan_rate × 100).
        Si aucune jointure KM → N/A.
        """
        if inp.total_joins == 0:
            return DimensionScore(
                name="referential", score=100.0, weight=WEIGHTS["referential"],
                verdict="N/A", details=("Aucune jointure KM pour cette table",),
                measured=False,
                reason=("aucune jointure au catalogue KM — indécidable : la table "
                        "peut n'avoir aucune clé étrangère, le catalogue peut être "
                        "muet sur elle, ou la collecte peut avoir échoué"),
            )

        details: list[str] = [
            f"{inp.healthy_joins}/{inp.total_joins} jointures saines",
        ]

        # Score basé sur le ratio de jointures saines
        health_ratio = inp.healthy_joins / inp.total_joins
        score = health_ratio * 100.0

        # Ajustement par le taux d'orphelins moyen
        if inp.avg_orphan_rate > 0:
            orphan_penalty = min(inp.avg_orphan_rate * 100, 30.0)
            score = max(score - orphan_penalty, 0.0)
            details.append(f"Taux orphelins moyen : {inp.avg_orphan_rate:.1%}")

        if score >= 90:
            verdict = "OK"
        elif score >= 60:
            verdict = "ALERTE"
        else:
            verdict = "CRITIQUE"

        return DimensionScore(
            name="referential", score=round(score, 1),
            weight=WEIGHTS["referential"], verdict=verdict,
            details=tuple(details),
        )

    def score_volume(self, inp: VolumeInput) -> DimensionScore:
        """Score de volumétrie.

        Variation = |current − previous| / previous × 100.
        < 20% → 100, < 50% → 50 (interpolé), sinon → 0.
        Si previous = 0 → N/A.
        """
        reference = 'J-1' if inp.reference_label == 'J-1' else inp.reference_label
        missing_reference = 'volume J-1' if reference == 'J-1' else f'volume de {reference}'
        if inp.previous_rows <= 0:
            details = [f"Volume actuel : {inp.current_rows:,} lignes"]
            if inp.current_rows > 0:
                details.append(f"Pas de {missing_reference} disponible")
            return DimensionScore(
                name="volume", score=100.0, weight=WEIGHTS["volume"],
                verdict="N/A", details=tuple(details),
                measured=False,
                reason=f"pas de {missing_reference} — aucune variation calculable",
            )

        variation_pct = abs(inp.current_rows - inp.previous_rows) / inp.previous_rows * 100.0
        direction = "+" if inp.current_rows >= inp.previous_rows else "−"

        current_label = 'J' if reference == 'J-1' else 'actuel'
        details = [
            f"Volume : {inp.current_rows:,} ({current_label}) vs {inp.previous_rows:,} ({reference})",
            f"Variation : {direction}{variation_pct:.1f}%",
        ]

        if variation_pct <= 20.0:
            score, verdict = 100.0, "OK"
        elif variation_pct <= 50.0:
            ratio = (variation_pct - 20.0) / 30.0
            score = 100.0 - (ratio * 50.0)
            verdict = "ALERTE"
            details.append("Variation notable")
        else:
            score, verdict = 0.0, "CRITIQUE"
            details.append("Variation excessive")

        return DimensionScore(
            name="volume", score=round(score, 1), weight=WEIGHTS["volume"],
            verdict=verdict, details=tuple(details),
        )

    # ── Score global ──────────────────────────────────────────────────────

    def score_table(
        self,
        db: str,
        schema: str,
        table: str,
        freshness: Optional[FreshnessInput] = None,
        completeness: Optional[CompletenessInput] = None,
        consistency: Optional[ConsistencyInput] = None,
        referential: Optional[ReferentialInput] = None,
        volume: Optional[VolumeInput] = None,
    ) -> QualityReport:
        """Calcule le score qualité global d'une table.

        Chaque dimension est optionnelle. Une dimension **non fournie** est
        marquée non mesurée : elle est exclue de la pondération, et non
        créditée de 100.

        C'est le correctif d'un défaut qui faussait tous les scores : la
        version précédente substituait une entrée vide à une entrée absente,
        puis comptait le N/A résultant à 100 dans la somme pondérée. Une
        table dont rien n'avait été mesuré sortait à 87,5/100 (grade B), et
        ``quality_overview`` — qui ne renseigne que la fraîcheur et une
        volumétrie sans J-1, soit une seule dimension mesurable — notait B
        une table non alimentée depuis un mois, 75 % du poids étant offerts
        d'office.

        Le score global est désormais la moyenne pondérée des seules
        dimensions mesurées et applicables, les poids étant renormalisés sur
        ce périmètre. ``coverage`` dit quelle part du poids total il
        représente, et ``global_score`` vaut ``None`` si ce périmètre est
        vide.
        """
        dims: list[DimensionScore] = []

        # Une entrée absente n'est pas une entrée vide : elle vaut « non
        # mesuré », pas « rien à signaler ». D'où le passage par
        # _unmeasured plutôt que par un `or Input()`.
        if freshness is None:
            dims.append(_unmeasured("freshness", "dimension non collectée"))
        else:
            dims.append(self.score_freshness(
                freshness, db=db, schema=schema, table=table))

        if completeness is None:
            dims.append(_unmeasured("completeness", "dimension non collectée"))
        else:
            dims.append(self.score_completeness(
                completeness, db=db, schema=schema, table=table))

        if consistency is None:
            dims.append(_unmeasured("consistency", "dimension non collectée"))
        else:
            dims.append(self.score_consistency(consistency))

        if referential is None:
            dims.append(_unmeasured("referential", "dimension non collectée"))
        else:
            dims.append(self.score_referential(referential))

        if volume is None:
            dims.append(_unmeasured("volume", "dimension non collectée"))
        else:
            dims.append(self.score_volume(volume))

        # ── Score global : un PLANCHER GARANTI, pas une moyenne ──────────
        #
        # Le dénominateur est le poids *applicable*, pas le poids total :
        # une dimension sans objet (table non-SCD2, par exemple) ne doit pas
        # être comptée comme un trou de couverture. On ne peut pas reprocher
        # à une table de ne pas avoir d'historisation à vérifier.
        #
        # Le numérateur, lui, ne compte que les dimensions mesurées. Le
        # score publié est donc « ce qui est acquis au vu de ce qui a été
        # mesuré » : le non-mesuré n'apporte rien, jamais.
        #
        # C'est ce choix — et non le seuil de couverture — qui rend la note
        # MONOTONE : perdre une mesure ne peut que retirer sa contribution,
        # donc faire baisser ou laisser stable le plancher. Jamais monter.
        #
        # La moyenne renormalisée sur le périmètre mesuré, elle, n'est pas
        # monotone, et c'est un piège sérieux : sur une table dont la
        # fraîcheur et l'intégrité référentielle sont CRITIQUES, elle passe
        # de 60 (grade C, deux anomalies) à 100 (grade A, aucune anomalie)
        # si ces deux collecteurs tombent. On la conserve comme indicateur
        # secondaire (`measured_score`), clairement nommé, jamais comme
        # note ni comme base du grade.
        counted = [d for d in dims if d.counts]
        counted_weight = sum(d.weight for d in counted)
        applicable_weight = sum(d.weight for d in dims if d.applicable)
        coverage = (counted_weight / applicable_weight) if applicable_weight else 0.0

        measured_score: Optional[float] = (
            round(sum(d.score * d.weight for d in counted) / counted_weight, 1)
            if counted_weight > 0 else None)

        if counted_weight > 0 and coverage >= MIN_GRADE_COVERAGE:
            global_score: Optional[float] = round(
                sum(d.score * d.weight for d in counted) / applicable_weight, 1)
            grade = _compute_grade(global_score)
        else:
            # Sous le seuil : ni chiffre, ni lettre. Un plancher calculé sur
            # un quart du périmètre est exact, mais si peu informatif qu'il
            # se lirait comme un mauvais score plutôt que comme une absence
            # de mesure — l'erreur symétrique de celle qu'on corrige.
            global_score = None
            grade = "?"

        unmeasured = tuple(
            f"{d.name} : {d.reason or 'non mesurée'}"
            for d in dims if not d.measured)
        not_applicable = tuple(
            f"{d.name} : {d.reason or 'sans objet'}"
            for d in dims if d.measured and not d.applicable)

        # SPOF ?
        spof_info = self._registry.get_spof(db, schema, table)
        is_spof = spof_info is not None
        spof_impact = spof_info["impact"] if spof_info else ""

        # Anomalies
        anomalies: list[str] = []
        for d in dims:
            if d.verdict == "CRITIQUE":
                anomalies.append(f"{d.name} : CRITIQUE")
        # Toute mesure manquante est une anomalie en soi.
        #
        # Sans cela, perdre un collecteur VIDE la liste d'anomalies : sur une
        # table dont la fraîcheur et l'intégrité sont CRITIQUES, la chute des
        # deux collecteurs concernés faisait passer le rapport de deux
        # anomalies à zéro. Le score, lui, est monotone ; les signaux
        # qualitatifs ne le sont pas, car on ne peut pas maintenir un verdict
        # CRITIQUE sur ce qu'on n'a plus mesuré. Ce qu'on peut — et doit —
        # faire, c'est interdire que cette perte se lise comme un sans-faute.
        if coverage < MIN_GRADE_COVERAGE:
            anomalies.append(
                f"couverture insuffisante : {coverage:.0%} du poids applicable "
                f"mesuré (minimum {MIN_GRADE_COVERAGE:.0%} pour un grade)")
        elif unmeasured:
            anomalies.append(
                f"couverture partielle : {coverage:.0%} du poids applicable "
                f"mesuré — {len(unmeasured)} dimension(s) non mesurée(s)")
        if is_spof:
            anomalies.append(f"⚠ TABLE SPOF — {spof_impact}")

        return QualityReport(
            db=db, schema=schema, table=table,
            global_score=global_score,
            grade=grade,
            dimensions=tuple(dims),
            is_spof=is_spof,
            spof_impact=spof_impact,
            anomalies=tuple(anomalies),
            coverage=round(coverage, 4),
            unmeasured=unmeasured,
            not_applicable=not_applicable,
            measured_score=measured_score,
        )

    # ── Formatage texte ───────────────────────────────────────────────────

    @staticmethod
    def format_report(report: QualityReport) -> str:
        """Formate un QualityReport en texte lisible pour le MCP."""
        parts: list[str] = []

        # En-tête
        parts.append(f"=== Score Qualité : {report.schema}.{report.table} "
                      f"({report.db.upper()}) ===")
        parts.append("")

        # Score global
        spof_badge = " ⚠ SPOF" if report.is_spof else ""
        if report.global_score is None:
            # Distinguer « rien mesuré » de « pas assez mesuré » : les deux
            # donnent un score absent, mais pas pour la même raison, et la
            # remédiation diffère.
            if report.coverage <= 0.0:
                motif = "aucune dimension mesurée"
            else:
                motif = (f"couverture de {report.coverage:.0%}, sous le seuil "
                         f"de {MIN_GRADE_COVERAGE:.0%} requis pour un grade")
            parts.append(f"Score global : non calculable — {motif}{spof_badge}")
        else:
            parts.append(f"Score global : {report.global_score:.0f}/100 "
                          f"— Grade {report.grade}{spof_badge}")
        parts.append(f"  Couverture : {report.coverage:.0%} du poids applicable "
                      f"effectivement mesuré")
        # `measured_score` n'est affiché QUE lorsqu'un score global existe
        # déjà. Sous le seuil, il deviendrait le seul chiffre de la page —
        # or il n'est pas monotone : sur une table dont la fraîcheur est
        # CRITIQUE, il passe de 38 à 100 si ce collecteur tombe. Le lecteur
        # y verrait une note, et la pire des notes possibles se lirait
        # comme la meilleure.
        if (report.global_score is not None
                and report.measured_score is not None
                and report.coverage < 1.0):
            parts.append(
                f"  Sur le seul périmètre mesuré : {report.measured_score:.0f}/100 "
                f"— indicatif, non comparable entre tables")
        if report.is_spof:
            parts.append(f"  Impact SPOF : {report.spof_impact}")
        parts.append("")

        # Dimensions
        parts.append("--- Dimensions ---")
        for d in report.dimensions:
            if d.counts:
                bar = _score_bar(d.score)
                valeur = f"{d.score:5.1f}/100"
            else:
                # Ni barre ni chiffre pour ce qu'on n'a pas mesuré : afficher
                # « 100.0/100 [N/A] » était précisément ce qui faisait lire
                # une absence de mesure comme un sans-faute.
                bar = _score_bar(None)
                valeur = "    —    "
            parts.append(f"  {d.name:<15s} {bar} {valeur} "
                          f"[{d.verdict}] (poids {d.weight:.0%})")
            for detail in d.details:
                parts.append(f"    → {detail}")
        parts.append("")

        # Ce qui n'a pas été mesuré, dit explicitement
        if report.unmeasured:
            parts.append("--- Non mesuré (exclu du score) ---")
            for u in report.unmeasured:
                parts.append(f"  ? {u}")
            parts.append("")
        if report.not_applicable:
            parts.append("--- Sans objet (exclu du score) ---")
            for n in report.not_applicable:
                parts.append(f"  – {n}")
            parts.append("")

        # Anomalies
        if report.anomalies:
            parts.append("--- Anomalies ---")
            for a in report.anomalies:
                parts.append(f"  🔴 {a}")
            parts.append("")

        return "\n".join(parts)

    @staticmethod
    def format_overview(reports: list[QualityReport]) -> str:
        """Formate un dashboard multi-tables."""
        if not reports:
            return "Aucune table à afficher."

        parts: list[str] = [
            "=== Dashboard Qualité ===",
            "",
            f"{'Table':<50s} {'Score':>6s} {'Grade':>6s} {'Couv.':>6s} "
            f"{'Verdict':>10s} {'SPOF':>5s}",
            "─" * 88,
        ]

        # Tri : pires en premier. Les tables sans score calculable passent en
        # tête — une absence de mesure est au moins aussi urgente qu'un
        # mauvais score, et sûrement pas à ranger parmi les bonnes élèves.
        #
        # Entre elles, on ne peut pas trier par score : il n'y en a pas. On
        # retombe sur la sévérité du pire verdict, qui reste une mesure
        # réelle. Sans cela, l'ordre de ces lignes n'aurait aucun sens tout
        # en ayant l'air d'un classement — c'est le cas de `quality_overview`,
        # qui ne fournit que la fraîcheur et une volumétrie sans J-1 — donc
        # une seule dimension réellement mesurable — et ne franchit donc
        # jamais le seuil de couverture.
        # « N/A » vaut -1, donc PIRE que CRITIQUE : une table dont plus
        # rien n'est mesurable est le cas le plus urgent, pas un cas moyen.
        # Avec une sévérité intermédiaire, perdre la mesure d'une table
        # CRITIQUE la faisait remonter dans le classement au-dessus d'une
        # table seulement en alerte — la dégradation payait.
        _SEVERITE = {"N/A": -1, "CRITIQUE": 0, "ALERTE": 1, "OK": 3}
        sorted_reports = sorted(
            reports,
            key=lambda r: (r.global_score is not None,
                           r.global_score if r.global_score is not None
                           else _SEVERITE.get(_worst_verdict(r), 99)),
        )

        for r in sorted_reports:
            table_name = f"{r.schema}.{r.table}"
            if len(table_name) > 48:
                table_name = "…" + table_name[-47:]
            spof = "⚠" if r.is_spof else ""
            worst = _worst_verdict(r)
            score_txt = "    —" if r.global_score is None else f"{r.global_score:5.1f}"
            parts.append(
                f"  {table_name:<48s} {score_txt} "
                f"{r.grade:>6s} {r.coverage:>5.0%} {worst:>10s} {spof:>5s}"
            )

        # Stats globales — la moyenne ne porte que sur les tables réellement
        # scorées, et le nombre d'exclues est dit, jamais absorbé.
        scored = [r.global_score for r in reports if r.global_score is not None]
        unscored = len(reports) - len(scored)
        moyenne = (f"Score moyen : {sum(scored) / len(scored):.0f}/100 "
                   f"(sur {len(scored)} tables)" if scored
                   else "Score moyen : non calculable")
        critical = sum(1 for r in reports
                       if any(d.verdict == "CRITIQUE" for d in r.dimensions))
        resume = (f"  {len(reports)} tables | {moyenne} | "
                  f"{critical} en état critique")
        if unscored:
            resume += f" | {unscored} sans mesure exploitable"
        parts.extend(["", "─" * 88, resume])

        return "\n".join(parts)


# ── Helpers privés ────────────────────────────────────────────────────────────

def _unmeasured(name: str, reason: str) -> DimensionScore:
    """Dimension non collectée — exclue du score, jamais créditée.

    ``score`` est à 0.0 par convention défensive : la valeur n'entre dans
    aucun calcul (``counts`` est faux), et si une régression future la
    réintroduisait dans la pondération, elle tirerait le score vers le bas
    plutôt que de le gonfler. C'est le sens d'erreur souhaitable pour un
    indicateur de qualité.
    """
    return DimensionScore(
        name=name, score=0.0, weight=WEIGHTS[name], verdict="N/A",
        details=(f"Non mesurée — {reason}",),
        measured=False, reason=reason,
    )


def _score_bar(score: Optional[float], width: int = 10) -> str:
    """Génère une barre ASCII proportionnelle au score."""
    if score is None:
        return "·" * width
    filled = round(score / 100 * width)
    return "█" * filled + "░" * (width - filled)


def _worst_verdict(report: QualityReport) -> str:
    """Retourne le pire verdict parmi les dimensions réellement mesurées.

    Les dimensions non mesurées sont écartées : sinon leur ``N/A``
    l'emporterait sur un ``OK`` dans la hiérarchie des priorités, et une
    table parfaitement fraîche s'afficherait ``N/A`` au seul motif que la
    complétude n'a pas été collectée. Ce que l'on n'a pas mesuré est déjà
    porté par ``coverage`` et ``unmeasured`` — ce verdict-ci résume ce que
    l'on sait, pas ce que l'on ignore.
    """
    if not report.dimensions:
        return "N/A"
    priority = {"CRITIQUE": 0, "ALERTE": 1, "N/A": 2, "OK": 3}
    retenues = [d for d in report.dimensions if d.counts]
    if not retenues:
        return "N/A"
    worst = min(retenues, key=lambda d: priority.get(d.verdict, 99))
    return worst.verdict
