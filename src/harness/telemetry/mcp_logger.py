"""Structured operation timings and execution-ledger instrumentation."""
from __future__ import annotations
import json
import os
import threading
import time
import functools
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from harness.results.capture import failure

def format_block_error(label, error):
    failure('operation_failed', 'The operation could not complete.')
    return f'{label}: operation unavailable.'

import harness.telemetry.evidence_ledger as _evidence
from harness.telemetry.context import state_path

def _logs_dir():
    return state_path('logs')
_RETENTION_HOURS = 24
_MAX_RESULT_LOG = 500
_MAX_ARG_LOG = 1000

def _log_path() -> Path:
    """Chemin du fichier log du jour."""
    return _logs_dir() / f"mcp_{datetime.now().strftime('%Y-%m-%d')}.jsonl"

def _cleanup_old_logs(logs_dir: Path | None=None) -> None:
    """Supprime les fichiers log de plus de _RETENTION_HOURS."""
    directory = _logs_dir() if logs_dir is None else Path(logs_dir)
    if not directory.exists():
        return
    cutoff = datetime.now() - timedelta(hours=_RETENTION_HOURS)
    for f in directory.glob('mcp_*.jsonl'):
        try:
            date_str = f.stem.replace('mcp_', '')
            file_date = datetime.strptime(date_str, '%Y-%m-%d')
            if file_date < cutoff:
                f.unlink()
        except (ValueError, OSError):
            pass

def _ensure_dir() -> None:
    """Crée le dossier logs/ si nécessaire."""
    _logs_dir().mkdir(parents=True, exist_ok=True)

def _truncate(s: str, limit: int) -> str:
    """Tronque une chaîne avec indicateur."""
    if not isinstance(s, str):
        s = str(s)
    if len(s) <= limit:
        return s
    return s[:limit] + f'…[+{len(s) - limit}]'

def _sanitize_args(args: dict) -> dict:
    """Tronque les arguments volumineux pour le log."""
    sanitized = {}
    for k, v in args.items():
        if isinstance(v, str):
            sanitized[k] = _truncate(v, _MAX_ARG_LOG)
        elif isinstance(v, list):
            sanitized[k] = f'[{len(v)} items]' if len(v) > 3 else v
        else:
            sanitized[k] = v
    return sanitized
_PROBE_ENV = 'HARNESS_MCP_PROBE'

def _write_event(event: dict, *, logs_dir: Path | None=None) -> None:
    """Écrit un événement dans le fichier JSONL du jour."""
    sonde = os.environ.get(_PROBE_ENV, '').strip()
    if sonde:
        event = {**event, 'origin': sonde}
    try:
        directory = _logs_dir() if logs_dir is None else Path(logs_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"mcp_{datetime.now().strftime('%Y-%m-%d')}.jsonl"
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(event, ensure_ascii=False, default=str) + '\n')
    except OSError:
        pass

def log_start() -> None:
    """Log le démarrage du serveur."""
    _cleanup_old_logs()
    _write_event({'ts': datetime.now().isoformat(), 'event': 'start', 'pid': os.getpid()})

def log_serving(startup_ms: int | None=None) -> None:
    """Log l'entrée dans la boucle stdio — le serveur est prêt à recevoir.

    ``startup_ms`` mesure le temps écoulé depuis ``log_start``. Un client MCP
    abandonne un serveur trop lent à démarrer : disposer de la mesure évite
    d'avoir à la deviner le jour où ça arrive.
    """
    event = {'ts': datetime.now().isoformat(), 'event': 'serving', 'pid': os.getpid()}
    if startup_ms is not None:
        event['startup_ms'] = startup_ms
    _write_event(event)

