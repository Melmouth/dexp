"""Compatibility evidence ledger with explicit execution context."""
from __future__ import annotations
import json
import re
import sqlite3
from harness.persistence import connect
import threading
import uuid
from contextvars import ContextVar
from contextlib import contextmanager
from functools import wraps
import inspect
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from harness.telemetry.context import current_actor, state_path, current_session, current_context
from harness.analysis.measure import Measure
from harness.persistence.retry import with_retry
logger = __import__('logging').getLogger(__name__)
_MAX_ARG_LOG = 1000

def _truncate(s: str, limit: int) -> str:
    if not isinstance(s, str):
        s = str(s)
    if len(s) <= limit:
        return s
    return s[:limit] + f'…[+{len(s) - limit}]'

def _sanitize_args(args: dict) -> dict:
    sanitized = {}
    for k, v in args.items():
        if isinstance(v, str):
            sanitized[k] = _truncate(v, _MAX_ARG_LOG)
        elif isinstance(v, list):
            sanitized[k] = f'[{len(v)} items]' if len(v) > 3 else v
        else:
            sanitized[k] = v
    return sanitized
RETENTION_DAYS = 30

def _get_db_path() -> str:
    return str(state_path('evidence.sqlite3'))
_SCHEMA = '\nCREATE TABLE IF NOT EXISTS tool_call (\n    id          INTEGER PRIMARY KEY AUTOINCREMENT,\n    call_id     TEXT NOT NULL UNIQUE,\n    ts          TEXT NOT NULL,\n    session_id  TEXT NOT NULL,\n    user_nni    TEXT NOT NULL,\n    tool        TEXT NOT NULL,\n    args_json   TEXT NOT NULL,\n    status      TEXT NOT NULL,          -- \'ok\' | \'error\'\n    duration_ms INTEGER\n);\nCREATE INDEX IF NOT EXISTS idx_tool_call_ts ON tool_call(ts);\nCREATE INDEX IF NOT EXISTS idx_tool_call_tool ON tool_call(tool);\n\nCREATE TABLE IF NOT EXISTS evidence (\n    id          INTEGER PRIMARY KEY AUTOINCREMENT,\n    call_id     TEXT NOT NULL,\n    ts          TEXT NOT NULL,\n    domain      TEXT NOT NULL,          -- \'sql\' aujourd\'hui ; \'etl\'/\'km\'/\'fichier\' à venir\n    db          TEXT NOT NULL DEFAULT \'\',\n    target      TEXT NOT NULL DEFAULT \'\',  -- schema.table, ou équivalent du domaine\n    sql         TEXT NOT NULL DEFAULT \'\',\n    sql_sha256  TEXT NOT NULL DEFAULT \'\',\n    is_scd2     INTEGER,               -- NULL = inconnu, pas "non"\n    preprod     INTEGER NOT NULL DEFAULT 0,\n    row_count   INTEGER,\n    truncated   INTEGER NOT NULL DEFAULT 0,\n    population  INTEGER,               -- NULL = dénominateur inconnu\n    coverage_known INTEGER NOT NULL DEFAULT 1  -- 0 = troncature/retour non observés\n);\nCREATE INDEX IF NOT EXISTS idx_evidence_call_id ON evidence(call_id);\nCREATE INDEX IF NOT EXISTS idx_evidence_target ON evidence(target);\n\nCREATE TABLE IF NOT EXISTS measure (\n    id              INTEGER PRIMARY KEY AUTOINCREMENT,\n    call_id         TEXT NOT NULL,\n    evidence_id     INTEGER,           -- NULL si rattachée au seul appel\n    ts              TEXT NOT NULL,\n    metric          TEXT NOT NULL,\n    value           REAL,\n    measured        INTEGER NOT NULL,\n    applicable      INTEGER NOT NULL,\n    reason          TEXT NOT NULL DEFAULT \'\',\n    source          TEXT NOT NULL DEFAULT \'\',\n    approximate     INTEGER NOT NULL DEFAULT 0,\n    verdict         TEXT NOT NULL DEFAULT \'\',\n    thresholds_json TEXT NOT NULL DEFAULT \'\'\n);\nCREATE INDEX IF NOT EXISTS idx_measure_call_id ON measure(call_id);\n\nCREATE TABLE IF NOT EXISTS _meta (\n    key   TEXT PRIMARY KEY,\n    value TEXT NOT NULL\n);\n'
CURRENT_CALL_ID: ContextVar[str] = ContextVar('evidence_ledger_call_id', default='')

def new_call_id() -> str:
    """Identifiant court, unique par appel d'outil."""
    return uuid.uuid4().hex[:16]

