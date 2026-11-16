"""Transactional projection of canonical schemas into the original FTS index.

Triggers are pure SQLite: another process can refresh resources without Python
UDF registration. Initialization never queries a source, seeds knowledge, or
commits the caller's transaction. ColumnIndex remains the original search engine.
"""
from __future__ import annotations

import sqlite3

from harness.data import catalog_index as index


_COLUMNS = ('db', 'schema_name', 'table_name', 'column_name', 'data_type',
            'ordinal_position', 'column_comment', 'table_comment', 'comment_fr',
            'comment_en', 'search_text', 'indexed_at')
_KEYS = ('db', 'schema_name', 'table_name', 'column_name')
_VIEW = 'harness_canonical_columns_v1'


def _statements(connection, script):
    pending = ''
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            connection.execute(pending)
            pending = ''
    if pending.strip():
        connection.execute(pending)


def _literal(text):
    return "'" + text.replace("'", "''") + "'"


def _text(value, *paths):
    choices = [f"CASE WHEN json_type({value},'{path}')='text' THEN "
               f"NULLIF(json_extract({value},'{path}'),'') END" for path in paths]
    return 'COALESCE(' + ','.join([*choices, "''"]) + ')'


def _strip(value):
    # SQLite trim() otherwise removes spaces only; Python str.strip() also
    # removes line breaks and Unicode whitespace in multiline descriptions.
    codes = '9,10,11,12,13,28,29,30,31,32,133,160,5760,8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288'
    return f'trim({value},char({codes}))'


def _language(raw, language):
    # Same [FR]...[EN] and untagged-comment semantics as ColumnIndex.
    after_fr = f"substr({raw},instr(lower({raw}),'[fr]')+4)"
    english = _strip(f"CASE WHEN instr(lower({after_fr}),'[en]')>0 THEN "
                     f"substr({after_fr},instr(lower({after_fr}),'[en]')+4) ELSE '' END")
    if language == 'fr':
        body = f"CASE WHEN instr(lower({after_fr}),'[en]')>0 THEN " \
               f"substr({after_fr},1,instr(lower({after_fr}),'[en]')-1) ELSE {after_fr} END"
        return _strip(f"CASE WHEN instr(lower({raw}),'[fr]')>0 THEN {body} ELSE {raw} END")
    return (f"CASE WHEN instr(lower({raw}),'[fr]')=0 OR upper({english}) "
            f"IN ('TO INFORM.','TO INFORM','.TO INFORM.') THEN '' ELSE {english} END")


def _tokens(name):
    # json_quote keeps quoted/backslash-containing identifiers safe while splitting
    # underscore tokens; joining the dictionary preserves repeated abbreviation order.
    items = f"'[' || replace(json_quote(lower({name})),'_','\",\"') || ']'"
    expansions = (f"SELECT a.expansion FROM json_each({items}) token JOIN abbreviations a "
                  "ON a.word=token.value ORDER BY CAST(token.key AS INTEGER)")
    return (f"replace(lower({name}),'_',' ') || COALESCE((SELECT ' ' || group_concat(expansion,' ') "
            f"FROM ({expansions})), '')")


def _first_sentence(value):
    return _strip(f"CASE WHEN instr({value},'.')>0 THEN substr({value},1,instr({value},'.')-1) ELSE {value} END")


