"""Transactional projections between native and historical knowledge contracts.

Both interfaces use the same catalogue. Triggers run in the writer's transaction;
no Python UDF or deferred reconciliation is required. Unsupported versioned
extensions remain versioned and are reported explicitly.
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
import sqlite3
from harness.persistence import connect

from harness.data.annotations import ANNOTATION_CATEGORIES, category_audit
from harness.data.knowledge_read_model import annotations_for_resources
from harness.data.relation_compatibility import projection_predicate
from harness.data.relation_identity import relation_identity_for as relation_identity_for

notes_for_resources = annotations_for_resources


def _execute_script(connection, script):
    """Unlike executescript, do not commit the caller's transaction."""
    statement = ''
    for character in script:
        statement += character
        if character == ';' and sqlite3.complete_statement(statement):
            connection.execute(statement)
            statement = ''
    if statement.strip():
        raise ValueError('Incomplete catalog projection SQL')


@lru_cache
def _definitions(filename):
    # These public-state DDL values remain unchanged. Their modern owner is an
    # import-safe store, not source code parsed at application startup.
    from harness.knowledge import annotation_store, join_store
    modules = {'annotation_store.py': (annotation_store,
        ('_SCHEMA_SQL', '_SEARCH_TEXT_EXPR', '_FTS_SQL', '_TRIGGER_AI', '_TRIGGER_AD', '_TRIGGER_AU')),
        'knowledge_manager.py': (join_store, ('_SCHEMA_SQL', '_MIGRATION_COLUMNS'))}
    module, fields = modules[filename]
    return {name: getattr(module, name) for name in fields}


