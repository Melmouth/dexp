"""Canonical catalog full-text index and ranked metadata search."""

import logging
import math
import os
import re
import sqlite3
from harness.persistence import connect, is_postgres
from harness.results.capture import (
    record as _typed_record,
    failure as _typed_failure,
    unavailable as _typed_unavailable,
)
import time
from typing import Optional
from harness.telemetry.mcp_logger import log_sub_timing

logger = logging.getLogger(__name__)
DEFAULT_MAX_AGE_HOURS = 20.0


_SCHEMA_SQL = "\nCREATE TABLE IF NOT EXISTS column_metadata (\n    id               INTEGER PRIMARY KEY AUTOINCREMENT,\n    db               TEXT NOT NULL,\n    schema_name      TEXT NOT NULL,\n    table_name       TEXT NOT NULL,\n    column_name      TEXT NOT NULL,\n    data_type        TEXT NOT NULL,\n    ordinal_position INTEGER,\n    column_comment   TEXT,\n    table_comment    TEXT,\n    comment_fr       TEXT,\n    comment_en       TEXT,\n    search_text      TEXT NOT NULL,\n    indexed_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),\n    UNIQUE(db, schema_name, table_name, column_name)\n);\n\nCREATE INDEX IF NOT EXISTS idx_colmeta_db ON column_metadata(db);\nCREATE INDEX IF NOT EXISTS idx_colmeta_schema ON column_metadata(db, schema_name);\nCREATE INDEX IF NOT EXISTS idx_colmeta_table ON column_metadata(db, schema_name, table_name);\n\nCREATE TABLE IF NOT EXISTS column_index_status (\n    id              INTEGER PRIMARY KEY AUTOINCREMENT,\n    db              TEXT NOT NULL,\n    schema_name     TEXT NOT NULL,\n    column_count    INTEGER NOT NULL,\n    comment_count   INTEGER NOT NULL DEFAULT 0,\n    indexed_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),\n    duration_secs   REAL,\n    UNIQUE(db, schema_name)\n);\n"
_FTS_SQL = "\nCREATE VIRTUAL TABLE IF NOT EXISTS column_metadata_fts USING fts5(\n    search_text,\n    content='column_metadata',\n    content_rowid='id',\n    tokenize='unicode61 remove_diacritics 2'\n);\n"
_TRIGGER_AI = "\nCREATE TRIGGER IF NOT EXISTS colmeta_fts_ai AFTER INSERT ON column_metadata BEGIN\n    INSERT INTO column_metadata_fts(rowid, search_text) VALUES (new.id, new.search_text);\nEND;\n"
_TRIGGER_AD = "\nCREATE TRIGGER IF NOT EXISTS colmeta_fts_ad AFTER DELETE ON column_metadata BEGIN\n    INSERT INTO column_metadata_fts(column_metadata_fts, rowid, search_text)\n        VALUES('delete', old.id, old.search_text);\nEND;\n"
_TRIGGER_AU = "\nCREATE TRIGGER IF NOT EXISTS colmeta_fts_au AFTER UPDATE ON column_metadata BEGIN\n    INSERT INTO column_metadata_fts(column_metadata_fts, rowid, search_text)\n        VALUES('delete', old.id, old.search_text);\n    INSERT INTO column_metadata_fts(rowid, search_text)\n        VALUES (new.id, new.search_text);\nEND;\n"
ABBREV_MAP = {
    "id": "identifiant identifier",
    "desc": "description",
    "lbl": "label libellé",
    "amt": "amount montant",
    "dt": "date",
    "nb": "number nombre",
    "num": "numéro number",
    "pct": "percent pourcentage",
    "org": "organization organisation",
    "orga": "organization organisation",
    "est": "estimated estimé",
    "rse": "responsabilité sociétale CSR",
    "pgi": "ERP progiciel gestion intégrée",
    "um": "unité managériale management unit",
    "dlf": "direction logistique fournisseur",
    "mdm": "master data management référentiel",
    "scd": "slowly changing dimension historisation",
    "hr": "human resources ressources humaines",
    "niv": "niveau level",
    "ref": "référence reference",
    "eval": "évaluation evaluation",
    "ctr": "contrat contract",
    "proc": "procédure procedure",
    "frs": "fournisseur supplier",
    "bu": "business unit unité",
    "cat": "catégorie category",
    "grp": "groupe group",
    "addr": "adresse address",
    "tel": "téléphone phone",
    "qty": "quantité quantity",
    "curr": "currency devise",
    "hdr": "header en-tête",
    "dtl": "detail détail",
    "src": "source",
    "tgt": "target cible",
    "flg": "flag indicateur",
    "sts": "status statut",
    "typ": "type",
}
_BILINGUAL_RE = re.compile("\\[FR\\]\\s*(.*?)(?:\\[EN\\]\\s*(.*)|$)", re.DOTALL | re.IGNORECASE)
_DISPLAY_COLUMNS = ["db", "schema_name", "table_name", "column_name", "data_type", "comment_fr", "comment_en"]


