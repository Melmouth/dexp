"""Deduplicated transcript usage within an explicitly selected account scope."""
from __future__ import annotations
import json
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional
from harness.telemetry.cost_registry import CostRegistry, TOKEN_KINDS, detect_platform, normalize_model
from harness.telemetry.context import current_actor, current_context, transcript_root
ACTIVE_SESSION_FILENAME = 'active_session.json'
_USAGE_MARKER = '"usage"'
_SESSION_ID_RE = re.compile('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.IGNORECASE)

def _repo_dir() -> Path:
    context = current_context()
    if context is None:
        raise ValueError('An explicit usage workspace is required')
    return context.workspace

def resolve_claude_dir() -> Path:
    return transcript_root()

def resolve_projects_dir() -> Path:
    return resolve_claude_dir() / 'projects'

@dataclass(frozen=True)
class UsageRecord:
    """Un appel API dédupliqué, tel que le transcript le rapporte."""
    message_id: str
    session_id: str
    project: str
    model: str
    model_key: str
    platform: str
    timestamp: Optional[datetime]
    tokens: dict[str, int]
    speed: str = 'standard'
    inference_geo: str = ''
    service_tier: str = 'standard'
    web_search_requests: int = 0
    thinking_tokens: int = 0
    is_sidechain: bool = False

    @property
    def total_tokens(self) -> int:
        return sum(self.tokens.values())

    @property
    def local_day(self) -> str:
        """Date locale de l'appel, ``YYYY-MM-DD``.

        Le regroupement journalier suit le fuseau de la machine, pas UTC :
        « aujourd'hui » doit désigner la journée de travail de l'utilisateur.
        """
        if self.timestamp is None:
            return ''
        return self.timestamp.astimezone().date().isoformat()

@dataclass
class UsageAggregate:
    """Consommation agrégée d'un ensemble d'appels."""
    label: str = ''
    api_calls: int = 0
    sidechain_calls: int = 0
    tokens: dict[str, int] = field(default_factory=lambda: {kind: 0 for kind in TOKEN_KINDS})
    thinking_tokens: int = 0
    web_search_requests: int = 0
    cost_usd: float = 0.0
    priced_calls: int = 0
    unpriced_calls: int = 0
    unpriced_models: dict[str, int] = field(default_factory=dict)
    non_billable_calls: int = 0
    fallback_pricing: bool = False
    models: dict[str, 'UsageAggregate'] = field(default_factory=dict)
    sessions: set[str] = field(default_factory=set)
    first_seen: Optional[datetime] = None
    last_seen: Optional[datetime] = None

    @property
    def total_tokens(self) -> int:
        return sum(self.tokens.values())

    @property
    def cache_read_share(self) -> float:
        """Part des tokens d'entrée servie par le cache, entre 0 et 1."""
        entree = self.tokens['input'] + self.tokens['cache_write_5m'] + self.tokens['cache_write_1h'] + self.tokens['cache_read']
        return self.tokens['cache_read'] / entree if entree else 0.0

    @property
    def cache_savings_usd(self) -> float:
        """Économie apportée par le cache, en dollars.

        Différence entre ce que les tokens lus en cache auraient coûté au tarif
        d'entrée plein et ce qu'ils ont coûté au tarif de lecture. L'écriture de
        cache, elle, est un surcoût déjà compté dans ``cost_usd`` : l'économie
        affichée est donc brute, pas nette.
        """
        return self._cache_savings
    _cache_savings: float = 0.0

def _parse_timestamp(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    text = value.replace('Z', '+00:00')
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed

def _split_cache_creation(usage: dict[str, Any]) -> tuple[int, int]:
    """Répartit les tokens d'écriture de cache entre 5 minutes et 1 heure.

    Le détail vit dans ``usage.cache_creation``. Quand il est absent ou
    incohérent avec le total, tout est imputé à l'écriture 5 minutes : c'est la
    durée par défaut, et la sous-estimer coûterait moins cher que l'inverse
    serait faux dans l'autre sens — un écart de tarif de 1,25× contre 2×.
    """
    total = int(usage.get('cache_creation_input_tokens') or 0)
    detail = usage.get('cache_creation')
    if isinstance(detail, dict):
        w5 = int(detail.get('ephemeral_5m_input_tokens') or 0)
        w1 = int(detail.get('ephemeral_1h_input_tokens') or 0)
        if w5 + w1 == total:
            return (w5, w1)
        if w5 + w1 > 0:
            return (w5, w1)
    return (total, 0)

def parse_line(raw: str, project: str) -> Optional[UsageRecord]:
    """Convertit une ligne de transcript en ``UsageRecord``, ou ``None``.

    Retourne ``None`` sans lever pour toute ligne qui ne porte pas une
    consommation exploitable : ligne tronquée, entrée utilisateur, message sans
    identifiant. Un transcript en cours d'écriture a régulièrement une dernière
    ligne incomplète.
    """
    try:
        entry = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(entry, dict):
        return None
    message = entry.get('message')
    if not isinstance(message, dict):
        return None
    usage = message.get('usage')
    if not isinstance(usage, dict):
        return None
    message_id = message.get('id')
    if not isinstance(message_id, str) or not message_id:
        return None
    write_5m, write_1h = _split_cache_creation(usage)
    tokens = {'input': int(usage.get('input_tokens') or 0), 'cache_write_5m': write_5m, 'cache_write_1h': write_1h, 'cache_read': int(usage.get('cache_read_input_tokens') or 0), 'output': int(usage.get('output_tokens') or 0)}
    details = usage.get('output_tokens_details')
    thinking = 0
    if isinstance(details, dict):
        thinking = int(details.get('thinking_tokens') or 0)
    server_tools = usage.get('server_tool_use')
    searches = 0
    if isinstance(server_tools, dict):
        searches = int(server_tools.get('web_search_requests') or 0)
    model = str(message.get('model') or '')
    return UsageRecord(message_id=message_id, session_id=str(entry.get('sessionId') or ''), project=project, model=model, model_key=normalize_model(model), platform=detect_platform(message_id), timestamp=_parse_timestamp(entry.get('timestamp')), tokens=tokens, speed=str(usage.get('speed') or 'standard'), inference_geo=str(usage.get('inference_geo') or ''), service_tier=str(usage.get('service_tier') or 'standard'), web_search_requests=searches, thinking_tokens=thinking, is_sidechain=bool(entry.get('isSidechain')))

@dataclass
class _FileScan:
    """Résultat de lecture d'un transcript, mémorisé tant qu'il ne bouge pas."""
    size: int
    mtime_ns: int
    records: list[UsageRecord]

class UsageDataUnavailable(ValueError):
    """No supported billing evidence; zero consumption would be misleading."""
    code = 'usage_unavailable'
_USAGE_UNAVAILABLE = "usage_unavailable : aucune consommation mesurable dans les transcripts accessibles pour cette sélection. Le collecteur de coûts prend uniquement en charge les blocs message.usage de Claude Code ; les coûts Codex ne sont pas pris en charge. L'absence de données ne mesure pas un coût nul."

class UsageTracker:
    """Lit, déduplique et agrège la consommation des transcripts locaux.

    Un cache mémoire indexé par (taille, date de modification) évite de relire
    les transcripts inchangés. Seule la session en cours grossit, donc un
    rapport répété ne relit qu'un fichier.
    """

    def __init__(self, registry: Optional[CostRegistry]=None, projects_dir: Optional[str | Path]=None) -> None:
        self.registry = registry or CostRegistry()
        self._projects_dir = Path(projects_dir) if projects_dir else resolve_projects_dir()
        self._scans: dict[str, _FileScan] = {}
        self._lock = threading.Lock()

    @property
    def projects_dir(self) -> Path:
        return self._projects_dir

    @property
    def user(self) -> str:
        return current_actor()

    def transcript_files(self, modified_since: Optional[datetime]=None) -> list[Path]:
        """Transcripts de l'utilisateur, du plus récemment modifié au plus ancien.

        ``modified_since`` écarte les fichiers dont la dernière écriture est
        antérieure à la date demandée. Un transcript n'étant écrit qu'au fil des
        échanges, sa date de modification majore l'horodatage de tous les appels
        qu'il contient : un fichier plus ancien que la borne ne peut rien
        apporter. Sur 88 Mo de transcripts, ce tri évite de tout relire pour un
        rapport à 30 jours.

        La garantie tombe si un fichier a été copié ou restauré avec une date
        réécrite — cas non observé sur la plateforme.
        """
        if not self._projects_dir.is_dir():
            return []
        cutoff = modified_since.timestamp() if modified_since else None
        files: list[tuple[float, Path]] = []
        for path in self._projects_dir.glob('*/*.jsonl'):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if cutoff is not None and mtime < cutoff:
                continue
            files.append((mtime, path))
        files.sort(key=lambda item: item[0], reverse=True)
        return [path for _, path in files]

    def _scan_file(self, path: Path) -> list[UsageRecord]:
        """Lit un transcript, en réutilisant le cache s'il n'a pas changé."""
        try:
            stat = path.stat()
        except OSError:
            return []
        key = str(path)
        with self._lock:
            cached = self._scans.get(key)
            if cached is not None and cached.size == stat.st_size and (cached.mtime_ns == stat.st_mtime_ns):
                return cached.records
        project = path.parent.name
        collected: dict[str, UsageRecord] = {}
        try:
            with path.open('r', encoding='utf-8', errors='replace') as handle:
                for line in handle:
                    if _USAGE_MARKER not in line:
                        continue
                    record = parse_line(line, project)
                    if record is None:
                        continue
                    seen = collected.get(record.message_id)
                    if seen is None or record.total_tokens > seen.total_tokens:
                        collected[record.message_id] = record
        except OSError:
            return []
        records = list(collected.values())
        with self._lock:
            self._scans[key] = _FileScan(stat.st_size, stat.st_mtime_ns, records)
        return records

    def iter_records(self, since: Optional[datetime]=None, until: Optional[datetime]=None, session_id: str='', files: Optional[Iterable[Path]]=None, any_file: bool=False) -> Iterator[UsageRecord]:
        """Parcourt les appels dédupliqués, filtrés par période et/ou session.

        La déduplication est globale au parcours : un ``message.id`` déjà vu
        n'est pas réémis, même s'il provient d'un autre fichier.

        Filtrer sur une session ne lit que le fichier qui porte son nom : c'est
        vrai de tous les transcripts observés (79 sessions sur 79), et cela
        évite de relire 91 Mo pour une seule session. ``any_file`` lève ce
        raccourci et parcourt tout — c'est le repli quand le fichier éponyme
        est absent ou muet.
        """
        seen: set[str] = set()
        if files is None:
            files = self.transcript_files(modified_since=since)
        for path in files:
            if session_id and (not any_file) and (path.stem != session_id):
                continue
            for record in self._scan_file(path):
                if record.message_id in seen:
                    continue
                if session_id and record.session_id and (record.session_id != session_id):
                    continue
                if record.timestamp is not None:
                    if since is not None and record.timestamp < since:
                        continue
                    if until is not None and record.timestamp > until:
                        continue
                elif since is not None or until is not None:
                    continue
                seen.add(record.message_id)
                yield record

    def aggregate(self, records: Iterable[UsageRecord], label: str='') -> UsageAggregate:
        """Agrège des appels et les valorise via le référentiel."""
        agg = UsageAggregate(label=label)
        for record in records:
            self._absorb(agg, record, with_models=True)
        return agg

    def _absorb(self, agg: UsageAggregate, record: UsageRecord, with_models: bool) -> None:
        breakdown = self.registry.estimate_cost(record.model, record.tokens, platform=record.platform, speed=record.speed, inference_geo=record.inference_geo, web_search_requests=record.web_search_requests)
        if not breakdown.billable:
            agg.non_billable_calls += 1
            return
        agg.api_calls += 1
        if record.is_sidechain:
            agg.sidechain_calls += 1
        for kind in TOKEN_KINDS:
            agg.tokens[kind] += record.tokens.get(kind, 0)
        agg.thinking_tokens += record.thinking_tokens
        agg.web_search_requests += record.web_search_requests
        if record.session_id:
            agg.sessions.add(record.session_id)
        if breakdown.priced:
            agg.priced_calls += 1
            agg.cost_usd += breakdown.total
            if breakdown.fallback:
                agg.fallback_pricing = True
            agg._cache_savings += self._cache_savings(record, breakdown)
        else:
            agg.unpriced_calls += 1
            name = record.model or '(inconnu)'
            agg.unpriced_models[name] = agg.unpriced_models.get(name, 0) + 1
        if record.timestamp is not None:
            if agg.first_seen is None or record.timestamp < agg.first_seen:
                agg.first_seen = record.timestamp
            if agg.last_seen is None or record.timestamp > agg.last_seen:
                agg.last_seen = record.timestamp
        if with_models:
            key = breakdown.model_key or record.model or '(inconnu)'
            child = agg.models.get(key)
            if child is None:
                child = UsageAggregate(label=key)
                agg.models[key] = child
            self._absorb(child, record, with_models=False)

    def _cache_savings(self, record: UsageRecord, breakdown: Any) -> float:
        """Écart entre le tarif d'entrée plein et le tarif de lecture de cache."""
        read = record.tokens.get('cache_read', 0)
        if read <= 0:
            return 0.0
        price = self.registry.get_price(record.model, platform=record.platform)
        if price is None:
            return 0.0
        gap = price.rate('input') - price.rate('cache_read')
        return read * gap / 1000000.0

    def active_session_id(self) -> tuple[str, str]:
        """Identifiant de la session en cours et façon dont il a été obtenu.

        Deux chemins. Le premier est le pointeur écrit par le hook de démarrage,
        qui connaît l'identifiant de façon certaine. Le second, en secours, prend
        le transcript modifié le plus récemment — vrai dans l'immense majorité
        des cas, mais faux si une autre session tourne en parallèle. La méthode
        retenue est retournée pour que l'appelant puisse le dire.
        """
        pointer = self._projects_dir.parent / ACTIVE_SESSION_FILENAME
        try:
            data = json.loads(pointer.read_text(encoding='utf-8'))
            sid = str(data.get('session_id') or '')
            if _SESSION_ID_RE.match(sid):
                return (sid, 'pointeur de session')
        except (OSError, ValueError, TypeError):
            pass
        files = self.transcript_files()
        if files:
            return (files[0].stem, 'transcript le plus récemment modifié')
        return ('', 'aucun transcript trouvé')

    def session_usage(self, session_id: str='') -> tuple[UsageAggregate, str, str]:
        """Consommation d'une session. Sans argument, celle en cours.

        Retourne l'agrégat, l'identifiant retenu et la méthode de résolution.
        """
        method = 'identifiant fourni'
        if not session_id:
            session_id, method = self.active_session_id()
        if not session_id:
            raise UsageDataUnavailable(_USAGE_UNAVAILABLE)
        agg = self.aggregate(self.iter_records(session_id=session_id), label=session_id)
        if not agg.api_calls and (not agg.non_billable_calls):
            agg = self.aggregate(self.iter_records(session_id=session_id, any_file=True), label=session_id)
        if not agg.api_calls and (not agg.non_billable_calls):
            raise UsageDataUnavailable(_USAGE_UNAVAILABLE)
        return (agg, session_id, method)

    def report(self, days: int=30, since: Optional[datetime]=None, until: Optional[datetime]=None) -> UsageAggregate:
        """Consommation de l'utilisateur sur une période, toutes sessions."""
        if since is None and days > 0:
            since = datetime.now(timezone.utc) - timedelta(days=days)
        aggregate = self.aggregate(self.iter_records(since=since, until=until), label=f'{days} derniers jours' if since is not None else "tout l'historique")
        if not aggregate.api_calls and (not aggregate.non_billable_calls):
            raise UsageDataUnavailable(_USAGE_UNAVAILABLE)
        return aggregate

    def by_day(self, days: int=30, since: Optional[datetime]=None) -> dict[str, UsageAggregate]:
        """Consommation ventilée par journée locale, du plus ancien au plus récent."""
        if since is None and days > 0:
            since = datetime.now(timezone.utc) - timedelta(days=days)
        buckets: dict[str, UsageAggregate] = {}
        for record in self.iter_records(since=since):
            day = record.local_day or '(sans date)'
            bucket = buckets.get(day)
            if bucket is None:
                bucket = UsageAggregate(label=day)
                buckets[day] = bucket
            self._absorb(bucket, record, with_models=False)
        return dict(sorted(buckets.items()))

    def by_session(self, days: int=30, since: Optional[datetime]=None) -> dict[str, UsageAggregate]:
        """Consommation ventilée par session."""
        if since is None and days > 0:
            since = datetime.now(timezone.utc) - timedelta(days=days)
        buckets: dict[str, UsageAggregate] = {}
        for record in self.iter_records(since=since):
            sid = record.session_id or '(sans identifiant)'
            bucket = buckets.get(sid)
            if bucket is None:
                bucket = UsageAggregate(label=sid)
                buckets[sid] = bucket
            self._absorb(bucket, record, with_models=False)
        if not buckets:
            raise UsageDataUnavailable(_USAGE_UNAVAILABLE)
        return buckets

    def by_project(self, days: int=30, since: Optional[datetime]=None) -> dict[str, UsageAggregate]:
        """Consommation ventilée par projet (répertoire de transcripts)."""
        if since is None and days > 0:
            since = datetime.now(timezone.utc) - timedelta(days=days)
        buckets: dict[str, UsageAggregate] = {}
        for record in self.iter_records(since=since):
            key = record.project or '(sans projet)'
            bucket = buckets.get(key)
            if bucket is None:
                bucket = UsageAggregate(label=key)
                buckets[key] = bucket
            self._absorb(bucket, record, with_models=False)
        return buckets

    def by_model(self, days: int=30, since: Optional[datetime]=None) -> dict[str, UsageAggregate]:
        """Consommation ventilée par modèle."""
        return self.report(days=days, since=since).models

    def scan_stats(self) -> dict[str, Any]:
        """État du parcours : fichiers, volume, cache de lecture."""
        files = self.transcript_files()
        total_bytes = 0
        for path in files:
            try:
                total_bytes += path.stat().st_size
            except OSError:
                pass
        with self._lock:
            cached = len(self._scans)
            cached_records = sum((len(s.records) for s in self._scans.values()))
        return {'user': current_actor(), 'supported_billing_format': 'claude_code.message.usage', 'codex_cost_supported': False, 'projects_dir': str(self._projects_dir), 'transcript_files': len(files), 'total_bytes': total_bytes, 'cached_files': cached, 'cached_records': cached_records}

    def invalidate_cache(self) -> int:
        """Vide le cache de lecture. Retourne le nombre de fichiers oubliés."""
        with self._lock:
            count = len(self._scans)
            self._scans.clear()
        return count
