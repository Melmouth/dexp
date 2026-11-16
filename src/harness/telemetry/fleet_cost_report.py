"""Fleet usage reporting from operator-selected exports and persisted rates."""
from __future__ import annotations
import argparse
import csv
import json
import os
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from harness.telemetry.cost_registry import CostRegistry
from harness.telemetry.codeburn_bridge import codeburn_model_to_key
from harness.telemetry.harness_usage import FleetUsage, HarnessUsageScanner, is_harness_tool
from harness.telemetry.usage_render import NBSP, fmt_int, fmt_pct, fmt_tokens, fmt_usd, table
from harness.telemetry.legends import markdown as legende
_WORKSPACE_ROOT = Path(os.environ.get('HARNESS_REPO_ROOT') or Path.cwd()).resolve()
DEFAULT_CSV_DIR = str(_WORKSPACE_ROOT / 'input' / 'codeburn-report')
DEFAULT_TRANSCRIPTS_ROOT = str(_WORKSPACE_ROOT / 'input' / 'transcripts')
DEFAULT_OUTPUT_MD = str(_WORKSPACE_ROOT / 'output' / 'strategy-cost-report.md')
AUTO_PDF = '\x00auto'
AUTO_HTML = '\x00auto-html'
STALE_AFTER_DAYS = 7
RUN_RATE_DAYS = 30
RECENT_DAYS = 7
RECENT_DIVERGENCE = 0.25
RECENT_CONCENTRATION = 0.5
NON_USER_ROWS = {'', 'User', 'codeburn-report', 'collect-codeburn.tests'}
TOKEN_COLUMNS = {'Input Tokens': 'input', 'Output Tokens': 'output', 'Cache Read Tokens': 'cache_read', 'Cache Write Tokens': 'cache_write_5m'}
COLLECTOR_ROW_SCHEMAS: dict[str, list[str]] = {'all_summary.csv': ['User', 'Period', 'Cost (USD)', 'Saved (USD)', 'API Calls', 'Sessions', 'Projects'], 'all_daily.csv': ['User', 'Period', 'Date', 'Cost (USD)', 'Saved (USD)', 'API Calls', 'Sessions', 'Input Tokens', 'Output Tokens', 'Cache Read Tokens', 'Cache Write Tokens'], 'all_models.csv': ['User', 'Period', 'Model', 'Cost (USD)', 'Saved (USD)', 'Share (%)', 'Cost/Edit (USD)', 'Input Tokens', 'Output Tokens', 'Cache Read Tokens', 'Cache Write Tokens'], 'all_sessions.csv': ['User', 'Project', 'Session ID', 'Started At', 'Cost (USD)', 'Saved (USD)', 'API Calls', 'Turns'], 'all_projects.csv': ['User', 'Project', 'Cost (USD)', 'Saved (USD)', 'Avg/Session (USD)', 'Share (%)', 'API Calls', 'Sessions']}
REALIGNED_FILES: list[str] = []
UNRESOLVED_FILES: list[str] = []
NUMERIC_COLUMNS = frozenset(TOKEN_COLUMNS) | {'Cost (USD)', 'Saved (USD)', 'API Calls', 'Sessions', 'Turns', 'Share (%)', 'Cost/Edit (USD)', 'Avg/Session (USD)'}
HARNESS_TOOL_PREFIX = 'mcp__harness__'
TOP_HARNESS_TOOLS = 12
SWITCHOVER_MIN_CALLS = 10
NON_CLAUDE_VENDORS = ('gemini', 'gpt', 'openai', 'mistral', 'llama', 'grok')
GLOBAL_USER = '(non attribué)'
GLOBAL_ROW_MIN_USERS = 3
ESCALATION_BASE_MIN_PCT = 1.0
HOST_BUCKET = 'poste-hote'
TOP_ACTIVITIES = 8
TOP_SESSIONS = 10
CONCENTRATION_ALERT_PCT = 60.0
RECONCILIATION_TOLERANCE_PCT = 0.5
MODEL_CALLS_GAP_PCT = 0.1

def _num(value: Any) -> float:
    """Convertit une cellule CSV en nombre. Une cellule illisible vaut zéro."""
    try:
        return float(str(value).strip().replace(NBSP, '').replace(' ', '') or 0)
    except (TypeError, ValueError):
        return 0.0

def _read_csv(path: Path) -> list[dict[str, str]]:
    """Lit un CSV du collecteur. Un fichier absent donne une liste vide.

    Quand les lignes portent plus de valeurs que l'en-tête n'annonce de
    colonnes, l'en-tête est périmé : le collecteur a suivi un changement de
    schéma de codeburn sans mettre sa première ligne à jour. On se rabat alors
    sur le schéma réel connu (`COLLECTOR_ROW_SCHEMAS`), faute de quoi chaque
    valeur serait lue sous le nom de sa voisine — et un token d'entrée facturé
    au tarif de sortie.
    """
    if not path.is_file():
        return []
    with path.open(encoding='utf-8', newline='') as handle:
        reader = csv.reader(handle)
        try:
            header = next(reader)
        except StopIteration:
            return []
        rows = [row for row in reader if row]
    schema = COLLECTOR_ROW_SCHEMAS.get(path.name)
    widths = {len(row) for row in rows}
    misaligned = {w for w in widths if w > len(header)}
    if misaligned and schema and (misaligned <= {len(schema)}):
        if path.name not in REALIGNED_FILES:
            REALIGNED_FILES.append(path.name)
        header = schema
    elif misaligned and schema:
        _flag_unresolved(path.name)
    parsed = [{name: row[i] if i < len(row) else '' for i, name in enumerate(header)} for row in rows]
    if schema and (not _columns_hold_numbers(parsed)):
        _flag_unresolved(path.name)
    return parsed

def _read_meta(path: Path) -> dict[str, Any]:
    """Lit `collection_meta.json`, produit par le collecteur depuis 09/2026.

    Son absence n'est pas une anomalie : les collectes antérieures n'en ont
    pas, et la fenêtre se déduit alors des dates observées.
    """
    if not path.is_file():
        return {}
    try:
        with path.open(encoding='utf-8') as handle:
            meta = json.load(handle)
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}

def _flag_unresolved(name: str) -> None:
    if name not in UNRESOLVED_FILES:
        UNRESOLVED_FILES.append(name)

def _columns_hold_numbers(rows: list[dict[str, str]]) -> bool:
    """Vérifie que les colonnes annoncées numériques portent bien des nombres.

    Une cellule vide ne prouve rien et ne compte pas. Le verdict se prend à la
    majorité : un export peut porter un `N/A` isolé sans que l'alignement soit
    en cause.
    """
    for column in NUMERIC_COLUMNS:
        values = [str(row[column]).strip() for row in rows if column in row and str(row[column]).strip()]
        if not values:
            continue
        bad = sum((1 for v in values if not _is_number(v)))
        if bad * 2 > len(values):
            return False
    return True

def _is_number(value: str) -> bool:
    try:
        float(value.replace(NBSP, '').replace(' ', '').rstrip('%'))
    except ValueError:
        return False
    return True

def _fmt_ratio(value: Optional[float], unit: str='') -> str:
    """Formate un ratio avec la virgule décimale française.

    Au-delà de dix, les décimales sont retirées : « ×142,11 » affiche une
    précision que la reconstitution de coût n'a pas.
    """
    if value is None:
        return '—'
    gabarit = '{:,.0f}' if abs(value) >= 10 else '{:,.2f}'
    return gabarit.format(value).replace(',', ' ').replace('.', ',') + unit