_BASE = '''
CREATE TABLE IF NOT EXISTS shared_catalog_guard(id INTEGER PRIMARY KEY CHECK(id=1));
CREATE TABLE IF NOT EXISTS shared_annotation_map(
 native_id TEXT PRIMARY KEY, legacy_id INTEGER NOT NULL, resource TEXT NOT NULL,
 origin TEXT NOT NULL CHECK(origin IN ('native','legacy')), UNIQUE(legacy_id,resource));
CREATE INDEX IF NOT EXISTS shared_annotation_legacy ON shared_annotation_map(legacy_id);
CREATE TABLE IF NOT EXISTS shared_join_map(
 native_id TEXT PRIMARY KEY, legacy_id INTEGER NOT NULL UNIQUE, origin TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS shared_join_quarantine(
 native_id TEXT NOT NULL, legacy_id INTEGER NOT NULL, row_json TEXT NOT NULL,
 reason TEXT NOT NULL, quarantined_at TEXT NOT NULL,
 PRIMARY KEY(native_id,legacy_id));
CREATE INDEX IF NOT EXISTS shared_resource_coordinates ON resources(source,namespace,name,kind);
DROP VIEW IF EXISTS shared_join_targets;
DROP VIEW IF EXISTS shared_relation_projection;
DROP VIEW IF EXISTS shared_annotation_targets;
DROP VIEW IF EXISTS shared_resource_scope;
CREATE VIEW shared_resource_scope AS
 SELECT r.id, r.kind, CASE WHEN r.kind='dataset' THEN r.id ELSE p.id END AS dataset_id,
        CASE WHEN r.kind='dataset' THEN r.source ELSE p.source END AS db,
        CASE WHEN r.kind='dataset' THEN r.namespace ELSE p.namespace END AS schema_name,
        CASE WHEN r.kind='dataset' THEN r.name ELSE p.name END AS table_name,
        CASE WHEN r.kind='column' THEN r.name ELSE '' END AS column_name,
        CASE WHEN r.kind='column' THEN 'column' ELSE 'table' END AS scope
 FROM resources r LEFT JOIN resources p ON p.id=json_extract(r.metadata_json,'$.properties.dataset')
 WHERE r.kind='dataset' OR (r.kind='column' AND p.kind='dataset');
CREATE VIEW shared_annotation_targets AS
 SELECT a.id AS legacy_id, r.id AS resource
 FROM data_annotations a JOIN shared_resource_scope r
   ON r.db=a.db AND r.schema_name=a.schema_name
 WHERE a.active=1 AND (
   (a.scope='schema' AND r.kind='dataset') OR
   (a.scope='table' AND r.kind='dataset' AND r.table_name=a.table_name) OR
   (a.scope='column' AND r.scope='column' AND r.table_name=a.table_name AND r.column_name=a.column_name) OR
   (a.scope='column' AND r.kind='dataset' AND r.table_name=a.table_name AND NOT EXISTS(
     SELECT 1 FROM shared_resource_scope c WHERE c.scope='column' AND c.db=a.db
       AND c.schema_name=a.schema_name AND c.table_name=a.table_name AND c.column_name=a.column_name)));
CREATE VIEW shared_relation_projection AS
 SELECT x.*, s.db AS source_db,s.schema_name AS source_schema,s.table_name AS source_table,
        t.db AS target_db,t.schema_name AS target_schema,t.table_name AS target_table,
        COALESCE(CASE WHEN json_type(x.details_json,'$.columns[0]')='text'
                      THEN json_extract(x.details_json,'$.columns[0]') END,
                 CASE WHEN json_type(x.details_json,'$.source_column')='text'
                      THEN json_extract(x.details_json,'$.source_column') END,
                 NULLIF(s.column_name,'')) AS source_column,
        COALESCE(CASE WHEN json_type(x.details_json,'$.columns[1]')='text'
                      THEN json_extract(x.details_json,'$.columns[1]') END,
                 CASE WHEN json_type(x.details_json,'$.target_column')='text'
                      THEN json_extract(x.details_json,'$.target_column') END,
                 NULLIF(t.column_name,'')) AS target_column
 FROM relations x JOIN shared_resource_scope s ON s.id=x.source
 JOIN shared_resource_scope t ON t.id=x.target WHERE x.kind='join'
 AND __LOSSLESS_JOIN_PREDICATE__;
CREATE VIEW shared_join_targets AS
 SELECT j.id AS legacy_id,
  CASE WHEN EXISTS(SELECT 1 FROM shared_join_map m JOIN relations r ON r.id=m.native_id
                   JOIN resources c ON c.id=r.source AND c.kind='column' WHERE m.legacy_id=j.id)
       THEN COALESCE((SELECT c.id FROM shared_resource_scope c WHERE c.kind='column'
         AND c.db=j.source_db AND c.schema_name=j.source_schema AND c.table_name=j.source_table
         AND c.column_name=j.source_column),s.id) ELSE s.id END AS source,
  CASE WHEN EXISTS(SELECT 1 FROM shared_join_map m JOIN relations r ON r.id=m.native_id
                   JOIN resources c ON c.id=r.target AND c.kind='column' WHERE m.legacy_id=j.id)
       THEN COALESCE((SELECT c.id FROM shared_resource_scope c WHERE c.kind='column'
         AND c.db=j.target_db AND c.schema_name=j.target_schema AND c.table_name=j.target_table
         AND c.column_name=j.target_column),t.id) ELSE t.id END AS target
 FROM join_catalog j
 JOIN shared_resource_scope s ON s.kind='dataset' AND s.db=j.source_db
  AND s.schema_name=j.source_schema AND s.table_name=j.source_table
 JOIN shared_resource_scope t ON t.kind='dataset' AND t.db=j.target_db
  AND t.schema_name=j.target_schema AND t.table_name=j.target_table;
'''.replace('__LOSSLESS_JOIN_PREDICATE__', projection_predicate())

# Re-evaluated inside the transaction, including when a newly discovered table
# enters the scope of a schema annotation or resolves a previously unknown join.
_SYNC_NOTES = '''
DELETE FROM annotations WHERE id IN (
 SELECT m.native_id FROM shared_annotation_map m
 WHERE NOT EXISTS(SELECT 1 FROM shared_annotation_targets t
                  WHERE t.legacy_id=m.legacy_id AND t.resource=m.resource));
DELETE FROM shared_annotation_map WHERE NOT EXISTS(SELECT 1 FROM annotations a WHERE a.id=native_id);
INSERT INTO shared_annotation_map(native_id,legacy_id,resource,origin)
 SELECT lower(hex(randomblob(16))),t.legacy_id,t.resource,'legacy'
 FROM shared_annotation_targets t
 WHERE NOT EXISTS(SELECT 1 FROM shared_annotation_map m
                  WHERE m.legacy_id=t.legacy_id AND m.resource=t.resource);
INSERT INTO annotations(id,resource,kind,text,status,provenance,created_at)
 SELECT m.native_id,m.resource,a.category,a.content,
        CASE WHEN a.confirmations>0 AND trim(a.confirmed_by)<>'' THEN 'confirmed' ELSE 'proposed' END,
        json_object('origin','legacy.annotation','id',a.id,'scope',a.scope,'column',a.column_name,
                    'source',a.source,'created_by',a.created_by),a.created_at
 FROM shared_annotation_map m JOIN data_annotations a ON a.id=m.legacy_id WHERE a.active=1
 ON CONFLICT(id) DO UPDATE SET
 kind=CASE WHEN annotations.kind='note' AND excluded.kind='tip' THEN annotations.kind ELSE excluded.kind END,
 text=excluded.text,status=excluded.status
 WHERE annotations.kind<>excluded.kind OR annotations.text<>excluded.text OR annotations.status<>excluded.status;
'''