def current_call_id() -> str:
    """Call id du thread courant, ou chaîne vide si jamais posé.

    Une chaîne vide n'est pas une erreur en soi : du code appelé hors
    d'un outil instrumenté (un test, un script de maintenance) n'a
    simplement pas de call_id, et les preuves qu'il écrirait resteraient
    rattachées à "" — regroupables entre elles, mais pas à un appel MCP
    précis.
    """
    return CURRENT_CALL_ID.get() or (current_context().call_id if current_context() is not None else '')
_degrade_lock = threading.Lock()
_degraded_scopes: dict[tuple[str, str], str] = {}
_call_scopes: dict[tuple[str, str], str] = {}
_degradation_scope = ContextVar('harness_legacy_ledger_degradation_scope', default=None)

def _scope_identity(db_path=None, session_id=None):
    parent = _degradation_scope.get()
    if db_path is None and parent:
        identity = parent[0]
    else:
        value = str(db_path or _get_db_path())
        from harness.persistence import target_for
        target = target_for(value)
        if target is not None:
            identity = 'postgres:' + str(target.settings.dsn_env) + ':' + target.schema
        else:
            if value.startswith('file:'):
                from urllib.parse import unquote, urlsplit
                value = unquote(urlsplit(value).path)
            identity = 'sqlite:' + str(Path(value).resolve())
    return (identity, str(session_id if session_id is not None else parent[1] if parent else current_session()))

@contextmanager
def assessment_scope(session_id, db_path=None):
    token = _degradation_scope.set(_scope_identity(db_path, session_id))
    try:
        yield
    finally:
        _degradation_scope.reset(token)

def _scoped_operation(function):
    signature = inspect.signature(function)

    @wraps(function)
    def call(*args, **kwargs):
        values = signature.bind_partial(*args, **kwargs).arguments
        database = values.get('db_path')
        identifier = values.get('call_id')
        try:
            scope = _scope_identity(database, values.get('session_id'))
        except ValueError:
            if values.get('strict'):
                raise
            scope = ('unconfigured:' + current_actor(), current_session())
        if identifier and function.__name__ != 'record_tool_call' and (values.get('session_id') is None):
            with _degrade_lock:
                session = _call_scopes.get((scope[0], identifier))
            if session is not None:
                scope = (scope[0], session)
        token = _degradation_scope.set(scope)
        try:
            if identifier and function.__name__ == 'record_tool_call':
                with _degrade_lock:
                    _call_scopes[scope[0], identifier] = scope[1]
            result = function(*args, **kwargs)
            if function.__name__ == 'record_tool_call' and result:
                with _degrade_lock:
                    _call_scopes[scope[0], result] = scope[1]
            return result
        finally:
            _degradation_scope.reset(token)
    return call

def _marquer_degrade(raison: str) -> None:
    scope = _scope_identity()
    with _degrade_lock:
        previous = scope in _degraded_scopes
        _degraded_scopes[scope] = raison
    if not previous:
        logger.error('[evidence_ledger] registre dégradé : %s', raison)

def is_degraded(*, db_path=None, session_id=None) -> tuple[bool, str]:
    """Only this authority and request can contribute a degradation warning."""
    with _degrade_lock:
        reason = _degraded_scopes.get(_scope_identity(db_path, session_id))
        return (reason is not None, reason or '')

def degradation_notice() -> str:
    degraded, reason = is_degraded()
    return f"⚠️ registre de preuves indisponible — cet appel n'est pas tracé ({reason})" if degraded else ''

def reset_degradation_for_tests() -> None:
    with _degrade_lock:
        _degraded_scopes.clear()
        _call_scopes.clear()
_local = threading.local()
_schema_lock = threading.Lock()
_schema_ready_for: set[str] = set()

def _connect(db_path: Optional[str]=None) -> sqlite3.Connection:
    path = db_path or _get_db_path()
    conn = getattr(_local, 'conn', None)
    cached_path = getattr(_local, 'path', None)
    if conn is not None and cached_path == path:
        return conn
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path, timeout=10, check_same_thread=False)
    mode_row = with_retry(lambda: conn.execute('PRAGMA journal_mode=WAL').fetchone())
    mode = (mode_row[0] if mode_row else '').lower()
    if mode != 'wal' and (not getattr(conn, 'is_postgres', False)):
        logger.warning("evidence.db : PRAGMA journal_mode=WAL a retourné '%s' au lieu de 'wal' — concurrence lecteurs/écrivains dégradée.", mode or '?')
    conn.row_factory = sqlite3.Row
    with _schema_lock:
        if path not in _schema_ready_for:
            conn.executescript(_SCHEMA)
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                if 'coverage_known' not in {row[1] for row in conn.execute('PRAGMA table_info(evidence)')}:
                    conn.execute('ALTER TABLE evidence ADD COLUMN coverage_known INTEGER NOT NULL DEFAULT 1')
            _schema_ready_for.add(path)
    _local.conn = conn
    _local.path = path
    return conn

