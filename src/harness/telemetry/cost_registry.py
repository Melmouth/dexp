"""Version-compatible pricing and environmental reference storage."""

from __future__ import annotations
import logging
import re
import sqlite3
from harness.persistence import connect
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from harness.persistence.retry import with_retry
from harness.telemetry.context import (
    current_actor,
    state_path,
)

PLATFORMS = ("api", "vertex", "bedrock", "foundry")
DEFAULT_PLATFORM = "api"
TOKEN_KINDS = ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output")
_KIND_TO_COLUMN = {
    "input": "input_per_mtok",
    "cache_write_5m": "cache_write_5m_per_mtok",
    "cache_write_1h": "cache_write_1h_per_mtok",
    "cache_read": "cache_read_per_mtok",
    "output": "output_per_mtok",
}
_SCHEMA_SQL = "\nCREATE TABLE IF NOT EXISTS model_pricing (\n    model_key                TEXT NOT NULL,\n    platform                 TEXT NOT NULL DEFAULT 'api',\n    input_per_mtok           REAL NOT NULL,\n    cache_write_5m_per_mtok  REAL NOT NULL,\n    cache_write_1h_per_mtok  REAL NOT NULL,\n    cache_read_per_mtok      REAL NOT NULL,\n    output_per_mtok          REAL NOT NULL,\n    currency                 TEXT NOT NULL DEFAULT 'USD',\n    source                   TEXT NOT NULL DEFAULT '',\n    effective_from           TEXT NOT NULL DEFAULT '',\n    updated_at               TEXT NOT NULL DEFAULT '',\n    updated_by               TEXT NOT NULL DEFAULT '',\n    PRIMARY KEY (model_key, platform)\n);\n\nCREATE TABLE IF NOT EXISTS model_alias (\n    alias      TEXT PRIMARY KEY,\n    model_key  TEXT NOT NULL,\n    note       TEXT NOT NULL DEFAULT ''\n);\n\nCREATE TABLE IF NOT EXISTS model_rse (\n    model_key            TEXT NOT NULL,\n    platform             TEXT NOT NULL DEFAULT 'api',\n    wh_per_mtok_input    REAL,\n    wh_per_mtok_output   REAL,\n    water_l_per_mtok     REAL,\n    gco2e_per_mtok_fixed REAL,\n    zone                 TEXT NOT NULL DEFAULT '',\n    method               TEXT NOT NULL DEFAULT '',\n    confidence           TEXT NOT NULL DEFAULT '',\n    source               TEXT NOT NULL DEFAULT '',\n    updated_at           TEXT NOT NULL DEFAULT '',\n    updated_by           TEXT NOT NULL DEFAULT '',\n    PRIMARY KEY (model_key, platform)\n);\n\nCREATE TABLE IF NOT EXISTS carbon_intensity (\n    zone           TEXT PRIMARY KEY,\n    gco2e_per_kwh  REAL NOT NULL,\n    year           INTEGER,\n    method         TEXT NOT NULL DEFAULT '',\n    source         TEXT NOT NULL DEFAULT '',\n    updated_at     TEXT NOT NULL DEFAULT '',\n    updated_by     TEXT NOT NULL DEFAULT ''\n);\n\nCREATE TABLE IF NOT EXISTS registry_meta (\n    key         TEXT PRIMARY KEY,\n    value       TEXT NOT NULL,\n    updated_at  TEXT NOT NULL DEFAULT ''\n);\n"
NON_BILLABLE_MODELS = frozenset({"<synthetic>", "synthetic"})
FAST_MODE_INPUT_OUTPUT: dict[str, tuple[float, float]] = {
    "claude-opus-5": (10.0, 50.0),
    "claude-opus-4-8": (10.0, 50.0),
}
US_INFERENCE_MULTIPLIER = 1.1
_VERSION_SUFFIX_RE = re.compile("-(\\d+)(?:-(\\d+))?$")
_US_MULTIPLIER_MIN_VERSION = (4, 6)