_SYNC_JOINS = '''
DELETE FROM relations WHERE id IN (SELECT native_id FROM shared_join_map m
 WHERE NOT EXISTS(SELECT 1 FROM shared_join_targets t WHERE t.legacy_id=m.legacy_id));
DELETE FROM shared_join_map WHERE NOT EXISTS(SELECT 1 FROM relations r WHERE r.id=native_id);
INSERT INTO shared_join_map(native_id,legacy_id,origin)
 SELECT lower(hex(randomblob(16))),t.legacy_id,'legacy' FROM shared_join_targets t
 WHERE NOT EXISTS(SELECT 1 FROM shared_join_map m WHERE m.legacy_id=t.legacy_id);
INSERT INTO relations(id,source,target,kind,details_json,provenance,created_at,identity)
 SELECT m.native_id,t.source,t.target,'join',
        json_object('columns',json_array(j.source_column,j.target_column),
                    'source_column',j.source_column,'target_column',j.target_column,
                    'cardinality',j.cardinality,'confidence',j.confidence,'is_scd2',j.is_scd2,
                    'context',j.context,'notes',j.notes,'healthy',j.healthy,
                    'last_checked_at',j.last_checked_at,'health_details',j.health_details,'legacy_id',j.id),
        json_object('origin','legacy.join','id',j.id,'created_by',j.created_by),j.created_at,'legacy:'||j.id
 FROM shared_join_map m JOIN join_catalog j ON j.id=m.legacy_id
 JOIN shared_join_targets t ON t.legacy_id=j.id WHERE 1
 ON CONFLICT(id) DO UPDATE SET source=excluded.source,target=excluded.target,
   details_json=json_patch(relations.details_json,excluded.details_json);
'''


def _trigger(name, event, table, body, when='1'):
    return (f'DROP TRIGGER IF EXISTS {name};\nCREATE TRIGGER {name} AFTER {event} ON {table} '
            f'WHEN NOT EXISTS(SELECT 1 FROM shared_catalog_guard) AND ({when}) BEGIN\n'
            'INSERT INTO shared_catalog_guard VALUES(1);\n' + body +
            '\nDELETE FROM shared_catalog_guard;\nEND;\n')


_NATIVE_NOTE_INSERT = '''
INSERT INTO data_annotations(scope,db,schema_name,table_name,column_name,category,content,
 source,confirmations,confirmed_by,created_by,created_at,updated_at)
 SELECT r.scope,r.db,r.schema_name,r.table_name,r.column_name,
        NEW.kind,NEW.text,'auto',
        CASE WHEN NEW.status='confirmed' THEN 1 ELSE 0 END,
        CASE WHEN NEW.status='confirmed' THEN 'harness:data.confirm' ELSE '' END,
        NEW.provenance,NEW.created_at,NEW.created_at
 FROM shared_resource_scope r WHERE r.id=NEW.resource;
INSERT INTO shared_annotation_map(native_id,legacy_id,resource,origin)
 SELECT NEW.id,a.id,NEW.resource,'native' FROM data_annotations a JOIN shared_resource_scope r
 ON r.id=NEW.resource AND a.db=r.db AND a.schema_name=r.schema_name AND a.scope=r.scope
 AND a.table_name=r.table_name AND a.column_name=r.column_name
 WHERE a.category=NEW.kind AND a.content=NEW.text;
'''

