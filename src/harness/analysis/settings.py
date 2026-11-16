"""Source-scoped quality thresholds and declared criticality."""
from __future__ import annotations
import sqlite3
from harness.persistence import connect
from harness.results.capture import record as _typed_record, failure as _typed_failure
import threading
import math
from typing import Optional

class QualitySettingError(ValueError):
    code = 'invalid_quality_setting'

    def __init__(self, field):
        self.field = field
        super().__init__('The quality setting is invalid: ' + field)

def _finite_nonnegative(value, field):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise QualitySettingError(field)

def _freshness_bounds(alert_hours, critical_hours):
    _finite_nonnegative(alert_hours, 'alert_hours')
    _finite_nonnegative(critical_hours, 'critical_hours')
    if critical_hours < alert_hours:
        raise QualitySettingError('critical_hours')
_SCHEMA_SQL = "\nCREATE TABLE IF NOT EXISTS freshness_sla (\n    frequency       TEXT PRIMARY KEY,\n    alert_hours     REAL NOT NULL,\n    critical_hours  REAL NOT NULL,\n    description     TEXT NOT NULL DEFAULT ''\n);\n\nCREATE TABLE IF NOT EXISTS freshness_override (\n    db              TEXT NOT NULL DEFAULT 'dwh',\n    schema_name     TEXT NOT NULL,\n    table_name      TEXT NOT NULL,\n    alert_hours     REAL NOT NULL,\n    critical_hours  REAL NOT NULL,\n    reason          TEXT NOT NULL DEFAULT '',\n    PRIMARY KEY (db, schema_name, table_name)\n);\n\nCREATE TABLE IF NOT EXISTS freshness_schema_default (\n    db              TEXT NOT NULL DEFAULT 'dwh',\n    schema_name     TEXT NOT NULL,\n    frequency       TEXT NOT NULL,\n    PRIMARY KEY (db, schema_name),\n    FOREIGN KEY (frequency) REFERENCES freshness_sla(frequency)\n);\n\nCREATE TABLE IF NOT EXISTS completeness_threshold (\n    db              TEXT NOT NULL DEFAULT 'dwh',\n    schema_name     TEXT NOT NULL,\n    table_name      TEXT NOT NULL,\n    column_name     TEXT NOT NULL,\n    min_fill_pct    REAL NOT NULL,\n    PRIMARY KEY (db, schema_name, table_name, column_name)\n);\n\nCREATE TABLE IF NOT EXISTS spof (\n    db              TEXT NOT NULL DEFAULT 'dwh',\n    schema_name     TEXT NOT NULL,\n    table_name      TEXT NOT NULL,\n    impact          TEXT NOT NULL,\n    dependents      INTEGER NOT NULL DEFAULT 0,\n    PRIMARY KEY (db, schema_name, table_name)\n);\n"

