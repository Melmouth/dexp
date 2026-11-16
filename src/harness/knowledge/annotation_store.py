"""Persistent annotation storage and ranked scoped lookup."""
import logging
import os
import sqlite3
from harness.persistence import connect
from harness.results.capture import record as _typed_record, failure as _typed_failure, unavailable as _typed_unavailable
import threading
from typing import Optional
from harness.telemetry.context import current_actor
from harness.persistence.retry import with_retry
logger = logging.getLogger(__name__)
VALID_SCOPES = frozenset({'schema', 'table', 'column'})
VALID_CATEGORIES = frozenset({'warning', 'rule', 'deprecation', 'alias', 'tip', 'correction'})
VALID_SOURCES = frozenset({'user', 'audit', 'auto'})

_CATEGORY_PRIORITY = {'deprecation': 0, 'warning': 1, 'rule': 2, 'correction': 3, 'tip': 4, 'alias': 5}
_CATEGORY_ICONS = {'deprecation': '🚫 DEPREC.', 'warning': '⚠ WARNING', 'rule': '📋 RULE', 'correction': '🔧 CORRECT.', 'tip': '💡 TIP', 'alias': '📖 ALIAS'}
_CAP_PER_CATEGORY = 5

def _select_top_per_category(rows: list, cap_per_cat: int=_CAP_PER_CATEGORY, sort_key=None) -> tuple[list, int]:
    """Sélectionne les top-N annotations par catégorie (max 6×N = 30).

    Garantit qu'aucune catégorie n'est masquée par une autre plus
    prioritaire. Chaque catégorie présente dans ``rows`` obtient jusqu'à
    ``cap_per_cat`` entrées, triées par ``sort_key``.

    Args:
        rows: Annotations brutes (sqlite3.Row).
        cap_per_cat: Max par catégorie (défaut 5).
        sort_key: Fonction de tri (défaut ``_CATEGORY_PRIORITY`` + confirmations).

    Returns:
        (selected, overflow) — les annotations retenues (triées globalement)
        et le nombre total d'annotations non affichées.
    """
    if sort_key is None:
        sort_key = AnnotationStore._sort_key
    by_cat: dict[str, list] = {}
    for r in rows:
        by_cat.setdefault(r['category'], []).append(r)
    selected = []
    overflow = 0
    for cat in sorted(by_cat, key=lambda c: _CATEGORY_PRIORITY.get(c, 99)):
        cat_rows = sorted(by_cat[cat], key=sort_key)
        selected.extend(cat_rows[:cap_per_cat])
        overflow += max(0, len(cat_rows) - cap_per_cat)
    selected.sort(key=sort_key)
    return (selected, overflow)
