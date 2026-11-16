"""Content-free capability usage from authorized transcript inputs."""
from __future__ import annotations
import json
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional
HARNESS_PREFIX = 'mcp__data_analysis__'
HARNESS_PREFIXES = ('mcp__harness__', HARNESS_PREFIX)
MCP_PREFIX = 'mcp__'
LEGACY_SQL_PREFIX = 'mcp__postgres_hlk_'
TOOL_USE_MARKER = '"tool_use"'
_TOOL_MARKERS = (TOOL_USE_MARKER, '"function_call"', '"custom_tool_call"', '"McpToolCall"')

def is_harness_tool(tool: str) -> bool:
    return isinstance(tool, str) and tool.startswith(HARNESS_PREFIXES)

def _gateway_name(name: str, arguments: Any) -> str:
    """Keep only a known capability name; never retain invocation arguments."""
    if not is_harness_tool(name) or _short(name) != 'harness_execute':
        return name
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (ValueError, TypeError):
            return name
    if not isinstance(arguments, dict):
        return name
    capability = arguments.get('name')
    if not isinstance(capability, str):
        return name
    short = capability.removeprefix('legacy.').replace('.', '_')
    if short in _FAMILY_OF:
        return 'mcp__harness__' + short
    return name
TOOL_FAMILIES: dict[str, tuple[str, ...]] = {'Recherche et cadrage': ('search_columns', 'search_columns_batch', 'find_columns', 'find_join_columns', 'column_index_stats'), 'Profilage': ('profile_table', 'profile_column', 'describe_schema', 'smart_sample', 'value_distribution'), 'Requêtage SQL': ('execute_sql', 'execute_sql_batch'), 'Qualité': ('audit_table', 'check_nulls', 'check_duplicates', 'check_freshness', 'check_scd2_consistency', 'check_orphans', 'check_cardinality', 'quality_score', 'quality_overview', 'quality_set_threshold', 'quality_set_spof'), 'Catalogue de jointures': ('km_lookup', 'km_find_path', 'km_list', 'km_stats', 'km_add', 'km_delete', 'km_healthcheck', 'km_health_report', 'validate_join'), 'Annotations métier': ('doc_search', 'doc_search_batch', 'doc_lookup', 'doc_add', 'doc_confirm', 'doc_delete'), 'Lignage ETL': ('etl_lineage', 'etl_impact', 'etl_search', 'etl_search_sql', 'etl_get_sql', 'etl_trace_column', 'etl_trace_data', 'etl_inspect_flow', 'etl_inspect_processor', 'etl_flow_status', 'etl_snapshot_info', 'etl_refresh_snapshot'), 'Coût et consommation': ('usage_report', 'usage_session_cost', 'usage_top_sessions', 'usage_compare_codeburn', 'usage_refresh_cache', 'cost_lookup', 'cost_rse_report', 'cost_set_price', 'cost_set_rse_factor', 'cost_set_carbon_intensity'), 'Infrastructure': ('infra_check', 'preprod_status', 'preprod_activate', 'preprod_deactivate'), 'Fichiers': ('file_inspect', 'file_read', 'file_search', 'file_write', 'file_join', 'export_query_to_file'), 'Capacités transversales': ('harness_capabilities', 'harness_runs', 'harness_inspect', 'harness_cancel', 'catalog_search', 'catalog_refresh', 'data_query', 'data_investigate', 'data_lineage', 'data_annotate', 'data_record_join', 'data_search', 'evidence_assess', 'repository_read', 'repository_search', 'repository_patch', 'demonstrability_score', 'perf_report')}
_FAMILY_OF: dict[str, str] = {tool: family for family, tools in TOOL_FAMILIES.items() for tool in tools}
WORKFLOW_SCOPING = frozenset({'search_columns', 'search_columns_batch', 'find_columns', 'find_join_columns'})
WORKFLOW_PROFILING = frozenset({'profile_table', 'describe_schema'})
WORKFLOW_SQL = frozenset({'execute_sql', 'execute_sql_batch', 'data_query'})
CAPITALISATION_TOOLS = frozenset({'km_add', 'doc_add', 'doc_confirm', 'quality_set_threshold', 'quality_set_spof'})
BATCH_TOOLS = frozenset({'execute_sql_batch', 'search_columns_batch', 'doc_search_batch', 'audit_table', 'validate_join'})