def _projection_view():
    abbreviations = ','.join('(' + _literal(key) + ',' + _literal(value) + ')'
                             for key, value in index.ABBREV_MAP.items())
    column_comment = _text('c.value', '$.column_comment', '$.comment', '$.description')
    table_comment = _text('r.metadata_json', '$.properties.table_comment', '$.properties.comment', '$.properties.description')
    column_fr, column_en = _text('c.value', '$.comment_fr'), _text('c.value', '$.comment_en')
    table_fr = _text('r.metadata_json', '$.properties.comment_fr')
    table_en = _text('r.metadata_json', '$.properties.comment_en')
    parts = [_tokens('column_name'), _tokens('table_name'), "replace(schema_name,'_',' ')", 'data_type',
             'comment_fr', 'comment_en', 'table_fr_first', 'table_en_first']
    text = " || ' ' || ".join(f'({part})' for part in parts)
    return f'''CREATE VIEW IF NOT EXISTS {_VIEW} AS
        WITH abbreviations(word,expansion) AS (VALUES {abbreviations}),
        raw AS (
            SELECT r.id AS resource_id,r.source AS db,r.namespace AS schema_name,r.name AS table_name,
                json_extract(c.value,'$.name') AS column_name,
                {_text('c.value', '$.type', '$.data_type')} AS data_type,
                CASE WHEN json_type(c.value,'$.ordinal_position')='integer'
                      AND json_extract(c.value,'$.ordinal_position')>0
                     THEN json_extract(c.value,'$.ordinal_position') ELSE CAST(c.key AS INTEGER)+1 END AS ordinal_position,
                {column_comment} AS column_comment,{table_comment} AS table_comment,
                {column_fr} AS column_fr_explicit,{column_en} AS column_en_explicit,
                {table_fr} AS table_fr_explicit,{table_en} AS table_en_explicit,
                COALESCE((SELECT MAX(json_extract(o.value,'$.observed_at'))
                    FROM json_each(r.metadata_json,'$.observations') o
                    WHERE json_type(o.value,'$.node.properties.columns')='array'
                      AND json_extract(o.value,'$.status')='active'),
                    json_extract(r.metadata_json,'$.historical_schema.observed_at'),r.observed_at) AS indexed_at
            FROM resources r JOIN json_each(r.columns_json) c
            WHERE r.kind='dataset' AND r.status='active' AND json_type(r.columns_json)='array'
                AND json_type(c.value,'$.name')='text' AND json_extract(c.value,'$.name')<>''
                AND json_type(r.metadata_json,'$.conflicts."properties.columns"') IS NULL
        ), localized AS (
            SELECT *,COALESCE(NULLIF(column_fr_explicit,''),{_language('column_comment', 'fr')}) AS comment_fr,
                COALESCE(NULLIF(column_en_explicit,''),{_language('column_comment', 'en')}) AS comment_en,
                COALESCE(NULLIF(table_fr_explicit,''),{_language('table_comment', 'fr')}) AS table_fr,
                COALESCE(NULLIF(table_en_explicit,''),{_language('table_comment', 'en')}) AS table_en
            FROM raw
        ), sentences AS (
            SELECT *,{_first_sentence('table_fr')} AS table_fr_first,
                {_first_sentence('table_en')} AS table_en_first FROM localized
        )
        SELECT resource_id,db,schema_name,table_name,column_name,data_type,ordinal_position,
            column_comment,table_comment,comment_fr,comment_en,trim({text}) AS search_text,indexed_at
        FROM sentences'''


def _upsert(where='1'):
    mutable = [name for name in _COLUMNS if name not in _KEYS]
    assignment = ','.join(f'{name}=excluded.{name}' for name in mutable)
    changed = ' OR '.join(f'column_metadata.{name} IS NOT excluded.{name}' for name in mutable)
    return (f"INSERT INTO column_metadata({','.join(_COLUMNS)}) "
            f"SELECT {','.join(_COLUMNS)} FROM {_VIEW} WHERE {where} "
            f"ON CONFLICT({','.join(_KEYS)}) DO UPDATE SET {assignment} WHERE {changed};")


def _refresh_status(source, namespace, observed_at):
    predicate = f'db={source} AND schema_name={namespace}'
    return f'''INSERT INTO column_index_status(db,schema_name,column_count,comment_count,indexed_at,duration_secs)
        SELECT {source},{namespace},COUNT(*),
            COALESCE(SUM(CASE WHEN comment_fr<>'' OR comment_en<>'' THEN 1 ELSE 0 END),0),
            COALESCE(MIN(indexed_at),{observed_at}),NULL FROM column_metadata WHERE {predicate}
        ON CONFLICT(db,schema_name) DO UPDATE SET column_count=excluded.column_count,
            comment_count=excluded.comment_count,indexed_at=excluded.indexed_at,duration_secs=NULL
        WHERE column_index_status.column_count IS NOT excluded.column_count
            OR column_index_status.comment_count IS NOT excluded.comment_count
            OR column_index_status.indexed_at IS NOT excluded.indexed_at
            OR column_index_status.duration_secs IS NOT NULL;'''


