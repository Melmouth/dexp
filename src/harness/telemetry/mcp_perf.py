"""Performance aggregation over stored operation events."""
from __future__ import annotations
import json
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Iterator
from harness.telemetry.mcp_logger import _logs_dir, _RETENTION_HOURS

@dataclass
class ToolStats:
    """Statistiques de latence agrégées pour un outil sur la fenêtre demandée."""
    tool: str
    count: int = 0
    errors: int = 0
    durations: list = field(default_factory=list)

    @property
    def p50(self) -> float:
        return statistics.median(self.durations) if self.durations else 0.0

    @property
    def p95(self) -> float:
        if not self.durations:
            return 0.0
        ordered = sorted(self.durations)
        idx = min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))
        return ordered[idx]

    @property
    def max(self) -> float:
        return max(self.durations) if self.durations else 0.0

def _iter_events(hours: int) -> Iterator[dict]:
    """Parcourt les événements JSONL dans la fenêtre demandée.

    ``hours <= 0`` désactive le filtre temporel (tout l'historique disponible,
    borné de toute façon par la rétention 24h du fichier). Best-effort ligne
    à ligne : une ligne tronquée par une écriture concurrente ne doit jamais
    faire échouer tout le rapport — elle est simplement ignorée.
    """
    if not _logs_dir().exists():
        return
    cutoff = datetime.now() - timedelta(hours=hours) if hours and hours > 0 else None
    for path in sorted(_logs_dir().glob('mcp_*.jsonl')):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if cutoff is not None:
                        try:
                            ts = datetime.fromisoformat(event.get('ts', ''))
                        except (ValueError, TypeError):
                            continue
                        if ts < cutoff:
                            continue
                    yield event
        except OSError:
            continue

def aggregate(hours: int=24, min_calls: int=1) -> dict:
    """Agrège les durées par outil sur la fenêtre demandée.

    Ne retient que les événements ``result``/``error`` (seuls porteurs de
    ``duration_ms``) ; les événements ``call``/``start``/``serving``/``ready``/
    ``sub_timing`` sont ignorés pour ce calcul — ``sub_timing`` est traité
    séparément par ``sub_timing_breakdown``.

    Args:
        hours: Fenêtre en heures (24 par défaut = toute la rétention utile).
        min_calls: Ignore les outils appelés moins de N fois (bruit statistique
            sur un seul appel).

    Returns:
        dict[str, ToolStats] — un outil non atteint par ``min_calls`` est absent.
    """
    stats: dict = {}
    for event in _iter_events(hours):
        if event.get('event') not in ('result', 'error'):
            continue
        tool = event.get('tool')
        duration = event.get('duration_ms')
        if tool is None or duration is None:
            continue
        s = stats.setdefault(tool, ToolStats(tool=tool))
        s.count += 1
        if event['event'] == 'error':
            s.errors += 1
        s.durations.append(duration)
    return {tool: s for tool, s in stats.items() if s.count >= min_calls}
_SUB_TIMING_ALIASES = {'search_columns_batch': 'search_columns'}

def sub_timing_breakdown(tool: str, hours: int=24) -> dict:
    """Moyenne des sous-mesures internes (événements ``sub_timing``) d'un outil.

    Retourne ``{phase: moyenne_ms}``, vide si l'outil n'émet pas de
    sous-mesures — seul ``search_columns``/``search_columns_batch`` le fait
    pour l'instant (voir ``ColumnIndex._log_search_timing`` dans
    ``column_index.py``), via ``_SUB_TIMING_ALIASES`` pour le second.
    """
    source_tool = _SUB_TIMING_ALIASES.get(tool, tool)
    sums: dict = {}
    counts: dict = {}
    for event in _iter_events(hours):
        if event.get('event') != 'sub_timing' or event.get('tool') != source_tool:
            continue
        for phase, ms in (event.get('timings') or {}).items():
            sums[phase] = sums.get(phase, 0) + ms
            counts[phase] = counts.get(phase, 0) + 1
    return {phase: round(sums[phase] / counts[phase], 1) for phase in sums}

def render_report(stats: dict, hours: int) -> str:
    """Formate le rapport en texte tabulé, outils les plus lents (p95) en tête."""
    if not stats:
        return f"Aucun appel d'outil enregistré sur les dernières {hours}h."
    ordered = sorted(stats.values(), key=lambda s: -s.p95)
    lines = [f'=== Latence des outils MCP — fenêtre {hours}h ===', '', 'tool\tappels\terreurs\tp50_ms\tp95_ms\tmax_ms']
    for s in ordered:
        lines.append(f'{s.tool}\t{s.count}\t{s.errors}\t{s.p50:.0f}\t{s.p95:.0f}\t{s.max:.0f}')
    for s in ordered:
        breakdown = sub_timing_breakdown(s.tool, hours)
        if breakdown:
            detail = ', '.join((f'{phase}={ms}ms' for phase, ms in breakdown.items()))
            lines.append('')
            lines.append(f'Détail {s.tool} (moyenne des sous-mesures) : {detail}')
    if hours > _RETENTION_HOURS:
        lines.append('')
        lines.append(f'⚠️ Rétention du log = {_RETENTION_HOURS}h (rotation automatique) — la fenêtre demandée ({hours}h) ne peut pas voir plus loin.')
    return '\n'.join(lines)