@dataclass(frozen=True)
class ToolEvent:
    """Un appel d'outil, réduit à ce qui se compte.

    Aucun champ ne peut porter de contenu : ni argument, ni résultat, ni texte.
    ``key`` dérive de l'identifiant du message émetteur — c'est ce qui permet de
    ne compter qu'une fois un appel présent dans deux transcripts.
    """
    tool: str
    timestamp: Optional[datetime]
    session: str
    key: str

@dataclass
class AccountUsage:
    """Exploitation du harnais par un compte."""
    user: str
    harness_calls: int = 0
    legacy_sql_calls: int = 0
    other_mcp_calls: int = 0
    native_calls: int = 0
    tools: Counter = field(default_factory=Counter)
    families: Counter = field(default_factory=Counter)
    monthly: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    capitalisation_calls: int = 0
    batch_calls: int = 0
    sessions: set[str] = field(default_factory=set)
    sql_sessions: int = 0
    compliant_sessions: int = 0
    scoped_sessions: int = 0
    profiled_sessions: int = 0
    first_seen: Optional[datetime] = None
    last_seen: Optional[datetime] = None

    @property
    def total_calls(self) -> int:
        return self.harness_calls + self.legacy_sql_calls + self.other_mcp_calls + self.native_calls

    @property
    def adoption(self) -> float:
        """Part des appels d'outils qui passent par le harnais."""
        total = self.total_calls
        return self.harness_calls / total if total else 0.0

    @property
    def switchover(self) -> Optional[float]:
        """Part de l'accès au datalake qui passe par le harnais.

        ``None`` quand le compte n'a accédé au datalake par aucun des deux
        chemins : un taux de bascule n'a alors rien à décrire.
        """
        base = self.harness_calls + self.legacy_sql_calls
        return self.harness_calls / base if base else None

    @property
    def depth(self) -> int:
        """Nombre d'outils distincts du harnais réellement appelés."""
        return len(self.tools)

    @property
    def compliance(self) -> Optional[float]:
        """Part des sessions SQL conformes au workflow, si le compte en a."""
        if not self.sql_sessions:
            return None
        return self.compliant_sessions / self.sql_sessions

    @property
    def batch_share(self) -> float:
        return self.batch_calls / self.harness_calls if self.harness_calls else 0.0