class QualityRegistry:
    """Registre SQLite de seuils qualité.

    Partage le fichier ``join_catalog.db`` (tables distinctes, pas de conflit).
    Thread-safe via un verrou global (pattern identique à JoinCatalog).
    """

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        is_uri = self._db_path.startswith('file:')
        conn = connect(self._db_path, timeout=10, uri=is_uri)
        if not is_uri:
            conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA busy_timeout=10000')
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

    def get_freshness_sla(self, frequency: str) -> Optional[dict]:
        """Retourne les seuils pour une fréquence donnée, ou None."""
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute('SELECT frequency, alert_hours, critical_hours, description FROM freshness_sla WHERE frequency = ?', (frequency,)).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def get_all_freshness_sla(self) -> list[dict]:
        """Retourne tous les SLAs de fraîcheur."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute('SELECT frequency, alert_hours, critical_hours, description FROM freshness_sla ORDER BY alert_hours').fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def set_freshness_sla(self, frequency: str, alert_hours: float, critical_hours: float, description: str='') -> str:
        """Ajoute ou met à jour un SLA de fraîcheur."""
        _freshness_bounds(alert_hours, critical_hours)
        if not isinstance(frequency, str) or not frequency.strip():
            raise QualitySettingError('frequency')
        with self._lock:
            conn = self._connect()
            try:
                conn.execute('INSERT INTO freshness_sla (frequency, alert_hours, critical_hours, description) VALUES (?, ?, ?, ?) ON CONFLICT(frequency) DO UPDATE SET alert_hours=excluded.alert_hours, critical_hours=excluded.critical_hours, description=excluded.description', (frequency, alert_hours, critical_hours, description))
                conn.commit()
                _typed_record('mutation', {'operation': 'freshness_sla', 'frequency': frequency, 'alert_hours': alert_hours, 'critical_hours': critical_hours, 'description': description})
                return f"✓ SLA fraîcheur '{frequency}' : alerte {alert_hours}h, critique {critical_hours}h"
            finally:
                conn.close()

    def get_freshness_override(self, db: str, schema: str, table: str) -> Optional[dict]:
        """Retourne l'override de fraîcheur pour une table, ou None."""
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute('SELECT db, schema_name, table_name, alert_hours, critical_hours, reason FROM freshness_override WHERE db=? AND schema_name=? AND table_name=?', (db, schema, table)).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def set_freshness_override(self, db: str, schema: str, table: str, alert_hours: float, critical_hours: float, reason: str='') -> str:
        """Ajoute ou met à jour un override de fraîcheur pour une table."""
        _freshness_bounds(alert_hours, critical_hours)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute('INSERT INTO freshness_override (db, schema_name, table_name, alert_hours, critical_hours, reason) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(db, schema_name, table_name) DO UPDATE SET alert_hours=excluded.alert_hours, critical_hours=excluded.critical_hours, reason=excluded.reason', (db, schema, table, alert_hours, critical_hours, reason))
                conn.commit()
                _typed_record('mutation', {'operation': 'freshness_override', 'db': db, 'schema': schema, 'table': table, 'alert_hours': alert_hours, 'critical_hours': critical_hours, 'reason': reason})
                return f'✓ Override fraîcheur {schema}.{table} ({db}) : alerte {alert_hours}h, critique {critical_hours}h'
            finally:
                conn.close()

    def delete_freshness_override(self, db: str, schema: str, table: str) -> str:
        """Supprime un override de fraîcheur."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute('DELETE FROM freshness_override WHERE db=? AND schema_name=? AND table_name=?', (db, schema, table))
                conn.commit()
                if cur.rowcount:
                    return f'✓ Override supprimé pour {schema}.{table} ({db})'
                return f'Aucun override trouvé pour {schema}.{table} ({db})'
            finally:
                conn.close()

    def get_freshness_schema_default(self, db: str, schema: str) -> Optional[dict]:
        """Retourne la fréquence par défaut d'un schéma, ou None.

        Résout la fréquence en SLA complet (alert_hours, critical_hours)
        en un seul appel via jointure interne sur freshness_sla.
        """
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute('SELECT d.db, d.schema_name, d.frequency, s.alert_hours, s.critical_hours FROM freshness_schema_default d JOIN freshness_sla s ON d.frequency = s.frequency WHERE d.db = ? AND d.schema_name = ?', (db, schema)).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def get_all_freshness_schema_defaults(self) -> list[dict]:
        """Retourne tous les défauts par schéma."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute('SELECT d.db, d.schema_name, d.frequency, s.alert_hours, s.critical_hours FROM freshness_schema_default d JOIN freshness_sla s ON d.frequency = s.frequency ORDER BY d.db, d.schema_name').fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def set_freshness_schema_default(self, db: str, schema: str, frequency: str) -> str:
        """Ajoute ou met à jour la fréquence par défaut d'un schéma."""
        with self._lock:
            conn = self._connect()
            try:
                sla = conn.execute('SELECT 1 FROM freshness_sla WHERE frequency = ?', (frequency,)).fetchone()
                if not sla:
                    _typed_failure('quality_configuration_invalid', 'The requested freshness frequency is not configured.')
                    return f"❌ Fréquence inconnue : '{frequency}'. Valeurs possibles : Multi-quotidien, Quotidien, Jour, Hebdomadaire, Mensuel"
                conn.execute('INSERT INTO freshness_schema_default (db, schema_name, frequency) VALUES (?, ?, ?) ON CONFLICT(db, schema_name) DO UPDATE SET frequency=excluded.frequency', (db, schema, frequency))
                conn.commit()
                _typed_record('mutation', {'operation': 'freshness_schema_default', 'db': db, 'schema': schema, 'frequency': frequency})
                return f"✓ Schéma {schema} ({db}) : fréquence par défaut '{frequency}'"
            finally:
                conn.close()

    def delete_freshness_schema_default(self, db: str, schema: str) -> str:
        """Supprime la fréquence par défaut d'un schéma."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute('DELETE FROM freshness_schema_default WHERE db = ? AND schema_name = ?', (db, schema))
                conn.commit()
                if cur.rowcount:
                    return f'✓ Défaut schéma supprimé pour {schema} ({db})'
                return f'Aucun défaut trouvé pour {schema} ({db})'
            finally:
                conn.close()

    def get_completeness_thresholds(self, db: str, schema: str, table: str) -> list[dict]:
        """Retourne les seuils de complétude pour une table."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute('SELECT column_name, min_fill_pct FROM completeness_threshold WHERE db=? AND schema_name=? AND table_name=? ORDER BY column_name', (db, schema, table)).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def set_completeness_threshold(self, db: str, schema: str, table: str, column: str, min_fill_pct: float) -> str:
        """Ajoute ou met à jour un seuil de complétude."""
        _finite_nonnegative(min_fill_pct, 'min_fill_pct')
        if min_fill_pct > 100:
            raise QualitySettingError('min_fill_pct')
        with self._lock:
            conn = self._connect()
            try:
                conn.execute('INSERT INTO completeness_threshold (db, schema_name, table_name, column_name, min_fill_pct) VALUES (?, ?, ?, ?, ?) ON CONFLICT(db, schema_name, table_name, column_name) DO UPDATE SET min_fill_pct=excluded.min_fill_pct', (db, schema, table, column, min_fill_pct))
                conn.commit()
                _typed_record('mutation', {'operation': 'completeness', 'db': db, 'schema': schema, 'table': table, 'column': column, 'min_fill_pct': min_fill_pct})
                return f'✓ Seuil complétude {schema}.{table}.{column} ({db}) : min {min_fill_pct}%'
            finally:
                conn.close()

    def is_spof(self, db: str, schema: str, table: str) -> bool:
        """Vérifie si une table est marquée SPOF."""
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute('SELECT 1 FROM spof WHERE db=? AND schema_name=? AND table_name=?', (db, schema, table)).fetchone()
                return row is not None
            finally:
                conn.close()

    def get_spof(self, db: str, schema: str, table: str) -> Optional[dict]:
        """Retourne les détails SPOF d'une table, ou None."""
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute('SELECT db, schema_name, table_name, impact, dependents FROM spof WHERE db=? AND schema_name=? AND table_name=?', (db, schema, table)).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def get_all_spof(self) -> list[dict]:
        """Retourne toutes les tables SPOF."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute('SELECT db, schema_name, table_name, impact, dependents FROM spof ORDER BY dependents DESC').fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def set_spof(self, db: str, schema: str, table: str, impact: str, dependents: int=0) -> str:
        """Ajoute ou met à jour une table SPOF."""
        if type(dependents) is not int or dependents < 0:
            raise QualitySettingError('dependents')
        with self._lock:
            conn = self._connect()
            try:
                conn.execute('INSERT INTO spof (db, schema_name, table_name, impact, dependents) VALUES (?, ?, ?, ?, ?) ON CONFLICT(db, schema_name, table_name) DO UPDATE SET impact=excluded.impact, dependents=excluded.dependents', (db, schema, table, impact, dependents))
                conn.commit()
                _typed_record('mutation', {'operation': 'spof', 'db': db, 'schema': schema, 'table': table, 'impact': impact, 'dependents': dependents})
                return f'✓ SPOF {schema}.{table} ({db}) : {impact} ({dependents} dépendants)'
            finally:
                conn.close()

    def delete_spof(self, db: str, schema: str, table: str) -> str:
        """Supprime une table SPOF."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute('DELETE FROM spof WHERE db=? AND schema_name=? AND table_name=?', (db, schema, table))
                conn.commit()
                if cur.rowcount:
                    return f'✓ SPOF supprimé pour {schema}.{table} ({db})'
                return f'Aucune entrée SPOF pour {schema}.{table} ({db})'
            finally:
                conn.close()

    def stats(self) -> dict:
        """Statistiques du registre."""
        with self._lock:
            conn = self._connect()
            try:
                sla_count = conn.execute('SELECT COUNT(*) FROM freshness_sla').fetchone()[0]
                override_count = conn.execute('SELECT COUNT(*) FROM freshness_override').fetchone()[0]
                schema_default_count = conn.execute('SELECT COUNT(*) FROM freshness_schema_default').fetchone()[0]
                threshold_count = conn.execute('SELECT COUNT(*) FROM completeness_threshold').fetchone()[0]
                spof_count = conn.execute('SELECT COUNT(*) FROM spof').fetchone()[0]
                return {'freshness_sla': sla_count, 'freshness_override': override_count, 'freshness_schema_default': schema_default_count, 'completeness_threshold': threshold_count, 'spof': spof_count}
            finally:
                conn.close()