def log_instrumentation_degraded(attendus: int, instrumentes: int, raison: str) -> None:
    """Signale que tous les outils n'ont pas pu être instrumentés.

    L'instrumentation s'appuie sur des attributs privés de FastMCP. Si
    elle tombe, le journal se vide sans que rien ne le dise, et un
    lecteur conclut « aucun appel » au lieu de « plus aucune mesure » —
    la confusion exacte que ce journal sert à éviter ailleurs.

    Écrit avant toute requête, donc visible même si le serveur n'est
    ensuite jamais sollicité.
    """
    _write_event({'ts': datetime.now().isoformat(), 'event': 'instrumentation_degraded', 'pid': os.getpid(), 'expected': attendus, 'instrumented': instrumentes, 'reason': _truncate(raison, _MAX_ARG_LOG)})
_ready_lock = threading.Lock()
_ready_logged = False

def log_first_request(kind: str) -> None:
    """Log la première requête JSON-RPC traitée, et elle seule.

    Idempotent : les appels suivants ne font rien. ``kind`` est le nom du type
    de requête (``ListToolsRequest``, ``CallToolRequest``…), utile pour savoir
    si le client a fait un vrai handshake ou un simple contrôle de santé.
    """
    global _ready_logged
    with _ready_lock:
        if _ready_logged:
            return
        _ready_logged = True
    _write_event({'ts': datetime.now().isoformat(), 'event': 'ready', 'pid': os.getpid(), 'first_request': kind})

def log_sub_timing(tool: str, timings: dict, extra: dict | None=None) -> None:
    """Log une ventilation interne d'un outil (phases internes chronométrées).

    Distinct de l'événement ``result`` écrit par ``instrument`` : celui-ci
    mesure la durée totale de l'outil vu de l'extérieur, celui-ci détaille
    où le temps est passé à l'intérieur (ex : connexion SQLite, requête FTS5,
    scoring). Un outil peut vouloir cette granularité sans que le décorateur
    générique — qui enveloppe les 65 outils sans connaître leur intérieur —
    ait à changer de contrat de retour pour la transporter.

    Best-effort : ne doit jamais faire échouer le chemin métier appelant.
    """
    event = {'ts': datetime.now().isoformat(), 'event': 'sub_timing', 'tool': tool, 'timings': timings}
    if extra:
        event.update(extra)
    _write_event(event)

def instrument(func):
    """Décorateur pour instrumenter une fonction MCP tool.

    Log l'appel (outil + arguments) et le résultat (durée + taille + erreur).
    """

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        tool_name = func.__name__
        t0 = time.monotonic()
        call_event = {'ts': datetime.now().isoformat(), 'event': 'call', 'tool': tool_name, 'args': _sanitize_args(kwargs) if kwargs else {}}
        _write_event(call_event)
        reset_token = None
        if _evidence is not None:
            cid = _evidence.new_call_id()
            reset_token = _evidence.CURRENT_CALL_ID.set(cid)
        else:
            cid = ''
        try:
            result = func(*args, **kwargs)
            elapsed_ms = round((time.monotonic() - t0) * 1000)
            _write_event({'ts': datetime.now().isoformat(), 'event': 'result', 'tool': tool_name, 'duration_ms': elapsed_ms, 'result_len': len(result) if isinstance(result, str) else None, 'result_preview': _truncate(result, _MAX_RESULT_LOG) if isinstance(result, str) else str(result)[:200]})
            if _evidence is not None:
                try:
                    _evidence.record_tool_call(tool_name, kwargs, 'ok', elapsed_ms, call_id=cid)
                except Exception:
                    pass
            return result
        except Exception as e:
            elapsed_ms = round((time.monotonic() - t0) * 1000)
            _write_event({'ts': datetime.now().isoformat(), 'event': 'error', 'tool': tool_name, 'duration_ms': elapsed_ms, 'error': str(e), 'traceback': traceback.format_exc()[-500:]})
            if _evidence is not None:
                try:
                    _evidence.record_tool_call(tool_name, kwargs, 'error', elapsed_ms, call_id=cid)
                except Exception:
                    pass
            try:
                return format_block_error(tool_name, e)
            except Exception:
                return f'❌ ERREUR [{tool_name}] — {e}'
        finally:
            if _evidence is not None and reset_token is not None:
                _evidence.CURRENT_CALL_ID.reset(reset_token)
    return wrapper