@dataclass
class FleetUsage:
    """Exploitation du harnais sur l'ensemble des comptes lus."""
    accounts: dict[str, AccountUsage] = field(default_factory=dict)
    files_read: int = 0
    files_skipped: int = 0
    bytes_read: int = 0

    @property
    def harness_calls(self) -> int:
        return sum((a.harness_calls for a in self.accounts.values()))

    @property
    def legacy_sql_calls(self) -> int:
        return sum((a.legacy_sql_calls for a in self.accounts.values()))

    @property
    def other_mcp_calls(self) -> int:
        return sum((a.other_mcp_calls for a in self.accounts.values()))

    @property
    def native_calls(self) -> int:
        return sum((a.native_calls for a in self.accounts.values()))

    @property
    def total_calls(self) -> int:
        return self.harness_calls + self.legacy_sql_calls + self.other_mcp_calls + self.native_calls

    @property
    def adoption(self) -> float:
        total = self.total_calls
        return self.harness_calls / total if total else 0.0

    @property
    def switchover(self) -> Optional[float]:
        base = self.harness_calls + self.legacy_sql_calls
        return self.harness_calls / base if base else None

    def monthly(self) -> dict[str, Counter]:
        """Appels par mois, tous comptes confondus, dans l'ordre du calendrier."""
        out: dict[str, Counter] = {}
        for account in self.accounts.values():
            for month, counts in account.monthly.items():
                out.setdefault(month, Counter()).update(counts)
        return {month: out[month] for month in sorted(out)}

    @property
    def users_with_harness(self) -> int:
        return sum((1 for a in self.accounts.values() if a.harness_calls))

    def tools(self) -> Counter:
        out: Counter = Counter()
        for account in self.accounts.values():
            out.update(account.tools)
        return out

    def families(self) -> Counter:
        out: Counter = Counter()
        for account in self.accounts.values():
            out.update(account.families)
        return out

    def accounts_per_tool(self) -> Counter:
        out: Counter = Counter()
        for account in self.accounts.values():
            for tool in account.tools:
                out[tool] += 1
        return out

    @property
    def capitalisation_calls(self) -> int:
        return sum((a.capitalisation_calls for a in self.accounts.values()))

    @property
    def batch_calls(self) -> int:
        return sum((a.batch_calls for a in self.accounts.values()))

    def compliance(self) -> Optional[float]:
        """Conformité au workflow, agrégée sur toutes les sessions SQL."""
        sql = sum((a.sql_sessions for a in self.accounts.values()))
        if not sql:
            return None
        return sum((a.compliant_sessions for a in self.accounts.values())) / sql

    @property
    def sql_sessions(self) -> int:
        return sum((a.sql_sessions for a in self.accounts.values()))