class QualitySettingsView:
    """Only the current scoped registry's reads; never construct/seed a registry."""
    def __init__(self, connection):
        self.db = connection
        self.tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('freshness_override','freshness_sla','freshness_schema_default','completeness_threshold','spof')")}

    def one(self, table, columns, predicates, values):
        if table.split()[0] not in self.tables or (' JOIN ' in table and 'freshness_sla' not in self.tables):
            return None
        row = self.db.execute(f'SELECT {columns} FROM {table} WHERE {predicates}', values).fetchone()
        return dict(row) if row else None

    def get_freshness_override(self, db, schema, table):
        return self.one('freshness_override', '*', 'db=? AND schema_name=? AND table_name=?', (db,schema,table))

    def get_freshness_sla(self, frequency):
        return self.one('freshness_sla', '*', 'frequency=?', (frequency,))

    def get_freshness_schema_default(self, db, schema):
        return self.one('freshness_schema_default d JOIN freshness_sla s ON s.frequency=d.frequency',
            'd.*,s.alert_hours,s.critical_hours', 'd.db=? AND d.schema_name=?', (db,schema))

    def get_completeness_thresholds(self, db, schema, table):
        if 'completeness_threshold' not in self.tables:
            return []
        return [dict(row) for row in self.db.execute('SELECT * FROM completeness_threshold '
            'WHERE db=? AND schema_name=? AND table_name=? ORDER BY column_name', (db,schema,table))]

    def get_spof(self, db, schema, table):
        return self.one('spof', '*', 'db=? AND schema_name=? AND table_name=?', (db,schema,table))