_NATIVE_NOTE_UPDATE = '''
SELECT CASE WHEN NEW.resource<>OLD.resource AND EXISTS(
 SELECT 1 FROM shared_annotation_map WHERE native_id=NEW.id)
 THEN RAISE(ABORT,'A shared annotation scope is immutable; create a distinct annotation') END;
UPDATE data_annotations SET content=NEW.text,category=CASE WHEN NEW.kind='note' THEN 'tip' ELSE NEW.kind END,
 confirmations=CASE WHEN NEW.status='confirmed' THEN max(confirmations,1) ELSE 0 END,
 confirmed_by=CASE WHEN NEW.status='confirmed' THEN CASE WHEN trim(confirmed_by)<>''
                    THEN confirmed_by ELSE 'harness:data.confirm' END ELSE '' END,
 updated_at=strftime('%Y-%m-%dT%H:%M:%S','now')
 WHERE id IN(SELECT legacy_id FROM shared_annotation_map WHERE native_id=NEW.id);
'''

_PROJECT_NATIVE_JOINS = '''
INSERT INTO join_catalog(source_schema,source_table,source_column,target_schema,target_table,target_column,
 cardinality,confidence,is_scd2,context,notes,source_db,target_db,healthy,last_checked_at,health_details,
 created_at,updated_at,created_by)
 SELECT p.source_schema,p.source_table,p.source_column,p.target_schema,p.target_table,p.target_column,
        COALESCE(json_extract(p.details_json,'$.cardinality'),'unknown'),
        COALESCE(json_extract(p.details_json,'$.confidence'),0),
        COALESCE(json_extract(p.details_json,'$.is_scd2'),0),
        COALESCE(json_extract(p.details_json,'$.context'),p.provenance),
        COALESCE(json_extract(p.details_json,'$.notes'),''),p.source_db,p.target_db,
        json_extract(p.details_json,'$.healthy'),json_extract(p.details_json,'$.last_checked_at'),
        COALESCE(json_extract(p.details_json,'$.health_details'),''),p.created_at,p.created_at,p.provenance
 FROM shared_relation_projection p WHERE p.source_column IS NOT NULL AND p.target_column IS NOT NULL
 AND NOT EXISTS(SELECT 1 FROM shared_join_map m WHERE m.native_id=p.id)
 AND NOT EXISTS(SELECT 1 FROM join_catalog j WHERE
  j.source_schema=p.source_schema AND j.source_table=p.source_table AND j.source_column=p.source_column
  AND j.target_schema=p.target_schema AND j.target_table=p.target_table AND j.target_column=p.target_column);
INSERT INTO shared_join_map(native_id,legacy_id,origin)
 SELECT p.id,j.id,'native' FROM shared_relation_projection p JOIN join_catalog j
 ON j.source_db=p.source_db AND j.target_db=p.target_db
 AND j.source_schema=p.source_schema AND j.source_table=p.source_table AND j.source_column=p.source_column
 AND j.target_schema=p.target_schema AND j.target_table=p.target_table AND j.target_column=p.target_column
 WHERE NOT EXISTS(SELECT 1 FROM shared_join_map m WHERE m.native_id=p.id OR m.legacy_id=j.id)
 AND (json_type(p.details_json,'$.cardinality') IS NULL OR json_extract(p.details_json,'$.cardinality') IS j.cardinality)
 AND (json_type(p.details_json,'$.confidence') IS NULL OR json_extract(p.details_json,'$.confidence') IS j.confidence)
 AND (json_type(p.details_json,'$.healthy') IS NULL OR json_extract(p.details_json,'$.healthy') IS j.healthy)
 AND (json_type(p.details_json,'$.context') IS NULL OR json_extract(p.details_json,'$.context') IS j.context)
 AND (json_type(p.details_json,'$.notes') IS NULL OR json_extract(p.details_json,'$.notes') IS j.notes)
 AND (json_type(p.details_json,'$.is_scd2') IS NULL OR json_extract(p.details_json,'$.is_scd2') IS j.is_scd2)
 AND (json_type(p.details_json,'$.last_checked_at') IS NULL OR json_extract(p.details_json,'$.last_checked_at') IS j.last_checked_at);
'''


def _quarantine_sql(columns):
    encoded = ','.join("'" + column + "',j.\"" + column + '\"' for column in columns)
    return f'''INSERT OR IGNORE INTO shared_join_quarantine
      SELECT m.native_id,m.legacy_id,json_object({encoded}),
        'Historical pair cannot represent the complete native relation',
        strftime('%Y-%m-%dT%H:%M:%fZ','now')
      FROM shared_join_map m JOIN join_catalog j ON j.id=m.legacy_id
      WHERE NOT EXISTS(SELECT 1 FROM shared_relation_projection p WHERE p.id=m.native_id
                       AND p.source_column IS NOT NULL AND p.target_column IS NOT NULL);
      DELETE FROM join_catalog WHERE id IN(SELECT m.legacy_id FROM shared_join_map m
        WHERE NOT EXISTS(SELECT 1 FROM shared_relation_projection p WHERE p.id=m.native_id
                         AND p.source_column IS NOT NULL AND p.target_column IS NOT NULL));
      DELETE FROM shared_join_map WHERE NOT EXISTS(SELECT 1 FROM join_catalog j WHERE j.id=legacy_id);
    '''