def install_column_projection(connection: sqlite3.Connection) -> None:
    """Install/backfill inside the caller's transaction; never commit or source I/O."""
    if not connection.in_transaction:
        raise ValueError('Install the column projection inside an explicit transaction')
    had_fts = connection.execute("SELECT 1 FROM sqlite_master WHERE name='column_metadata_fts'").fetchone()
    _statements(connection, index._SCHEMA_SQL)
    for statement in (index._FTS_SQL, index._TRIGGER_AI, index._TRIGGER_AD, index._TRIGGER_AU):
        connection.execute(statement)
    if not had_fts:
        connection.execute("INSERT INTO column_metadata_fts(column_metadata_fts) VALUES('rebuild')")
    connection.execute(_projection_view())
    match_new = 'db=NEW.source AND schema_name=NEW.namespace AND table_name=NEW.name'
    match_old = 'db=OLD.source AND schema_name=OLD.namespace AND table_name=OLD.name'
    current = f"SELECT column_name FROM {_VIEW} WHERE resource_id=NEW.id"
    # A resource's native identity owns its projected column rows. Unrelated
    # pre-existing legacy rows are retained; there is no blanket index reset.
    insert = (f'DELETE FROM column_metadata WHERE {match_new} AND column_name NOT IN ({current});'
              + _upsert('resource_id=NEW.id')
              + _refresh_status('NEW.source', 'NEW.namespace', 'NEW.observed_at'))
    update = (f'DELETE FROM column_metadata WHERE {match_old} AND '
              f"(NEW.kind<>'dataset' OR NEW.source<>OLD.source OR NEW.namespace<>OLD.namespace "
              f'OR NEW.name<>OLD.name OR column_name NOT IN ({current}));'
              + _upsert('resource_id=NEW.id')
              + _refresh_status('OLD.source', 'OLD.namespace', 'OLD.observed_at')
              + _refresh_status('NEW.source', 'NEW.namespace', 'NEW.observed_at'))
    delete = (f'DELETE FROM column_metadata WHERE {match_old};'
              + _refresh_status('OLD.source', 'OLD.namespace', 'OLD.observed_at'))
    for event, condition, body in (
        ('INSERT', "NEW.kind='dataset'", insert),
        ('UPDATE', "NEW.kind='dataset' OR OLD.kind='dataset'", update),
        ('DELETE', "OLD.kind='dataset'", delete),
    ):
        connection.execute(f'CREATE TRIGGER IF NOT EXISTS harness_columns_{event.lower()} '
                           f'AFTER {event} ON resources WHEN {condition} BEGIN {body} END')
    connection.execute(f'''DELETE FROM column_metadata WHERE EXISTS(
        SELECT 1 FROM resources r WHERE r.kind='dataset' AND r.source=column_metadata.db
            AND r.namespace=column_metadata.schema_name AND r.name=column_metadata.table_name)
        AND NOT EXISTS(SELECT 1 FROM {_VIEW} p WHERE p.db=column_metadata.db
            AND p.schema_name=column_metadata.schema_name AND p.table_name=column_metadata.table_name
            AND p.column_name=column_metadata.column_name)''')
    connection.execute(_upsert())
    scopes = connection.execute("SELECT source,namespace,MAX(observed_at) FROM resources WHERE kind='dataset' "
                                "GROUP BY source,namespace").fetchall()
    for source, namespace, observed_at in scopes:
        connection.execute(_refresh_status(_literal(source), _literal(namespace), _literal(observed_at)))