def _parse_timestamp(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None

def _tool_calls(message: dict[str, Any]) -> list[tuple[str, str]]:
    """Couples (identifiant d'appel, nom d'outil) portés par un message.

    Le gateway historique peut porter un nom de capacité connu dans ``input``.
    Seul ce nom est retenu ; aucun argument métier ni résultat ne l'est.
    """
    content = message.get('content')
    if not isinstance(content, list):
        return []
    calls: list[tuple[str, str]] = []
    for block in content:
        if not isinstance(block, dict) or block.get('type') != 'tool_use':
            continue
        name = block.get('name')
        if not isinstance(name, str) or not name:
            continue
        call_id = block.get('id')
        calls.append((call_id if isinstance(call_id, str) and call_id else '', _gateway_name(name, block.get('input'))))
    return calls

def session_of(path: Path) -> str:
    """Session à laquelle rattacher un transcript.

    Un sous-agent écrit dans ``<session>/subagents/agent-*.jsonl`` : ses appels
    appartiennent à la session qui l'a lancé, pas à une session distincte. Les
    rattacher au parent est ce qui permet de juger le workflow sur l'ensemble du
    travail réellement fait — un profilage délégué reste un profilage.
    """
    if path.parent.name == 'subagents':
        return path.parent.parent.name
    return path.stem

def _codex_call(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """Structured Codex calls only: never interpret code in exec input."""
    body = payload.get('payload')
    if not isinstance(body, dict):
        return []
    if payload.get('type') == 'event_msg' and body.get('type') == 'item_completed':
        item = body.get('item')
        if not isinstance(item, dict) or item.get('type') != 'McpToolCall':
            return []
        server, tool = (item.get('server'), item.get('tool'))
        if not isinstance(server, str) or not isinstance(tool, str) or (not server) or (not tool):
            return []
        name = f'mcp__{server}__{tool}'
        call_id = item.get('id')
        arguments = item.get('arguments')
    elif payload.get('type') == 'response_item' and body.get('type') in ('function_call', 'custom_tool_call'):
        name = body.get('name')
        if not isinstance(name, str) or not name:
            return []
        namespace = body.get('namespace')
        if isinstance(namespace, str) and namespace.startswith('mcp__') and (not name.startswith(MCP_PREFIX)):
            name = namespace.rstrip('_') + '__' + name
        elif namespace == 'harness' and (not name.startswith(MCP_PREFIX)):
            name = 'mcp__harness__' + name
        call_id = body.get('call_id') or body.get('id')
        arguments = body.get('arguments')
    else:
        return []
    return [(call_id if isinstance(call_id, str) and call_id else '', _gateway_name(name, arguments))]

def read_transcript(path: Path) -> list[ToolEvent]:
    """Read Claude tool_use and Codex structured calls, deduplicated by call ID.

    Codex item_completed is authoritative for MCP calls nested in exec; the
    surrounding JavaScript remains opaque. No result or argument is retained.
    """
    events: dict[str, ToolEvent] = {}
    session = session_of(path)
    try:
        handle = path.open(encoding='utf-8', errors='replace')
    except OSError:
        return []
    with handle:
        for index, line in enumerate(handle):
            if not any((marker in line for marker in _TOOL_MARKERS)):
                continue
            try:
                payload = json.loads(line)
            except (ValueError, TypeError):
                continue
            if not isinstance(payload, dict):
                continue
            message = payload.get('message')
            calls = _tool_calls(message) if isinstance(message, dict) else _codex_call(payload)
            stamp = _parse_timestamp(payload.get('timestamp'))
            for position, (call_id, name) in enumerate(calls):
                key = call_id or f'{path.name}:{index}:{position}'
                previous = events.get(key)
                if previous is not None:
                    if not is_harness_tool(name) or is_harness_tool(previous.tool):
                        continue
                    stamp = previous.timestamp or stamp
                events[key] = ToolEvent(tool=name, timestamp=stamp, session=session, key=key)
    return list(events.values())

def _short(tool: str) -> str:
    for prefix in HARNESS_PREFIXES:
        if tool.startswith(prefix):
            return tool[len(prefix):]
    return tool

def _absorb_session(account: AccountUsage, events: Iterable[ToolEvent]) -> None:
    """Impute une session à un compte, workflow compris.

    La conformité se juge sur l'ordre : un appel SQL est conforme si un cadrage
    et un profilage l'ont précédé *dans la même session*. Un `profile_table`
    lancé après coup ne rattrape pas une requête écrite à l'aveugle.
    """
    scoping_seen = False
    profiling_seen = False
    sql_seen = False
    scoped_before_sql = False
    profiled_before_sql = False
    for event in events:
        tool = event.tool
        if is_harness_tool(tool):
            kind = 'harnais'
            short = _short(tool)
            account.harness_calls += 1
            account.tools[short] += 1
            account.families[_FAMILY_OF.get(short, 'Autres')] += 1
            if short in CAPITALISATION_TOOLS:
                account.capitalisation_calls += 1
            if short in BATCH_TOOLS:
                account.batch_calls += 1
            if short in WORKFLOW_SCOPING:
                scoping_seen = True
            elif short in WORKFLOW_PROFILING:
                profiling_seen = True
            elif short in WORKFLOW_SQL:
                if not sql_seen:
                    sql_seen = True
                    scoped_before_sql = scoping_seen
                    profiled_before_sql = profiling_seen
        elif tool.startswith(LEGACY_SQL_PREFIX):
            kind = 'postgres_direct'
            account.legacy_sql_calls += 1
        elif tool.startswith(MCP_PREFIX):
            kind = 'autre_mcp'
            account.other_mcp_calls += 1
        else:
            kind = 'natif'
            account.native_calls += 1
        if event.timestamp is not None:
            account.monthly[event.timestamp.strftime('%Y-%m')][kind] += 1
            if account.first_seen is None or event.timestamp < account.first_seen:
                account.first_seen = event.timestamp
            if account.last_seen is None or event.timestamp > account.last_seen:
                account.last_seen = event.timestamp
    if sql_seen:
        account.sql_sessions += 1
        if scoped_before_sql:
            account.scoped_sessions += 1
        if profiled_before_sql:
            account.profiled_sessions += 1
        if scoped_before_sql and profiled_before_sql:
            account.compliant_sessions += 1

@dataclass
class _FileScan:
    """Lecture mémorisée d'un transcript, tant que le fichier ne bouge pas."""
    size: int
    mtime_ns: int
    events: list[ToolEvent]

class HarnessUsageScanner:
    """Parcourt les transcripts de la plateforme pour y compter les outils.

    Un cache mémoire indexé par (taille, date de modification) évite de relire
    un transcript inchangé, comme dans ``usage_tracker``. Le corpus de la flotte
    approche 700 Mo : sans ce cache, deux rapports successifs le reliraient
    intégralement.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self._scans: dict[str, _FileScan] = {}
        self._lock = threading.Lock()

    def accounts(self) -> list[str]:
        """Comptes de la plateforme qui ont un répertoire de transcripts."""
        if not self.root.is_dir():
            return []
        found: list[str] = []
        for entry in sorted(self.root.iterdir()):
            if not entry.is_dir():
                continue
            if any(((entry / client / folder).is_dir() for client, folder in (('.claude', 'projects'), ('.codex', 'sessions')))):
                found.append(entry.name)
        return found

    def transcripts(self, user: str, since: Optional[datetime]=None) -> list[Path]:
        """Transcripts d'un compte, les plus récemment écrits d'abord.

        Le parcours est récursif : un tiers des transcripts de la plateforme sont
        ceux de sous-agents, rangés un niveau plus bas. Les ignorer sous-estimait
        l'usage d'autant.

        ``since`` écarte les fichiers dont la dernière écriture précède la borne :
        un transcript s'écrivant au fil des échanges, sa date de modification
        majore l'horodatage de tous les appels qu'il contient.
        """
        bases = [self.root / user / client / folder for client, folder in (('.claude', 'projects'), ('.codex', 'sessions'))]
        cutoff = since.timestamp() if since else None
        found: list[tuple[float, Path]] = []
        candidates: list[Path] = []
        for base in bases:
            try:
                candidates.extend(base.rglob('*.jsonl'))
            except OSError:
                continue
        for path in candidates:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if cutoff is not None and mtime < cutoff:
                continue
            found.append((mtime, path))
        found.sort(key=lambda item: item[0], reverse=True)
        return [path for _, path in found]

    def _scan_file(self, path: Path) -> Optional[list[ToolEvent]]:
        """Événements d'un transcript, depuis le cache s'il n'a pas changé."""
        try:
            stat = path.stat()
        except OSError:
            return None
        key = str(path)
        with self._lock:
            cached = self._scans.get(key)
            if cached is not None and cached.size == stat.st_size and (cached.mtime_ns == stat.st_mtime_ns):
                return cached.events
        events = read_transcript(path)
        with self._lock:
            self._scans[key] = _FileScan(size=stat.st_size, mtime_ns=stat.st_mtime_ns, events=events)
        return events

    def scan(self, since: Optional[datetime]=None, users: Optional[Iterable[str]]=None) -> FleetUsage:
        """Exploitation du harnais, compte par compte.

        Un compte illisible est compté dans ``files_skipped`` et n'interrompt
        rien : une permission refusée sur un répertoire ne doit pas faire échouer
        le rapport de tous les autres.
        """
        fleet = FleetUsage()
        wanted = list(users) if users is not None else self.accounts()
        for user in wanted:
            account = AccountUsage(user=user)
            seen: set[str] = set()
            grouped: dict[str, list[ToolEvent]] = defaultdict(list)
            for path in self.transcripts(user, since=since):
                events = self._scan_file(path)
                if events is None:
                    fleet.files_skipped += 1
                    continue
                fleet.files_read += 1
                try:
                    fleet.bytes_read += path.stat().st_size
                except OSError:
                    pass
                for event in events:
                    if event.key in seen:
                        continue
                    seen.add(event.key)
                    grouped[event.session].append(event)
            for session, events in grouped.items():
                events.sort(key=_chronological)
                _absorb_session(account, events)
                account.sessions.add(session)
            if account.total_calls:
                fleet.accounts[user] = account
        return fleet

def _chronological(event: ToolEvent) -> tuple[int, float]:
    """Clé de tri : les appels sans horodatage restent en tête, dans leur ordre."""
    if event.timestamp is None:
        return (0, 0.0)
    return (1, event.timestamp.timestamp())