def _triggers(quarantine):
    sql = ''
    for event in ('INSERT', 'UPDATE', 'DELETE'):
        sql += _trigger('shared_legacy_notes_' + event.lower(), event, 'data_annotations', _SYNC_NOTES)
        sql += _trigger('shared_legacy_joins_' + event.lower(), event, 'join_catalog', _SYNC_JOINS)
    sql += _trigger('shared_native_note_insert', 'INSERT', 'annotations', _NATIVE_NOTE_INSERT,
                    "EXISTS(SELECT 1 FROM shared_resource_scope WHERE id=NEW.resource)")
    sql += _trigger('shared_native_note_update', 'UPDATE', 'annotations', _NATIVE_NOTE_UPDATE + _SYNC_NOTES)
    sql += _trigger('shared_native_note_delete', 'DELETE', 'annotations', '''
      DELETE FROM data_annotations WHERE id IN(SELECT legacy_id FROM shared_annotation_map WHERE native_id=OLD.id);
      DELETE FROM annotations WHERE id IN(SELECT native_id FROM shared_annotation_map
        WHERE legacy_id IN(SELECT legacy_id FROM shared_annotation_map WHERE native_id=OLD.id));
      DELETE FROM shared_annotation_map WHERE NOT EXISTS(SELECT 1 FROM data_annotations a WHERE a.id=legacy_id);
    ''')
    # The historical uniqueness key omits source DBs. A direct insertion with
    # different DBs must fail even if its INSERT uses OR IGNORE.
    sql += '''DROP TRIGGER IF EXISTS shared_join_namespace_guard;
      CREATE TRIGGER shared_join_namespace_guard BEFORE INSERT ON join_catalog
      WHEN EXISTS(SELECT 1 FROM join_catalog j WHERE j.source_schema=NEW.source_schema
       AND j.source_table=NEW.source_table AND j.source_column=NEW.source_column
       AND j.target_schema=NEW.target_schema AND j.target_table=NEW.target_table
       AND j.target_column=NEW.target_column
       AND (j.source_db<>NEW.source_db OR j.target_db<>NEW.target_db))
      BEGIN SELECT RAISE(ABORT,'Historical join coordinates collide across data sources'); END;
    '''
    for event in ('INSERT', 'UPDATE'):
        sql += _trigger('shared_native_join_' + event.lower(), event, 'relations',
                        quarantine + '''
          DELETE FROM join_catalog WHERE id IN(SELECT legacy_id FROM shared_join_map WHERE native_id=NEW.id)
           AND NOT EXISTS(SELECT 1 FROM shared_relation_projection p WHERE p.id=NEW.id
                          AND p.source_column IS NOT NULL AND p.target_column IS NOT NULL);
          DELETE FROM shared_join_map WHERE native_id=NEW.id
           AND NOT EXISTS(SELECT 1 FROM join_catalog j WHERE j.id=legacy_id);
          SELECT CASE WHEN EXISTS(SELECT 1 FROM shared_relation_projection p JOIN join_catalog j
           ON j.source_schema=p.source_schema AND j.source_table=p.source_table AND j.source_column=p.source_column
           AND j.target_schema=p.target_schema AND j.target_table=p.target_table AND j.target_column=p.target_column
           WHERE p.id=NEW.id AND (j.source_db<>p.source_db OR j.target_db<>p.target_db))
           THEN RAISE(ABORT,'Historical join coordinates collide across data sources') END;
        ''' + _PROJECT_NATIVE_JOINS + '''
          UPDATE join_catalog SET
           (source_db,source_schema,source_table,source_column,target_db,target_schema,target_table,target_column)=
            (SELECT source_db,source_schema,source_table,source_column,target_db,target_schema,target_table,target_column
             FROM shared_relation_projection WHERE id=NEW.id),
           cardinality=COALESCE(json_extract(NEW.details_json,'$.cardinality'),'unknown'),
           confidence=COALESCE(json_extract(NEW.details_json,'$.confidence'),0),
           is_scd2=COALESCE(json_extract(NEW.details_json,'$.is_scd2'),0),
           context=COALESCE(json_extract(NEW.details_json,'$.context'),NEW.provenance),
           notes=COALESCE(json_extract(NEW.details_json,'$.notes'),''),
           healthy=json_extract(NEW.details_json,'$.healthy'),
           last_checked_at=json_extract(NEW.details_json,'$.last_checked_at'),
           health_details=COALESCE(json_extract(NEW.details_json,'$.health_details'),''),
           updated_at=strftime('%Y-%m-%dT%H:%M:%S','now')
          WHERE id IN(SELECT legacy_id FROM shared_join_map WHERE native_id=NEW.id);
        ''', "NEW.kind='join'")
    sql += _trigger('shared_native_join_delete', 'DELETE', 'relations', '''
      DELETE FROM join_catalog WHERE id IN(SELECT legacy_id FROM shared_join_map WHERE native_id=OLD.id);
      DELETE FROM shared_join_map WHERE native_id=OLD.id;
    ''')
    sql += _trigger('shared_native_join_reclassify', 'UPDATE', 'relations', '''
      DELETE FROM join_catalog WHERE id IN(SELECT legacy_id FROM shared_join_map WHERE native_id=NEW.id);
      DELETE FROM shared_join_map WHERE native_id=NEW.id;
    ''', "OLD.kind='join' AND NEW.kind<>'join'")
    for event in ('INSERT', 'UPDATE', 'DELETE'):
        sql += _trigger('shared_resource_' + event.lower(), event, 'resources', _SYNC_NOTES + _SYNC_JOINS)
    return sql