class ColumnIndex:
    """Index FTS5 de colonnes pour la recherche sémantique sur le catalogue configuré."""

    def __init__(self, db_path: str, *, sources=()):
        """Initialise l'index (crée le schéma si absent).

        Args:
            db_path: Chemin vers le fichier SQLite (partagé avec join_catalog).
        """
        self.db_path = str(db_path)
        self._ensure_schema()
        self._km_mtime: float = 0.0
        self._join_degree: dict = {}
        self._fk_refs: dict = {}
        self._load_km_signals()

    def configure_ranking(self, policy):
        """Admit an explicit backend policy without changing a model argument."""
        from harness.compat.ranking import validate_ranking_policy

        self._ranking_policy = validate_ranking_policy(policy)
        self._DB_PRIORITY = dict(self._ranking_policy["source_priorities"])

    def _ensure_schema(self):
        """Crée les tables, l'index FTS5 et les triggers si absents."""
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA_SQL)
            conn.execute(_FTS_SQL)
            conn.execute(_TRIGGER_AI)
            conn.execute(_TRIGGER_AD)
            conn.execute(_TRIGGER_AU)
            conn.commit()
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        """Ouvre une connexion SQLite avec WAL mode et timeout de 10s."""
        conn = connect(self.db_path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.row_factory = sqlite3.Row
        return conn

    def _load_km_signals(self) -> None:
        """Charge les signaux de ranking depuis join_catalog (même SQLite).

        Deux dicts pré-calculés :
        - _join_degree : nombre total de jointures (source+target) par table
        - _fk_refs     : nombre de fois qu'une colonne est target d'une FK

        Invalidation : rechargé si le mtime du fichier SQLite a changé.
        """
        try:
            if is_postgres(self.db_path):
                raise FileNotFoundError
            st = os.stat(self.db_path)
            if st.st_mtime == self._km_mtime:
                return
            self._km_mtime = st.st_mtime
        except OSError:
            if not is_postgres(self.db_path):
                return
        try:
            conn = self._connect()
            jd: dict = {}
            for row in conn.execute(
                "SELECT schema_name, table_name, COUNT(*) as degree FROM (  SELECT source_schema AS schema_name, source_table AS table_name FROM join_catalog  UNION ALL  SELECT target_schema, target_table FROM join_catalog) GROUP BY schema_name, table_name"
            ):
                jd[row["schema_name"], row["table_name"]] = row["degree"]
            self._join_degree = jd
            fk: dict = {}
            for row in conn.execute(
                "SELECT target_schema, target_table, target_column, COUNT(*) AS refs FROM join_catalog GROUP BY target_schema, target_table, target_column"
            ):
                fk[row["target_schema"], row["target_table"], row["target_column"]] = row["refs"]
            self._fk_refs = fk
            conn.close()
        except Exception:
            pass

    _DB_PRIORITY = {}

    def _rank_score(self, row: dict, search_terms: list) -> float:
        """Calcule le score de ranking multi-signal pour une colonne."""
        col = row["column_name"]
        table = row["table_name"]
        schema = row["schema_name"]
        db = row["db"]
        exact = 0
        col_lower = col.lower()
        for term in search_terms:
            if col_lower == term:
                exact = 1
                break
        is_pk = 1 if col == table + "_id" or col == "_id" else 0
        fk = self._fk_refs.get((schema, table, col), 0)
        jdeg = self._join_degree.get((schema, table), 0)
        db_prio = self._DB_PRIORITY.get(db, 0)
        configured = getattr(self, "_ranking_policy", None)
        if configured is not None:
            from harness.compat.ranking import schema_penalty

            penalty = schema_penalty(schema, configured)
        else:
            penalty = 0
        return (
            exact * 10 + is_pk * 8 + math.log2(1 + fk) * 15 + math.log2(1 + jdeg) * 6 + db_prio * 3 - penalty
        )

    def _contexte_de_recherche(self) -> str:
        """Âge de l'index, mentionné seulement s'il mérite attention.

        `search()` n'appelait jamais `index_age_hours()` : une recherche
        sur un index vieux de trois semaines rendait un résultat de forme
        identique à une recherche sur un index d'une heure. Le silence
        n'est acceptable que tant que l'index est frais.
        """
        try:
            age = self.index_age_hours()
        except Exception:
            age = None
        if age is None:
            return "\n⚠️ Âge de l'index inconnu — les résultats peuvent ne pas refléter le schéma actuel."
        if age <= DEFAULT_MAX_AGE_HOURS:
            return ""
        return f"\n⚠️ Index vieux de {age:.0f} h (seuil {DEFAULT_MAX_AGE_HOURS:.0f} h) — une colonne récente peut en être absente, une colonne supprimée y figurer encore."

    def _format_results(self, rows: list, query: str, candidats: int = 0) -> str:
        """Formate les résultats de recherche en texte tabulé.

        Args:
            rows: Liste de sqlite3.Row.
            query: Requête originale (affichée dans l'en-tête).

        Returns:
            Texte avec en-têtes et lignes séparées par des tabulations.
        """
        contexte = self._contexte_de_recherche()
        if not rows:
            return f"Aucune colonne trouvée pour '{query}'.{contexte}"
        if candidats and candidats > len(rows):
            entete = f"=== Recherche : '{query}' — {len(rows)} résultat(s) affiché(s) sur {candidats} trouvé(s) ==="
        else:
            entete = f"=== Recherche : '{query}' — {len(rows)} résultat(s) ==="
        lines = [entete + contexte, "", "\t".join(_DISPLAY_COLUMNS)]
        for row in rows:
            values = []
            for col in _DISPLAY_COLUMNS:
                val = row[col] if isinstance(row, (sqlite3.Row, dict)) else ""
                s = str(val) if val is not None else ""
                if col in ("comment_fr", "comment_en") and len(s) > 120:
                    s = s[:117] + "..."
                values.append(s)
            lines.append("\t".join(values))
        return "\n".join(lines)

    @staticmethod
    def parse_bilingual_comment(comment: Optional[str]) -> tuple:
        """Parse un commentaire bilingue [FR]...[EN]... .

        Args:
            comment: Commentaire brut, peut être None.

        Returns:
            Tuple (comment_fr, comment_en). Les deux peuvent être vides.
        """
        if not comment:
            return ("", "")
        match = _BILINGUAL_RE.search(comment)
        if match:
            fr = (match.group(1) or "").strip()
            en = (match.group(2) or "").strip()
            if en.upper() in ("TO INFORM.", "TO INFORM", ".TO INFORM."):
                en = ""
            return (fr, en)
        return (comment.strip(), "")

    @staticmethod
    def tokenize_name(name: str) -> str:
        """Sépare un nom_underscore en tokens lisibles avec expansion d'abréviations.

        Args:
            name: Nom de colonne/table (ex: 'contract_signature_date').

        Returns:
            Chaîne de tokens séparés par des espaces
            (ex: 'contract signature date contrat').
        """
        tokens = name.lower().split("_")
        expanded = list(tokens)
        for token in tokens:
            if token in ABBREV_MAP:
                expanded.append(ABBREV_MAP[token])
        return " ".join(expanded)

    @staticmethod
    def build_search_text(
        column_name: str,
        table_name: str,
        schema_name: str,
        data_type: str,
        comment_fr: str,
        comment_en: str,
        table_comment_fr: str = "",
        table_comment_en: str = "",
    ) -> str:
        """Construit le texte composite pour l'index FTS5.

        Concatène noms tokenisés, type de données, commentaires FR/EN,
        et première phrase des commentaires de table.

        Args:
            column_name: Nom de la colonne.
            table_name: Nom de la table.
            schema_name: Nom du schéma.
            data_type: Type PostgreSQL.
            comment_fr: Commentaire FR de la colonne.
            comment_en: Commentaire EN de la colonne.
            table_comment_fr: Commentaire FR de la table (optionnel).
            table_comment_en: Commentaire EN de la table (optionnel).

        Returns:
            Texte composite prêt pour l'indexation FTS5.
        """
        parts = [
            ColumnIndex.tokenize_name(column_name),
            ColumnIndex.tokenize_name(table_name),
            schema_name.replace("_", " "),
            data_type,
        ]
        if comment_fr:
            parts.append(comment_fr)
        if comment_en:
            parts.append(comment_en)
        if table_comment_fr:
            first = table_comment_fr.split(".")[0].strip()
            if first:
                parts.append(first)
        if table_comment_en:
            first = table_comment_en.split(".")[0].strip()
            if first:
                parts.append(first)
        return " ".join(filter(None, parts))

    def search(self, query: str, db: str = "", schema: str = "", data_type: str = "", limit: int = 10) -> str:
        """Recherche de colonnes par mots-clés via FTS5 + ranking multi-signal.

        Défaut limit=10 : mesuré sur échantillon représentatif (2026-09), la
        bonne réponse tombe dans le top 10 dans 67% des cas où elle est
        trouvée (8/12) ; au-delà, rang 11-20 (17%) ou hors de portée (17%,
        rangs 40+). Élargir via `limit` reste possible au cas par cas, mais
        un défaut plus large ne change quasi rien à la pertinence et gonfle
        le volume de sortie des outils batch (search_columns_batch) — c'est
        justement ce volume qui a déclenché la latence de sortie volumineuse
        documentée dans perf_report / logs/mcp_*.jsonl.

        Phase 1 : pré-filtre BM25 (top 200 résultats textuels).
        Phase 2 : scoring multi-signal (exact match, PK, FK refs, join degree,
                  DB priority, schema penalty) puis tri décroissant.

        Args:
            query: Mots-clés de recherche (FR ou EN).
                   Exemples : 'contrat signature date', 'supplier amount'.
            db: Filtre par base (raw, dwh, dmt). Vide = toutes.
            schema: Filtre par nom de schéma (matching partiel).
            data_type: Filtre par type de données (matching partiel).
            limit: Nombre max de résultats (1-100, défaut 10).

        Returns:
            Résultats formatés en texte tabulé, triés par pertinence multi-signal.
        """
        if not query or not query.strip():
            _typed_failure("invalid_arguments", "The search query must contain text.")
            return "Erreur : la requête de recherche est vide."
        limit = max(1, min(int(limit), 100))
        _timings: dict = {}
        _t0 = time.monotonic()
        from harness.data.search import terms

        tokens = terms(query)[1]
        fts_terms = []
        for token in tokens:
            clean = re.sub("[^\\w\\-]", "", token, flags=re.UNICODE)
            if clean:
                fts_terms.append(f'"{clean}"*')
                lower = clean.lower()
                if lower in ABBREV_MAP:
                    for exp in ABBREV_MAP[lower].split():
                        exp_clean = re.sub("[^\\w\\-]", "", exp, flags=re.UNICODE)
                        if exp_clean:
                            fts_terms.append(f'"{exp_clean}"*')
        if not fts_terms:
            _typed_failure("invalid_arguments", "The search query contains no searchable term.")
            return "Erreur : aucun terme de recherche valide."
        fts_query = " OR ".join(fts_terms)
        conditions = []
        params: list = [fts_query]
        if db:
            conditions.append("cm.db = ?")
            params.append(db.lower())
        if schema:
            conditions.append("cm.schema_name LIKE ?")
            params.append(f"%{schema}%")
        if data_type:
            conditions.append("cm.data_type LIKE ?")
            params.append(f"%{data_type}%")
        where_extra = " AND " + " AND ".join(conditions) if conditions else ""
        _timings["parse_ms"] = round((time.monotonic() - _t0) * 1000)
        _t1 = time.monotonic()
        self._load_km_signals()
        _timings["km_signals_ms"] = round((time.monotonic() - _t1) * 1000)
        pool_size = max(limit * 5, 200)
        sql = f"\n            SELECT\n                cm.db,\n                cm.schema_name,\n                cm.table_name,\n                cm.column_name,\n                cm.data_type,\n                cm.comment_fr,\n                cm.comment_en\n            FROM column_metadata_fts fts\n            JOIN column_metadata cm ON cm.id = fts.rowid\n            WHERE column_metadata_fts MATCH ?\n            {where_extra}\n            ORDER BY bm25(column_metadata_fts)\n            LIMIT ?\n        "
        params.append(pool_size)
        _t2 = time.monotonic()
        conn = self._connect()
        _timings["connect_ms"] = round((time.monotonic() - _t2) * 1000)
        _t3 = time.monotonic()
        try:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                _typed_unavailable("index_unavailable", "The column search index is not initialized.")
                return "Index non construit. Exécuter : python scripts/build_column_index.py"
            raise
        finally:
            conn.close()
        _timings["fts_query_ms"] = round((time.monotonic() - _t3) * 1000)
        if not rows:
            _typed_record(
                "search",
                {
                    "query": query,
                    "matches": [],
                    "candidate_count": 0,
                    "limit": limit,
                    "truncated": False,
                    "filters": {"db": db, "schema": schema, "data_type": data_type},
                    "ranking_signals": {
                        "database_priorities": dict(self._DB_PRIORITY),
                        "candidate_limit": pool_size,
                    },
                    "index_observed_at": None,
                },
            )
            self._log_search_timing(_timings, len(rows))
            return f"Aucune colonne trouvée pour '{query}'."
        search_terms = [re.sub("[^\\w]", "", t, flags=re.UNICODE).lower() for t in tokens if t.strip()]
        _t4 = time.monotonic()
        for row in rows:
            row["_score"] = self._rank_score(row, search_terms)
        rows.sort(key=lambda r: -r["_score"])
        candidats = len(rows)
        rows = rows[:limit]
        from harness.data.sources import resource_id

        for row in rows:
            row["resource"] = resource_id(row["db"], row["schema_name"], row["table_name"])
        _typed_record(
            "search",
            {
                "query": query,
                "matches": rows,
                "candidate_count": candidats,
                "limit": limit,
                "truncated": candidats > len(rows),
                "filters": {"db": db, "schema": schema, "data_type": data_type},
                "ranking_signals": {
                    "database_priorities": dict(self._DB_PRIORITY),
                    "candidate_limit": pool_size,
                    "signals": [
                        "column_name_exact_match",
                        "conventional_key_name",
                        "recorded_fk_degree",
                        "recorded_join_degree",
                        "configured_database_priority",
                        "historical_schema_penalty",
                    ],
                },
                "index_age_hours": self.index_age_hours(),
                "candidate_pool_may_be_limited": candidats >= pool_size,
            },
        )
        _timings["scoring_ms"] = round((time.monotonic() - _t4) * 1000)
        self._log_search_timing(_timings, len(rows))
        return self._format_results(rows, query, candidats=candidats)

    def _log_search_timing(self, timings: dict, n_rows: int) -> None:
        """Émet la ventilation interne de ``search()`` en best-effort.

        Ne doit jamais empêcher ``search()`` de retourner son résultat —
        un logging cassé ne doit jamais dégrader une recherche fonctionnelle.
        """
        try:
            log_sub_timing("search_columns", timings, extra={"n_rows": n_rows})
        except Exception:
            pass

    def stats(self) -> str:
        """Statistiques de l'index de colonnes.

        Returns:
            Résumé textuel : total par base/schéma, fraîcheur, couverture commentaires.
        """
        conn = self._connect()
        try:
            try:
                total = conn.execute("SELECT COUNT(*) FROM column_metadata").fetchone()[0]
            except sqlite3.OperationalError:
                _typed_unavailable("index_unavailable", "The column search index is not initialized.")
                return "Index non construit. Exécuter : python scripts/build_column_index.py"
            if total == 0:
                _typed_record("index", {"total_columns": 0, "databases": [], "schemas": [], "status": []})
                return "Index vide (0 colonnes). Exécuter : python scripts/build_column_index.py"
            db_rows = conn.execute(
                "SELECT db, COUNT(*) AS nb,        SUM(CASE WHEN comment_fr != '' OR comment_en != '' THEN 1 ELSE 0 END) AS with_comment FROM column_metadata GROUP BY db ORDER BY db"
            ).fetchall()
            status_rows = conn.execute(
                "SELECT db, schema_name, column_count, comment_count, indexed_at FROM column_index_status ORDER BY db, schema_name"
            ).fetchall()
            schema_rows = conn.execute(
                "SELECT db, schema_name, COUNT(*) AS nb,        SUM(CASE WHEN comment_fr != '' OR comment_en != '' THEN 1 ELSE 0 END) AS with_comment FROM column_metadata GROUP BY db, schema_name ORDER BY nb DESC LIMIT 20"
            ).fetchall()
            _typed_record(
                "index",
                {
                    "total_columns": total,
                    "databases": [dict(row) for row in db_rows],
                    "schemas": [dict(row) for row in schema_rows],
                    "status": [dict(row) for row in status_rows],
                    "schema_listing_limit": 20,
                    "index_age_hours": self.index_age_hours(),
                },
            )
            lines = [
                "=== Statistiques de l'index de colonnes ===",
                "",
                f"Total : {total} colonnes indexées",
                "",
                "--- Par base ---",
            ]
            for r in db_rows:
                pct = round(r["with_comment"] / r["nb"] * 100, 1) if r["nb"] > 0 else 0
                lines.append(
                    f"  {r['db']}: {r['nb']} colonnes, {r['with_comment']} avec commentaire ({pct}%)"
                )
            lines.append("")
            lines.append("--- Top schémas (par nombre de colonnes) ---")
            for r in schema_rows:
                pct = round(r["with_comment"] / r["nb"] * 100, 1) if r["nb"] > 0 else 0
                lines.append(
                    f"  {r['db']}.{r['schema_name']}: {r['nb']} col. ({r['with_comment']} commentées, {pct}%)"
                )
            if status_rows:
                dates = [r["indexed_at"] for r in status_rows if r["indexed_at"]]
                if dates:
                    oldest = min(dates)
                    newest = max(dates)
                    lines.append("")
                    lines.append("--- Construction de l'index (contenu) ---")
                    lines.append(
                        "  indexed_at date le contenu indexé ; consulter methodology.catalog_freshness, si disponible, pour la revalidation du catalogue."
                    )
                    lines.append(f"  Dernière indexation : {newest}")
                    if oldest != newest:
                        lines.append(f"  Plus ancienne : {oldest}")
                    age = self.index_age_hours()
                    if age is not None:
                        lines.append(f"  Âge de l'index : {age:.1f} h")
                    lines.append(f"  Schémas indexés : {len(status_rows)}")
            return "\n".join(lines)
        finally:
            conn.close()

    _DOC_COL_LIMIT = 50

    def has_column(self, db: str, schema: str, table: str, column: str) -> bool:
        """Vérifie si une colonne existe dans l'index pour une table donnée.

        Lookup direct sur l'index ``idx_colmeta_table``. Aucun appel PostgreSQL.

        Args:
            db: Base cible (raw, dwh, dmt).
            schema: Nom du schéma.
            table: Nom de la table.
            column: Nom de la colonne à chercher.

        Returns:
            True si la colonne existe dans l'index, False sinon.
        """
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM column_metadata WHERE db = ? AND schema_name = ? AND table_name = ? AND column_name = ? LIMIT 1",
                (db, schema, table, column),
            ).fetchone()
            return row is not None
        except sqlite3.OperationalError:
            return False
        finally:
            conn.close()

    def get_column_type(self, db: str, schema: str, table: str, column: str) -> str:
        """Return the recorded type for this exact column, without source IO."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT data_type FROM column_metadata WHERE db = ? AND schema_name = ? AND table_name = ? AND column_name = ?",
                (db, schema, table, column),
            ).fetchone()
            return row[0] if row else ""
        finally:
            conn.close()

    def get_table_doc(self, db: str, schema: str, table: str) -> str:
        """Documentation d'une table : commentaire de table + commentaires par colonne.

        Lit le SQLite local (index ``column_metadata``). Aucun appel PostgreSQL.
        Utilisé par ``profile_table`` pour injecter du contexte métier dans les
        résultats de profilage.

        Args:
            db: Base cible (raw, dwh, dmt).
            schema: Nom du schéma.
            table: Nom de la table.

        Returns:
            Bloc texte formaté, ou chaîne vide si la table n'est pas indexée.
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT column_name, comment_fr, comment_en, table_comment FROM column_metadata WHERE db = ? AND schema_name = ? AND table_name = ? ORDER BY ordinal_position",
                (db.lower(), schema, table),
            ).fetchall()
        except sqlite3.OperationalError:
            return ""
        finally:
            conn.close()
        if not rows:
            return ""
        lines = ["--- Documentation (index de colonnes) ---"]
        raw_table_comment = rows[0]["table_comment"] or ""
        if raw_table_comment:
            comment_fr, comment_en = self.parse_bilingual_comment(raw_table_comment)
            if comment_fr:
                lines.append(f"[FR] {comment_fr}")
            if comment_en:
                lines.append(f"[EN] {comment_en}")
            lines.append("")
        documented = [
            (r["column_name"], r["comment_fr"] or "") for r in rows if r["comment_fr"] or r["comment_en"]
        ]
        total_cols = len(rows)
        if documented:
            lines.append(f"Colonnes documentées ({len(documented)}/{total_cols}) :")
            max_name = max((len(name) for name, _ in documented[: self._DOC_COL_LIMIT]))
            for name, cfr in documented[: self._DOC_COL_LIMIT]:
                desc = cfr[:100] + "…" if len(cfr) > 100 else cfr
                lines.append(f"  {name:<{max_name}}  {desc}")
            overflow = len(documented) - self._DOC_COL_LIMIT
            if overflow > 0:
                lines.append(f"  … et {overflow} autres colonnes documentées")
        return "\n".join(lines)

    def get_schema_table_comments(self, db: str, schema: str) -> str:
        """Commentaires des tables d'un schéma (une ligne par table documentée).

        Lit le SQLite local. Utilisé par ``describe_schema`` pour enrichir
        la liste des tables avec leurs descriptions métier.

        Args:
            db: Base cible (raw, dwh, dmt).
            schema: Nom du schéma.

        Returns:
            Bloc texte tabulé, ou chaîne vide si aucun commentaire trouvé.
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT DISTINCT table_name, table_comment FROM column_metadata WHERE db = ? AND schema_name = ?   AND table_comment IS NOT NULL AND table_comment != '' ORDER BY table_name",
                (db.lower(), schema),
            ).fetchall()
        except sqlite3.OperationalError:
            return ""
        finally:
            conn.close()
        if not rows:
            return ""
        lines = []
        max_name = max((len(r["table_name"]) for r in rows))
        for r in rows:
            comment_fr, _ = self.parse_bilingual_comment(r["table_comment"])
            if comment_fr:
                desc = comment_fr[:120] + "…" if len(comment_fr) > 120 else comment_fr
                lines.append(f"  {r['table_name']:<{max_name}}  {desc}")
        if not lines:
            return ""
        return f"{len(lines)} tables documentées sur ce schéma :\n" + "\n".join(lines)

    def index_age_hours(self) -> Optional[float]:
        """Âge de l'indexation la plus récente, en heures.

        L'âge est calculé côté SQLite (``julianday('now')``) et non en Python :
        ``indexed_at`` est écrit avec ``strftime(..., 'now')``, donc en UTC. Le
        comparer à une horloge locale décalerait le résultat du fuseau.

        Returns:
            L'âge en heures, ou ``None`` si l'index n'a jamais été construit
            (table vide) ou si l'horodatage est illisible.
        """
        try:
            conn = self._connect()
        except sqlite3.Error as exc:
            logger.warning("[column_index] Âge de l'index illisible : %s", exc)
            return None
        try:
            row = conn.execute(
                "SELECT (julianday('now') - julianday(MAX(indexed_at))) * 24.0 FROM column_index_status"
            ).fetchone()
        except sqlite3.Error as exc:
            logger.warning("[column_index] Âge de l'index illisible : %s", exc)
            return None
        finally:
            conn.close()
        if not row or row[0] is None:
            return None
        return max(0.0, float(row[0]))

    def is_stale(self, max_age_hours: float = DEFAULT_MAX_AGE_HOURS) -> bool:
        """Indique si l'index mérite d'être reconstruit.

        Args:
            max_age_hours: Seuil d'obsolescence. Une valeur ``<= 0`` force
                le rebuild à chaque appel.

        Returns:
            ``True`` si l'index n'a jamais été construit ou dépasse le seuil.
        """
        if max_age_hours <= 0:
            return True
        age = self.index_age_hours()
        if age is None:
            return True
        return age > max_age_hours

    def _transform_rows(self, db: str, raw_rows: list[tuple]) -> list[tuple]:
        """Transforme les lignes PG brutes en tuples prêts pour SQLite.

        Réutilise les méthodes statiques de la classe (parse_bilingual_comment,
        build_search_text) — même logique que build_column_index.py.
        """
        table_comment_cache: dict[tuple, tuple] = {}
        result = []
        for row in raw_rows:
            (
                table_schema,
                table_name,
                column_name,
                data_type,
                ordinal_position,
                column_comment_raw,
                table_comment_raw,
            ) = row
            comment_fr, comment_en = self.parse_bilingual_comment(column_comment_raw)
            cache_key = (table_schema, table_name)
            if cache_key not in table_comment_cache:
                tbl_fr, tbl_en = self.parse_bilingual_comment(table_comment_raw)
                table_comment_cache[cache_key] = (tbl_fr, tbl_en)
            tbl_comment_fr, tbl_comment_en = table_comment_cache[cache_key]
            search_text = self.build_search_text(
                column_name=column_name,
                table_name=table_name,
                schema_name=table_schema,
                data_type=data_type,
                comment_fr=comment_fr,
                comment_en=comment_en,
                table_comment_fr=tbl_comment_fr,
                table_comment_en=tbl_comment_en,
            )
            result.append(
                (
                    db,
                    table_schema,
                    table_name,
                    column_name,
                    data_type,
                    ordinal_position,
                    column_comment_raw or "",
                    table_comment_raw or "",
                    comment_fr,
                    comment_en,
                    search_text,
                )
            )
        return result

    def _ingest_db(self, db: str, rows: list[tuple]) -> dict:
        """Écrit les métadonnées d'une base dans SQLite (DELETE + INSERT atomique)."""
        conn = self._connect()
        try:
            conn.execute("DELETE FROM column_metadata WHERE db = ?", (db,))
            conn.executemany(
                "INSERT INTO column_metadata (db, schema_name, table_name, column_name, data_type,  ordinal_position, column_comment, table_comment,  comment_fr, comment_en, search_text) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
            comment_count = sum((1 for r in rows if r[8] or r[9]))
            schemas: dict[str, list] = {}
            for r in rows:
                schemas.setdefault(r[1], []).append(r)
            for schema_name, schema_rows in schemas.items():
                s_comments = sum((1 for r in schema_rows if r[8] or r[9]))
                conn.execute(
                    "INSERT OR REPLACE INTO column_index_status (db, schema_name, column_count, comment_count, indexed_at) VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%S', 'now'))",
                    (db, schema_name, len(schema_rows), s_comments),
                )
            conn.commit()
            return {"total": len(rows), "comments": comment_count, "schemas": len(schemas)}
        finally:
            conn.close()

    def _rebuild_fts(self) -> None:
        """Reconstruit l'index FTS5 complet après un DELETE + INSERT massif."""
        conn = self._connect()
        try:
            conn.execute("INSERT INTO column_metadata_fts(column_metadata_fts) VALUES('rebuild')")
            conn.commit()
        finally:
            conn.close()