_SEARCH_TEXT_EXPR = "category || ' ' || content || ' ' || schema_name || ' ' || table_name || ' ' || column_name"
_SCHEMA_SQL = "\nCREATE TABLE IF NOT EXISTS data_annotations (\n    id              INTEGER PRIMARY KEY AUTOINCREMENT,\n    scope           TEXT NOT NULL CHECK(scope IN ('schema','table','column')),\n    db              TEXT NOT NULL,\n    schema_name     TEXT NOT NULL,\n    table_name      TEXT NOT NULL DEFAULT '',\n    column_name     TEXT NOT NULL DEFAULT '',\n    category        TEXT NOT NULL CHECK(category IN ('warning','rule','deprecation','alias','tip','correction')),\n    content         TEXT NOT NULL,\n    source          TEXT NOT NULL DEFAULT 'user' CHECK(source IN ('user','audit','auto')),\n    confirmations   INTEGER NOT NULL DEFAULT 1,\n    confirmed_by    TEXT NOT NULL DEFAULT '',\n    active          INTEGER NOT NULL DEFAULT 1,\n    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now')),\n    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now')),\n    search_text     TEXT GENERATED ALWAYS AS (\n                        category || ' ' || content || ' ' || schema_name\n                        || ' ' || table_name || ' ' || column_name\n                    ) VIRTUAL,\n    UNIQUE(db, schema_name, table_name, column_name, category, content)\n);\n\nCREATE INDEX IF NOT EXISTS idx_annot_table\n    ON data_annotations(db, schema_name, table_name, active);\nCREATE INDEX IF NOT EXISTS idx_annot_schema\n    ON data_annotations(db, schema_name, active);\n"
_FTS_SQL = "\nCREATE VIRTUAL TABLE IF NOT EXISTS data_annotations_fts USING fts5(\n    search_text,\n    content='data_annotations',\n    content_rowid='id',\n    tokenize='unicode61 remove_diacritics 2'\n);\n"
_TRIGGER_AI = '\nCREATE TRIGGER IF NOT EXISTS annot_fts_ai AFTER INSERT ON data_annotations BEGIN\n    INSERT INTO data_annotations_fts(rowid, search_text)\n    VALUES (new.id, new.search_text);\nEND;\n'
_TRIGGER_AD = "\nCREATE TRIGGER IF NOT EXISTS annot_fts_ad AFTER DELETE ON data_annotations BEGIN\n    INSERT INTO data_annotations_fts(data_annotations_fts, rowid, search_text)\n    VALUES('delete', old.id, old.search_text);\nEND;\n"
_TRIGGER_AU = "\nCREATE TRIGGER IF NOT EXISTS annot_fts_au AFTER UPDATE ON data_annotations BEGIN\n    INSERT INTO data_annotations_fts(data_annotations_fts, rowid, search_text)\n    VALUES('delete', old.id, old.search_text);\n    INSERT INTO data_annotations_fts(rowid, search_text)\n    VALUES (new.id, new.search_text);\nEND;\n"