class SharedCatalog:
    def __init__(self, data_service):
        self.path = Path(data_service.path)
        self.data_service = data_service

    @contextmanager
    def resource_projection(self, connection):
        """Synchronize derived knowledge once per atomic resource batch.

        The guard only suspends recursive compatibility projections. Column FTS,
        namespace collision and category guards remain active. Direct SQLite
        writers keep the existing per-row triggers; the graph adapter supplies
        this batch boundary only while holding its own write transaction.
        """
        if not connection.in_transaction:
            raise ValueError('A resource projection batch requires an explicit transaction')
        owned = not connection.execute('SELECT 1 FROM shared_catalog_guard').fetchone()
        if owned:
            connection.execute('INSERT INTO shared_catalog_guard VALUES(1)')
        try:
            yield
            if owned:
                _execute_script(connection, _SYNC_NOTES + _SYNC_JOINS)
        finally:
            if owned:
                connection.execute('DELETE FROM shared_catalog_guard WHERE id=1')

    def install(self):
        from .column_projection import install_column_projection
        with connect(self.path, timeout=30) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            definitions = _definitions('annotation_store.py')
            _execute_script(db, definitions['_SCHEMA_SQL'])
            if 'search_text' not in {row[1] for row in db.execute('PRAGMA table_xinfo(data_annotations)')}:
                db.execute('ALTER TABLE data_annotations ADD COLUMN search_text TEXT GENERATED ALWAYS AS ('
                           + definitions['_SEARCH_TEXT_EXPR'] + ') VIRTUAL')
            for name in ('_FTS_SQL', '_TRIGGER_AI', '_TRIGGER_AD', '_TRIGGER_AU'):
                db.execute(definitions[name])
            definitions = _definitions('knowledge_manager.py')
            _execute_script(db, definitions['_SCHEMA_SQL'])
            existing = {row[1] for row in db.execute('PRAGMA table_info(join_catalog)')}
            for column, declaration in definitions['_MIGRATION_COLUMNS'].items():
                if column not in existing:
                    db.execute(f'ALTER TABLE join_catalog ADD COLUMN {column} {declaration}')
            for table in ('data_annotations', 'join_catalog'):
                if 'created_by' not in {row[1] for row in db.execute('PRAGMA table_info(' + table + ')')}:
                    db.execute('ALTER TABLE ' + table + " ADD COLUMN created_by TEXT NOT NULL DEFAULT 'unknown'")
            _execute_script(db, _BASE)
            quarantine = _quarantine_sql([row[1] for row in db.execute('PRAGMA table_info(join_catalog)')])
            _execute_script(db, _triggers(quarantine))
            install_column_projection(db)
            db.execute('INSERT INTO shared_catalog_guard VALUES(1)')
            # Preserve the entire old projection before removing an incomplete
            # pair from the executable catalog. Native knowledge is untouched.
            _execute_script(db, quarantine)
            # Project pre-existing native annotations without recreating their IDs.
            for row in list(db.execute('SELECT a.* FROM annotations a JOIN shared_resource_scope r ON r.id=a.resource '
                                       'WHERE NOT EXISTS(SELECT 1 FROM shared_annotation_map m WHERE m.native_id=a.id)')):
                if row['kind'] not in ANNOTATION_CATEGORIES and row['kind'] != 'note':
                    continue  # Preserve and report unknown pre-existing categories without guessing.
                scope = db.execute('SELECT * FROM shared_resource_scope WHERE id=?', (row['resource'],)).fetchone()
                category = 'tip' if row['kind'] == 'note' else row['kind']
                existing = db.execute('''SELECT id FROM data_annotations WHERE db=? AND schema_name=? AND table_name=?
                    AND column_name=? AND category=? AND content=?''',
                    (scope['db'], scope['schema_name'], scope['table_name'], scope['column_name'], category, row['text'])).fetchone()
                if existing:
                    continue  # Report a pre-existing ambiguity instead of overwriting provenance.
                cursor = db.execute('''INSERT INTO data_annotations(scope,db,schema_name,table_name,column_name,
                    category,content,source,confirmations,confirmed_by,created_by,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,'auto',?,?,?,?,?)''',
                    (scope['scope'], scope['db'], scope['schema_name'], scope['table_name'], scope['column_name'],
                     category, row['text'], int(row['status']=='confirmed'),
                     'harness:data.confirm' if row['status']=='confirmed' else '', row['provenance'],
                     row['created_at'], row['created_at']))
                db.execute('INSERT INTO shared_annotation_map VALUES(?,?,?,?)',
                           (row['id'], cursor.lastrowid, row['resource'], 'native'))
            _execute_script(db, _PROJECT_NATIVE_JOINS + _SYNC_NOTES + _SYNC_JOINS)
            db.execute("INSERT INTO data_annotations_fts(data_annotations_fts) VALUES('rebuild')")
            db.execute('DELETE FROM shared_catalog_guard')
        self.data_service._projection_context = self.resource_projection
        return self.report()

    def report(self):
        with connect(self.path) as db:
            db.execute('BEGIN')
            unprojected_notes = db.execute('SELECT count(*) FROM annotations a WHERE NOT EXISTS('
                'SELECT 1 FROM shared_annotation_map m WHERE m.native_id=a.id)').fetchone()[0]
            unprojected_joins = db.execute("SELECT count(*) FROM relations r WHERE kind='join' AND NOT EXISTS("
                'SELECT 1 FROM shared_join_map m WHERE m.native_id=r.id)').fetchone()[0]
            unresolved_notes = db.execute('SELECT count(*) FROM data_annotations a WHERE active=1 AND NOT EXISTS('
                'SELECT 1 FROM shared_annotation_targets t WHERE t.legacy_id=a.id)').fetchone()[0]
            unresolved_joins = db.execute('SELECT count(*) FROM join_catalog j WHERE NOT EXISTS('
                'SELECT 1 FROM shared_join_targets t WHERE t.legacy_id=j.id)').fetchone()[0]
            return {'shared_file': True, 'unprojected_native_annotations': unprojected_notes,
                    'annotation_categories': category_audit(db),
                    'unprojected_native_joins': unprojected_joins,
                    'quarantined_legacy_joins': db.execute('SELECT count(*) FROM shared_join_quarantine').fetchone()[0],
                    'legacy_temporal_relations_requiring_completion': db.execute(
                        'SELECT count(*) FROM join_catalog WHERE is_scd2<>0').fetchone()[0],
                    'unresolved_legacy_annotation_scopes': unresolved_notes,
                    'unresolved_legacy_joins': unresolved_joins,
                    'limits': ['Historical joins represent one column pair and cannot disambiguate equal coordinates across sources.',
                               'A historical SCD2 flag does not define validity predicates; complete it before reusing a temporal relation.',
                               'Native non-table/column annotations and ambiguous pre-existing entries remain native.',
                               'Unresolved legacy scopes stay recorded and are projected when their resources are discovered.',
                               'A default legacy confirmation count is not evidence of human approval.']}


