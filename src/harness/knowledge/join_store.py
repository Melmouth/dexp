"""Stored column-pair contracts and scored relationship paths."""
import logging
import os
import sqlite3
from harness.persistence import connect, is_postgres
from harness.results.capture import record as _typed_record, failure as _typed_failure
import threading
from collections import defaultdict, deque
from typing import Optional
from harness.telemetry.context import current_actor
from harness.persistence.retry import with_retry
logger = logging.getLogger(__name__)
_SCHEMA_SQL = "\nCREATE TABLE IF NOT EXISTS join_catalog (\n    id              INTEGER PRIMARY KEY AUTOINCREMENT,\n    source_schema   TEXT NOT NULL,\n    source_table    TEXT NOT NULL,\n    source_column   TEXT NOT NULL,\n    target_schema   TEXT NOT NULL,\n    target_table    TEXT NOT NULL,\n    target_column   TEXT NOT NULL,\n    cardinality     TEXT NOT NULL,\n    confidence      REAL NOT NULL DEFAULT 1.0,\n    is_scd2         INTEGER NOT NULL DEFAULT 0,\n    context         TEXT DEFAULT '',\n    notes           TEXT DEFAULT '',\n    source_db       TEXT NOT NULL DEFAULT 'dwh',\n    target_db       TEXT NOT NULL DEFAULT 'dwh',\n    healthy         INTEGER,\n    last_checked_at TEXT,\n    health_details  TEXT DEFAULT '',\n    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),\n    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),\n    UNIQUE(source_schema, source_table, source_column,\n           target_schema, target_table, target_column)\n);\n\nCREATE INDEX IF NOT EXISTS idx_join_source ON join_catalog(source_schema, source_table);\nCREATE INDEX IF NOT EXISTS idx_join_target ON join_catalog(target_schema, target_table);\nCREATE INDEX IF NOT EXISTS idx_join_confidence ON join_catalog(confidence);\n"
_VALID_CARDINALITIES = {'1:1', '1:N', 'N:1', 'N:M'}

_DISPLAY_COLUMNS = ['id', 'source_schema', 'source_table', 'source_column', 'target_schema', 'target_table', 'target_column', 'cardinality', 'confidence', 'is_scd2', 'context', 'notes', 'source_db', 'target_db', 'healthy', 'last_checked_at']
_MIGRATION_COLUMNS = {'source_db': "TEXT NOT NULL DEFAULT 'dwh'", 'target_db': "TEXT NOT NULL DEFAULT 'dwh'", 'healthy': 'INTEGER', 'last_checked_at': 'TEXT', 'health_details': "TEXT DEFAULT ''", 'created_by': "TEXT NOT NULL DEFAULT 'unknown'"}