@dataclass
class FleetData:
    """Les CSV du collecteur, tels quels."""
    csv_dir: Path
    collected_at: Optional[datetime] = None
    summary: list[dict[str, str]] = field(default_factory=list)
    models: list[dict[str, str]] = field(default_factory=list)
    tools: list[dict[str, str]] = field(default_factory=list)
    activity: list[dict[str, str]] = field(default_factory=list)
    daily: list[dict[str, str]] = field(default_factory=list)
    sessions: list[dict[str, str]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def nominal_bounds(self) -> tuple[Optional[str], Optional[str]]:
        """Les bornes `--from`/`--to` passées au collecteur, brutes.

        Séparées du libellé parce qu'elles servent à *comparer* : confronter
        deux libellés revenait à confronter `2026-07-15 to 2026-09-08` à
        `2026-07-15 → 2026-09-08`, jamais égaux même quand ils désignent la
        même fenêtre — d'où une réserve d'annexe qui se déclenchait toujours.
        """
        collector = self.meta.get('collector') or {}
        borne_debut = (collector.get('nominalFrom') or '').strip()
        borne_fin = (collector.get('nominalTo') or '').strip()
        if borne_debut and borne_fin:
            return (borne_debut, borne_fin)
        for row in self.summary:
            value = (row.get('Period') or '').strip()
            morceaux = value.split(' to ') if value else []
            if len(morceaux) == 2 and all((m.strip() for m in morceaux)):
                return (morceaux[0].strip(), morceaux[1].strip())
        return (None, None)

    @property
    def nominal_period(self) -> str:
        """Les bornes `--from`/`--to` passées au collecteur.

        C'est un paramètre d'appel, pas une mesure : les valeurs par défaut
        couvrent l'année entière quand les données ne couvrent qu'un trimestre.
        Le rapport ne l'annonce qu'en annexe.
        """
        borne_debut, borne_fin = self.nominal_bounds
        if borne_debut and borne_fin:
            return f'{borne_debut} to {borne_fin}'
        for row in self.summary:
            value = (row.get('Period') or '').strip()
            if value:
                return value
        return 'période non déclarée'

    @property
    def observed_days(self) -> list[str]:
        """Journées effectivement portées par la collecte, triées."""
        jours = {(row.get('Date') or '').strip()[:10] for row in self.daily} | {(row.get('Started At') or '').strip()[:10] for row in self.sessions}
        return sorted((j for j in jours if len(j) == 10 and j[:4].isdigit()))

    @property
    def measured_window(self) -> tuple[Optional[str], Optional[str]]:
        """Première et dernière journée réellement mesurées.

        Le collecteur récent la publie dans `collection_meta.json` ; pour les
        collectes antérieures, elle se déduit des dates observées. Le rapport
        annonce cette fenêtre-là, jamais la période nominale : une collecte du
        7 septembre portant `2026-01-01 to 2026-12-31` couvre en réalité trois
        mois, et « le cumul depuis janvier » y était faux.
        """
        debut = (self.meta.get('dataMinDay') or '').strip()
        fin = (self.meta.get('dataMaxDay') or '').strip()
        if debut and fin:
            return (debut, fin)
        jours = self.observed_days
        return (jours[0], jours[-1]) if jours else (None, None)

    @property
    def period(self) -> str:
        """Libellé de la fenêtre mesurée, à défaut la période nominale."""
        debut, fin = self.measured_window
        if debut and fin:
            return f'{debut} → {fin}'
        return self.nominal_period

    @property
    def window_days(self) -> Optional[int]:
        """Durée de la fenêtre mesurée, bornes comprises."""
        debut, fin = self.measured_window
        if not (debut and fin):
            return None
        try:
            d0 = datetime.strptime(debut, '%Y-%m-%d')
            d1 = datetime.strptime(fin, '%Y-%m-%d')
        except ValueError:
            return None
        return (d1 - d0).days + 1

    @property
    def collector_version(self) -> str:
        return ((self.meta.get('collector') or {}).get('codeburnVersion') or '').strip()

    @property
    def age_days(self) -> Optional[float]:
        if self.collected_at is None:
            return None
        return (datetime.now() - self.collected_at).total_seconds() / 86400.0

    @property
    def stale(self) -> bool:
        age = self.age_days
        return age is not None and age > STALE_AFTER_DAYS

    @property
    def session_count(self) -> int:
        """Nombre de sessions déclarées, à la maille du compte."""
        return sum((int(_num(row.get('Sessions'))) for row in self.summary if (row.get('User') or '').strip() not in NON_USER_ROWS))

    @property
    def summary_calls(self) -> int:
        """Appels API déclarés par compte, la mesure la plus complète.

        Sert d'étalon au détail par modèle : celui-ci n'attribue que les appels
        que codeburn sait rattacher à un modèle, et reste donc en deçà.
        """
        return sum((int(_num(row.get('API Calls'))) for row in self.summary if (row.get('User') or '').strip() not in NON_USER_ROWS))

    def summary_calls_by_user(self) -> dict[str, int]:
        """Le même compteur, à la maille du compte.

        Les lignes se **cumulent** : le collecteur n'en écrit qu'une par compte,
        mais rien ne le garantit, et remplacer au lieu d'additionner ferait
        diverger cette ventilation de :attr:`summary_calls`, qui somme tout.
        Par construction, la somme des valeurs rendues ici égale ce total.
        """
        out: dict[str, int] = {}
        for row in self.summary:
            user = (row.get('User') or '').strip()
            if user in NON_USER_ROWS:
                continue
            out[user] = out.get(user, 0) + int(_num(row.get('API Calls')))
        return out

def load_fleet(csv_dir: str | Path=DEFAULT_CSV_DIR) -> FleetData:
    """Charge la collecte. Ne lève pas : un CSV manquant donne une section vide."""
    base = Path(csv_dir)
    anchor = base / 'all_summary.csv'
    collected = datetime.fromtimestamp(anchor.stat().st_mtime) if anchor.is_file() else None
    return FleetData(csv_dir=base, collected_at=collected, meta=_read_meta(base / 'collection_meta.json'), summary=_read_csv(anchor), models=_read_csv(base / 'all_models.csv'), tools=_read_csv(base / 'all_tools.csv'), activity=_read_csv(base / 'all_activity.csv'), daily=_read_csv(base / 'all_daily.csv'), sessions=_read_csv(base / 'all_sessions.csv'))

@dataclass
class RepricedRow:
    """Une ligne (compte, modèle) confrontée à la grille du référentiel."""
    user: str
    model_label: str
    model_key: str
    api_calls: int
    tokens: dict[str, int]
    codeburn_cost: float
    internal_cost: Optional[float]
    priced: bool
    reason: str = ''

    @property
    def total_tokens(self) -> int:
        return sum(self.tokens.values())

    @property
    def delta_codeburn(self) -> float:
        """Écart signé entre la grille interne et codeburn, sur cette ligne.

        Presque toujours positif — codeburn chiffre à zéro ce qu'il ne connaît
        pas. Il peut être très légèrement négatif sur un modèle connu des deux
        côtés, par arrondi. C'est cette grandeur-là qui s'additionne : la somme
        des écarts signés complète exactement le montant vu par codeburn.
        """
        if self.internal_cost is None:
            return 0.0
        return self.internal_cost - self.codeburn_cost

    @property
    def recovered(self) -> float:
        """Montant que codeburn ne voyait pas sur cette ligne.

        Écrêté à zéro : « ce que codeburn ne voyait pas » ne peut pas être
        négatif, et c'est le chiffre que le discours cite. Pour additionner,
        prendre `delta_codeburn` — sans quoi l'annexe manque le cent.
        """
        return max(0.0, self.delta_codeburn)

@dataclass
class FleetReport:
    """Résultat de la revalorisation, prêt à être rendu."""
    data: FleetData
    rows: list[RepricedRow]
    collapsed_models: list[str] = field(default_factory=list)
    api_calls_imputed: bool = False

    @property
    def priced_rows(self) -> list[RepricedRow]:
        return [r for r in self.rows if r.priced]

    @property
    def unpriced_rows(self) -> list[RepricedRow]:
        return [r for r in self.rows if not r.priced]

    @property
    def total_internal(self) -> float:
        return sum((r.internal_cost or 0.0 for r in self.priced_rows))

    @property
    def total_codeburn(self) -> float:
        return sum((r.codeburn_cost for r in self.rows))

    @property
    def total_recovered(self) -> float:
        """Ce que la revalorisation rend visible — écrêté aux lignes gagnantes.

        À distinguer de :attr:`total_delta_codeburn`, le solde des deux mesures.
        Les deux ne sont cités qu'en annexe, et côte à côte : sortir celui-ci
        seul dans le corps du rapport ferait passer un montant récupéré pour un
        écart de mesure.
        """
        return sum((r.recovered for r in self.priced_rows))

    @property
    def total_delta_codeburn(self) -> float:
        """Complément arithmétique du montant vu par codeburn — chiffre d'annexe."""
        return sum((r.delta_codeburn for r in self.priced_rows))

    @property
    def total_calls(self) -> int:
        """Appels de la flotte, au compteur le plus complet des deux.

        `all_summary.csv` compte tous les appels d'un compte ; `all_models.csv`
        n'attribue que ceux que codeburn rattache à un modèle et reste en deçà
        — 13 170 contre 13 291 sur la collecte du 8 septembre. Tant que le
        détail par modèle était reconstitué au prorata du résumé, les deux
        coïncidaient et le choix ne se posait pas ; depuis que le collecteur
        restitue la colonne, il se pose. Les totaux de flotte retiennent le
        résumé, la section 7 ne peut ventiler que l'attribué, et l'annexe dit
        l'écart plutôt que de le combler.

        Le total est **la somme des compteurs de compte**, pas une lecture
        séparée du résumé : ainsi la section 1 ne peut pas annoncer un nombre
        que la section 5 ne totalise pas. Sur la collecte du 8 septembre les
        deux formules donnent le même 13 291 — seize comptes, une ligne de
        résumé chacun — mais seule celle-ci le garantit.
        """
        par_compte = sum((e['calls'] for e in self.by_user().values()))
        return par_compte or self.data.summary_calls

    @property
    def model_calls_gap(self) -> Optional[dict[str, Any]]:
        """Écart entre les appels attribués à un modèle et ceux du résumé.

        Les deux nombres viennent du même export mais pas du même fichier :
        `all_summary.csv` compte tous les appels d'un compte, `all_models.csv`
        seulement ceux que codeburn rattache à un modèle. L'écart est un
        résidu de la source, pas une erreur de lecture — l'annexe le dit
        plutôt que de le combler au prorata.
        """
        resume = self.data.summary_calls
        if not resume:
            return None
        modeles = sum((r.api_calls for r in self.rows if r.user != GLOBAL_USER))
        return {'models': modeles, 'summary': resume, 'pct': (modeles - resume) / resume * 100.0}

    @property
    def total_tokens(self) -> int:
        return sum((r.total_tokens for r in self.rows))

    @property
    def common_rows(self) -> list[RepricedRow]:
        """Lignes valorisées des deux côtés — la zone où la grille se vérifie."""
        return [r for r in self.priced_rows if r.codeburn_cost > 0]

    @property
    def common_internal(self) -> float:
        return sum((r.internal_cost or 0.0 for r in self.common_rows))

    @property
    def common_codeburn(self) -> float:
        return sum((r.codeburn_cost for r in self.common_rows))

    @property
    def reconciliation_gap_pct(self) -> Optional[float]:
        """Écart relatif entre les deux mesures sur leur périmètre commun."""
        if not self.common_codeburn:
            return None
        return abs(self.common_internal - self.common_codeburn) / self.common_codeburn * 100.0

    @property
    def borrowed_from_codeburn(self) -> float:
        """Coût des modèles hors grille interne, tel que chiffré par codeburn."""
        return sum((r.codeburn_cost for r in self.unpriced_rows))

    @property
    def total_fleet(self) -> float:
        """Dépense flotte toutes sources : grille interne + reprise externe."""
        return self.total_internal + self.borrowed_from_codeburn

    @property
    def users(self) -> list[str]:
        return sorted({r.user for r in self.rows if r.user != GLOBAL_USER})

    def by_user(self) -> dict[str, dict[str, Any]]:
        """Agrégat par compte, valorisé et non valorisé séparés."""
        out: dict[str, dict[str, Any]] = defaultdict(lambda: {'cost': 0.0, 'borrowed': 0.0, 'codeburn': 0.0, 'calls': 0, 'tokens': 0, 'models': set(), 'unpriced_models': set()})
        for row in self.rows:
            if row.user == GLOBAL_USER:
                continue
            entry = out[row.user]
            entry['codeburn'] += row.codeburn_cost
            entry['calls'] += row.api_calls
            entry['tokens'] += row.total_tokens
            if row.priced:
                entry['cost'] += row.internal_cost or 0.0
                entry['models'].add(row.model_key)
            else:
                entry['borrowed'] += row.codeburn_cost
                entry['unpriced_models'].add(row.model_key or row.model_label)
        resume = self.data.summary_calls_by_user()
        for user, entry in out.items():
            entry['total'] = entry['cost'] + entry['borrowed']
            if resume.get(user):
                entry['calls'] = resume[user]
        return dict(out)

    def by_model(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = defaultdict(lambda: {'cost': 0.0, 'codeburn': 0.0, 'calls': 0, 'tokens': 0, 'users': set(), 'priced': True, 'reason': ''})
        for row in self.rows:
            key = row.model_key or row.model_label
            entry = out[key]
            entry['codeburn'] += row.codeburn_cost
            entry['calls'] += row.api_calls
            entry['tokens'] += row.total_tokens
            entry['users'].add(row.user)
            if row.priced:
                entry['cost'] += row.internal_cost or 0.0
            else:
                entry['priced'] = False
                entry['reason'] = row.reason
        return dict(out)

    def sessions_by_user(self) -> dict[str, int]:
        """Nombre de sessions par compte, tel que déclaré par le collecteur."""
        out: dict[str, int] = {}
        for row in self.data.summary:
            user = (row.get('User') or '').strip()
            if user in NON_USER_ROWS:
                continue
            out[user] = int(_num(row.get('Sessions')))
        return out

def model_key_for(label: str) -> str:
    """Clé de référentiel pour un libellé du collecteur.

    Codeburn écrit « Opus 4.6 » là où le référentiel indexe
    ``claude-opus-4-6``. La traduction passe par le pont, qui préfixe
    ``claude-`` à tout libellé sans marque — utile pour « opus 4-6 », faux
    pour « gemini 3 flash ». Un modèle d'un autre fournisseur garde donc son
    libellé d'origine : afficher ``claude-gemini-3-flash`` dans un rapport de
    pilotage serait une erreur de fait.
    """
    text = (label or '').strip().lower()
    if not text:
        return ''
    if any((text.startswith(vendor) for vendor in NON_CLAUDE_VENDORS)):
        return text.replace(' ', '-')
    return codeburn_model_to_key(label)

def _detect_global_models(raw_rows: list[dict[str, str]]) -> set[str]:
    """Modèles dont le collecteur recopie un même agrégat sur chaque compte.

    Certains outils ne rapportent pas leur consommation par compte : le
    collecteur inscrit alors le même total pour tout le monde. Sommer ces
    lignes multiplie la dépense par le nombre de comptes — sur la collecte du
    1er septembre, les quatre modèles Gemini portaient des chiffres
    rigoureusement identiques sur les seize comptes.

    Le signe est net : tokens, appels et coût égaux au chiffre près chez au
    moins trois comptes. Deux comptes peuvent coïncider par hasard sur un
    petit volume ; trois lignes identiques sur cinq champs, non.
    """
    par_modele: dict[str, list[tuple]] = defaultdict(list)
    for raw in raw_rows:
        user = (raw.get('User') or '').strip()
        label = (raw.get('Model') or '').strip()
        if user in NON_USER_ROWS or not label:
            continue
        par_modele[label].append((raw.get('Cost (USD)'), raw.get('API Calls'), raw.get('Input Tokens'), raw.get('Output Tokens'), raw.get('Cache Read Tokens')))
    return {label for label, signatures in par_modele.items() if len(signatures) >= GLOBAL_ROW_MIN_USERS and len(set(signatures)) == 1}

def _detect_global_tools(tool_rows: list[dict[str, str]]) -> set[str]:
    """Outils dont le nombre d'appels est le même chez tous les comptes.

    Même artefact que pour les modèles, sur une source plus pauvre : la seule
    grandeur comparable est le nombre d'appels. Le critère est donc plus
    strict — l'outil doit apparaître chez **tous** les comptes du fichier avec
    exactement le même compte d'appels. Un outil réellement utilisé par tout
    le monde produirait des chiffres différents.
    """
    par_outil: dict[str, list[str]] = defaultdict(list)
    comptes: set[str] = set()
    for raw in tool_rows:
        name = (raw.get('Tool') or '').strip()
        user = (raw.get('User') or '').strip()
        if not name or user in NON_USER_ROWS:
            continue
        comptes.add(user)
        par_outil[name].append((raw.get('Calls') or '').strip())
    if len(comptes) < GLOBAL_ROW_MIN_USERS:
        return set()
    return {name for name, calls in par_outil.items() if len(calls) == len(comptes) and len(set(calls)) == 1}

def _impute_api_calls(rows: list[RepricedRow], daily_rows: list[dict[str, str]]) -> None:
    """Reconstitue les appels par ligne modèle depuis le détail quotidien.

    Le décalage de colonnes du collecteur a fait sortir le nombre d'appels de
    `all_models.csv` : il ne subsiste qu'à la maille du compte, dans
    `all_daily.csv`. Le total par compte reste donc **mesuré** — c'est lui
    qu'affichent les sections 1 et 5 ; seule sa ventilation entre modèles est
    reconstituée, au prorata des tokens.

    La répartition se fait au plus fort reste, pour que la somme des lignes
    d'un compte retombe exactement sur ce que le collecteur a mesuré.
    """
    mesures: dict[str, int] = defaultdict(int)
    for raw in daily_rows:
        user = (raw.get('User') or '').strip()
        if user in NON_USER_ROWS:
            continue
        mesures[user] += int(_num(raw.get('API Calls')))
    par_compte: dict[str, list[RepricedRow]] = defaultdict(list)
    for row in rows:
        par_compte[row.user].append(row)
    for user, appels in mesures.items():
        lot = par_compte.get(user) or []
        volume = sum((row.total_tokens for row in lot))
        if not appels or not volume:
            continue
        parts = [(row, appels * row.total_tokens / volume) for row in lot]
        for row, part in parts:
            row.api_calls = int(part)
        reste = appels - sum((row.api_calls for row in lot))
        parts.sort(key=lambda p: p[1] - int(p[1]), reverse=True)
        for row, _ in parts[:reste]:
            row.api_calls += 1

def reprice(data: FleetData, registry: Optional[CostRegistry]=None) -> FleetReport:
    """Confronte chaque ligne modèle du collecteur à la grille du référentiel."""
    reg = registry if registry is not None else CostRegistry(str(_WORKSPACE_ROOT / '.harness' / 'legacy' / 'costs.sqlite3'))
    rows: list[RepricedRow] = []
    globaux = _detect_global_models(data.models)
    vus: set[str] = set()
    for raw in data.models:
        user = (raw.get('User') or '').strip()
        if user in NON_USER_ROWS:
            continue
        label = (raw.get('Model') or '').strip()
        if not label:
            continue
        if label in globaux:
            if label in vus:
                continue
            vus.add(label)
            user = GLOBAL_USER
        tokens = {kind: int(_num(raw.get(column))) for column, kind in TOKEN_COLUMNS.items()}
        key = model_key_for(label)
        breakdown = reg.estimate_cost(key, tokens)
        rows.append(RepricedRow(user=user, model_label=label, model_key=breakdown.model_key or key, api_calls=int(_num(raw.get('API Calls'))), tokens=tokens, codeburn_cost=_num(raw.get('Cost (USD)')), internal_cost=breakdown.total if breakdown.priced else None, priced=breakdown.priced, reason=breakdown.reason))
    impute = not any((row.api_calls for row in rows))
    if impute:
        _impute_api_calls(rows, data.daily)
    return FleetReport(data=data, rows=rows, collapsed_models=sorted((model_key_for(label) for label in globaux)), api_calls_imputed=impute)

def _daily_rows(report: FleetReport) -> list[tuple[str, str, int, int, int]]:
    """Détail quotidien nettoyé : (date, compte, tokens, appels, sessions)."""
    out = []
    for raw in report.data.daily:
        user = (raw.get('User') or '').strip()
        date = (raw.get('Date') or '').strip()
        if user in NON_USER_ROWS or len(date) < 7:
            continue
        out.append((date, user, sum((int(_num(raw.get(col))) for col in TOKEN_COLUMNS)), int(_num(raw.get('API Calls'))), int(_num(raw.get('Sessions')))))
    return out

def daily_rate_per_token(report: FleetReport) -> dict[str, float]:
    """Coût d'un token pour chaque compte, calé sur le détail quotidien.

    Le détail quotidien et le détail par modèle ne reportent pas exactement le
    même volume — quelques pour cent d'écart. Diviser le total revalorisé du
    compte par **les tokens que le détail quotidien lui attribue** garantit que
    la somme des mois retombe sur le total du rapport. Sans ce calage, la
    section 1 et la section 2 annonceraient deux montants différents pour le
    même mois.
    """
    volumes: dict[str, int] = defaultdict(int)
    for _, user, tokens, _, _ in _daily_rows(report):
        volumes[user] += tokens
    totaux = report.by_user()
    return {user: totaux[user]['total'] / volume for user, volume in volumes.items() if volume and user in totaux}

def daily_records(report: FleetReport) -> list[dict[str, Any]]:
    """Détail quotidien costé — le grain le plus fin du rapport qui porte une date.

    C'est de lui que descendent la trajectoire et le rythme courant, et c'est
    lui que le dashboard embarque pour pouvoir filtrer sur une période sans
    jamais réappliquer un tarif : le coût est déjà là, calculé ici.
    """
    taux = daily_rate_per_token(report)
    fleet_rate = report.total_fleet / report.total_tokens if report.total_tokens else 0.0
    return [{'date': date, 'user': user, 'tokens': tokens, 'calls': calls, 'sessions': sessions, 'cost': taux.get(user, fleet_rate) * tokens} for date, user, tokens, calls, sessions in _daily_rows(report)]

def _month_bounds(mois: str) -> tuple[str, str]:
    """Premier et dernier jour du mois `AAAA-MM`."""
    debut = datetime.strptime(mois + '-01', '%Y-%m-%d')
    suivant = datetime(debut.year + debut.month // 12, debut.month % 12 + 1, 1)
    return (debut.strftime('%Y-%m-%d'), (suivant - timedelta(days=1)).strftime('%Y-%m-%d'))

def monthly_sessions(report: FleetReport) -> dict[str, int]:
    """Sessions **distinctes** ouvertes chaque mois.

    Sommer la colonne `Sessions` du détail quotidien recompte une session à
    cheval sur deux journées : 392 par ce chemin contre 311 sessions réelles
    sur la collecte du 8 septembre. Le rapport ne retient que les distinctes,
    rattachées au mois de leur ouverture.
    """
    par_mois: dict[str, int] = defaultdict(int)
    for rec in session_records(report):
        mois = (rec.get('started') or '')[:7]
        if len(mois) == 7:
            par_mois[mois] += 1
    return dict(par_mois)

def monthly_trend(report: FleetReport) -> list[dict[str, Any]]:
    """Dépense et volume par mois calendaire.

    Les volumes viennent directement du collecteur : ils sont mesurés. Le coût
    est réparti en appliquant à chaque compte son coût moyen au token, faute
    d'une ventilation par modèle dans le détail quotidien.

    Un mois est **partiel** dès que la fenêtre mesurée ne le couvre pas de son
    premier à son dernier jour — des deux côtés, pas seulement du dernier. La
    règle d'avant ne marquait que le mois en cours : juin 2026, dont la
    collecte ne porte qu'une journée parce que les transcripts antérieurs
    n'existent plus, servait alors de base à un « ×44 ». Une variation calculée
    sur un mois tronqué ne mesure que la troncature.
    """
    par_mois: dict[str, dict[str, Any]] = defaultdict(lambda: {'cost': 0.0, 'calls': 0, 'tokens': 0, 'days': set()})
    for rec in daily_records(report):
        entry = par_mois[rec['date'][:7]]
        entry['cost'] += rec['cost']
        entry['calls'] += rec['calls']
        entry['tokens'] += rec['tokens']
        entry['days'].add(rec['date'])
    sessions_mois = monthly_sessions(report)
    debut_fenetre, fin_fenetre = report.data.measured_window
    out = []
    for mois, valeurs in sorted(par_mois.items()):
        jours = valeurs.pop('days')
        try:
            premier, dernier = _month_bounds(mois)
        except ValueError:
            premier = dernier = ''
        partiel = bool(premier and debut_fenetre and fin_fenetre and (debut_fenetre > premier or fin_fenetre < dernier))
        out.append({'month': mois, **valeurs, 'sessions': sessions_mois.get(mois, 0), 'days': len(jours), 'last_date': max(jours) if jours else '', 'partial': partiel})
    return out

def run_rate(report: FleetReport) -> Optional[dict[str, Any]]:
    """Rythme de dépense sur les derniers jours d'activité observés.

    Le cumul sur la fenêtre mesurée ne dit pas ce que coûtera le mois
    prochain — il décrit une montée en charge, pas un régime établi. La
    fenêtre est ancrée sur le dernier jour d'activité de la collecte, pas sur
    la date d'exécution : deux exécutions sur la même collecte donnent le même
    chiffre.
    """
    lignes = [rec for rec in daily_records(report) if len(rec['date']) >= 10]
    if not lignes:
        return None
    dernier = max((rec['date'] for rec in lignes))
    try:
        borne = (datetime.strptime(dernier, '%Y-%m-%d') - timedelta(days=RUN_RATE_DAYS - 1)).strftime('%Y-%m-%d')
    except ValueError:
        return None
    fenetre = [rec for rec in lignes if rec['date'] >= borne]
    if not fenetre:
        return None
    cout = sum((rec['cost'] for rec in fenetre))
    sessions = sum((1 for rec in session_records(report) if borne <= (rec.get('started') or '') <= dernier))
    recent_borne = (datetime.strptime(dernier, '%Y-%m-%d') - timedelta(days=RECENT_DAYS - 1)).strftime('%Y-%m-%d')
    recentes = [rec for rec in fenetre if rec['date'] >= recent_borne]
    recent_cout = sum((rec['cost'] for rec in recentes))
    par_compte: dict[str, float] = {}
    for rec in recentes:
        par_compte[rec['user']] = par_compte.get(rec['user'], 0.0) + rec['cost']
    tete = max(par_compte.items(), key=lambda kv: kv[1], default=None)
    return {'cost': cout, 'calls': sum((rec['calls'] for rec in fenetre)), 'sessions': sessions, 'active_days': len({rec['date'] for rec in fenetre}), 'users': len({rec['user'] for rec in fenetre}), 'until': dernier, 'since': borne, 'monthly': cout / RUN_RATE_DAYS * 30.0, 'recent_since': recent_borne, 'recent_cost': recent_cout, 'recent_monthly': recent_cout / RECENT_DAYS * 30.0, 'recent_users': len(par_compte), 'recent_top_user': tete[0] if tete else '', 'recent_top_share': tete[1] / recent_cout if tete and recent_cout else 0.0}

def activity_records(report: FleetReport) -> list[dict[str, Any]]:
    """Postes d'activité costés, au grain (compte, nature de travail).

    La quote-part est calculée ici une fois pour toutes : le dashboard n'a plus
    qu'à sommer les enregistrements du périmètre retenu.
    """
    par_user: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in report.data.activity:
        user = (raw.get('User') or '').strip()
        nom = (raw.get('Activity') or '').strip()
        if user in NON_USER_ROWS or not nom or nom == 'Activity':
            continue
        par_user[user].append({'activity': nom, 'codeburn': _num(raw.get('Cost (USD)')), 'turns': int(_num(raw.get('Turns')))})
    totaux = report.by_user()
    records: list[dict[str, Any]] = []
    for user, postes in par_user.items():
        cible = totaux.get(user, {}).get('total', 0.0)
        base_cout = sum((p['codeburn'] for p in postes))
        base_tours = sum((p['turns'] for p in postes))
        for poste in postes:
            if base_cout > 0:
                part = poste['codeburn'] / base_cout
            elif base_tours > 0:
                part = poste['turns'] / base_tours
            else:
                part = 0.0
            records.append({'user': user, 'activity': poste['activity'], 'cost': cible * part, 'turns': poste['turns']})
    return records

def activity_split(report: FleetReport) -> list[dict[str, Any]]:
    """Répartition de la dépense par nature de travail.

    Le CSV d'activité ne porte pas le modèle employé : le total revalorisé de
    chaque compte est réparti sur ses postes d'activité, au prorata du coût
    relevé par le collecteur, et à défaut au prorata des tours de conversation.
    """
    agg: dict[str, dict[str, Any]] = defaultdict(lambda: {'cost': 0.0, 'turns': 0, 'users': set()})
    for rec in activity_records(report):
        entry = agg[rec['activity']]
        entry['cost'] += rec['cost']
        entry['turns'] += rec['turns']
        entry['users'].add(rec['user'])
    return sorted(({'activity': nom, **valeurs} for nom, valeurs in agg.items()), key=lambda e: -e['cost'])

def session_records(report: FleetReport) -> list[dict[str, Any]]:
    """Sessions costées, une par ligne, dans l'ordre du CSV.

    Le CSV de sessions ne porte ni tokens ni modèle. La dépense revalorisée de
    chaque compte est donc répartie sur ses sessions au prorata des appels API,
    grandeur mesurée et disponible ligne à ligne.

    La répartition est **normalisée compte par compte** : la part d'une session
    est celle de ses appels dans ceux de toutes les sessions du même compte. Un
    taux absolu ne convient pas, parce que les deux compteurs d'appels de la
    collecte ne coïncident pas — appliquer un coût moyen tiré du détail par
    modèle à des appels comptés par le CSV de sessions fabriquait 19,83 $ sur
    la collecte du 8 septembre, et faisait diverger le coût moyen d'une session
    entre la section 1 et la section 6. Normalisée, la répartition somme au
    total du compte par construction.

    Ni `Project` ni `Session ID` ne sont repris : un chemin absolu et un
    identifiant de session n'ont rien à faire dans un fichier qui circule.
    L'ordre du CSV est conservé — c'est lui qui départage deux sessions de même
    coût dans le classement de la section 6.
    """
    totaux = {user: e['total'] for user, e in report.by_user().items()}
    fleet_rate = report.total_fleet / report.total_calls if report.total_calls else 0.0
    brut: list[tuple[str, int, dict[str, str]]] = []
    appels_du_compte: dict[str, int] = defaultdict(int)
    for raw in report.data.sessions:
        user = (raw.get('User') or '').strip()
        if user in NON_USER_ROWS:
            continue
        appels = int(_num(raw.get('API Calls')))
        appels_du_compte[user] += appels
        brut.append((user, appels, raw))
    sessions: list[dict[str, Any]] = []
    for user, appels, raw in brut:
        base = appels_du_compte[user]
        if user in totaux and base:
            cout = totaux[user] * appels / base
        else:
            cout = fleet_rate * appels
        sessions.append({'user': user, 'cost': cout, 'calls': appels, 'turns': int(_num(raw.get('Turns'))), 'started': (raw.get('Started At') or '')[:10]})
    return sessions

def session_economics(report: FleetReport) -> Optional[dict[str, Any]]:
    """Coût unitaire des sessions et concentration de la dépense."""
    sessions = session_records(report)
    if not sessions:
        return None
    couts = sorted((s['cost'] for s in sessions), reverse=True)
    total = sum(couts) or 1.0
    return {'count': len(sessions), 'total': sum(couts), 'mean': statistics.mean(couts), 'median': statistics.median(couts), 'max': couts[0], 'p90': statistics.quantiles(couts, n=10)[8] if len(couts) >= 10 else couts[0], 'top10_share': sum(couts[:10]) / total * 100.0, 'top25_share': sum(couts[:25]) / total * 100.0, 'turns': sum((s['turns'] for s in sessions)), 'top': sorted(sessions, key=lambda s: -s['cost'])[:TOP_SESSIONS]}

def cache_economics(report: FleetReport, registry: CostRegistry) -> Optional[dict[str, Any]]:
    """Part du volume servie par le cache, et économie que cela représente.

    L'économie est calculée modèle par modèle : ce que les tokens de cache ont
    coûté au tarif de lecture, contre ce qu'ils auraient coûté facturés comme
    entrée fraîche. C'est une comparaison à volume constant.
    """
    lu = payé = plein = 0
    economie = 0.0
    for row in report.priced_rows:
        volume = row.tokens.get('cache_read', 0)
        if not volume:
            continue
        try:
            reel = registry.estimate_cost(row.model_key, {'cache_read': volume})
            brut = registry.estimate_cost(row.model_key, {'input': volume})
        except Exception:
            continue
        if not (reel.priced and brut.priced):
            continue
        lu += volume
        economie += brut.total - reel.total
        payé += 1
    if not lu:
        return None
    entree = sum((r.tokens.get('input', 0) for r in report.rows))
    ecriture = sum((r.tokens.get('cache_write_5m', 0) for r in report.rows))
    plein = lu + entree + ecriture
    return {'cache_read': lu, 'input': entree, 'cache_write': ecriture, 'share': lu / plein * 100.0, 'saved': economie, 'models': payé}

def harness_adoption(report: FleetReport) -> Optional[dict[str, Any]]:
    """Part des appels d'outils qui vont au harnais **selon le collecteur**.

    Retourne ``None`` quand l'export ne nomme aucun outil ``mcp__*``. C'est le
    cas observé : ``all_tools.csv`` liste vingt-cinq outils natifs et **omet
    purement et simplement** les appels aux serveurs MCP — il ne les regroupe
    pas sous un libellé générique, il ne les rapporte pas du tout. Un taux
    calculé sur cette base afficherait 0 % là où il n'y a pas de mesure.

    Le test est refait à chaque exécution plutôt qu'affirmé une fois pour
    toutes : si le collecteur se met à nommer les outils, le rapport le verra.
    En attendant, la section « usage du harnais » ne repose pas sur cette
    source mais sur les transcripts (voir :func:`load_harness_usage`).
    """
    globaux = _detect_global_tools(report.data.tools)
    vus: set[str] = set()
    harnais = total = 0
    for raw in report.data.tools:
        nom = (raw.get('Tool') or '').strip()
        user = (raw.get('User') or '').strip()
        if not nom or user in NON_USER_ROWS:
            continue
        if nom in globaux:
            if nom in vus:
                continue
            vus.add(nom)
        appels = int(_num(raw.get('Calls')))
        total += appels
        if is_harness_tool(nom):
            harnais += appels
    if not total or not harnais:
        return None
    return {'harness': harnais, 'total': total, 'share': harnais / total * 100.0}

def load_harness_usage(root: str | Path=DEFAULT_TRANSCRIPTS_ROOT) -> Optional[FleetUsage]:
    """Usage du harnais lu dans les transcripts, ou ``None`` si illisible.

    Source distincte du reste du rapport, et c'est délibéré : le collecteur ne
    rapporte aucun appel MCP, donc rien de ce que fait le harnais. Les
    transcripts, eux, nomment chaque outil appelé.

    L'extraction est restreinte aux noms d'outils — jamais le contenu des
    messages, jamais les arguments, jamais les résultats. C'est ce qui la rend
    acceptable à la maille de la plateforme.

    Un échec de lecture ne fait pas tomber le rapport : la section le dira.
    """
    try:
        usage = HarnessUsageScanner(root).scan()
    except Exception:
        return None
    return usage if usage.total_calls else None

def harness_maturity(usage: FleetUsage) -> dict[str, Any]:
    """Indicateurs de maturité d'usage, au-delà du simple volume d'appels.

    Un compte peut appeler beaucoup le harnais en n'utilisant que ``execute_sql``.
    La profondeur, la conformité au workflow et la capitalisation distinguent
    l'usage d'un outil de son usage *comme il a été conçu*.
    """
    conformite = usage.compliance()
    return {'depth': len(usage.tools()), 'compliance': conformite, 'sql_sessions': usage.sql_sessions, 'capitalisation': usage.capitalisation_calls, 'batch_share': usage.batch_calls / usage.harness_calls if usage.harness_calls else 0.0, 'families': usage.families()}

def model_unit_costs(report: FleetReport) -> list[dict[str, Any]]:
    """Coût au million de tokens par modèle — la base du levier « mix »."""
    out = []
    for key, entry in report.by_model().items():
        if not entry['priced'] or not entry['tokens']:
            continue
        out.append({'model': key, 'cost': entry['cost'], 'tokens': entry['tokens'], 'calls': entry['calls'], 'users': entry['users'], 'per_mtok': entry['cost'] / entry['tokens'] * 1000000})
    return sorted(out, key=lambda e: -e['cost'])

def _freshness_line(data: FleetData) -> str:
    if data.collected_at is None:
        return f'**Collecte introuvable.** Aucun `all_summary.csv` dans `{data.csv_dir}` — le rapport ne porte sur rien.'
    stamp = data.collected_at.strftime('%d/%m/%Y')
    age = data.age_days or 0.0
    if data.stale:
        return f'Collecte du {stamp}, soit {age:.0f} jours. **Au-delà de {STALE_AFTER_DAYS} jours, ces chiffres décrivent un état passé.**'
    return f'Collecte du {stamp}.'
BASCULE_BASE_MIN = 100

def _constat_harnais(usage: Optional[FleetUsage]) -> Optional[str]:
    """Le constat de bascule, s'il repose sur deux mois réellement comparés.

    La comparaison porte sur le **mois précédent**, pas sur le premier de la
    série. Opposer le dernier mois au premier laissait passer un creux
    intermédiaire — mesuré sur la collecte du 8 septembre, juillet à 31,8 % et
    août à 20,8 % — et la première page racontait alors une montée régulière que
    le tableau de la section 4 dément trois pages plus loin.

    Le constat n'est émis que si le dernier mois domine **tous** les précédents.
    « Devenir l'accès normal » se démontre sur la série entière ; un rebond après
    un creux n'y suffit pas.
    """
    if usage is None:
        return None
    mensuel = {mois: counts for mois, counts in usage.monthly().items() if counts.get('harnais', 0) or counts.get('postgres_direct', 0)}
    if len(mensuel) < 2:
        return None
    ordonnes = sorted(mensuel)
    taux: dict[str, float] = {}
    for mois in ordonnes:
        counts = mensuel[mois]
        base = counts.get('harnais', 0) + counts.get('postgres_direct', 0)
        if not base:
            return None
        taux[mois] = counts.get('harnais', 0) / base * 100.0
    dernier, precedent = (ordonnes[-1], ordonnes[-2])
    fin = mensuel[dernier]
    if fin.get('harnais', 0) + fin.get('postgres_direct', 0) < BASCULE_BASE_MIN:
        return None
    if any((taux[dernier] <= taux[m] for m in ordonnes[:-1])):
        return None
    return f"**Le harnais devient l'accès normal au datalake.** {fmt_pct(taux[dernier])} des accès y passaient en {_mois_fr(dernier)}, contre {fmt_pct(taux[precedent])} le mois précédent — et jamais autant sur les mois observés avant lui. L'accès SQL direct s'éteint au profit d'un chemin qui cadre, profile et capitalise ce qu'il découvre (section 4)."

def host_bucket_stats(report: FleetReport) -> Optional[dict[str, Any]]:
    """Ce que porte le compartiment du poste hôte, ou ``None`` s'il est absent.

    Le poste hôte n'est pas un identifiant de compte : c'est le compte sous lequel tourne la
    plateforme elle-même, et son ``$HOME`` porte les fournisseurs que la
    redirection par ``CLAUDE_CONFIG_DIR`` ne déplace pas. C'est là que vit la
    phase pilote de février, et le collecteur ne la voyait que par accident —
    quand l'opérateur lançait la collecte depuis ce home, auquel cas les mêmes
    lignes se recopiaient sur les seize comptes.

    Retourne ``None`` sur une collecte antérieure au correctif : le rapport se
    tait alors plutôt que d'annoncer un compartiment qui n'existe pas.
    """
    par_compte = report.by_user()
    entry = par_compte.get(HOST_BUCKET)
    if not entry:
        return None
    dates = sorted((r['date'] for r in daily_records(report) if r['user'] == HOST_BUCKET and r['date']))
    return {'user': HOST_BUCKET, 'cost': entry['total'], 'calls': entry['calls'], 'days': len(set(dates)), 'from': dates[0] if dates else '', 'to': dates[-1] if dates else ''}

def host_bucket_line(report: FleetReport) -> str:
    """Le poste hôte, dit en première page parce qu'il déplace la date de début.

    Sans lui la fenêtre s'ouvrait au plus ancien transcript de compte — le
    10/06/2026 — et un lecteur du pilotage qui a connu les débuts de la
    démarche lisait « 92 jours » là où elle en a sept mois. Ce n'était pas de
    l'activité effacée : c'était de l'activité que la collecte ne regardait
    pas. Elle est mesurée depuis, et la phrase qui l'annonce vaut mieux en
    page une qu'en annexe, parce qu'elle explique une date de début que
    personne ne va chercher en section 10.
    """
    stats = host_bucket_stats(report)
    if not stats or not stats['from']:
        return ''
    return f"**La démarche a commencé avant la bascule multi-comptes.** Le compartiment `{stats['user']}` porte {fmt_usd(stats['cost'])} sur {fmt_int(stats['days'])} {_pluriel(stats['days'], 'journée')} d'activité, du `{stats['from']}` au `{stats['to']}` : c'est le poste sous lequel tourne la plateforme, et l'activité qu'il porte n'est imputable à aucun identifiant de compte. Elle ouvre la fenêtre mesurée et entre dans les totaux (section 10)."

def _section_essentiel(report: FleetReport, trend: list[dict[str, Any]], rate: Optional[dict[str, Any]], cache: Optional[dict[str, Any]], usage: Optional[FleetUsage]=None) -> list[str]:
    """Ce que le pilotage lit s'il ne lit qu'une page."""
    data = report.data
    users = report.users
    sessions = data.session_count
    total = report.total_fleet
    comptes = [u for u in users if u != HOST_BUCKET]
    indicateurs = [['**Dépense cumulée sur la période**', f'**{fmt_usd(total)}**'], ['Comptes actifs', fmt_int(len(comptes))], ['Sessions', fmt_int(sessions)], ['Appels API', fmt_int(report.total_calls)], ['Volume traité', fmt_tokens(report.total_tokens) + ' tokens']]
    if rate:
        indicateurs.insert(1, [f'**Rythme actuel** ({RUN_RATE_DAYS} derniers jours)', f"**{fmt_usd(rate['monthly'])} / mois**"])
    if sessions:
        indicateurs.append(['Coût moyen par session', fmt_usd(total / sessions)])
    if report.total_calls:
        indicateurs.append(['Coût moyen par appel API', fmt_usd(total / report.total_calls, decimals=3)])
    lines = ["## 1. L'essentiel", '', f'{_freshness_line(data)} Fenêtre mesurée : `{data.period}`' + (f" ({fmt_int(data.window_days)} {_pluriel(data.window_days, 'jour')})." if data.window_days else '.')]
    ligne_hote = host_bucket_line(report)
    if ligne_hote:
        lines += ['', ligne_hote]
    lines += ['', table(['Indicateur', 'Valeur'], indicateurs)]
    lines += legende('s1-indicateurs')
    lines += ['']
    constats: list[str] = []
    complets = [m for m in trend if m['cost'] > 0 and (not m['partial'])]
    socle = total * ESCALATION_BASE_MIN_PCT / 100.0 if total else 0.0
    bases = [m for m in complets if m['cost'] >= socle]
    if len(complets) >= 2 and bases:
        pic = max(complets, key=lambda m: m['cost'])
        part = pic['cost'] / total * 100.0 if total else 0.0
        premier = bases[0]
        if premier['cost'] > 0 and pic['cost'] > premier['cost']:
            facteur = pic['cost'] / premier['cost']
            constats.append(f"**L'usage a changé d'échelle sur la période.** Le mois {_de_mois(pic['month'])} porte à lui seul {fmt_usd(pic['cost'])}, soit {fmt_pct(part)} de la dépense cumulée, contre {fmt_usd(premier['cost'])} en {_mois_fr(premier['month'])} — un facteur ×{_fmt_ratio(facteur)}, de mois complet à mois complet. Le cumul décrit donc une montée en charge, pas un régime établi.")
    par_user = report.by_user()
    couts = sorted((e['total'] for u, e in par_user.items() if u != HOST_BUCKET), reverse=True)
    if len(couts) >= 3:
        top2 = sum(couts[:2]) / (report.total_fleet or 1.0) * 100.0
        mediane = statistics.median(couts)
        constats.append(f"**La dépense est très concentrée.** Deux comptes sur {len(couts)} portent {fmt_pct(top2)} du total ; la dépense médiane par compte est de {fmt_usd(mediane)}. Le pilotage d'un budget global se joue sur une poignée d'usages, pas sur la moyenne.")
    if cache and cache['saved'] > 0:
        constats.append(f"**Le cache absorbe l'essentiel du volume.** {fmt_pct(cache['share'])} des tokens présentés en entrée sont servis depuis le cache, ce qui représente {fmt_usd(cache['saved'])} d'économie sur la période — la dépense serait de {fmt_usd(total + cache['saved'])} sans lui.")
    constat_harnais = _constat_harnais(usage)
    if constat_harnais:
        constats.append(constat_harnais)
    if constats:
        lines += ["**Ce qu'il faut en retenir.**", '']
        lines += [f'- {c}' for c in constats]
    return lines
_MOIS_FR = {'01': 'janvier', '02': 'février', '03': 'mars', '04': 'avril', '05': 'mai', '06': 'juin', '07': 'juillet', '08': 'août', '09': 'septembre', '10': 'octobre', '11': 'novembre', '12': 'décembre'}

def _mois_fr(iso: str) -> str:
    """« 2026-08 » → « août 2026 »."""
    annee, _, mois = iso.partition('-')
    return f'{_MOIS_FR.get(mois, mois)} {annee}'

def _mois_consecutifs(precedent: str, suivant: str) -> bool:
    """« 2026-04 » et « 2026-06 » ne se suivent pas, même côte à côte.

    La trajectoire n'affiche que les mois porteurs d'activité : mai 2026 est
    absent de la collecte, si bien qu'avril et juin étaient adjacents dans le
    tableau et que leur rapport s'affichait sous l'intitulé « Variation ».
    Comparer deux mois séparés par un troisième n'est pas une variation
    mensuelle, et rien dans la ligne ne signalait le saut.
    """
    try:
        a_annee, a_mois = (int(p) for p in precedent.split('-')[:2])
        b_annee, b_mois = (int(p) for p in suivant.split('-')[:2])
    except (ValueError, IndexError):
        return False
    return b_annee * 12 + b_mois - (a_annee * 12 + a_mois) == 1

def _de_mois(iso: str) -> str:
    """« 2026-08 » → « d'août 2026 » — élision devant voyelle."""
    libelle = _mois_fr(iso)
    return f"d'{libelle}" if libelle[0] in 'aeiouâéèêî' else f'de {libelle}'

def _ordre_de_grandeur(montant: float) -> str:
    """Arrondit une projection à une précision qu'elle peut soutenir.

    Reconduire trente jours sur douze mois donnait « 21 684,39 $ » : deux
    décimales sur une extrapolation d'un facteur douze, là où l'incertitude se
    compte en milliers. Le rapport arrondit donc au centième de la valeur, ce
    qui laisse trois chiffres significatifs et retire la fausse précision.
    """
    if montant <= 0:
        return fmt_usd(montant, decimals=0)
    pas = 10 ** max(0, len(f'{int(montant)}') - 3)
    return fmt_usd(round(montant / pas) * pas, decimals=0)

def _pluriel(nombre: int, singulier: str, pluriel: str='') -> str:
    """Accorde un nom avec son nombre, sans parenthèses de secrétariat."""
    return singulier if abs(nombre) <= 1 else pluriel or singulier + 's'

def _section_trajectoire(report: FleetReport, trend: list[dict[str, Any]], rate: Optional[dict[str, Any]]) -> list[str]:
    lines = ['## 2. Trajectoire', '']
    if not trend:
        lines += ["Le détail quotidien n'est pas présent dans la collecte (`all_daily.csv`) : la trajectoire ne peut pas être établie."]
        return lines
    total = report.total_fleet or 1.0
    socle = total * ESCALATION_BASE_MIN_PCT / 100.0
    rows = []
    precedent: Optional[dict[str, Any]] = None
    ecarte = False
    for mois in trend:
        variation = '—'
        entier = precedent is not None and precedent['cost'] > 0 and (not mois['partial']) and (not precedent['partial'])
        if entier:
            assert precedent is not None
            if not _mois_consecutifs(precedent['month'], mois['month']):
                ecarte = True
            elif precedent['cost'] < socle:
                ecarte = True
            else:
                facteur = mois['cost'] / precedent['cost']
                if facteur >= 3:
                    variation = f'×{_fmt_ratio(facteur)}'
                else:
                    delta = (facteur - 1) * 100.0
                    variation = f'+{fmt_pct(delta)}' if delta >= 0 else fmt_pct(delta)
        precedent = mois
        libelle = _mois_fr(mois['month'])
        if mois['partial']:
            libelle += ' *(partiel)*'
        rows.append([libelle, fmt_usd(mois['cost']), fmt_pct(mois['cost'] / total * 100.0), variation, fmt_int(mois['sessions']), fmt_int(mois['calls']), fmt_tokens(mois['tokens'])])
    lines += ['Volumes mesurés par le collecteur ; coût reconstitué au taux moyen du token de chaque compte (voir annexe).', '', table(['Mois', 'Coût', 'Part', 'Variation', 'Sessions', 'Appels', 'Tokens'], rows)]
    lines += legende('s2-trajectoire')
    residu = report.total_fleet - sum((m['cost'] for m in trend))
    if residu > 0.01:
        lines += ['', f"Les parts ne totalisent pas 100 % : {fmt_usd(residu)} ne sont pas datables, faute d'être rapportés par compte dans le détail quotidien (voir section 5)."]
    partiels = [m for m in trend if m['partial']]
    if partiels:
        details = ', '.join((f"{_mois_fr(m['month'])} ({fmt_int(m['days'])} {_pluriel(m['days'], 'jour')} {_pluriel(m['days'], 'relevé')})" for m in partiels))
        pluriel = len(partiels) > 1
        lines += ['', f"{('Deux mois sont' if pluriel else 'Un mois est')} tronqué{('s' if pluriel else '')} par les bornes de la mesure — {details}. {('Leurs montants ne sont' if pluriel else 'Son montant n’est')} pas comparable{('s' if pluriel else '')} à ceux des mois pleins ; aucune variation n'est calculée à partir {('d’eux' if pluriel else 'de lui')}, ni pour {('eux' if pluriel else 'lui')}."]
    if ecarte:
        lines += ['', f"Une variation n'est affichée qu'entre deux mois entiers qui se suivent, et à condition que le mois de référence pèse au moins {fmt_pct(ESCALATION_BASE_MIN_PCT)} du cumul : en deçà, un facteur mesure la petitesse de son dénominateur plutôt qu'une montée en charge."]
    if rate:
        depuis = datetime.strptime(rate['since'], '%Y-%m-%d').strftime('%d/%m')
        jusqu = datetime.strptime(rate['until'], '%Y-%m-%d').strftime('%d/%m/%Y')
        lines += ['', f"**Rythme courant.** Sur les {RUN_RATE_DAYS} derniers jours de la collecte (du {depuis} au {jusqu}), la flotte a dépensé {fmt_usd(rate['cost'])} sur {fmt_int(rate['active_days'])} {_pluriel(rate['active_days'], 'jour')} d'activité, pour {fmt_int(rate['sessions'])} {_pluriel(rate['sessions'], 'session')} et {fmt_int(rate['users'])} {_pluriel(rate['users'], 'compte')} {_pluriel(rate['users'], 'actif')}. Reconduit tel quel : **{fmt_usd(rate['monthly'])} par mois**, soit de l'ordre de {_ordre_de_grandeur(rate['monthly'] * 12)} sur douze mois.", '', "C'est une reconduction, pas une prévision : elle suppose un usage stable, alors que la fenêtre retenue est précisément celle de la montée en charge. Elle donne l'ordre de grandeur à provisionner si le rythme actuel se maintient — au-dessus si l'adoption s'élargit à d'autres comptes, en dessous si l'activité retombe au niveau du premier semestre."]
        lines += _rythme_recent(rate)
    return lines

def _rythme_recent(rate: dict[str, Any]) -> list[str]:
    """Confronte la dernière semaine à la moyenne de trente jours.

    Une moyenne est muette sur sa propre pente. Reconduire 30 jours dont les
    7 derniers valent le double, c'est provisionner sur un chiffre que les
    données contredisent déjà — et le lecteur qui s'en aperçoit après coup ne
    revient pas sur le reste du rapport. La contrepartie vaut aussi : nommer
    le compte qui porte la poussée évite de faire passer un usage isolé pour
    un régime de flotte.
    """
    if not rate.get('monthly') or not rate.get('recent_cost'):
        return []
    ecart = (rate['recent_monthly'] - rate['monthly']) / rate['monthly']
    if abs(ecart) < RECENT_DIVERGENCE:
        return []
    depuis = datetime.strptime(rate['recent_since'], '%Y-%m-%d').strftime('%d/%m')
    jusqu = datetime.strptime(rate['until'], '%Y-%m-%d').strftime('%d/%m')
    phrase = f"**La moyenne masque une pente.** Les {RECENT_DAYS} derniers jours de la même fenêtre (du {depuis} au {jusqu}) valent {fmt_usd(rate['recent_cost'])}, soit {fmt_usd(rate['recent_monthly'])} ramenés à trente jours — {fmt_pct(abs(ecart) * 100.0)} " + ('de plus' if ecart > 0 else 'de moins') + ' que le rythme ci-dessus.'
    if ecart > 0:
        if rate.get('recent_top_share', 0.0) >= RECENT_CONCENTRATION:
            phrase += f" Cette semaine tient pour {fmt_pct(rate['recent_top_share'] * 100.0)} au seul compte `{rate['recent_top_user']}` : c'est la poussée d'un usage, pas encore un régime de flotte."
        else:
            phrase += f" Elle se répartit sur {fmt_int(rate['recent_users'])} {_pluriel(rate['recent_users'], 'compte')}, sans qu'un seul en porte la moitié : la pente est celle de la flotte, pas d'un usage."
    return ['', phrase]

def _section_activite(report: FleetReport, split: list[dict[str, Any]]) -> list[str]:
    lines = ['## 3. À quoi sert la dépense', '']
    if not split:
        lines += ["La ventilation par nature d'activité n'est pas présente dans la collecte (`all_activity.csv`)."]
        return lines
    total = sum((e['cost'] for e in split)) or 1.0
    retenus = split[:TOP_ACTIVITIES]
    reste = split[TOP_ACTIVITIES:]
    rows = [[e['activity'], fmt_usd(e['cost']), fmt_pct(e['cost'] / total * 100.0), fmt_int(e['turns']), fmt_int(len(e['users']))] for e in retenus]
    if reste:
        rows.append([f'Autres ({len(reste)} postes)', fmt_usd(sum((e['cost'] for e in reste))), fmt_pct(sum((e['cost'] for e in reste)) / total * 100.0), fmt_int(sum((e['turns'] for e in reste))), '—'])
    lines += ['Nature du travail confié aux agents, telle que classée par le collecteur. Dépense répartie depuis le total revalorisé de chaque compte (voir annexe) : à lire comme un ordre de grandeur relatif.', '', table(['Poste', 'Dépense', 'Part', 'Tours', 'Comptes'], rows)]
    lines += legende('s3-activite')
    if len(split) >= 2:
        tete = split[0]
        deux = sum((e['cost'] for e in split[:2])) / total * 100.0
        lines += ['', f"**{tete['activity']}** est le premier poste avec {fmt_pct(tete['cost'] / total * 100.0)} de la dépense ; les deux premiers postes en concentrent {fmt_pct(deux)}."]
    return lines

def _comptes_bascules(usage: FleetUsage, mois_ordonnes: list[str]) -> list[str]:
    """Comptes passés de l'accès direct au harnais entre les deux derniers mois.

    Un taux de bascule agrégé peut monter sans que personne ne bascule : il
    suffit que le compte qui pesait le plus en accès direct cesse de
    travailler. C'est la première objection qu'un lecteur opposera au chiffre,
    et la seule réponse recevable est nominative — combien de comptes ont
    changé de chemin, pas combien de points le ratio a gagnés.

    Un compte est retenu s'il accédait majoritairement en direct le mois
    précédent, sur un volume qui n'est pas du bruit, et majoritairement par le
    harnais le dernier mois. Le seuil est celui qui gouverne déjà l'affichage
    du taux par compte : deux appels ne font pas une bascule.
    """
    if len(mois_ordonnes) < 2:
        return []
    precedent, dernier = (mois_ordonnes[-2], mois_ordonnes[-1])
    bascules = []
    for account in usage.accounts.values():
        avant = account.monthly.get(precedent) or {}
        apres = account.monthly.get(dernier) or {}
        h_avant, d_avant = (avant.get('harnais', 0), avant.get('postgres_direct', 0))
        h_apres, d_apres = (apres.get('harnais', 0), apres.get('postgres_direct', 0))
        if h_avant + d_avant < SWITCHOVER_MIN_CALLS:
            continue
        if d_avant > h_avant and h_apres > d_apres:
            bascules.append(account.user)
    return sorted(bascules)

def _section_harnais(usage: Optional[FleetUsage]) -> list[str]:
    """Ce que la dépense a servi à faire *avec le harnais*, et pas ailleurs.

    Seule section qui ne vient pas des CSV du collecteur : celui-ci ne rapporte
    aucun appel MCP, donc rien de ce que fait le harnais. La source est les
    transcripts, dont on n'extrait que les noms d'outils.
    """
    lines = ['## 4. Usage de Data Explorer', '']
    if usage is None:
        lines += ["Les transcripts de la plateforme n'ont pas pu être lus : l'usage du harnais n'est pas mesuré sur cette édition."]
        return lines
    bascule = usage.switchover
    mensuel = usage.monthly()
    mensuel = {mois: counts for mois, counts in mensuel.items() if counts.get('harnais', 0) or counts.get('postgres_direct', 0)}
    mois_ordonnes = sorted(mensuel)
    dernier = mois_ordonnes[-1] if mois_ordonnes else None
    vus = [a.last_seen for a in usage.accounts.values() if a.last_seen]
    fin = max(vus) if vus else None
    partiel = dernier is not None and fin is not None and (fin.strftime('%Y-%m') == dernier) and ((fin + timedelta(days=1)).month == fin.month)

    def _taux(mois: Optional[str]) -> Optional[float]:
        if mois is None:
            return None
        counts = mensuel[mois]
        base = counts.get('harnais', 0) + counts.get('postgres_direct', 0)
        return counts.get('harnais', 0) / base * 100.0 if base else None
    taux_dernier = _taux(dernier)
    lines += ["Data Explorer fournit un MCP unique pour la recherche, le profilage, les connaissances et le lignage. La mesure compare ses appels aux accès directs reconnus dans les transcripts importés — **noms d'outils seuls**, ni requêtes ni contenus.", '', f"Sur {fmt_int(usage.total_calls)} {_pluriel(usage.total_calls, 'appel')} d'outils {_pluriel(usage.total_calls, 'relevé')}, {fmt_int(usage.harness_calls)} " + ('passe' if usage.harness_calls == 1 else 'passent') + f" par le harnais et {fmt_int(usage.legacy_sql_calls)} par l'accès direct historique. " + ("Aucun accès au datalake n'est relevé sur la période." if bascule is None else f'**{fmt_pct(taux_dernier)} des accès au datalake passent désormais par le harnais** — taux {_de_mois(dernier)}' + (', mois en cours' if partiel else '') + f". Sur l'ensemble de la fenêtre mesurée, montée en charge comprise, la part cumulée est de {fmt_pct(bascule * 100.0)}." if taux_dernier is not None else f"**{fmt_pct(bascule * 100.0)} des accès au datalake passent par le harnais** sur l'ensemble de la fenêtre mesurée.")]
    if len(mensuel) >= 2:
        rows = []
        for mois in mois_ordonnes:
            counts = mensuel[mois]
            harnais = counts.get('harnais', 0)
            direct = counts.get('postgres_direct', 0)
            base = harnais + direct
            libelle = _mois_fr(mois)
            if mois == dernier and partiel:
                libelle += ' (partiel)'
            rows.append([libelle, fmt_int(harnais), fmt_int(direct), fmt_pct(harnais / base * 100.0) if base else '—'])
        lines += ['', '### Bascule vers le harnais, mois par mois', '', table(['Mois', 'Appels harnais', 'Accès direct', 'Taux de bascule'], rows)]
        lines += legende('s4-bascule')
        premier = mensuel[mois_ordonnes[0]]
        base_p = premier.get('harnais', 0) + premier.get('postgres_direct', 0)
        base_d = mensuel[dernier].get('harnais', 0) + mensuel[dernier].get('postgres_direct', 0)
        if base_p and base_d:
            taux_p = premier.get('harnais', 0) / base_p * 100.0
            taux_d = mensuel[dernier].get('harnais', 0) / base_d * 100.0
            phrase = f'La bascule est passée de {fmt_pct(taux_p)} en {_mois_fr(mois_ordonnes[0])} à {fmt_pct(taux_d)} en {_mois_fr(dernier)}.'
            creux = min(((mensuel[m].get('harnais', 0) / (mensuel[m].get('harnais', 0) + mensuel[m].get('postgres_direct', 0)) * 100.0, m) for m in mois_ordonnes[1:-1] if mensuel[m].get('harnais', 0) + mensuel[m].get('postgres_direct', 0)), default=None)
            if creux is not None and creux[0] < min(taux_p, taux_d):
                phrase += f" Le trajet n'est pas linéaire : il redescend à {fmt_pct(creux[0])} {_de_mois(creux[1])}, quand l'élargissement à de nouveaux comptes a précédé leur passage au harnais."
            if base_p < SWITCHOVER_MIN_CALLS * 10:
                phrase += f' Le point de départ repose sur {fmt_int(base_p)} accès seulement : il situe un ordre de grandeur, pas un régime.'
            if partiel:
                phrase += " Le dernier mois s'arrête au jour de la collecte : c'est le taux qui se lit, pas le volume."
            lines += ['', phrase]
            bascules = _comptes_bascules(usage, mois_ordonnes)
            if bascules:
                n = len(bascules)
                lines += ['', (f'Un compte qui accédait encore en direct en {_mois_fr(mois_ordonnes[-2])} passe' if n == 1 else f'{fmt_int(n)} comptes qui accédaient encore en direct en {_mois_fr(mois_ordonnes[-2])} passent') + f" par le harnais en {_mois_fr(dernier)} : l'accès direct s'éteint parce que des comptes changent de chemin, non parce que leur activité cesse."]
    actifs = [a for a in usage.accounts.values() if a.harness_calls or a.legacy_sql_calls]
    if actifs:
        rows = []
        for account in sorted(actifs, key=lambda a: -a.harness_calls):
            base = account.harness_calls + account.legacy_sql_calls
            conformite = account.compliance
            rows.append([f'`{account.user}`', fmt_int(account.harness_calls), fmt_int(account.legacy_sql_calls), fmt_pct(account.switchover * 100.0) if account.switchover is not None and base >= SWITCHOVER_MIN_CALLS else '—', fmt_int(account.depth) if account.harness_calls else '—', fmt_pct(conformite * 100.0) if conformite is not None else '—', fmt_int(account.capitalisation_calls)])
        lines += ['', '### Par compte', '', table(['Compte', 'Harnais', 'Accès direct', 'Bascule', 'Outils distincts', 'Workflow conforme', 'Capitalisation'], rows)]
        lines += legende('s4-comptes')
        muets = len(usage.accounts) - len(actifs)
        if muets > 0:
            lines += ['', (f"Un compte couvert par les transcripts n'apparaît pas ici : il a travaillé" if muets == 1 else f"{fmt_int(muets)} comptes couverts par les transcripts n'apparaissent pas ici : ils ont travaillé") + ' sans jamais accéder au datalake, ni par le harnais ni en direct.']
    familles = usage.families()
    if familles:
        total_f = sum(familles.values()) or 1
        lines += ['', '### À quoi le harnais sert', '', table(["Famille d'outils", 'Appels', 'Part'], [[nom, fmt_int(n), fmt_pct(n / total_f * 100.0)] for nom, n in familles.most_common(TOP_HARNESS_TOOLS)])]
        lines += legende('s4-familles')
    maturite = harness_maturity(usage)
    conformite = maturite['compliance']
    tetes = usage.tools().most_common(3)
    phrases = [f"{fmt_int(maturite['depth'])} outils distincts du harnais sont employés sur la plateforme, par {fmt_int(usage.users_with_harness)} {_pluriel(usage.users_with_harness, 'compte')}."]
    if tetes:
        phrases.append(('Le plus sollicité est ' if len(tetes) == 1 else 'Les plus sollicités sont ') + ', '.join((f'`{nom}` ({fmt_int(n)})' for nom, n in tetes)) + '.')
    if conformite is not None:
        sessions_sql = maturite['sql_sessions']
        phrases.append(f"Sur {fmt_int(sessions_sql)} {_pluriel(sessions_sql, 'session')} ayant exécuté du SQL, {fmt_pct(conformite * 100.0)} ont cadré et profilé avant leur première requête.")
    if usage.harness_calls:
        phrases.append(f"{fmt_pct(maturite['batch_share'] * 100.0)} des appels sont groupés (`*_batch`), ce qui réduit d'autant les allers-retours facturés.")
    capital = maturite['capitalisation']
    if not capital:
        phrases.append("Aucun appel n'a enrichi le catalogue de jointures ni les annotations métier.")
    else:
        phrases.append(f"{fmt_int(capital)} {_pluriel(capital, 'appel')} " + ('a enrichi' if capital == 1 else 'ont enrichi') + ' le catalogue de jointures ou les annotations métier — un savoir acquis une fois, disponible pour toutes les sessions suivantes.')
    lines += ['', "### Maturité d'usage", '', ' '.join(phrases)]
    return lines

def _section_par_compte(report: FleetReport) -> list[str]:
    par_user = report.by_user()
    sessions = report.sessions_by_user()
    total = report.total_fleet
    rows = []
    cumul = 0.0
    for user, entry in sorted(par_user.items(), key=lambda kv: -kv[1]['total']):
        part = entry['total'] / total * 100.0 if total else 0.0
        cumul += part
        nb_sessions = sessions.get(user, 0)
        rows.append([f'`{user}`', fmt_usd(entry['total']), fmt_pct(part), fmt_pct(cumul), fmt_int(nb_sessions), fmt_usd(entry['total'] / nb_sessions) if nb_sessions else '—', fmt_int(entry['calls']), fmt_tokens(entry['tokens'])])
    lines = ['## 5. Consommation par compte', '', 'Dépense revalorisée à la grille du référentiel, triée par montant décroissant. La colonne cumulée situe chaque compte dans la distribution.', '', table(['Compte', 'Dépense', 'Part', 'Cumul', 'Sessions', '$/session', 'Appels', 'Tokens'], rows)]
    if rows:
        lines += legende('s5-comptes')
    if report.collapsed_models:
        n = len(report.collapsed_models)
        un = n == 1
        noms = ', '.join((f'`{m}`' for m in report.collapsed_models))
        lines += ['', f"{fmt_int(n)} {_pluriel(n, 'modèle')} ({noms}) " + ("n'est pas rapporté" if un else 'ne sont pas rapportés') + ' par compte par le collecteur ; ' + ('il est compté' if un else 'ils sont comptés') + ' une fois dans le total de la section 1, pour ' + f'{fmt_usd(report.borrowed_from_codeburn)}, mais ' + ("n'apparaît" if un else "n'apparaissent") + ' pas dans ce tableau.']
    if HOST_BUCKET in report.by_user():
        lines += ['', f"`{HOST_BUCKET}` n'est pas un compte : c'est le poste sous lequel tourne la plateforme, et son activité n'est imputable à aucun identifiant de compte (section 10). Elle figure ici parce qu'elle est réelle, et elle explique que ce tableau porte une ligne de plus que la section 1 ne compte de comptes."]
    return lines

def _section_sessions(report: FleetReport, eco: Optional[dict[str, Any]]) -> list[str]:
    lines = ['## 6. Coût unitaire et sessions lourdes', '']
    if not eco:
        lines += ["Le détail par session n'est pas présent dans la collecte (`all_sessions.csv`)."]
        return lines
    lines += ["Dépense de chaque compte répartie sur ses sessions au prorata des appels API (voir annexe). Ce qui compte ici est la forme de la distribution, pas le montant exact d'une session donnée.", '', table(['Indicateur', 'Valeur'], [['Sessions analysées', fmt_int(eco['count'])], ["Coût médian d'une session", fmt_usd(eco['median'])], ["Coût moyen d'une session", fmt_usd(eco['mean'])], ['9ᵉ décile', fmt_usd(eco['p90'])], ['Session la plus lourde', fmt_usd(eco['max'])], ['Part des 10 sessions les plus lourdes', fmt_pct(eco['top10_share'])], ['Part des 25 sessions les plus lourdes', fmt_pct(eco['top25_share'])]]), '', f"**Une poignée de sessions fait le budget.** {fmt_pct(eco['top10_share'])} de la dépense tient dans 10 sessions sur {fmt_int(eco['count'])}. Un examen de ces sessions — ce qu'elles cherchaient à produire, si elles ont abouti — rapporte davantage qu'une consigne générale de sobriété adressée à toute la flotte.", '', table(['#', 'Compte', 'Coût réparti', 'Appels', 'Tours', 'Date'], [[fmt_int(i), f"`{s['user']}`", fmt_usd(s['cost']), fmt_int(s['calls']), fmt_int(s['turns']), s['started'] or '—'] for i, s in enumerate(eco['top'], start=1)])]
    lines += legende('s6-distribution')
    return lines

def _section_modeles(report: FleetReport, unit: list[dict[str, Any]], cache: Optional[dict[str, Any]]) -> list[str]:
    lines = ['## 7. Modèles et efficacité', '']
    total = report.total_internal or 1.0
    if unit:
        lines += ["Le `$/Mtok` est le coût **observé** au million de tokens : il intègre le mix réel entre entrée, sortie et cache de chaque modèle, et n'est donc pas son tarif catalogue.", '', table(['Modèle', 'Dépense', 'Part', 'Appels', 'Tokens', '$/Mtok', 'Comptes'], [[f"`{e['model']}`", fmt_usd(e['cost']), fmt_pct(e['cost'] / total * 100.0), fmt_int(e['calls']), fmt_tokens(e['tokens']), fmt_usd(e['per_mtok']), 'non attribué' if e['model'] in report.collapsed_models else fmt_int(len(e['users']))] for e in unit])]
        lines += legende('s7-modeles')
        tete = unit[0]
        moins_cher = min(unit, key=lambda e: e['per_mtok'])
        if moins_cher['model'] != tete['model'] and moins_cher['per_mtok'] > 0:
            facteur = tete['per_mtok'] / moins_cher['per_mtok']
            lines += ['', f"**Le mix de modèles est le premier déterminant du coût.** `{tete['model']}` porte {fmt_pct(tete['cost'] / total * 100.0)} de la dépense à {fmt_usd(tete['per_mtok'])} le million de tokens, quand `{moins_cher['model']}` revient à {fmt_usd(moins_cher['per_mtok'])} — un rapport de {_fmt_ratio(facteur, '')}. Tout report de charge d'un modèle vers l'autre se lit dans cet écart, à condition que la tâche s'y prête : sur les travaux où le modèle le plus capable évite une reprise, il reste le moins cher des deux."]
    if cache:
        lines += ['', '### Effet du cache', '', table(['Indicateur', 'Valeur'], [['Tokens servis depuis le cache', fmt_tokens(cache['cache_read'])], ["Tokens d'entrée facturés plein tarif", fmt_tokens(cache['input'])], ["Tokens d'écriture de cache", fmt_tokens(cache['cache_write'])], ['Part du volume servie par le cache', fmt_pct(cache['share'])], ['**Économie réalisée**', f"**{fmt_usd(cache['saved'])}**"]])]
        lines += legende('s7-cache')
        lines += ['', f"À volume identique sans cache, la dépense aurait été de {fmt_usd(report.total_fleet + cache['saved'])} au lieu de {fmt_usd(report.total_fleet)}. C'est un acquis de la façon dont les sessions sont conduites, pas un effet de tarif : il se perd si les contextes cessent d'être réutilisés."]
    if report.unpriced_rows:
        modeles = sorted({r.model_key or r.model_label for r in report.unpriced_rows})
        appels_hg = sum((r.api_calls for r in report.unpriced_rows))
        tokens_hg = sum((r.total_tokens for r in report.unpriced_rows))
        lines += ['', f"{fmt_int(len(modeles))} {_pluriel(len(modeles), 'modèle')} hors grille interne ({', '.join((f'`{m}`' for m in modeles))}) pèsent {fmt_usd(report.borrowed_from_codeburn)}, soit {fmt_pct(report.borrowed_from_codeburn / (report.total_fleet or 1) * 100.0)} du total ; leur coût est repris du chiffrage externe, jamais compté à zéro. Ils portent {fmt_int(appels_hg)} {_pluriel(appels_hg, 'appel')} et {fmt_tokens(tokens_hg)} tokens, absents du tableau ci-dessus : ses colonnes ne totalisent donc pas les volumes de la section 1."]
    return lines

def _section_leviers(report: FleetReport, eco: Optional[dict[str, Any]], cache: Optional[dict[str, Any]], unit: list[dict[str, Any]], rate: Optional[dict[str, Any]]) -> list[str]:
    """Leviers d'action, chacun adossé à un chiffre du rapport.

    Aucune recommandation n'est formulée sans le montant qu'elle met en jeu :
    un levier sans ordre de grandeur ne permet pas d'arbitrer.
    """
    lines = ['## 8. Leviers', '']
    leviers: list[list[str]] = []
    total = report.total_fleet or 1.0
    if eco and eco['top10_share'] > 20:
        leviers.append(['Examiner les sessions les plus lourdes', f"{fmt_pct(eco['top10_share'])} de la dépense", f"10 sessions sur {fmt_int(eco['count'])} concentrent {fmt_usd(eco['total'] * eco['top10_share'] / 100.0)}. Comprendre ce qu'elles produisaient est le geste au meilleur rendement."])
    if unit and len(unit) >= 2:
        tete = unit[0]
        moins_cher = min(unit, key=lambda e: e['per_mtok'])
        if moins_cher['model'] != tete['model'] and moins_cher['per_mtok'] > 0:
            report_10 = tete['cost'] * 0.1 * (1 - moins_cher['per_mtok'] / tete['per_mtok'])
            leviers.append(['Arbitrer le mix de modèles', f'≈ {_ordre_de_grandeur(report_10)} pour 10 % de charge reportée', f"`{tete['model']}` coûte {_fmt_ratio(tete['per_mtok'] / moins_cher['per_mtok'])} fois `{moins_cher['model']}` au million de tokens. À réserver aux tâches où la différence de résultat le justifie."])
    if cache and cache['saved'] > 0:
        leviers.append(['Préserver la réutilisation du contexte', f"{fmt_usd(cache['saved'])} déjà acquis", f"{fmt_pct(cache['share'])} du volume passe par le cache. C'est un gain à défendre, pas à conquérir : il disparaît si les sessions se fragmentent."])
    if report.unpriced_rows:
        leviers.append(['Compléter la grille tarifaire', f'{fmt_usd(report.borrowed_from_codeburn)} non vérifiables', 'Les modèles hors grille sont chiffrés par une source tierce. Renseigner leur tarif (`cost_set_price`) referme cet angle mort.'])
    if rate and rate['monthly'] > 0:
        leviers.append(['Cadrer le budget sur le rythme, pas sur le cumul', f"{fmt_usd(rate['monthly'])} / mois observés", f'Le cumul de {fmt_usd(total)} sur la fenêtre mesurée ({report.data.period}) décrit une montée en charge, pas un régime établi. Le rythme des 30 derniers jours est la base de projection pertinente.'])
    if not leviers:
        lines += ['Aucun levier significatif ne se dégage de cette collecte.']
        return lines
    lines += ['Chaque levier est adossé à un chiffre du rapport. Les montants indiqués sont des ordres de grandeur destinés à hiérarchiser, pas des économies engagées.', '', table(['Levier', 'Enjeu', 'Fondement'], leviers)]
    lines += legende('s8-leviers')
    return lines

def _section_rse(registry: CostRegistry) -> list[str]:
    lines = ['## 9. Volet environnemental', '']
    try:
        facteurs = registry.list_rse()
        zones = registry.list_carbon_intensity()
    except Exception as exc:
        return lines + [f'Référentiel environnemental illisible : {exc}']
    if not facteurs and (not zones):
        lines += ["Le référentiel environnemental est **vide** : aucun facteur énergétique par modèle, aucune intensité carbone par zone. Aucune empreinte n'est donc chiffrée dans ce rapport.", '', "Le référentiel refuse un facteur sans source publiée. Pour ouvrir ce volet, il faut verser des sources recevables via `cost_set_rse_factor` (Wh/Mtok par modèle) et `cost_set_carbon_intensity` (gCO2e/kWh par zone d'hébergement) — l'écriture au référentiel partagé requiert un accord explicite."]
        return lines
    lines += [table(['Modèle', 'Wh/Mtok entrée', 'Wh/Mtok sortie', 'Source', 'Confiance'], [[f"`{f.get('model_key', '')}`", str(f.get('wh_per_mtok_input', '—')), str(f.get('wh_per_mtok_output', '—')), str(f.get('source', '—')), str(f.get('confidence', '—'))] for f in facteurs])]
    if zones:
        lines += ['', table(['Zone', 'gCO2e/kWh', 'Source'], [[str(z.get('zone', '')), str(z.get('gco2e_per_kwh', '—')), str(z.get('source', '—'))] for z in zones])]
    return lines

def _reserve_adoption(report: FleetReport, usage: Optional[FleetUsage]) -> str:
    """Réserve sur la section 4 — d'où elle vient, et ce qu'elle ne couvre pas."""
    mesure = harness_adoption(report)
    if mesure is not None:
        return f"**L'usage du harnais est recoupé par le collecteur** : {fmt_pct(mesure['share'])} des appels d'outils qu'il nomme ({fmt_int(mesure['harness'])} sur {fmt_int(mesure['total'])}) appartiennent au serveur `harness` ou au serveur historique `data_analysis`."
    if usage is None:
        return "**La section 4 n'a pas pu être produite.** Le collecteur n'exporte aucun appel du harnais reconnu — il ne les regroupe pas sous un libellé générique, il ne les rapporte pas du tout — et les transcripts n'ont pas pu être lus."
    return f"**L'usage du harnais (section 4) ne vient pas de la même source que le reste du rapport.** Le collecteur n'exporte aucun appel du serveur `harness` ou `data_analysis` : il ne les regroupe pas sous un libellé générique, il ne les rapporte pas du tout. La section est donc établie en relisant les transcripts d'exécution — {fmt_int(usage.files_read)} fichiers, dont on n'extrait que les **noms d'outils appelés** : ni requêtes, ni contenus de messages, ni résultats. Deux limites en découlent : un transcript effacé sort de la mesure, et la période couverte est celle des transcripts présents, qui ne recoupe pas exactement celle déclarée par le collecteur. Les volumes d'appels de cette section ne se rapprochent donc pas des montants des autres. Elle se relit au présent, jamais d'une édition à l'autre : un mois passé peut y changer de valeur entre deux rapports sans qu'aucun des deux se trompe, les transcripts qui le portaient ayant été effacés entre-temps."

def _reserve_periode(data: FleetData) -> str:
    """Réserve sur la fenêtre : ce qui est mesuré, ce qui n'est qu'un paramètre.

    Le collecteur reçoit une période par défaut très large — `2026-01-01 to
    2026-12-31` sur les collectes de septembre — qui n'est pas une mesure mais
    l'intervalle passé à `codeburn export`. Le rapport a longtemps affiché
    celle-là, d'où un « cumul depuis janvier » qui décrivait huit mois de
    silence autant que trois mois d'usage.
    """
    debut, fin = data.measured_window
    phrase = f'**La période affichée est celle réellement mesurée** (`{data.period}`' + (f", {fmt_int(data.window_days)} {_pluriel(data.window_days, 'jour')}" if data.window_days else '') + '), déduite des journées présentes dans la collecte. Deux exécutions sur la même collecte donnent le même rapport.'
    nominale = data.nominal_period
    if (debut, fin) != data.nominal_bounds and nominale and debut and fin:
        phrase += f" La période `{nominale}` que porte la collecte n'est pas une mesure : c'est l'intervalle demandé à l'export, borné par défaut à l'année civile."
    phrase += ' La mesure ne remonte pas plus haut que les transcripts vivants au jour de la collecte.'
    return phrase

def _reserve_poste_hote(report: FleetReport) -> str:
    """Describe an imported unattributed bucket without inventing collection history."""
    stats = host_bucket_stats(report)
    if not stats:
        return "**Aucun compartiment de poste hôte n'est présent.** La collecte ne permet pas de conclure à l'absence d'activité hors des comptes recensés."
    return (f"**Le compartiment `{stats['user']}` est non attribué à une personne.** "
        f"Il porte {fmt_usd(stats['cost'])} sur {fmt_int(stats['days'])} "
        f"{_pluriel(stats['days'], 'journée')} d'activité, du `{stats['from']}` au `{stats['to']}`. "
        "Ces valeurs entrent dans les totaux de la collecte. Une attribution ou une refacturation "
        "nécessite une provenance supplémentaire ; la présence de ce compartiment ne démontre "
        "pas la méthode utilisée par le collecteur.")

def _reserve_appels(report: FleetReport) -> str:
    """Réserve sur les appels par modèle : mesurés, ou reconstitués.

    La distinction n'est pas cosmétique — la section 7 lit un coût unitaire par
    appel. Dire lequel des deux régimes s'applique est la condition pour que ce
    coût unitaire soit interprétable.
    """
    if report.api_calls_imputed:
        return "**Les appels par modèle sont reconstitués, pas mesurés.** La collecte ne porte pas de nombre d'appels à la maille du modèle ; il est réparti au prorata des tokens, de sorte que la somme par compte retombe exactement sur ce que le collecteur a mesuré. Les totaux des sections 1 et 5 sont mesurés ; leur ventilation en section 7 ne l'est pas."
    ecart = report.model_calls_gap
    phrase = '**Les appels par modèle sont mesurés**, repris tels quels du détail par modèle de la collecte.'
    if ecart is not None and abs(ecart['pct']) >= MODEL_CALLS_GAP_PCT:
        phrase += f" Leur somme, {fmt_int(ecart['models'])}, reste en deçà des {fmt_int(ecart['summary'])} appels du résumé par compte — {fmt_pct(abs(ecart['pct']))} d'écart. Le manque vient de la source : le détail par modèle de codeburn n'attribue pas les appels qu'il ne rattache à aucun modèle. Les totaux de flotte retiennent le résumé, plus complet ; la section 7 ne peut ventiler que ce qui est attribué."
    return phrase

def annexe_reserves(report: FleetReport, usage: Optional[FleetUsage]=None) -> list[str]:
    """Les réserves de la section 10, en markdown inline, dans l'ordre d'affichage.

    Sorties de la fonction de rendu pour que le dashboard les reprenne mot pour
    mot : une réserve qui ne figurerait que dans le PDF serait une réserve que
    la moitié des lecteurs ne verrait pas.
    """
    data = report.data
    reserves = ["**Mesuré contre réparti.** Les tokens, les appels et les sessions sont mesurés par compte. La ventilation par activité (section 3) et par session (section 6) répartit le total revalorisé de chaque compte, faute d'un modèle indiqué ligne à ligne : au prorata du coût relevé pour les activités, du nombre d'appels pour les sessions. La trajectoire (section 2) applique à chaque compte son coût moyen au token. Ces répartitions situent un poste ; elles ne refacturent pas.", "**Les parts sont arrondies au dixième de point, les montants au centime.** Une colonne de pourcentages peut donc totaliser 99,9 % ou 100,1 %, et une colonne de montants s'écarter d'un centime de son total : les agrégats et les phrases sont calculés sur les valeurs exactes, jamais sur les valeurs affichées.", '**Les écritures de cache ne sont pas ventilées.** Le collecteur donne un total sans distinguer les rétentions 5 min (×1,25) des rétentions 1 h (×2). Toutes sont valorisées au tarif le moins cher : le coût affiché est un plancher, jamais une majoration.', "**La plateforme d'exécution n'est pas connue ligne à ligne.** Le collecteur ne dit pas si un appel a transité par Vertex ou Bedrock ; la grille premier parti est appliquée partout.", _reserve_adoption(report, usage), _reserve_periode(data), _reserve_poste_hote(report), _reserve_appels(report)]
    if report.collapsed_models:
        reserves.insert(0, f"**Certains modèles ne sont pas rapportés par compte.** Le collecteur inscrit le même agrégat sur la ligne de chaque utilisateur pour {', '.join((f'`{m}`' for m in report.collapsed_models))}. Ces lignes sont comptées une fois et laissées hors imputation ; les sommer multiplierait leur dépense par le nombre de comptes.")
    if REALIGNED_FILES:
        reserves.insert(0, f"**Les en-têtes du collecteur étaient périmés.** {', '.join((f'`{f}`' for f in REALIGNED_FILES))} annoncent moins de colonnes que leurs lignes n'en portent : codeburn a inséré une colonne `Saved (USD)` que `collect-codeburn.sh` ne déclare pas. Les colonnes ont été remises en face de leur nom à la lecture — sans quoi les tokens d'entrée étaient valorisés au tarif de sortie. Le contrôle de concordance ci-dessus atteste du réalignement. Ce rattrapage est un filet, pas une correction : il ne vaut que pour les schémas déjà connus. Le correctif de fond revient au collecteur, qui doit lire ses en-têtes dans l'export plutôt que les écrire en dur." + (" Un effet subsiste sur cette collecte-ci : le décalage a fait sortir le nombre d'appels du détail par modèle." if report.api_calls_imputed else ''))
    if UNRESOLVED_FILES:
        reserves.insert(0, f"**Un en-tête du collecteur est faux sans être rectifiable.** {', '.join((f'`{f}`' for f in UNRESOLVED_FILES))} : les lignes ne correspondent ni à l'en-tête déclaré, ni au schéma connu de `collect-codeburn.sh`. Le fichier a été lu tel quel plutôt que redressé au jugé — les chiffres qui en dépendent sont donc **suspects**, et le contrôle de concordance ci-dessus est le seul juge de leur validité. Mettre à jour `COLLECTOR_ROW_SCHEMAS` avec le schéma réel de l'export avant d'exploiter ce rapport.")
    if data.stale:
        reserves.insert(0, f'**La collecte a plus de {STALE_AFTER_DAYS} jours** : les chiffres décrivent un état passé.')
    return reserves

def _section_annexe(report: FleetReport, registry: CostRegistry, usage: Optional[FleetUsage]=None) -> list[str]:
    """Méthode, contrôle de fiabilité et réserves — tout en un seul endroit."""
    data = report.data
    try:
        stats = registry.stats()
        nb_tarifs = fmt_int(stats.get('pricing_rows', 0))
        source_grille = stats.get('pricing_source') or 'source non déclarée'
    except Exception:
        nb_tarifs = '—'
        source_grille = 'référentiel illisible'
    lines = ['## 10. Annexe — méthode et fiabilité', '', '### Comment les montants sont obtenus', '', "La dépense n'est pas reprise du chiffrage du collecteur : elle est **recalculée à partir des tokens**, modèle par modèle, avec la grille tarifaire du référentiel. Le collecteur chiffre en effet à 0 $ les modèles qu'il ne connaît pas, tout en reportant fidèlement leurs tokens — un zéro qui se lit comme une mesure.", '', table(['Étape', 'Source'], [['Collecte', '`collect-codeburn.sh`, tous les comptes de la plateforme'], ['Fichiers lus', f'`{data.csv_dir}`'], ['Grille tarifaire', f'{nb_tarifs} tarifs — {source_grille}'], ['Revalorisation et rendu', '`scripts/fleet_cost_report.py`']]), '', '### Contrôle de fiabilité de la grille', '']
    ecart = report.reconciliation_gap_pct
    if ecart is None:
        lines += ["Aucun modèle n'est valorisé des deux côtés sur cette collecte : le contrôle croisé n'a pas pu être effectué."]
    elif ecart < RECONCILIATION_TOLERANCE_PCT:
        lines += [f'Sur les modèles que les deux chaînes savent valoriser, la grille interne donne {fmt_usd(report.common_internal)} et le chiffrage externe {fmt_usd(report.common_codeburn)} — un écart de {fmt_usd(abs(report.common_internal - report.common_codeburn))}. Deux calculs indépendants qui convergent à ce niveau valident les tarifs employés, et donc la revalorisation appliquée aux modèles que le chiffrage externe ignore.', '', f"Sur l'ensemble des lignes que la grille interne sait valoriser, le chiffrage externe voit {fmt_usd(report.total_internal - report.total_delta_codeburn)} quand la grille en porte {fmt_usd(report.total_internal)} : **{fmt_usd(report.total_delta_codeburn)} que le chiffrage externe ne voyait pas**. C'est le complément arithmétique, écarts négatifs compris — les trois montants s'additionnent au centime."]
        if abs(report.total_recovered - report.total_delta_codeburn) >= 0.005:
            lines[-1] += f" Compté autrement — sur les seules lignes où la grille est au-dessus, écarts négatifs exclus — le montant récupéré est de {fmt_usd(report.total_recovered)}. C'est ce que la revalorisation rend visible ; le premier chiffre est le solde des deux mesures."
    else:
        lines += [f'**Écart de {fmt_pct(ecart)} entre les deux chaînes de calcul** sur leur périmètre commun ({fmt_usd(report.common_internal)} contre {fmt_usd(report.common_codeburn)}). Au-delà de {fmt_pct(RECONCILIATION_TOLERANCE_PCT)}, un tarif du référentiel est probablement faux : les montants de ce rapport sont à considérer comme non validés.']
    reserves = annexe_reserves(report, usage)
    lines += ['', '### Réserves', '', *[f'- {r}' for r in reserves], '', '### Confidentialité', '', "Ce document est **nominatif** : il associe un identifiant de compte à un montant. Il est produit dans `output/`, répertoire exclu de git, et n'a pas vocation à être versé au dépôt ni diffusé hors du pilotage de la démarche."]
    return lines

@dataclass
class ReportView:
    """Tout ce que le rapport a calculé, avant qu'un rendu s'en empare.

    Le markdown et le dashboard HTML consomment cet objet et rien d'autre :
    c'est ce qui les rend concordants par construction plutôt que par
    relecture. Un chiffre qui diffère entre les deux rendus ne peut venir que
    d'une erreur de mise en forme, jamais d'un calcul refait de son côté.
    """
    report: FleetReport
    registry: CostRegistry
    usage: Optional[FleetUsage] = None
    trend: list[dict[str, Any]] = field(default_factory=list)
    rate: Optional[dict[str, Any]] = None
    split: list[dict[str, Any]] = field(default_factory=list)
    eco: Optional[dict[str, Any]] = None
    cache: Optional[dict[str, Any]] = None
    unit: list[dict[str, Any]] = field(default_factory=list)

def build_view(report: FleetReport, registry: CostRegistry, usage: Optional[FleetUsage]=None) -> ReportView:
    """Calcule une fois les six agrégats dont vivent les dix sections."""
    return ReportView(report=report, registry=registry, usage=usage, trend=monthly_trend(report), rate=run_rate(report), split=activity_split(report), eco=session_economics(report), cache=cache_economics(report, registry), unit=model_unit_costs(report))

def build_sections(view: ReportView) -> list[list[str]]:
    """Les dix sections, chacune sous forme de lignes markdown.

    Point d'entrée commun aux deux rendus : le markdown les concatène, le
    dashboard les convertit en HTML. Deux rendus qui partent de la même liste
    ne peuvent pas annoncer deux chiffres différents.
    """
    report, usage = (view.report, view.usage)
    trend, rate, split = (view.trend, view.rate, view.split)
    eco, cache, unit = (view.eco, view.cache, view.unit)
    return [_section_essentiel(report, trend, rate, cache, usage), _section_trajectoire(report, trend, rate), _section_activite(report, split), _section_harnais(usage), _section_par_compte(report), _section_sessions(report, eco), _section_modeles(report, unit, cache), _section_leviers(report, eco, cache, unit, rate), _section_rse(view.registry), _section_annexe(report, view.registry, usage)]

def build_markdown(report: FleetReport, registry: CostRegistry, usage: Optional[FleetUsage]=None, view: Optional[ReportView]=None) -> str:
    """Assemble le rapport. Structure fixe : mêmes sections à chaque exécution."""
    view = view if view is not None else build_view(report, registry, usage)
    body: list[str] = []
    for section in build_sections(view):
        body.extend(section)
        body.append('')
    return '\n'.join(body).rstrip() + '\n'

def generate(csv_dir: str | Path=DEFAULT_CSV_DIR, output_md: str | Path=DEFAULT_OUTPUT_MD, output_pdf: str | Path='', registry: Optional[CostRegistry]=None, transcripts_root: str | Path=DEFAULT_TRANSCRIPTS_ROOT, output_html: str | Path='') -> tuple[str, str]:
    """Produit le markdown et, si demandé, le PDF. Retourne les deux chemins.

    Le dashboard HTML, quand il est demandé, est écrit au passage : il naît de
    la même ``ReportView`` que le markdown, donc des mêmes chiffres.
    """
    reg = registry if registry is not None else CostRegistry(str(_WORKSPACE_ROOT / '.harness' / 'legacy' / 'costs.sqlite3'))
    data = load_fleet(csv_dir)
    report = reprice(data, reg)
    view = build_view(report, reg, load_harness_usage(transcripts_root))
    markdown = build_markdown(report, reg, view.usage, view=view)
    md_path = Path(output_md)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(markdown, encoding='utf-8')
    if output_html:
        from harness.telemetry.fleet_dashboard import render_html
        html_path = Path(output_html)
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_html(view), encoding='utf-8')
    pdf_path = ''
    if output_pdf:
        from harness.reporting.pdf_cli import generate_pdf
        stamp = data.collected_at.strftime('%d/%m/%Y') if data.collected_at else 'collecte inconnue'
        pdf_path = generate_pdf(md_content=markdown, output_path=str(output_pdf), title="Consommation de la flotte d'agents", subtitle=f'Pilotage de la démarche — collecte du {stamp}', color='violet')
    return (str(md_path.resolve()), pdf_path)

def default_pdf_path(now: Optional[datetime]=None) -> str:
    """Chemin daté du PDF, quand ``--output-pdf`` est donné sans valeur."""
    stamp = (now or datetime.now()).strftime('%Y%m%d')
    return str(_WORKSPACE_ROOT / 'output' / f'strategy-cost-report_{stamp}.pdf')

def default_html_path(now: Optional[datetime]=None) -> str:
    """Chemin daté du dashboard, quand ``--output-html`` est donné sans valeur."""
    stamp = (now or datetime.now()).strftime('%Y%m%d')
    return str(_WORKSPACE_ROOT / 'output' / f'strategy-cost-report_{stamp}.html')

def main() -> int:
    parser = argparse.ArgumentParser(description="Rapport de consommation de la flotte, à l'attention du pilotage.")
    parser.add_argument('--csv-dir', default=DEFAULT_CSV_DIR, help='Répertoire produit par collect-codeburn.sh')
    parser.add_argument('--transcripts-root', default=DEFAULT_TRANSCRIPTS_ROOT, help='Racine explicite des transcripts à intégrer au rapport')
    parser.add_argument('--output-md', default=DEFAULT_OUTPUT_MD, help='Markdown intermédiaire')
    parser.add_argument('--output-pdf', nargs='?', const=AUTO_PDF, default='', help='PDF de sortie. Sans valeur, chemin daté du jour dans output/. Option absente : pas de PDF.')
    parser.add_argument('--pdf', dest='output_pdf', action='store_const', const=AUTO_PDF, help='Raccourci pour --output-pdf sans valeur.')
    parser.add_argument('--output-html', nargs='?', const=AUTO_HTML, default='', help='Dashboard HTML de sortie. Sans valeur, chemin daté du jour dans output/. Option absente : pas de dashboard.')
    parser.add_argument('--html', dest='output_html', action='store_const', const=AUTO_HTML, help='Raccourci pour --output-html sans valeur.')
    args = parser.parse_args()
    output_pdf = args.output_pdf
    if output_pdf == AUTO_PDF:
        output_pdf = default_pdf_path()
    output_html = args.output_html
    if output_html == AUTO_HTML:
        output_html = default_html_path()
    md, pdf = generate(csv_dir=args.csv_dir, output_md=args.output_md, output_pdf=output_pdf, output_html=output_html, transcripts_root=args.transcripts_root)
    print(f'[OK] Markdown : {md}')
    if output_html:
        print(f'[OK] HTML     : {Path(output_html).resolve()}')
    if pdf:
        print(f'[OK] PDF      : {pdf}')
    return 0
if __name__ == '__main__':
    sys.exit(main())