def is_available() -> bool:
    """La base est-elle accessible en écriture ? Sonde légère, sans effet."""
    try:
        _connect().execute('SELECT 1')
        return True
    except Exception:
        return False
_SESSION_ID_RE = re.compile('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.IGNORECASE)

def _resoudre_session_id() -> str:
    return current_session()

def session_id() -> str:
    return current_session()

@_scoped_operation
def record_tool_call(tool: str, args: dict, status: str, duration_ms: Optional[int]=None, call_id: Optional[str]=None, *, session_id: Optional[str]=None, db_path: Optional[str]=None, strict: bool=False) -> str:
    """Enregistre un appel d'outil. Retourne le call_id utilisé.

    Le call_id est retourné même en cas d'échec d'écriture : l'appelant
    (le décorateur `instrument`) le pose dans `CURRENT_CALL_ID` pour que
    le corps de l'outil puisse rattacher ses preuves, que l'écriture du
    `tool_call` lui-même ait réussi ou non.

    Les adaptateurs intégrés passent chemin/session explicitement, sans
    modifier l'environnement global. `strict` leur permet de signaler à
    l'appelant une écriture manquante ; les workers gardent le best-effort.
    """
    cid = call_id or new_call_id()
    try:
        conn = _connect(db_path)
        with_retry(lambda: conn.execute('INSERT INTO tool_call (call_id, ts, session_id, user_nni, tool, args_json, status, duration_ms) VALUES (?,?,?,?,?,?,?,?)', (cid, datetime.now(timezone.utc).isoformat(), session_id or current_session(), current_actor(), tool, json.dumps(_sanitize_args(args), ensure_ascii=False, default=str), status, duration_ms)))
        conn.commit()
    except Exception as exc:
        _marquer_degrade(f'écriture tool_call : {exc}')
        if strict:
            raise
    return cid

@_scoped_operation
def record_evidence(call_id: str, domain: str, target: str, *, db: str='', sql: str='', is_scd2: Optional[bool]=None, preprod: bool=False, row_count: Optional[int]=None, truncated: bool=False, population: Optional[int]=None, coverage_known: bool=True, db_path: Optional[str]=None, strict: bool=False) -> Optional[int]:
    """Enregistre une preuve (une requête exécutée). Rend son id, ou None.

    `None` signifie « non enregistrée » — à cause d'une dégradation du
    registre, jamais parce que la preuve ne vaut rien : l'appelant ne doit
    pas traiter ce retour comme un verdict sur la mesure elle-même.
    ``coverage_known=False`` conserve un SQL observé sans inventer sa couverture.
    Les adaptateurs intégrés passent ``db_path`` et ``strict`` explicitement ;
    les appels historiques gardent leur chemin et leur écriture best-effort.
    """
    sql_tronque = _truncate(sql, _MAX_ARG_LOG) if sql else ''
    empreinte = _sha256(sql) if sql else ''
    try:
        conn = _connect(db_path) if db_path is not None else _connect()
        cur = with_retry(lambda: conn.execute('INSERT INTO evidence (call_id, ts, domain, db, target, sql, sql_sha256, is_scd2, preprod, row_count, truncated, population, coverage_known) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (call_id, datetime.now(timezone.utc).isoformat(), domain, db, target, sql_tronque, empreinte, None if is_scd2 is None else int(is_scd2), int(preprod), row_count, int(truncated), population, int(coverage_known))))
        conn.commit()
        return cur.lastrowid
    except Exception as exc:
        _marquer_degrade(f'écriture evidence : {exc}')
        if strict:
            raise
        return None

@_scoped_operation
def record_measure(call_id: str, metric: str, mesure: Measure, *, evidence_id: Optional[int]=None, verdict: str='', thresholds: Optional[dict]=None, db_path: Optional[str]=None, strict: bool=False) -> None:
    """Enregistre une mesure, portée par le triplet canonique `Measure`.

    Aucune réimplémentation du triplet ici : `mesure.measured`,
    `.applicable`, `.reason`, `.value`, `.approximate`, `.source` sont
    stockés tels quels. C'est la même brique que `quality_engine`
    utilise désormais — pas une quatrième variante.
    """
    try:
        conn = _connect(db_path) if db_path is not None else _connect()
        with_retry(lambda: conn.execute('INSERT INTO measure (call_id, evidence_id, ts, metric, value, measured, applicable, reason, source, approximate, verdict, thresholds_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', (call_id, evidence_id, datetime.now(timezone.utc).isoformat(), metric, mesure.value, int(mesure.measured), int(mesure.applicable), mesure.reason, mesure.source, int(mesure.approximate), verdict, json.dumps(thresholds, ensure_ascii=False) if thresholds else '')))
        conn.commit()
    except Exception as exc:
        _marquer_degrade(f'écriture measure : {exc}')
        if strict:
            raise

def _sha256(texte: str) -> str:
    import hashlib
    return hashlib.sha256(texte.encode('utf-8')).hexdigest()

@_scoped_operation
def purge_expired(retention_days: int=RETENTION_DAYS) -> int:
    """Supprime les lignes plus vieilles que `retention_days`. Rend le compte.

    Au-delà de la fenêtre de rétention, une ligne n'appuie plus rien :
    elle décrit une session d'analyse qui ne sera plus consultée. Appelée
    paresseusement (une fois par processus, au premier accès), pas à
    chaque écriture — le coût d'un DELETE sur une table qui grossit en
    continu ne doit pas retomber sur le chemin chaud.
    """
    seuil = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    try:
        conn = _connect()
        total = 0
        for table in ('measure', 'evidence', 'tool_call'):
            cur = with_retry(lambda t=table: conn.execute(f'DELETE FROM {t} WHERE ts < ?', (seuil,)))
            total += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        conn.commit()
        return total
    except Exception as exc:
        _marquer_degrade(f'purge : {exc}')
        return 0
_purge_done = False
_purge_lock = threading.Lock()

def purge_once_per_process() -> None:
    """Déclenche `purge_expired` au plus une fois par processus."""
    global _purge_done
    with _purge_lock:
        if _purge_done:
            return
        _purge_done = True
    purge_expired()

@_scoped_operation
def stats() -> dict:
    """Décompte brut par table — diagnostic, pas pour le score lui-même."""
    try:
        conn = _connect()
        out = {}
        for table in ('tool_call', 'evidence', 'measure'):
            out[table] = conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
        return out
    except Exception as exc:
        _marquer_degrade(f'lecture stats : {exc}')
        return {'tool_call': 0, 'evidence': 0, 'measure': 0}

def calls_for_session(sid: Optional[str]=None, since_ts: Optional[str]=None) -> list[sqlite3.Row]:
    """Appels d'une session, par ordre d'enregistrement persistant décroissant.

    `since_ts` restreint aux appels strictement postérieurs à cet
    horodatage ISO — c'est le fenêtrage qui permet à
    `demonstrability_score` de noter « depuis ce point du fil » plutôt
    que la session entière à chaque appel. `None` (défaut) : aucune
    restriction. Ce filtre temporel reste une option de compatibilité explicite ;
    les curseurs d'appel se fondent sur l'identifiant entier du registre, pas
    sur l'horloge qui peut reculer ou donner deux dates égales.
    """
    sid = sid or current_session()
    conn = _connect()
    if since_ts:
        return conn.execute('SELECT * FROM tool_call WHERE session_id = ? AND ts > ? ORDER BY id DESC', (sid, since_ts)).fetchall()
    return conn.execute('SELECT * FROM tool_call WHERE session_id = ? ORDER BY id DESC', (sid,)).fetchall()

def call_ts(call_id: str, *, session_id: Optional[str]=None) -> Optional[str]:
    """Horodatage ISO d'un `tool_call` donné, ou `None` s'il est inconnu.

    Conservé pour les consommateurs temporels explicites. Le score par curseur
    résout sa borne dans une capture des appels et utilise leur identifiant
    entier persistant ; cet horodatage ne délimite plus cette fenêtre.
    Un identifiant absent ou appartenant à une autre session rend `None`.
    """
    try:
        conn = _connect()
        query, params = ('SELECT ts FROM tool_call WHERE call_id = ?', [call_id])
        if session_id is not None:
            query += ' AND session_id = ?'
            params.append(session_id)
        row = conn.execute(query, params).fetchone()
        return row['ts'] if row else None
    except Exception:
        return None

def evidence_for_call(call_id: str) -> list[sqlite3.Row]:
    conn = _connect()
    return conn.execute('SELECT * FROM evidence WHERE call_id = ? ORDER BY ts', (call_id,)).fetchall()

def measures_for_call(call_id: str) -> list[sqlite3.Row]:
    conn = _connect()
    return conn.execute('SELECT * FROM measure WHERE call_id = ? ORDER BY ts', (call_id,)).fetchall()