class AnnotationStore:
    """Stockage et recherche d'annotations métier sur le configured catalogue.

    Architecture calquée sur ``JoinCatalog`` : connexion thread-local,
    même fichier SQLite, même patterns de validation et de formatage.
    """

    def __init__(self, db_path: str, *, sources=None):
        self.db_path = str(db_path)
        self.sources = frozenset(sources) if sources is not None else None
        self._local = threading.local()
        self._ensure_schema()
    _MIGRATION_COLUMNS = {'created_by': "TEXT NOT NULL DEFAULT 'unknown'"}

    def _ensure_schema(self):
        """Crée les tables, l'index FTS5 et les triggers si absents."""
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        conn = self._connect()
        conn.executescript(_SCHEMA_SQL)
        conn.execute(_FTS_SQL)
        conn.execute(_TRIGGER_AI)
        conn.execute(_TRIGGER_AD)
        conn.execute(_TRIGGER_AU)
        conn.commit()
        self._migrate_schema()

    def _migrate_schema(self):
        """Ajoute les colonnes de migration si absentes.

        Pattern idempotent : vérifie chaque colonne via PRAGMA table_info
        avant d'exécuter ALTER TABLE ADD COLUMN.
        """
        conn = self._connect()
        existing = {row['name'] for row in conn.execute('PRAGMA table_info(data_annotations)').fetchall()}
        for col_name, col_def in self._MIGRATION_COLUMNS.items():
            if col_name not in existing:
                try:
                    conn.execute(f'ALTER TABLE data_annotations ADD COLUMN {col_name} {col_def}')
                except sqlite3.OperationalError as exc:
                    if 'duplicate column' not in str(exc).lower():
                        raise
        conn.execute('CREATE INDEX IF NOT EXISTS idx_annot_author ON data_annotations(created_by)')
        conn.commit()
        self._migrate_search_text(conn)

    def _migrate_search_text(self, conn: sqlite3.Connection) -> bool:
        """Rend l'index FTS réparable sur une base antérieure.

        Historique : l'index se déclarait ``content='data_annotations'`` alors
        que ``search_text`` n'existait pas dans la table — la concaténation
        n'était produite que par les triggers. La recherche fonctionnait, parce
        qu'elle ne passe que par ``MATCH``, ``bm25()`` et une jointure sur
        rowid, qui ne relisent jamais la colonne de contenu. Mais ``'rebuild'``
        et ``count(*)`` échouaient sur ``no such column: T.search_text`` : si
        l'index dérivait un jour de la table, rien ne permettait de le
        reconstruire.

        La migration ajoute la colonne générée, puis reconstruit l'index depuis
        la table. Idempotente : ne fait rien si la colonne est déjà là.

        Returns:
            True si la migration a été appliquée, False si elle était inutile.
        """
        cols = {row['name'] for row in conn.execute('PRAGMA table_xinfo(data_annotations)').fetchall()}
        if 'search_text' in cols:
            return False
        try:
            conn.execute(f'ALTER TABLE data_annotations ADD COLUMN search_text TEXT GENERATED ALWAYS AS ({_SEARCH_TEXT_EXPR}) VIRTUAL')
        except sqlite3.OperationalError as exc:
            if 'duplicate column' in str(exc).lower():
                return False
            raise
        conn.execute('DROP TABLE IF EXISTS data_annotations_fts')
        conn.execute(_FTS_SQL)
        conn.execute("INSERT INTO data_annotations_fts(data_annotations_fts) VALUES('rebuild')")
        for name in ('annot_fts_ai', 'annot_fts_ad', 'annot_fts_au'):
            conn.execute(f'DROP TRIGGER IF EXISTS {name}')
        for trigger in (_TRIGGER_AI, _TRIGGER_AD, _TRIGGER_AU):
            conn.execute(trigger)
        conn.commit()
        return True

    def _connect(self) -> sqlite3.Connection:
        """Connexion SQLite thread-local persistante (pattern JoinCatalog)."""
        conn = getattr(self._local, 'conn', None)
        if conn is None:
            conn = connect(self.db_path, timeout=10, check_same_thread=False)
            mode_row = conn.execute('PRAGMA journal_mode=WAL').fetchone()
            mode = (mode_row[0] if mode_row else '').lower()
            if mode != 'wal' and (not getattr(conn, 'is_postgres', False)):
                logger.warning("join_catalog.db (annotations) : PRAGMA journal_mode=WAL a retourné '%s' au lieu de 'wal' — concurrence lecteurs/écrivains dégradée.", mode or '?')
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    @staticmethod
    def _sort_key(row) -> tuple:
        """Clé de tri : catégorie (priorité) → confirmations desc."""
        return (_CATEGORY_PRIORITY.get(row['category'], 99), -row['confirmations'])

    def _format_annotation(self, row) -> str:
        """Formate une annotation sur une ligne compacte."""
        icon = _CATEGORY_ICONS.get(row['category'], '•')
        conf = f"(×{row['confirmations']})" if row['confirmations'] > 1 else ''
        scope_tag = ''
        if row['scope'] == 'column' and row['column_name']:
            scope_tag = f"[{row['column_name']}] "
        return f"  {icon:<14} {scope_tag}{row['content']} {conf}".rstrip()

    def add(self, scope: str, db: str, schema_name: str, category: str, content: str, table_name: str='', column_name: str='', source: str='user') -> str:
        """Ajouter une annotation métier.

        Args:
            scope: 'schema', 'table' ou 'column'.
            db: Base cible ('raw', 'dwh', 'dmt').
            schema_name: Nom du schéma.
            category: 'warning', 'rule', 'deprecation', 'alias', 'tip', 'correction'.
            content: Texte de l'annotation.
            table_name: Nom de la table (requis si scope='table' ou 'column').
            column_name: Nom de la colonne (requis si scope='column').
            source: 'user', 'audit' ou 'auto'.

        Returns:
            Message de confirmation ou d'erreur.
        """
        if scope not in VALID_SCOPES:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f"Erreur : scope invalide '{scope}'. Valeurs : {', '.join(sorted(VALID_SCOPES))}"
        if self.sources is not None and db not in self.sources:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f"Erreur : db invalide '{db}'. Valeurs : {', '.join(sorted(self.sources))}"
        if category not in VALID_CATEGORIES:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f"Erreur : category invalide '{category}'. Valeurs : {', '.join(sorted(VALID_CATEGORIES))}"
        if source not in VALID_SOURCES:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f"Erreur : source invalide '{source}'. Valeurs : {', '.join(sorted(VALID_SOURCES))}"
        if not content or not content.strip():
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return 'Erreur : content ne peut pas être vide.'
        if scope == 'table' and (not table_name):
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return "Erreur : table_name requis pour scope='table'."
        if scope == 'column' and (not table_name or not column_name):
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return "Erreur : table_name et column_name requis pour scope='column'."
        if scope == 'schema':
            table_name = ''
            column_name = ''
        if scope == 'table':
            column_name = ''
        content = content.strip()
        conn = self._connect()
        existing = conn.execute('SELECT id, content, confirmations FROM data_annotations WHERE db = ? AND schema_name = ? AND table_name = ?   AND column_name = ? AND category = ? AND active = 1', (db, schema_name, table_name, column_name, category)).fetchone()
        if existing:
            if existing['content'] == content:
                _typed_record('mutation', {'operation': 'annotation_add', 'outcome': 'already_exists', 'id': existing['id'], 'confirmations': existing['confirmations']})
                return f"Annotation déjà existante (id={existing['id']}, {existing['confirmations']} confirmations). Utiliser doc_confirm({existing['id']}) pour confirmer."

        def _do() -> sqlite3.Cursor:
            cur = conn.execute('INSERT OR IGNORE INTO data_annotations (scope, db, schema_name, table_name, column_name, category, content, source, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', (scope, db, schema_name, table_name, column_name, category, content, source, current_actor()))
            conn.commit()
            return cur
        cursor = with_retry(_do)
        _typed_record('mutation', {'operation': 'annotation_add', 'outcome': 'created' if cursor.rowcount > 0 else 'unchanged', 'id': cursor.lastrowid if cursor.rowcount > 0 else None, 'scope': scope, 'db': db, 'schema': schema_name, 'table': table_name, 'column': column_name, 'category': category, 'content': content, 'source': source})
        if cursor.rowcount > 0:
            obj = f'{db}.{schema_name}'
            if table_name:
                obj += f'.{table_name}'
            if column_name:
                obj += f'.{column_name}'
            return f'✅ Annotation ajoutée (id={cursor.lastrowid}) : [{category}] sur {obj}\nContenu : {content}'
        _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
        return 'Erreur : annotation non ajoutée (doublon exact détecté).'

    def confirm(self, annotation_id: int, confirmed_by: str='') -> str:
        """Confirmer une annotation existante (+1 vote de confiance).

        Args:
            annotation_id: ID de l'annotation à confirmer.
            confirmed_by: Identifiant optionnel du confirmateur.

        Returns:
            Message de confirmation avec le nouveau score.
        """
        conn = self._connect()

        def _do() -> Optional[sqlite3.Row]:
            row = conn.execute('SELECT id, confirmations, confirmed_by, content, category FROM data_annotations WHERE id = ? AND active = 1', (annotation_id,)).fetchone()
            if not row:
                return None
            existing_by = row['confirmed_by']
            if confirmed_by:
                new_by = f'{existing_by},{confirmed_by}' if existing_by else confirmed_by
            else:
                new_by = existing_by
            conn.execute("UPDATE data_annotations SET confirmations = confirmations + 1, confirmed_by = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%S','now') WHERE id = ? AND active = 1", (new_by, annotation_id))
            conn.commit()
            return conn.execute('SELECT confirmations, category, content FROM data_annotations WHERE id = ?', (annotation_id,)).fetchone()
        result = with_retry(_do)
        if result is None:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f'Erreur : aucune annotation active avec id={annotation_id}.'
        _typed_record('mutation', {'operation': 'annotation_confirm', 'id': annotation_id, 'confirmations': result['confirmations'], 'category': result['category'], 'content': result['content']})
        return f"✅ Annotation id={annotation_id} confirmée ({result['confirmations']} confirmations).\n[{result['category']}] {result['content']}"

    def delete(self, annotation_id: int) -> str:
        """Supprimer une annotation par son identifiant.

        Args:
            annotation_id: ID de l'annotation à supprimer.

        Returns:
            Message de confirmation ou d'erreur.
        """
        conn = self._connect()

        def _do() -> sqlite3.Cursor:
            cur = conn.execute('DELETE FROM data_annotations WHERE id = ?', (annotation_id,))
            conn.commit()
            return cur
        cursor = with_retry(_do)
        _typed_record('mutation', {'operation': 'annotation_delete', 'id': annotation_id, 'deleted': cursor.rowcount > 0})
        if cursor.rowcount > 0:
            return f'Annotation id={annotation_id} supprimée.'
        _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
        return f'Erreur : aucune annotation trouvée avec id={annotation_id}.'

    def lookup(self, db: str, schema_name: str, table_name: str='', column_name: str='') -> str:
        """Annotations actives pour un objet de données (scope isolé).

        Scope isolé = pas de cascade. Retourne uniquement les annotations
        du scope correspondant aux paramètres fournis :
        - column_name fourni → scope='column' uniquement
        - table_name fourni (sans column) → scope='table' uniquement
        - schema_name seul → scope='schema' uniquement

        Sélection top-5 par catégorie (max 30 annotations) — garantit
        qu'aucune catégorie n'est masquée par une autre plus prioritaire.
        Retourne ``""`` si aucune annotation (dégradation silencieuse
        pour injection dans profile_table / describe_schema).

        Args:
            db: Base cible.
            schema_name: Nom du schéma.
            table_name: Nom de la table (optionnel).
            column_name: Nom de la colonne (optionnel).

        Returns:
            Bloc texte formaté ou chaîne vide.
        """
        if column_name:
            scope = 'column'
        elif table_name:
            scope = 'table'
        else:
            scope = 'schema'
        conn = self._connect()
        rows = conn.execute('SELECT id, scope, category, content, column_name, confirmations FROM data_annotations WHERE db = ? AND schema_name = ? AND table_name = ?   AND column_name = ? AND scope = ? AND active = 1', (db, schema_name, table_name or '', column_name or '', scope)).fetchall()
        _typed_record('knowledge_rows', {'annotations': [dict(row) for row in rows], 'scope': {'db': db, 'schema': schema_name, 'table': table_name, 'column': column_name, 'scope': scope}})
        if not rows:
            return ''
        display, overflow = _select_top_per_category(rows)
        total = len(rows)
        lines = [f'--- Annotations ({total} actives) ---']
        for r in display:
            lines.append(self._format_annotation(r))
        if overflow > 0:
            lines.append('')
            lines.append(f'⚠ +{overflow} autres annotations non affichées. Appeler doc_lookup(schema_name="{schema_name}"' + (f', table_name="{table_name}"' if table_name else '') + ') pour la liste complète.')
        return '\n'.join(lines)

    def lookup_batch(self, objects: set[tuple[str, str, str]], columns: set[tuple[str, str, str, str]] | None=None) -> str:
        """Annotations pour un ensemble de tables, colonnes et schémas (enrichissement KM).

        Conçu pour être injecté dans ``km_find_path`` et ``km_lookup`` :
        récupère les annotations table-level, column-level (colonnes de
        jointure) et schema-level pour tous les objets impliqués.

        Sélection top-5 par catégorie par objet (max 30 par objet) —
        garantit qu'aucune catégorie n'est masquée par une autre.

        Args:
            objects: Set de (db, schema, table) à interroger.
            columns: Set optionnel de (db, schema, table, column) — colonnes
                de jointure traversées. Les annotations column-level
                (ex: warning sur une FK à fort taux NULL) sont critiques
                pour évaluer la fiabilité d'un chemin.

        Returns:
            Bloc texte formaté, ou chaîne vide si aucune annotation.
        """
        if not objects:
            return ''
        conn = self._connect()
        table_blocks: list[str] = []
        column_blocks: list[str] = []
        schema_blocks: list[str] = []
        has_any = False
        show_empty = len(objects) <= 6
        sorted_objects = sorted(objects, key=lambda o: (o[0], o[1], o[2]))
        for db, schema_name, table_name in sorted_objects:
            rows = conn.execute("SELECT id, scope, category, content, column_name, confirmations FROM data_annotations WHERE db = ? AND schema_name = ? AND table_name = ?   AND scope = 'table' AND active = 1", (db, schema_name, table_name)).fetchall()
            label = f'{schema_name}.{table_name} ({db})'
            if rows:
                has_any = True
                display, overflow = _select_top_per_category(rows)
                block_lines = [f'▶ {label}']
                for r in display:
                    block_lines.append(f'  {self._format_annotation(r)}')
                if overflow > 0:
                    block_lines.append(f'  ⚠ +{overflow} autres annotations non affichées. Appeler doc_lookup(db="{db}", schema_name="{schema_name}", table_name="{table_name}") pour tout voir.')
                table_blocks.append('\n'.join(block_lines))
            elif show_empty:
                table_blocks.append(f'▶ {label}\n  (aucune annotation)')
        if columns:
            sorted_cols = sorted(columns, key=lambda c: (c[0], c[1], c[2], c[3]))
            for db, schema_name, table_name, column_name in sorted_cols:
                rows = conn.execute("SELECT id, scope, category, content, column_name,   confirmations FROM data_annotations WHERE db = ? AND schema_name = ? AND table_name = ?   AND column_name = ? AND scope = 'column' AND active = 1", (db, schema_name, table_name, column_name)).fetchall()
                if rows:
                    has_any = True
                    display, overflow = _select_top_per_category(rows)
                    label = f'{schema_name}.{table_name}.{column_name} ({db})'
                    block_lines = [f'▶ {label}']
                    for r in display:
                        block_lines.append(f'  {self._format_annotation(r)}')
                    if overflow > 0:
                        block_lines.append(f'  ⚠ +{overflow} autres annotations non affichées. Appeler doc_lookup(db="{db}", schema_name="{schema_name}", table_name="{table_name}", column_name="{column_name}") pour tout voir.')
                    column_blocks.append('\n'.join(block_lines))
        unique_schemas: set[tuple[str, str]] = set()
        for db, schema_name, _ in objects:
            unique_schemas.add((db, schema_name))
        for db, schema_name in sorted(unique_schemas):
            rows = conn.execute("SELECT id, scope, category, content, column_name, confirmations FROM data_annotations WHERE db = ? AND schema_name = ? AND table_name = ''   AND scope = 'schema' AND active = 1", (db, schema_name)).fetchall()
            if rows:
                has_any = True
                display, overflow = _select_top_per_category(rows)
                block_lines = [f'▶ {schema_name} ({db})']
                for r in display:
                    block_lines.append(f'  {self._format_annotation(r)}')
                if overflow > 0:
                    block_lines.append(f'  ⚠ +{overflow} autres annotations non affichées. Appeler doc_lookup(db="{db}", schema_name="{schema_name}") pour tout voir.')
                schema_blocks.append('\n'.join(block_lines))
        if not has_any:
            return ''
        lines = ['=== Annotations des tables impliquées ===', '']
        if table_blocks:
            lines.extend(table_blocks)
            lines.append('')
        if column_blocks:
            lines.append('-- Annotations colonnes de jointure --')
            lines.extend(column_blocks)
            lines.append('')
        if schema_blocks:
            lines.append('-- Annotations schéma --')
            lines.extend(schema_blocks)
            lines.append('')
        return '\n'.join(lines)

    def lookup_full(self, db: str='', schema_name: str='', table_name: str='', column_name: str='') -> str:
        """Toutes les annotations actives pour un objet (sans cap, pour appel explicite).

        Si aucun filtre n'est fourni, retourne toutes les annotations actives.

        Args:
            db: Filtre par base (optionnel).
            schema_name: Filtre par schéma (optionnel).
            table_name: Filtre par table (optionnel).
            column_name: Filtre par colonne (optionnel).

        Returns:
            Résultats formatés ou message "aucun résultat".
        """
        conditions = ['active = 1']
        params: list = []
        if db:
            conditions.append('db = ?')
            params.append(db)
        if schema_name:
            conditions.append('schema_name = ?')
            params.append(schema_name)
        if table_name:
            conditions.append('table_name = ?')
            params.append(table_name)
        if column_name:
            conditions.append('column_name = ?')
            params.append(column_name)
        where = ' AND '.join(conditions)
        conn = self._connect()
        rows = conn.execute(f'SELECT id, scope, db, schema_name, table_name, column_name,        category, content, source, confirmations, created_at FROM data_annotations WHERE {where} ORDER BY schema_name, table_name, column_name', params).fetchall()
        _typed_record('knowledge_rows', {'annotations': [dict(row) for row in rows], 'scope': {'db': db, 'schema': schema_name, 'table': table_name, 'column': column_name}})
        if not rows:
            return 'Aucune annotation active avec ces filtres.'
        sorted_rows = sorted(rows, key=self._sort_key)
        lines = [f'=== Annotations ({len(sorted_rows)} actives) ===', '']
        for r in sorted_rows:
            obj = f"{r['db']}.{r['schema_name']}"
            if r['table_name']:
                obj += f".{r['table_name']}"
            if r['column_name']:
                obj += f".{r['column_name']}"
            icon = _CATEGORY_ICONS.get(r['category'], '•')
            conf = f"×{r['confirmations']}" if r['confirmations'] > 1 else ''
            lines.append(f"id={r['id']}  {icon}  [{r['scope']}] {obj}")
            lines.append(f"  {r['content']}")
            meta_parts = [f"source={r['source']}"]
            if conf:
                meta_parts.append(conf)
            meta_parts.append(r['created_at'][:10])
            lines.append(f"  ({', '.join(meta_parts)})")
            lines.append('')
        return '\n'.join(lines)

    def search(self, query: str, limit: int=20, scope: str='', category: str='', db: str='', schema_name: str='') -> str:
        """Recherche plein texte dans les annotations (FTS5 + BM25).

        Combine la recherche par mots-clés avec des filtres structurels
        optionnels pour affiner les résultats.

        Args:
            query: Mots-clés de recherche (FR ou EN).
            limit: Nombre max de résultats (défaut 20).
            scope: Filtre par scope ('schema', 'table', 'column'). Vide = tous.
            category: Filtre par catégorie ('warning', 'rule', etc.). Vide = toutes.
            db: Filtre par base ('raw', 'dwh', 'dmt'). Vide = toutes.
            schema_name: Filtre par schéma (match exact). Vide = tous.

        Returns:
            Résultats formatés ou message d'erreur.
        """
        import re as re_mod
        if category and category not in VALID_CATEGORIES:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return f"Erreur : category invalide '{category}'. Valeurs : {', '.join(sorted(VALID_CATEGORIES))}"
        if not query or not query.strip():
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return 'Erreur : requête de recherche vide.'
        from harness.data.search import terms
        tokens = terms(query)[1]
        fts_terms = []
        for token in tokens:
            clean = re_mod.sub('[^\\w\\-]', '', token, flags=re_mod.UNICODE)
            if clean:
                fts_terms.append(f'"{clean}"*')
        if not fts_terms:
            _typed_failure('invalid_knowledge_operation', 'The requested knowledge operation is invalid or its target is unavailable.')
            return 'Erreur : aucun terme de recherche valide.'
        fts_query = ' OR '.join(fts_terms)
        limit = max(1, min(int(limit), 100))
        extra_conditions = []
        params: list = [fts_query]
        if scope:
            extra_conditions.append('a.scope = ?')
            params.append(scope)
        if category:
            extra_conditions.append('a.category = ?')
            params.append(category)
        if db:
            extra_conditions.append('a.db = ?')
            params.append(db)
        if schema_name:
            extra_conditions.append('a.schema_name = ?')
            params.append(schema_name)
        where_extra = ' AND ' + ' AND '.join(extra_conditions) if extra_conditions else ''
        params.append(limit)
        conn = self._connect()
        try:
            rows = conn.execute(f'SELECT a.id, a.scope, a.db, a.schema_name, a.table_name,        a.column_name, a.category, a.content, a.confirmations,        bm25(data_annotations_fts) AS rank FROM data_annotations_fts fts JOIN data_annotations a ON a.id = fts.rowid WHERE data_annotations_fts MATCH ? AND a.active = 1{where_extra} ORDER BY rank LIMIT ?', params).fetchall()
        except sqlite3.OperationalError as e:
            if 'no such table' in str(e):
                _typed_unavailable('index_unavailable', 'The annotation search index is not initialized.')
                return 'Index FTS5 non construit pour les annotations.'
            raise
        _typed_record('annotation_search', {'query': query, 'matches': [dict(row) for row in rows], 'limit': limit, 'truncated': len(rows) >= limit, 'total': None, 'filters': {'scope': scope, 'category': category, 'db': db, 'schema': schema_name}})
        if not rows:
            filters = []
            if scope:
                filters.append(f'scope={scope}')
            if category:
                filters.append(f'category={category}')
            if db:
                filters.append(f'db={db}')
            if schema_name:
                filters.append(f'schema={schema_name}')
            filter_str = f" (filtres: {', '.join(filters)})" if filters else ''
            return f"Aucune annotation trouvée pour '{query}'{filter_str}."
        lines = [f"=== Recherche annotations : '{query}' — {len(rows)} résultat(s) ===", '']
        for r in rows:
            obj = f"{r['db']}.{r['schema_name']}"
            if r['table_name']:
                obj += f".{r['table_name']}"
            if r['column_name']:
                obj += f".{r['column_name']}"
            icon = _CATEGORY_ICONS.get(r['category'], '•')
            conf = f"×{r['confirmations']}" if r['confirmations'] > 1 else ''
            lines.append(f"id={r['id']}  {icon}  {obj}  {conf}")
            lines.append(f"  {r['content']}")
            lines.append('')
        return '\n'.join(lines)

    def stats(self) -> str:
        """Statistiques du système d'annotations.

        Returns:
            Résumé textuel : totaux par scope, catégorie, source.
        """
        conn = self._connect()
        try:
            total = conn.execute('SELECT COUNT(*) FROM data_annotations WHERE active = 1').fetchone()[0]
        except sqlite3.OperationalError:
            return 'Table data_annotations non initialisée.'
        if total == 0:
            return 'Aucune annotation enregistrée.'
        lines = ['=== Statistiques des annotations ===', '', f'Total : {total} annotations actives']
        scope_rows = conn.execute('SELECT scope, COUNT(*) AS nb FROM data_annotations WHERE active = 1 GROUP BY scope ORDER BY nb DESC').fetchall()
        lines.append('')
        lines.append('--- Par scope ---')
        for r in scope_rows:
            lines.append(f"  {r['scope']}: {r['nb']}")
        cat_rows = conn.execute('SELECT category, COUNT(*) AS nb FROM data_annotations WHERE active = 1 GROUP BY category ORDER BY nb DESC').fetchall()
        lines.append('')
        lines.append('--- Par catégorie ---')
        for r in cat_rows:
            icon = _CATEGORY_ICONS.get(r['category'], '•')
            lines.append(f"  {icon}: {r['nb']}")
        src_rows = conn.execute('SELECT source, COUNT(*) AS nb FROM data_annotations WHERE active = 1 GROUP BY source ORDER BY nb DESC').fetchall()
        lines.append('')
        lines.append('--- Par source ---')
        for r in src_rows:
            lines.append(f"  {r['source']}: {r['nb']}")
        conf_row = conn.execute('SELECT SUM(confirmations) AS total_conf,        MAX(confirmations) AS max_conf FROM data_annotations WHERE active = 1').fetchone()
        lines.append('')
        lines.append('--- Confirmations ---')
        lines.append(f"  Total votes : {conf_row['total_conf']}")
        lines.append(f"  Max sur une annotation : {conf_row['max_conf']}")
        return '\n'.join(lines)