class JoinCatalog:
    """Gestionnaire du catalogue de jointures SQLite du configured catalogue."""

    def __init__(self, db_path: str, *, sources=None):
        """Initialise le catalogue.

        Args:
            db_path: Chemin vers le fichier SQLite.
                     Le répertoire parent est créé automatiquement.
        """
        self.db_path = str(db_path)
        self.sources = frozenset(sources) if sources is not None else None
        self._local = threading.local()
        self._ensure_db()
        self._migrate_schema()
        self._km_mtime: float = 0.0
        self._join_degree: dict = {}
        self._table_cols: dict = {}
        self._load_path_signals()

    def _ensure_db(self):
        """Crée le schéma et les index. Seed si la table est vide."""
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        conn = self._connect()
        conn.executescript(_SCHEMA_SQL)
        conn.commit()

    def _migrate_schema(self):
        """Ajoute les colonnes de la v1.2 (health check) si absentes.

        Pattern idempotent : vérifie chaque colonne via PRAGMA table_info
        avant d'exécuter ALTER TABLE ADD COLUMN.
        """
        conn = self._connect()
        existing = {row['name'] for row in conn.execute('PRAGMA table_info(join_catalog)').fetchall()}
        for col_name, col_def in _MIGRATION_COLUMNS.items():
            if col_name not in existing:
                try:
                    conn.execute(f'ALTER TABLE join_catalog ADD COLUMN {col_name} {col_def}')
                except sqlite3.OperationalError as exc:
                    if 'duplicate column' not in str(exc).lower():
                        raise
        conn.execute('CREATE INDEX IF NOT EXISTS idx_join_healthy ON join_catalog(healthy)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_join_author ON join_catalog(created_by)')
        conn.commit()

    def _connect(self) -> sqlite3.Connection:
        """Retourne la connexion SQLite persistante du thread courant (thread-local).

        La connexion est créée à la première utilisation et réutilisée pour
        tous les appels suivants dans le même thread. WAL mode activé.
        """
        conn = getattr(self._local, 'conn', None)
        if conn is None:
            conn = connect(self.db_path, timeout=10, check_same_thread=False)
            mode_row = conn.execute('PRAGMA journal_mode=WAL').fetchone()
            mode = (mode_row[0] if mode_row else '').lower()
            if mode != 'wal' and (not getattr(conn, 'is_postgres', False)):
                logger.warning("join_catalog.db : PRAGMA journal_mode=WAL a retourné '%s' au lieu de 'wal' — le fichier est peut-être sur un système de fichiers qui ne supporte pas le WAL (ex. NFS), et la concurrence lecteurs/écrivains en est dégradée.", mode or '?')
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    def _format_rows(self, columns: list, rows: list) -> str:
        """Formate les résultats en tab-separated (cohérent avec mcp_postgres.py).

        Args:
            columns: Liste des noms de colonnes.
            rows: Liste de tuples ou sqlite3.Row.

        Returns:
            Texte avec en-têtes et lignes séparées par des tabulations.
            Les valeurs None sont remplacées par une chaîne vide.
        """
        _typed_record('knowledge_rows', {'columns': list(columns), 'rows': [list(row) for row in rows]})
        if not rows:
            return '\t'.join(columns) + '\n(aucun résultat)'
        lines = ['\t'.join(columns)]
        for row in rows:
            values = []
            for col in columns:
                val = row[col] if isinstance(row, sqlite3.Row) else ''
                values.append(str(val) if val is not None else '')
            lines.append('\t'.join(values))
        return '\n'.join(lines)

    def lookup(self, source_table: str='', target_table: str='', source_schema: str='', target_schema: str='') -> tuple[str, set[tuple[str, str, str]]]:
        """Cherche des jointures par table source et/ou cible.

        La recherche est bidirectionnelle : si seul source_table est fourni,
        il est cherché dans les colonnes source_table ET target_table.
        Le matching est partiel (LIKE %...%).

        Args:
            source_table: Nom (partiel) de la table source.
            target_table: Nom (partiel) de la table cible.
            source_schema: Nom (partiel) du schéma source.
            target_schema: Nom (partiel) du schéma cible.

        Returns:
            Tuple (texte_formaté, tables_impliquées) où tables_impliquées
            est un set de (db, schema, table) pour toutes les tables
            présentes dans les résultats. Vide si aucun résultat.

        Raises:
            ValueError: Si aucun paramètre n'est fourni.
        """
        if not any([source_table, target_table, source_schema, target_schema]):
            raise ValueError('Au moins un paramètre de recherche doit être fourni (source_table, target_table, source_schema, target_schema).')
        conditions = []
        params = []
        if source_table and (not target_table):
            conditions.append('(source_table LIKE ? OR target_table LIKE ?)')
            params.extend([f'%{source_table}%', f'%{source_table}%'])
        else:
            if source_table:
                conditions.append('source_table LIKE ?')
                params.append(f'%{source_table}%')
            if target_table:
                conditions.append('target_table LIKE ?')
                params.append(f'%{target_table}%')
        if source_schema:
            conditions.append('source_schema LIKE ?')
            params.append(f'%{source_schema}%')
        if target_schema:
            conditions.append('target_schema LIKE ?')
            params.append(f'%{target_schema}%')
        where = ' AND '.join(conditions)
        sql = f"SELECT {', '.join(_DISPLAY_COLUMNS)} FROM join_catalog WHERE {where} ORDER BY confidence DESC LIMIT 50"
        conn = self._connect()
        rows = conn.execute(sql, params).fetchall()
        involved_tables: set[tuple[str, str, str]] = set()
        for row in rows:
            involved_tables.add((row['source_db'] or 'dwh', row['source_schema'], row['source_table']))
            involved_tables.add((row['target_db'] or 'dwh', row['target_schema'], row['target_table']))
        return (self._format_rows(_DISPLAY_COLUMNS, rows), involved_tables)

    def add(self, source_schema: str, source_table: str, source_column: str, target_schema: str, target_table: str, target_column: str, cardinality: str, confidence: float=1.0, is_scd2: bool=False, context: str='', notes: str='', source_db: str='dwh', target_db: str='dwh') -> str:
        """Ajoute une jointure au catalogue."""
        if cardinality not in _VALID_CARDINALITIES:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f"Erreur : cardinalité '{cardinality}' invalide. Valeurs acceptées : {', '.join(sorted(_VALID_CARDINALITIES))}"
        if not 0.0 <= confidence <= 5.0:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f'Erreur : confiance {confidence} hors limites. Valeurs acceptées : 0.0 à 5.0'
        valid_dbs = self.sources or {source_db, target_db}
        if source_db not in valid_dbs:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f"Erreur : source_db '{source_db}' invalide. Accepté : {', '.join(sorted(valid_dbs))}"
        if target_db not in valid_dbs:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f"Erreur : target_db '{target_db}' invalide. Accepté : {', '.join(sorted(valid_dbs))}"
        conn = self._connect()

        def _do() -> sqlite3.Cursor:
            cur = conn.execute('INSERT OR IGNORE INTO join_catalog (source_schema, source_table, source_column,  target_schema, target_table, target_column,  cardinality, confidence, is_scd2, context, notes,  source_db, target_db, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (source_schema, source_table, source_column, target_schema, target_table, target_column, cardinality, confidence, int(is_scd2), context, notes, source_db, target_db, current_actor()))
            conn.commit()
            return cur
        cursor = with_retry(_do)
        _typed_record('mutation', {'operation': 'relation_add', 'outcome': 'created' if cursor.rowcount > 0 else 'already_exists', 'id': cursor.lastrowid if cursor.rowcount > 0 else None, 'source': {'db': source_db, 'schema': source_schema, 'table': source_table, 'column': source_column}, 'target': {'db': target_db, 'schema': target_schema, 'table': target_table, 'column': target_column}, 'cardinality': cardinality, 'confidence': confidence, 'is_scd2': is_scd2, 'context': context, 'notes': notes})
        if cursor.rowcount > 0:
            return f'Jointure ajoutée (id={cursor.lastrowid}) : {source_schema}.{source_table}.{source_column} → {target_schema}.{target_table}.{target_column} [{cardinality}]'
        else:
            return f'Jointure déjà existante : {source_schema}.{source_table}.{source_column} → {target_schema}.{target_table}.{target_column}'

    def delete(self, join_id: int) -> str:
        """Supprime une jointure par son ID."""
        conn = self._connect()

        def _do() -> sqlite3.Cursor:
            cur = conn.execute('DELETE FROM join_catalog WHERE id = ?', (join_id,))
            conn.commit()
            return cur
        cursor = with_retry(_do)
        _typed_record('mutation', {'operation': 'relation_delete', 'id': join_id, 'deleted': cursor.rowcount > 0})
        if cursor.rowcount > 0:
            return f'Jointure id={join_id} supprimée.'
        else:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f'Erreur : aucune jointure trouvée avec id={join_id}.'

    def list_all(self, schema: str='', context: str='', min_confidence: float=0.0) -> str:
        """Liste les jointures, filtrées optionnellement."""
        conditions = []
        params = []
        if schema:
            conditions.append('(source_schema = ? OR target_schema = ?)')
            params.extend([schema, schema])
        if context:
            conditions.append("context LIKE '%' || ? || '%'")
            params.append(context)
        if min_confidence > 0:
            conditions.append('confidence >= ?')
            params.append(min_confidence)
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        sql = f"SELECT {', '.join(_DISPLAY_COLUMNS)} FROM join_catalog{where} ORDER BY context, source_schema, source_table LIMIT 200"
        conn = self._connect()
        rows = conn.execute(sql, params).fetchall()
        total = conn.execute(f'SELECT COUNT(*) FROM join_catalog{where}', params).fetchone()[0]
        _typed_record('selection', {'total': total, 'limit': 200, 'truncated': total > len(rows)})
        result = self._format_rows(_DISPLAY_COLUMNS, rows)
        if total > 200:
            result += f'\n... ({total} jointures au total, affichage limité à 200)'
        return result

    def stats(self) -> str:
        """Statistiques du catalogue."""
        conn = self._connect()
        row = conn.execute('SELECT COUNT(*) AS total,        ROUND(AVG(confidence), 2) AS avg_conf,        MIN(confidence) AS min_conf,        MAX(confidence) AS max_conf FROM join_catalog').fetchone()
        total = row['total']
        avg_conf = row['avg_conf']
        min_conf = row['min_conf']
        max_conf = row['max_conf']
        schema_rows = conn.execute('SELECT source_schema, COUNT(*) AS nb FROM join_catalog GROUP BY source_schema ORDER BY nb DESC').fetchall()
        card_rows = conn.execute('SELECT cardinality, COUNT(*) AS nb FROM join_catalog GROUP BY cardinality ORDER BY nb DESC').fetchall()
        lines = [f'=== Statistiques du catalogue de jointures ===', f'', f'Total : {total} jointures', f'Confiance : min={min_conf}, max={max_conf}, moyenne={avg_conf}', f'', f'--- Par schéma source ---']
        for r in schema_rows:
            lines.append(f"  {r['source_schema']}: {r['nb']}")
        lines.append('')
        lines.append('--- Par cardinalité ---')
        for r in card_rows:
            lines.append(f"  {r['cardinality']}: {r['nb']}")
        health_row = conn.execute('SELECT   SUM(CASE WHEN healthy = 1 THEN 1 ELSE 0 END) AS nb_healthy,   SUM(CASE WHEN healthy = 0 THEN 1 ELSE 0 END) AS nb_unhealthy,   SUM(CASE WHEN healthy IS NULL THEN 1 ELSE 0 END) AS nb_unchecked,   MAX(last_checked_at) AS last_check FROM join_catalog').fetchone()
        _typed_record('stats', {'summary': dict(row), 'schemas': [dict(item) for item in schema_rows], 'cardinalities': [dict(item) for item in card_rows], 'health': dict(health_row)})
        lines.append('')
        lines.append('--- Santé ---')
        lines.append(f"  ✓ Healthy: {health_row['nb_healthy'] or 0}")
        lines.append(f"  ✗ Unhealthy: {health_row['nb_unhealthy'] or 0}")
        lines.append(f"  ⊘ Non vérifié: {health_row['nb_unchecked'] or 0}")
        lines.append(f"  Dernière vérification : {health_row['last_check'] or 'jamais'}")
        return '\n'.join(lines)

    def get_joins_for_check(self, schema: str='', context: str='', join_ids: Optional[list]=None) -> list:
        """Récupère les jointures à vérifier sous forme de dicts."""
        conditions = []
        params: list = []
        if join_ids:
            placeholders = ','.join(('?' for _ in join_ids))
            conditions.append(f'id IN ({placeholders})')
            params.extend(join_ids)
        if schema:
            conditions.append('(source_schema = ? OR target_schema = ?)')
            params.extend([schema, schema])
        if context:
            conditions.append("context LIKE '%' || ? || '%'")
            params.append(context)
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        sql = f'SELECT * FROM join_catalog{where} ORDER BY id'
        conn = self._connect()
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def update_health(self, join_id: int, healthy: Optional[bool], health_details: str='', conn: Optional[sqlite3.Connection]=None) -> bool:
        """Met à jour le statut de santé d'une jointure.

        Args:
            join_id: Identifiant de la jointure.
            healthy: True (sain), False (malade), None (non vérifié/skipped).
            health_details: JSON structuré avec le détail des vérifications.
            conn: Connexion SQLite à réutiliser (optionnel). Si None, utilise
                  la connexion thread-local. Permet le batch sans commit intermédiaire.

        Returns:
            True si une ligne a bien été mise à jour, False si ``join_id``
            n'existe plus (ex. supprimée par un ``km_delete`` concurrent
            entre la lecture qui a préparé ce check et cet appel).
        """
        healthy_val = None if healthy is None else int(healthy)
        c = conn if conn is not None else self._connect()

        def _do() -> sqlite3.Cursor:
            cur = c.execute("UPDATE join_catalog SET healthy = ?,     last_checked_at = strftime('%Y-%m-%dT%H:%M:%S', 'now'),     health_details = ?,     updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?", (healthy_val, health_details, join_id))
            if conn is None:
                c.commit()
            return cur
        cursor = with_retry(_do)
        return cursor.rowcount > 0

    def health_summary(self, schema: str='', only_unhealthy: bool=False) -> str:
        """Rapport de santé des jointures à partir des résultats stockés."""
        conditions = []
        params: list = []
        if schema:
            conditions.append('(source_schema = ? OR target_schema = ?)')
            params.extend([schema, schema])
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        conn = self._connect()
        summary = conn.execute(f'SELECT   COUNT(*) AS total,   SUM(CASE WHEN healthy = 1 THEN 1 ELSE 0 END) AS healthy_count,   SUM(CASE WHEN healthy = 0 THEN 1 ELSE 0 END) AS unhealthy_count,   SUM(CASE WHEN healthy IS NULL THEN 1 ELSE 0 END) AS unchecked_count,   MAX(last_checked_at) AS last_check FROM join_catalog{where}', params).fetchone()
        total = summary['total']
        healthy_count = summary['healthy_count'] or 0
        unhealthy_count = summary['unhealthy_count'] or 0
        unchecked_count = summary['unchecked_count'] or 0
        last_check = summary['last_check']
        _typed_record('stats', {'health': dict(summary), 'stored_verification': True})
        lines = ['=== Rapport de santé des jointures ===', '', f"Dernière vérification : {last_check or 'jamais'}", '', f'  ✓ Healthy:   {healthy_count}/{total}', f'  ✗ Unhealthy: {unhealthy_count}/{total}', f'  ⊘ Non vérifié: {unchecked_count}/{total}']
        if unhealthy_count > 0:
            unhealthy_where = f"{where}{(' AND' if conditions else ' WHERE')} healthy = 0"
            rows = conn.execute(f'SELECT id, source_schema, source_table, source_column, target_schema, target_table, target_column, cardinality, health_details FROM join_catalog{unhealthy_where} ORDER BY id', params).fetchall()
            _typed_record('knowledge_rows', {'health': [dict(row) for row in rows]})
            lines.append('')
            lines.append('--- Jointures problématiques ---')
            for row in rows:
                src = f"{row['source_schema']}.{row['source_table']}.{row['source_column']}"
                tgt = f"{row['target_schema']}.{row['target_table']}.{row['target_column']}"
                lines.append(f"id={row['id']}  {src} → {tgt}")
                if row['health_details']:
                    import json
                    try:
                        details = json.loads(row['health_details'])
                        reason = details.get('reason', '')
                        if reason:
                            lines.append(f'       Raison : {reason}')
                        checks = details.get('checks', {})
                        for check_name, check_res in checks.items():
                            if not check_res.get('passed', True):
                                if check_name == 'cardinality':
                                    lines.append(f"       Cardinalité déclarée: {check_res.get('declared')}  Réelle: {check_res.get('actual')}")
                                elif check_name == 'orphans':
                                    rate = check_res.get('rate', 0)
                                    lines.append(f"       Taux d'orphelins: {rate:.1%}")
                                elif check_name == 'existence':
                                    lines.append(f"       {check_res.get('detail', 'Table ou colonne introuvable')}")
                    except (json.JSONDecodeError, TypeError):
                        lines.append(f"       Détails : {row['health_details']}")
        if not only_unhealthy and healthy_count > 0:
            healthy_where = f"{where}{(' AND' if conditions else ' WHERE')} healthy = 1"
            rows = conn.execute(f'SELECT id, source_schema, source_table, source_column, target_schema, target_table, target_column FROM join_catalog{healthy_where} ORDER BY id', params).fetchall()
            _typed_record('knowledge_rows', {'health': [dict(row) for row in rows]})
            lines.append('')
            lines.append(f'--- Jointures saines ({healthy_count}) ---')
            for row in rows:
                src = f"{row['source_schema']}.{row['source_table']}.{row['source_column']}"
                tgt = f"{row['target_schema']}.{row['target_table']}.{row['target_column']}"
                lines.append(f"id={row['id']}  {src} → {tgt}")
        return '\n'.join(lines)

    def compact_summary(self, table: str, schema: str='', limit: int=10) -> str:
        """Résumé compact des jointures KM pour une table (enrichissement inline).

        Retourne les top N jointures triées par confiance, avec compteurs
        de santé agrégés. Conçu pour être injecté dans ``profile_table``
        sans risque d'overflow.

        Args:
            table: Nom exact de la table (match exact, pas LIKE).
            schema: Filtre schéma optionnel (match exact).
            limit: Nombre max de jointures affichées (défaut 10).

        Returns:
            Bloc texte formaté, ou chaîne vide si aucune jointure trouvée.
        """
        conn = self._connect()
        conditions = ["(source_table = ? AND (source_schema = ? OR ? = ''))", "(target_table = ? AND (target_schema = ? OR ? = ''))"]
        where = ' OR '.join(conditions)
        params = (table, schema, schema, table, schema, schema)
        rows = conn.execute(f'SELECT source_schema, source_table, source_column,        target_schema, target_table, target_column,        cardinality, confidence, healthy FROM join_catalog WHERE {where} ORDER BY confidence DESC', params).fetchall()
        if not rows:
            return ''
        total = len(rows)
        healthy = sum((1 for r in rows if r['healthy'] == 1))
        unhealthy = sum((1 for r in rows if r['healthy'] == 0))
        unchecked = total - healthy - unhealthy
        health_parts = []
        if healthy:
            health_parts.append(f'{healthy} ✓ healthy')
        if unhealthy:
            health_parts.append(f'{unhealthy} ✗ unhealthy')
        if unchecked:
            health_parts.append(f'{unchecked} ⊘ non vérifiées')
        health_str = ', '.join(health_parts)
        lines = ['--- Jointures connues (catalogue KM) ---', f'{total} jointures ({health_str})', '', f'Top {min(limit, total)} par confiance :']
        display_rows = rows[:limit]
        for r in display_rows:
            if r['source_table'] == table and (not schema or r['source_schema'] == schema):
                col = r['source_column']
                peer = f"{r['target_schema']}.{r['target_table']}.{r['target_column']}"
                arrow = '→'
                card = r['cardinality']
            else:
                col = r['target_column']
                peer = f"{r['source_schema']}.{r['source_table']}.{r['source_column']}"
                arrow = '←'
                card = self._flip_cardinality(r['cardinality'])
            if r['healthy'] == 1:
                health = '✓'
            elif r['healthy'] == 0:
                health = '✗'
            else:
                health = '⊘'
            conf = f"★{r['confidence']:.1f}"
            lines.append(f'  {conf}  {col:<25} {arrow} {peer:<50} {card}  {health}')
        overflow = total - limit
        if overflow > 0:
            lines.append('')
            lines.append(f'→ {overflow} autres jointures. Appeler km_lookup(source_table="{table}") pour la liste complète.')
        return '\n'.join(lines)

    @staticmethod
    def _flip_cardinality(card: str) -> str:
        """Inverse la cardinalité (1:N → N:1, etc.)."""
        parts = card.split(':')
        return f'{parts[1]}:{parts[0]}' if len(parts) == 2 else card

    @staticmethod
    def _compose_cardinalities(cardinalities: list) -> str:
        """Compose une liste de cardinalités (approche conservative)."""
        has_left_n = any((c.split(':')[0] == 'N' for c in cardinalities))
        has_right_n = any((c.split(':')[1] == 'N' for c in cardinalities))
        left = 'N' if has_left_n else '1'
        right = 'N' if has_right_n else '1'
        return f'{left}:{right}'

    def _load_path_signals(self) -> None:
        """Charge les signaux de scoring des chemins depuis la BDD SQLite.

        Deux dicts pré-calculés :
        - _join_degree : nombre total de jointures (source+target) par table
        - _table_cols  : nombre de colonnes par table (pour la détection bridge/fat)

        Invalidation : rechargé si le mtime de la BDD a changé.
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
        conn = self._connect()
        try:
            jd: dict = {}
            for row in conn.execute('SELECT schema_name, table_name, COUNT(*) as degree FROM (  SELECT source_schema AS schema_name, source_table AS table_name FROM join_catalog  UNION ALL  SELECT target_schema, target_table FROM join_catalog) GROUP BY schema_name, table_name'):
                jd[row['schema_name'], row['table_name']] = row['degree']
            self._join_degree = jd
            tc: dict = {}
            try:
                for row in conn.execute("SELECT schema_name, table_name, COUNT(*) AS cols FROM column_metadata GROUP BY schema_name, table_name"):
                    tc[row['schema_name'], row['table_name']] = row['cols']
            except sqlite3.OperationalError:
                pass
            self._table_cols = tc
        except Exception:
            pass

    def _path_quality(self, path: list, start_node: tuple, end_node: tuple) -> float:
        """Score de qualité d'un chemin BFS.

        path : liste de (edge_dict, is_forward) — chaque hop du BFS.
        start_node : (schema, table) source.
        end_node : (schema, table) destination.

        Retourne un score flottant (plus élevé = meilleur chemin).
        """
        if not path:
            return 0.0
        src_schema, src_table = start_node
        tgt_schema, tgt_table = end_node
        endpoint_schemas = {src_schema, tgt_schema}
        km_entity_names = set()
        for s, t in self._join_degree:
            km_entity_names.add(t)
        intermediates = []
        current = start_node
        for edge, is_forward in path:
            if is_forward:
                nxt = (edge['target_schema'], edge['target_table'])
            else:
                nxt = (edge['source_schema'], edge['source_table'])
            if nxt != end_node:
                intermediates.append(nxt)
            current = nxt
        if not intermediates:
            min_conf = min((e['confidence'] for e, _ in path))
            return 50 + min_conf * 5
        node_scores = []
        for ischema, itable in intermediates:
            cols = self._table_cols.get((ischema, itable), 30)
            ns = 0.0
            parts = itable.split('_')
            bridge_match = False
            if len(parts) >= 2:
                for i in range(1, len(parts)):
                    left = '_'.join(parts[:i])
                    right = '_'.join(parts[i:])
                    if left in km_entity_names and right in km_entity_names:
                        bridge_match = True
                        break
            if bridge_match:
                ns += 30
            if ischema in endpoint_schemas:
                ns += 10
            else:
                ns -= 15
            ns += max(0, 15 - cols / 10)
            if itable.startswith('d_'):
                ns -= 20
            if cols > 50:
                ns -= 10
            node_scores.append(ns)
        avg_quality = sum(node_scores) / len(node_scores)
        min_conf = min((e['confidence'] for e, _ in path))
        score = avg_quality + min_conf * 5 - len(path) * 3
        return score

    def find_path(self, source_table: str, target_table: str, source_schema: str='', target_schema: str='', max_depth: int=4, min_confidence: float=0.0) -> tuple[str, set[tuple[str, str, str]], set[tuple[str, str, str, str]]]:
        """Trouve les chemins de jointure entre deux tables via BFS.

        Returns:
            Tuple (texte_formaté, tables_traversées, colonnes_traversées) :
            - tables : set de (db, schema, table) pour annotations table + schema
            - colonnes : set de (db, schema, table, column) pour annotations column
            Vides en cas d'erreur.
        """
        _empty_t: set[tuple[str, str, str]] = set()
        _empty_c: set[tuple[str, str, str, str]] = set()
        if not source_table or not target_table:
            _typed_failure('invalid_knowledge_operation', 'A path requires source and target tables.')
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return ('Erreur : source_table et target_table sont requis.', _empty_t, _empty_c)
        if source_table == target_table and source_schema == target_schema:
            _typed_failure('invalid_knowledge_operation', 'A path requires distinct source and target objects.')
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return ('Erreur : source_table et target_table sont identiques.', _empty_t, _empty_c)
        requested_depth = max_depth
        max_depth = min(max(max_depth, 1), 6)
        max_results = 10
        conn = self._connect()
        query = 'SELECT * FROM join_catalog'
        params: list = []
        if min_confidence > 0:
            query += ' WHERE confidence >= ?'
            params.append(min_confidence)
        edges = conn.execute(query, params).fetchall()
        if not edges:
            _typed_record('paths', {'paths': [], 'max_depth': max_depth, 'limit': max_results})
            return ('Aucune jointure dans le catalogue.', _empty_t, _empty_c)
        identities = defaultdict(set)
        for edge in edges:
            for side in ('source', 'target'):
                identities[(edge[side + '_schema'], edge[side + '_table'])].add(edge[side + '_db'])
        if any(len(sources) > 1 for sources in identities.values()):
            _typed_failure('ambiguous_resource', 'Use resource-qualified endpoints to distinguish same-named tables across sources.')
            return ('Ambiguous resource identities.', _empty_t, _empty_c)
        graph: dict = defaultdict(list)
        all_nodes: set = set()
        for edge in edges:
            src_node = (edge['source_schema'], edge['source_table'])
            tgt_node = (edge['target_schema'], edge['target_table'])
            all_nodes.add(src_node)
            all_nodes.add(tgt_node)
            graph[src_node].append((tgt_node, edge, True))
            graph[tgt_node].append((src_node, edge, False))
        if source_schema:
            start_nodes = {(source_schema, source_table)} & all_nodes
        else:
            start_nodes = {n for n in all_nodes if n[1] == source_table}
        if target_schema:
            end_nodes = {(target_schema, target_table)} & all_nodes
        else:
            end_nodes = {n for n in all_nodes if n[1] == target_table}
        src_label = f'{source_schema}.{source_table}' if source_schema else source_table
        tgt_label = f'{target_schema}.{target_table}' if target_schema else target_table
        if not start_nodes:
            _typed_failure('knowledge_object_not_found', 'The source table is absent from the relationship catalog.')
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return (f"Erreur : table '{src_label}' introuvable dans le catalogue.", _empty_t, _empty_c)
        if not end_nodes:
            _typed_failure('knowledge_object_not_found', 'The target table is absent from the relationship catalog.')
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return (f"Erreur : table '{tgt_label}' introuvable dans le catalogue.", _empty_t, _empty_c)
        self._load_path_signals()
        max_candidates = 50
        raw_results: list = []
        queue: deque = deque()
        for start in start_nodes:
            queue.append((start, start, [], frozenset([start])))
        while queue and len(raw_results) < max_candidates:
            current, origin, path, visited = queue.popleft()
            if len(path) > max_depth:
                continue
            if current in end_nodes and len(path) > 0:
                raw_results.append((origin, current, path))
                continue
            if len(path) == max_depth:
                continue
            for neighbor, edge, is_forward in graph[current]:
                if neighbor not in visited:
                    queue.append((neighbor, origin, path + [(edge, is_forward)], visited | frozenset([neighbor])))
        if not raw_results:
            _typed_record('paths', {'paths': [], 'candidate_count': 0, 'max_depth': max_depth, 'requested_depth': requested_depth, 'limit': max_results, 'truncated': False})
            return (f'Aucun chemin trouvé entre {src_label} et {tgt_label} (profondeur max={max_depth}, confiance min={min_confidence}).', _empty_t, _empty_c)
        scored = []
        for origin, end, path in raw_results:
            q = self._path_quality(path, origin, end)
            scored.append((q, origin, end, path))
        scored.sort(key=lambda x: -x[0])
        top_results = scored[:max_results]
        _typed_record('paths', {'paths': [{'score': score, 'source': list(origin), 'target': list(end), 'edges': [{'relation': dict(edge), 'forward': forward} for edge, forward in path]} for score, origin, end, path in top_results], 'candidate_count': len(raw_results), 'max_depth': max_depth, 'requested_depth': requested_depth, 'limit': max_results, 'truncated': bool(queue) or len(scored) > max_results})
        involved_tables: set[tuple[str, str, str]] = set()
        involved_columns: set[tuple[str, str, str, str]] = set()
        for _, _, _, path in top_results:
            for edge, _ in path:
                src_db = edge['source_db'] or 'dwh'
                tgt_db = edge['target_db'] or 'dwh'
                involved_tables.add((src_db, edge['source_schema'], edge['source_table']))
                involved_tables.add((tgt_db, edge['target_schema'], edge['target_table']))
                involved_columns.add((src_db, edge['source_schema'], edge['source_table'], edge['source_column']))
                involved_columns.add((tgt_db, edge['target_schema'], edge['target_table'], edge['target_column']))
        lines = [f'=== Chemins de jointure : {src_label} → {tgt_label} ===']
        for idx, (quality, origin, end, path) in enumerate(top_results, 1):
            cardinalities = []
            min_conf = min((e['confidence'] for e, _ in path))
            hop_lines = []
            for hop_idx, (edge, is_forward) in enumerate(path, 1):
                if is_forward:
                    src_d = f"{edge['source_schema']}.{edge['source_table']}.{edge['source_column']}"
                    tgt_d = f"{edge['target_schema']}.{edge['target_table']}.{edge['target_column']}"
                    card = edge['cardinality']
                else:
                    src_d = f"{edge['target_schema']}.{edge['target_table']}.{edge['target_column']}"
                    tgt_d = f"{edge['source_schema']}.{edge['source_table']}.{edge['source_column']}"
                    card = self._flip_cardinality(edge['cardinality'])
                cardinalities.append(card)
                scd2 = 'oui' if edge['is_scd2'] else 'non'
                hop_lines.append(f"  {hop_idx}. {src_d} → {tgt_d}  [{card}]  conf={edge['confidence']}/5 (déclarée)  {_etat_mesure(edge)}  scd2={scd2}")
            composed = self._compose_cardinalities(cardinalities)
            hops = len(path)
            lines.append('')
            lines.append(f"--- Chemin {idx} ({hops} hop{('s' if hops > 1 else '')}, cardinalité composée={composed}) ---")
            lines.append(f'    {_fiabilite_du_chemin(path)}')
            lines.append(f"    Confiance déclarée : min {min_conf:.2f}/5 sur les hops — chiffre saisi à l'inscription, pas une mesure.")
            lines.append(f"    Score de classement : {quality:.1f} — heuristique de forme (nommage des tables intermédiaires, longueur du chemin) servant à ORDONNER les chemins entre eux. Ce n'est ni une probabilité, ni une fiabilité.")
            lines.extend(hop_lines)
        lines.append('')
        nb = len(top_results)
        lines.append(f"({nb} chemin{('s' if nb > 1 else '')} trouvé{('s' if nb > 1 else '')} sur {len(raw_results)} candidat{('s' if len(raw_results) > 1 else '')}, profondeur max={max_depth}, confiance min={min_confidence})")
        if queue:
            lines.append('Recherche partielle : la limite historique de 50 chemins candidats a été atteinte. Le classement porte uniquement sur les chemins examinés ; des alternatives peuvent rester à explorer.')
        if requested_depth != max_depth:
            lines.append(f'Profondeur demandée={requested_depth}, profondeur effective={max_depth} (plage historique prise en charge : 1 à 6).')
        return ('\n'.join(lines), involved_tables, involved_columns)

def _age_en_jours(horodatage) -> float | None:
    """Âge d'un horodatage ISO, en jours. ``None`` si illisible ou absent."""
    if not horodatage:
        return None
    from datetime import datetime
    try:
        dt = datetime.fromisoformat(str(horodatage).replace('Z', ''))
    except (ValueError, TypeError):
        return None
    return (datetime.now() - dt).total_seconds() / 86400.0

def _etat_mesure(edge) -> str:
    """État VÉRIFIÉ d'une jointure, avec l'âge de la vérification.

    `confidence` est un chiffre saisi à l'inscription, que rien ne relie à
    une mesure : le healthcheck ne l'écrit jamais. Une jointure mesurée à
    60 % d'orphelins garde la confiance qu'on lui a donnée. Les deux axes
    sont donc affichés séparément, et celui-ci est le seul adossé à une
    vérification.

    L'âge compte autant que le verdict : « sain » date du dernier contrôle,
    pas de maintenant.
    """
    try:
        sante = edge['healthy']
    except (KeyError, IndexError, TypeError):
        sante = None
    try:
        quand = edge['last_checked_at']
    except (KeyError, IndexError, TypeError):
        quand = None
    if sante is None:
        return 'jamais vérifiée'
    etat = 'sain' if sante == 1 else 'DÉFAILLANT'
    jours = _age_en_jours(quand)
    if jours is None:
        return f'{etat} (date de vérification inconnue)'
    return f'{etat} depuis {jours:.0f} j'

def _fiabilite_du_chemin(path) -> str:
    """Fiabilité composée le long d'un chemin, et non prise au minimum.

    `min()` donnait le même chiffre à un saut unique et à quatre sauts de
    même qualité, alors que la probabilité qu'un chemin tienne décroît avec
    sa longueur. La composition est ici un simple décompte : combien de
    hops sont vérifiés, combien sont sains. Un chemin ne vaut pas mieux que
    son maillon le plus faible, et un maillon non vérifié rend le chemin
    non vérifié — pas « probablement bon ».
    """
    total = len(path)
    verifies = 0
    sains = 0
    for edge, _ in path:
        try:
            sante = edge['healthy']
        except (KeyError, IndexError, TypeError):
            sante = None
        if sante is None:
            continue
        verifies += 1
        if sante == 1:
            sains += 1
    if verifies == 0:
        return f"Fiabilité mesurée : AUCUN des {total} hop(s) n'a été vérifié — ce chemin n'est pas validé, il est seulement déclaré."
    if verifies < total:
        return f'Fiabilité mesurée : {sains}/{verifies} hop(s) sains, mais {total - verifies} hop(s) sur {total} jamais vérifié(s) — le chemin dans son ensemble reste non validé.'
    if sains == total:
        return f'Fiabilité mesurée : les {total} hop(s) sont vérifiés et sains.'
    return f'Fiabilité mesurée : {total - sains} hop(s) DÉFAILLANT(S) sur {total} — ne pas agréger sur ce chemin.'