def _model_version(model_key: str) -> tuple[int, int]:
    """Extrait (majeur, mineur) du suffixe numérique d'une clé de modèle.

    ``claude-opus-4-6`` → (4, 6) ; ``claude-opus-5`` → (5, 0) ; ``claude-opus-4``
    → (4, 0). Retourne (0, 0) si aucun suffixe numérique n'est trouvé — un
    modèle sans version reconnue n'est jamais éligible à un multiplicateur
    générationnel.
    """
    m = _VERSION_SUFFIX_RE.search(model_key)
    if not m:
        return (0, 0)
    major = int(m.group(1))
    minor = int(m.group(2)) if m.group(2) else 0
    return (major, minor)


WEB_SEARCH_USD_PER_REQUEST = 10.0 / 1000.0
CACHE_MULTIPLIERS = {"cache_write_5m": 1.25, "cache_write_1h": 2.0, "cache_read": 0.1}


@dataclass(frozen=True)
class Price:
    """Une ligne tarifaire résolue, avec la trace de sa provenance."""

    model_key: str
    platform: str
    per_mtok: dict[str, float]
    currency: str
    source: str
    effective_from: str
    fallback: bool = False
    requested_platform: str = ""

    def rate(self, kind: str) -> float:
        return self.per_mtok.get(kind, 0.0)


@dataclass
class CostBreakdown:
    """Valorisation d'un lot de tokens pour un modèle donné."""

    model: str
    model_key: str
    platform: str
    currency: str = "USD"
    tokens: dict[str, int] = field(default_factory=dict)
    cost: dict[str, float] = field(default_factory=dict)
    extras: dict[str, float] = field(default_factory=dict)
    total: float = 0.0
    priced: bool = True
    billable: bool = True
    fallback: bool = False
    modifiers: list[str] = field(default_factory=list)
    reason: str = ""
    source: str = ""

    @property
    def total_tokens(self) -> int:
        return sum(self.tokens.values())


_DATE_SUFFIX = re.compile("[-@]\\d{6,8}$")
_VENDOR_PREFIX = re.compile("^(anthropic\\.|anthropic/|publishers/anthropic/models/)")
_REGION_PREFIX = re.compile("^(us|eu|apac|global)\\.")
_BEDROCK_REVISION = re.compile("-v\\d+:\\d+$")


def normalize_model(model: str) -> str:
    """Ramène un identifiant de modèle à sa forme canonique.

    Les mêmes poids apparaissent sous plusieurs identifiants selon la
    plateforme : ``claude-opus-5``, ``claude-opus-5@20260115``,
    ``anthropic.claude-opus-5-v1:0``, ``us.anthropic.claude-opus-5-v1:0``.
    Tous doivent tomber sur la même ligne tarifaire.

    La fonction retire l'habillage plateforme mais n'invente rien : un modèle
    inconnu ressort simplement nettoyé, et la recherche de prix échouera
    proprement plus loin.
    """
    key = (model or "").strip().lower()
    if not key:
        return ""
    key = _REGION_PREFIX.sub("", key)
    key = _VENDOR_PREFIX.sub("", key)
    key = _BEDROCK_REVISION.sub("", key)
    key = _DATE_SUFFIX.sub("", key)
    key = key.replace(".", "-")
    return key.strip("-")


def detect_platform(message_id: str) -> str:
    """Déduit la plateforme d'un identifiant de message.

    Les réponses routées par Vertex AI portent un identifiant ``msg_vrtx_*``,
    celles de Bedrock ``msg_bdrk_*``. Une réponse premier parti n'a pas de
    marqueur. C'est le seul indice disponible dans les transcripts.
    """
    mid = (message_id or "").strip().lower()
    if mid.startswith("msg_vrtx"):
        return "vertex"
    if mid.startswith("msg_bdrk"):
        return "bedrock"
    return DEFAULT_PLATFORM


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CostRegistry:
    """Registre SQLite des tarifs et facteurs RSE par modèle.

    Base dédiée (``cost_registry.db``) et non greffée sur ``join_catalog.db`` :
    le référentiel de coût n'a aucun lien avec le catalogue de jointures, il a
    son propre cycle de vie et ses propres droits d'écriture.

    Thread-safe via un verrou global (même pattern que ``QualityRegistry``).
    """

    def __init__(self, db_path: str | None = None) -> None:
        self._db_path = str(db_path if db_path is not None else state_path("costs.sqlite3"))
        if not self._db_path.startswith("file:"):
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._price_memo: dict[tuple[str, str], Optional[Price]] = {}
        self._alias_memo: dict[str, str] = {}
        self._memo_lock = threading.Lock()
        self._init_db()

    def _clear_memo(self) -> None:
        with self._memo_lock:
            self._price_memo.clear()
            self._alias_memo.clear()

    @property
    def db_path(self) -> str:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        is_uri = self._db_path.startswith("file:")
        conn = connect(self._db_path, timeout=10, uri=is_uri)
        if not is_uri:
            mode_row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            mode = (mode_row[0] if mode_row else "").lower()
            if mode != "wal" and (not getattr(conn, "is_postgres", False)):
                logging.getLogger(__name__).warning(
                    "cost_registry.db : PRAGMA journal_mode=WAL a retourné '%s' au lieu de 'wal' — concurrence lecteurs/écrivains dégradée.",
                    mode or "?",
                )
        conn.execute("PRAGMA busy_timeout=10000")
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(_SCHEMA_SQL)
                conn.commit()
            finally:
                conn.close()

    def resolve_model_key(self, model: str) -> str:
        """Applique la normalisation puis la table d'alias."""
        key = normalize_model(model)
        if not key:
            return ""
        with self._memo_lock:
            cached = self._alias_memo.get(key)
        if cached is not None:
            return cached
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT model_key FROM model_alias WHERE alias = ?", (key,)).fetchone()
            finally:
                conn.close()
        resolved = row["model_key"] if row else key
        with self._memo_lock:
            self._alias_memo[key] = resolved
        return resolved

    def get_price(self, model: str, platform: str = DEFAULT_PLATFORM) -> Optional[Price]:
        """Retourne la grille applicable, ou ``None`` si le modèle est inconnu.

        Résolution : grille de la plateforme demandée, sinon repli sur la
        grille premier parti avec ``fallback=True``. Le repli est un choix
        explicite — mieux vaut un coût approché signalé comme tel qu'un zéro
        silencieux, qui est précisément le défaut de codeburn.
        """
        key = self.resolve_model_key(model)
        if not key or key in NON_BILLABLE_MODELS:
            return None
        requested = (platform or DEFAULT_PLATFORM).strip().lower()
        memo_key = (key, requested)
        with self._memo_lock:
            if memo_key in self._price_memo:
                return self._price_memo[memo_key]
        candidates = [requested]
        if requested != DEFAULT_PLATFORM:
            candidates.append(DEFAULT_PLATFORM)
        found: Optional[Price] = None
        with self._lock:
            conn = self._connect()
            try:
                for candidate in candidates:
                    row = conn.execute(
                        "SELECT * FROM model_pricing WHERE model_key = ? AND platform = ?", (key, candidate)
                    ).fetchone()
                    if row is None:
                        continue
                    found = Price(
                        model_key=key,
                        platform=candidate,
                        per_mtok={kind: float(row[column]) for kind, column in _KIND_TO_COLUMN.items()},
                        currency=row["currency"],
                        source=row["source"],
                        effective_from=row["effective_from"],
                        fallback=candidate != requested,
                        requested_platform=requested,
                    )
                    break
            finally:
                conn.close()
        with self._memo_lock:
            self._price_memo[memo_key] = found
        return found

    def list_prices(self, platform: str = "") -> list[dict[str, Any]]:
        """Toutes les lignes tarifaires, éventuellement filtrées par plateforme."""
        sql = "SELECT * FROM model_pricing"
        params: tuple[Any, ...] = ()
        if platform:
            sql += " WHERE platform = ?"
            params = (platform.strip().lower(),)
        sql += " ORDER BY platform, input_per_mtok DESC, model_key"
        with self._lock:
            conn = self._connect()
            try:
                return [dict(r) for r in conn.execute(sql, params).fetchall()]
            finally:
                conn.close()

    def list_aliases(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                return [dict(r) for r in conn.execute("SELECT * FROM model_alias ORDER BY alias").fetchall()]
            finally:
                conn.close()

    def set_price(
        self,
        model_key: str,
        input_per_mtok: float,
        output_per_mtok: float,
        cache_write_5m_per_mtok: float | None = None,
        cache_write_1h_per_mtok: float | None = None,
        cache_read_per_mtok: float | None = None,
        platform: str = DEFAULT_PLATFORM,
        currency: str = "USD",
        source: str = "",
        effective_from: str = "",
        updated_by: str = "",
    ) -> dict[str, Any]:
        """Insère ou remplace une ligne tarifaire.

        Les trois tarifs de cache sont facultatifs : à défaut, ils sont dérivés
        du prix d'entrée par les multiplicateurs publiés (×1,25 pour l'écriture
        5 min, ×2 pour l'écriture 1 h, ×0,1 pour la lecture). Ces
        multiplicateurs sont documentés par Anthropic et valent pour tous les
        modèles sauf Fable 5.1 et Mythos 5.1, dont la lecture de cache est à
        ×0,025 — pour ceux-là, passer la valeur explicitement.
        """
        key = normalize_model(model_key)
        if not key:
            raise ValueError("model_key vide")
        plat = (platform or DEFAULT_PLATFORM).strip().lower()
        if plat not in PLATFORMS:
            raise ValueError(f"plateforme inconnue : {platform!r} — attendu {', '.join(PLATFORMS)}")
        if input_per_mtok < 0 or output_per_mtok < 0:
            raise ValueError("un tarif ne peut pas être négatif")
        cw5 = cache_write_5m_per_mtok
        cw1 = cache_write_1h_per_mtok
        cr = cache_read_per_mtok
        derived = [
            name
            for name, value in (("cache_write_5m", cw5), ("cache_write_1h", cw1), ("cache_read", cr))
            if value is None
        ]
        if cw5 is None:
            cw5 = round(input_per_mtok * 1.25, 6)
        if cw1 is None:
            cw1 = round(input_per_mtok * 2.0, 6)
        if cr is None:
            cr = round(input_per_mtok * 0.1, 6)
        now = _now()
        with self._lock:
            conn = self._connect()
            try:

                def _do() -> None:
                    conn.execute(
                        "INSERT OR REPLACE INTO model_pricing (model_key, platform, input_per_mtok, cache_write_5m_per_mtok,  cache_write_1h_per_mtok, cache_read_per_mtok, output_per_mtok,  currency, source, effective_from, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            key,
                            plat,
                            float(input_per_mtok),
                            float(cw5),
                            float(cw1),
                            float(cr),
                            float(output_per_mtok),
                            currency.upper(),
                            source,
                            effective_from,
                            now,
                            updated_by or current_actor(),
                        ),
                    )
                    conn.commit()

                with_retry(_do)
            finally:
                conn.close()
        self._clear_memo()
        return {"model_key": key, "platform": plat, "derived_rates": derived, "updated_at": now}

    def delete_price(self, model_key: str, platform: str = DEFAULT_PLATFORM) -> bool:
        key = normalize_model(model_key)
        plat = (platform or DEFAULT_PLATFORM).strip().lower()
        if plat not in PLATFORMS:
            raise ValueError(f"plateforme inconnue : {platform!r} — attendu {', '.join(PLATFORMS)}")
        with self._lock:
            conn = self._connect()
            try:

                def _do() -> sqlite3.Cursor:
                    cur = conn.execute(
                        "DELETE FROM model_pricing WHERE model_key = ? AND platform = ?", (key, plat)
                    )
                    conn.commit()
                    return cur

                cur = with_retry(_do)
                deleted = cur.rowcount > 0
            finally:
                conn.close()
        self._clear_memo()
        return deleted

    def set_alias(self, alias: str, model_key: str, note: str = "") -> None:
        a = normalize_model(alias)
        k = normalize_model(model_key)
        if not a or not k:
            raise ValueError("alias et model_key doivent être renseignés")
        with self._lock:
            conn = self._connect()
            try:

                def _do() -> None:
                    conn.execute(
                        "INSERT OR REPLACE INTO model_alias (alias, model_key, note) VALUES (?, ?, ?)",
                        (a, k, note),
                    )
                    conn.commit()

                with_retry(_do)
            finally:
                conn.close()
        self._clear_memo()

    def get_rse(self, model: str, platform: str = DEFAULT_PLATFORM) -> Optional[dict[str, Any]]:
        """Facteurs environnementaux d'un modèle, ou ``None`` si non renseignés.

        Renvoyer ``None`` est le cas nominal tant que la table est vide : les
        outils doivent afficher « non renseigné », jamais un zéro qui se
        lirait comme « aucun impact ».
        """
        key = self.resolve_model_key(model)
        if not key:
            return None
        requested = (platform or DEFAULT_PLATFORM).strip().lower()
        candidates = [requested]
        if requested != DEFAULT_PLATFORM:
            candidates.append(DEFAULT_PLATFORM)
        with self._lock:
            conn = self._connect()
            try:
                for candidate in candidates:
                    row = conn.execute(
                        "SELECT * FROM model_rse WHERE model_key = ? AND platform = ?", (key, candidate)
                    ).fetchone()
                    if row is not None:
                        out = dict(row)
                        out["fallback"] = candidate != requested
                        return out
            finally:
                conn.close()
        return None

    def set_rse(
        self,
        model_key: str,
        wh_per_mtok_input: float | None = None,
        wh_per_mtok_output: float | None = None,
        water_l_per_mtok: float | None = None,
        gco2e_per_mtok_fixed: float | None = None,
        zone: str = "",
        method: str = "",
        confidence: str = "",
        source: str = "",
        platform: str = DEFAULT_PLATFORM,
        updated_by: str = "",
    ) -> dict[str, Any]:
        """Enregistre les facteurs RSE d'un modèle.

        ``source`` est obligatoire : un facteur environnemental sans référence
        ne peut pas être défendu devant un tiers, et l'objectif du référentiel
        est précisément de produire des chiffres opposables.
        """
        key = normalize_model(model_key)
        if not key:
            raise ValueError("model_key vide")
        if not source.strip():
            raise ValueError(
                "source obligatoire — un facteur RSE sans référence n'est pas exploitable dans un rapport"
            )
        plat = (platform or DEFAULT_PLATFORM).strip().lower()
        if plat not in PLATFORMS:
            raise ValueError(f"plateforme inconnue : {platform!r} — attendu {', '.join(PLATFORMS)}")
        values = (wh_per_mtok_input, wh_per_mtok_output, water_l_per_mtok, gco2e_per_mtok_fixed)
        if all((v is None for v in values)):
            raise ValueError("aucun facteur fourni")
        for v in values:
            if v is not None and v < 0:
                raise ValueError("un facteur RSE ne peut pas être négatif")
        now = _now()
        with self._lock:
            conn = self._connect()
            try:

                def _do() -> None:
                    conn.execute(
                        "INSERT OR REPLACE INTO model_rse (model_key, platform, wh_per_mtok_input, wh_per_mtok_output,  water_l_per_mtok, gco2e_per_mtok_fixed, zone, method,  confidence, source, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            key,
                            plat,
                            wh_per_mtok_input,
                            wh_per_mtok_output,
                            water_l_per_mtok,
                            gco2e_per_mtok_fixed,
                            zone,
                            method,
                            confidence,
                            source,
                            now,
                            updated_by or current_actor(),
                        ),
                    )
                    conn.commit()

                with_retry(_do)
            finally:
                conn.close()
        return {"model_key": key, "platform": plat, "updated_at": now}

    def list_rse(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                return [
                    dict(r)
                    for r in conn.execute("SELECT * FROM model_rse ORDER BY model_key, platform").fetchall()
                ]
            finally:
                conn.close()

    def delete_rse(self, model_key: str, platform: str = DEFAULT_PLATFORM) -> bool:
        key = normalize_model(model_key)
        plat = (platform or DEFAULT_PLATFORM).strip().lower()
        if plat not in PLATFORMS:
            raise ValueError(f"plateforme inconnue : {platform!r} — attendu {', '.join(PLATFORMS)}")
        with self._lock:
            conn = self._connect()
            try:

                def _do() -> sqlite3.Cursor:
                    cur = conn.execute(
                        "DELETE FROM model_rse WHERE model_key = ? AND platform = ?", (key, plat)
                    )
                    conn.commit()
                    return cur

                cur = with_retry(_do)
                return cur.rowcount > 0
            finally:
                conn.close()

    def get_carbon_intensity(self, zone: str) -> Optional[dict[str, Any]]:
        z = (zone or "").strip().lower()
        if not z:
            return None
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM carbon_intensity WHERE zone = ?", (z,)).fetchone()
            finally:
                conn.close()
        return dict(row) if row else None

    def set_carbon_intensity(
        self,
        zone: str,
        gco2e_per_kwh: float,
        year: int | None = None,
        method: str = "",
        source: str = "",
        updated_by: str = "",
    ) -> dict[str, Any]:
        z = (zone or "").strip().lower()
        if not z:
            raise ValueError("zone vide")
        if gco2e_per_kwh < 0:
            raise ValueError("une intensité carbone ne peut pas être négative")
        if not source.strip():
            raise ValueError("source obligatoire pour une intensité carbone")
        now = _now()
        with self._lock:
            conn = self._connect()
            try:

                def _do() -> None:
                    conn.execute(
                        "INSERT OR REPLACE INTO carbon_intensity (zone, gco2e_per_kwh, year, method, source, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (z, float(gco2e_per_kwh), year, method, source, now, updated_by or current_actor()),
                    )
                    conn.commit()

                with_retry(_do)
            finally:
                conn.close()
        return {"zone": z, "updated_at": now}

    def list_carbon_intensity(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                return [
                    dict(r) for r in conn.execute("SELECT * FROM carbon_intensity ORDER BY zone").fetchall()
                ]
            finally:
                conn.close()

    def estimate_cost(
        self,
        model: str,
        tokens: dict[str, int | float],
        platform: str = DEFAULT_PLATFORM,
        speed: str = "standard",
        inference_geo: str = "",
        web_search_requests: int = 0,
    ) -> CostBreakdown:
        """Valorise un lot de tokens.

        ``tokens`` est indexé par les clés de ``TOKEN_KINDS``. Les clés
        inconnues sont ignorées, les absentes valent zéro.

        ``speed``, ``inference_geo`` et ``web_search_requests`` proviennent
        directement du bloc ``usage`` des transcripts et modulent le tarif.

        Un modèle sans tarif ne renvoie pas 0 $ mais un ``CostBreakdown`` avec
        ``priced=False`` et un motif : l'appelant doit pouvoir distinguer
        « n'a rien coûté » de « on ne sait pas le valoriser ».
        """
        clean = {kind: int(tokens.get(kind, 0) or 0) for kind in TOKEN_KINDS}
        key = self.resolve_model_key(model)
        if key in NON_BILLABLE_MODELS:
            return CostBreakdown(
                model=model,
                model_key=key,
                platform=platform,
                tokens=clean,
                priced=False,
                billable=False,
                reason="message synthétique — non facturé par construction",
            )
        if not key:
            return CostBreakdown(
                model=model,
                model_key=key,
                platform=platform,
                tokens=clean,
                priced=False,
                billable=True,
                reason="modèle absent ou vide dans le transcript — appel non identifiable",
            )
        price = self.get_price(model, platform=platform)
        if price is None:
            return CostBreakdown(
                model=model,
                model_key=key,
                platform=platform,
                tokens=clean,
                priced=False,
                reason=f"aucun tarif au référentiel pour « {key} » — l'ajouter via cost_set_price",
            )
        rates = dict(price.per_mtok)
        modifiers: list[str] = []
        if speed == "fast" and price.model_key in FAST_MODE_INPUT_OUTPUT:
            fast_in, fast_out = FAST_MODE_INPUT_OUTPUT[price.model_key]
            rates["input"] = fast_in
            rates["output"] = fast_out
            for kind, mult in CACHE_MULTIPLIERS.items():
                rates[kind] = round(fast_in * mult, 6)
            modifiers.append("mode rapide")
        if (inference_geo or "").strip().lower() == "us" and _model_version(
            price.model_key
        ) >= _US_MULTIPLIER_MIN_VERSION:
            rates = {kind: rate * US_INFERENCE_MULTIPLIER for kind, rate in rates.items()}
            modifiers.append("résidence US (×1,1)")
        cost = {kind: clean[kind] * rates.get(kind, 0.0) / 1000000.0 for kind in TOKEN_KINDS}
        extras: dict[str, float] = {}
        searches = int(web_search_requests or 0)
        if searches > 0:
            extras["web_search"] = searches * WEB_SEARCH_USD_PER_REQUEST
        return CostBreakdown(
            model=model,
            model_key=price.model_key,
            platform=price.platform,
            currency=price.currency,
            tokens=clean,
            cost=cost,
            extras=extras,
            total=sum(cost.values()) + sum(extras.values()),
            fallback=price.fallback,
            modifiers=modifiers,
            source=price.source,
        )

    def estimate_rse(
        self, model: str, tokens: dict[str, int | float], platform: str = DEFAULT_PLATFORM, zone: str = ""
    ) -> Optional[dict[str, Any]]:
        """Estime l'empreinte d'un lot de tokens, ou ``None`` si non renseignée.

        Les tokens d'entrée, d'écriture et de lecture de cache sont tous
        comptés comme de l'entrée : ils traversent le même chemin de calcul
        côté serveur. C'est une convention du référentiel, pas une mesure —
        elle est rappelée dans la sortie.
        """
        factors = self.get_rse(model, platform=platform)
        if factors is None:
            return None
        clean = {kind: int(tokens.get(kind, 0) or 0) for kind in TOKEN_KINDS}
        mtok_in = (
            clean["input"] + clean["cache_write_5m"] + clean["cache_write_1h"] + clean["cache_read"]
        ) / 1000000.0
        mtok_out = clean["output"] / 1000000.0
        wh = None
        if factors.get("wh_per_mtok_input") is not None or factors.get("wh_per_mtok_output") is not None:
            wh = mtok_in * float(factors.get("wh_per_mtok_input") or 0.0) + mtok_out * float(
                factors.get("wh_per_mtok_output") or 0.0
            )
        water = None
        if factors.get("water_l_per_mtok") is not None:
            water = (mtok_in + mtok_out) * float(factors["water_l_per_mtok"])
        gco2e = None
        intensity_zone = (zone or factors.get("zone") or "").strip().lower()
        intensity = self.get_carbon_intensity(intensity_zone) if intensity_zone else None
        if wh is not None and intensity is not None:
            gco2e = wh / 1000.0 * float(intensity["gco2e_per_kwh"])
        if factors.get("gco2e_per_mtok_fixed") is not None:
            fixed = (mtok_in + mtok_out) * float(factors["gco2e_per_mtok_fixed"])
            gco2e = fixed if gco2e is None else gco2e + fixed
        return {
            "model_key": factors["model_key"],
            "platform": factors["platform"],
            "wh": wh,
            "water_l": water,
            "gco2e": gco2e,
            "zone": intensity_zone,
            "carbon_intensity": intensity,
            "method": factors.get("method", ""),
            "confidence": factors.get("confidence", ""),
            "source": factors.get("source", ""),
            "convention": "entrée, écriture et lecture de cache agrégées comme tokens d'entrée — convention du référentiel, non mesurée",
        }

    def get_meta(self, key: str) -> str:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT value FROM registry_meta WHERE key = ?", (key,)).fetchone()
            finally:
                conn.close()
        return row["value"] if row else ""

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO registry_meta (key, value, updated_at) VALUES (?, ?, ?)",
                    (key, value, _now()),
                )
                conn.commit()
            finally:
                conn.close()

    def stats(self) -> dict[str, Any]:
        """État du référentiel : couverture tarifaire et RSE."""
        with self._lock:
            conn = self._connect()
            try:
                by_platform = {
                    r["platform"]: r["n"]
                    for r in conn.execute(
                        "SELECT platform, COUNT(*) AS n FROM model_pricing GROUP BY platform ORDER BY platform"
                    ).fetchall()
                }
                counts = {
                    "pricing_rows": conn.execute("SELECT COUNT(*) FROM model_pricing").fetchone()[0],
                    "alias_rows": conn.execute("SELECT COUNT(*) FROM model_alias").fetchone()[0],
                    "rse_rows": conn.execute("SELECT COUNT(*) FROM model_rse").fetchone()[0],
                    "carbon_rows": conn.execute("SELECT COUNT(*) FROM carbon_intensity").fetchone()[0],
                }
            finally:
                conn.close()
        counts["pricing_by_platform"] = by_platform
        counts["db_path"] = self._db_path
        counts["pricing_source"] = self.get_meta("pricing_source")
        counts["rse_status"] = self.get_meta("rse_status")
        return counts
