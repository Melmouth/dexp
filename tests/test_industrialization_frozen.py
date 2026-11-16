"""0003 replay is immutable and preserves the published 0.7 authorities."""
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import hashlib
import json
import os
import sqlite3
import shutil

import pytest

from harness.persistence import PersistenceSettings, connect, migration_context, register_tree
from harness.persistence.alembic.industrialization_0003 import snapshot


def old_contract(target):
    from harness.persistence.revisions import baseline_for, postgres_baseline_inventory
    canonical, objects = baseline_for(target.logical_name)
    value = {'canonical_authority': canonical, 'objects': objects, 'operator_extension': objects is None}
    if target.settings.mode == 'postgres':
        from harness.persistence.alembic.functions_0001 import _FUNCTIONS
        value['postgres_objects'] = postgres_baseline_inventory().get(canonical)
        value['functions_sha256'] = hashlib.sha256(_FUNCTIONS.encode()).hexdigest()
        if canonical == 'product.sqlite3':
            import harness.persistence.alembic.policies_0002 as policies
            value['policies_sha256'] = hashlib.sha256(Path(policies.__file__).read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def head_two(path, settings, monkeypatch, logical_name=None):
    from harness.persistence import revisions, sqlite_revisions
    with monkeypatch.context() as patch:
        patch.setattr(revisions, 'HEAD', '0002_state_contracts')
        patch.setattr(sqlite_revisions, 'HEAD', '0002_state_contracts')
        with migration_context():
            if settings.mode == 'postgres':
                db = connect(path)
            else:
                from alembic import command
                from alembic.config import Config
                from harness.persistence.sqlite_core import SQLiteCoreConnection
                db = SQLiteCoreConnection(path, logical_name or path.name, settings)
                db.target = SimpleNamespace(settings=settings, logical_name=logical_name or path.name, schema=None)
                configuration = Config()
                configuration.set_main_option('script_location', str(Path(revisions.__file__).with_name('alembic')))
                configuration.attributes.update(connection=db.core, adapter=db)
                command.upgrade(configuration, '0002_state_contracts')
                db.commit()
            with db:
                db.execute('UPDATE harness_schema_contracts SET baseline_sha256=?,revision=? WHERE id=1',
                           (old_contract(db.target), '0002_state_contracts'))
        return db


@pytest.fixture(params=['sqlite', 'postgres'])
def settings(request, tmp_path):
    if request.param == 'postgres':
        if not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'):
            pytest.skip('Explicit isolated state PostgreSQL required')
        value = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
            migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
            application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
            namespace='frozen-0003-' + uuid4().hex)
    else:
        value = PersistenceSettings(namespace='frozen-0003-' + uuid4().hex)
    register_tree(tmp_path, value)
    yield value
    if value.mode == 'postgres':
        import psycopg2
        from psycopg2 import sql
        with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db:
            with db.cursor() as cursor:
                for name in ('product.sqlite3', 'data/catalog.sqlite3'):
                    cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(value.database(name).schema)))


def test_snapshot_has_no_rows_and_covers_policies_native_ddl_and_fence():
    value = snapshot()
    assert value['runtime_service_imports'] is False and value['row_data_included'] is False
    assert set(value['migration_owned_sources']) == {'industrialization_0003.py', 'fence_0003.py', 'policies_0003.py'}
    for authority in value['authorities'].values():
        assert authority['sqlite'] and authority['postgres'] and authority['postgres_policies']
        assert all(not statement.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')) for statement in authority['sqlite'])
    assert 'knowledge_dependencies' in value['authorities']['product.sqlite3']['tables']


def test_declaration_cache_is_immutable_and_invalidated_by_file_identity(tmp_path, monkeypatch):
    import harness.persistence.alembic.industrialization_0003 as frozen
    for name in frozen._FILES:
        shutil.copy2(frozen._ROOT / name, tmp_path / name)
    monkeypatch.setattr(frozen, '_ROOT', tmp_path)
    reads = []
    original = Path.read_bytes
    def observed(path):
        if path.parent == tmp_path:
            reads.append(path.name)
        return original(path)
    monkeypatch.setattr(Path, 'read_bytes', observed)
    value = frozen.snapshot()
    initial_reads = len(reads)
    with pytest.raises(TypeError):
        value['revision'] = 'mutable'
    for _ in range(50):
        assert frozen.snapshot() is value
        assert frozen.contract_extension(None)
    assert len(reads) == initial_reads == 4
    fence = tmp_path / 'fence_0003.py'
    stamp = fence.stat()
    fence.write_bytes(original(fence) + b'\n# tampered\n')
    os.utime(fence, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with pytest.raises(ValueError, match='differs from its reviewed snapshot'):
        frozen.snapshot()


def test_fresh_revision_does_not_import_mutable_services_or_compile_ddl(tmp_path, settings, monkeypatch):
    import harness.product.admin_service as administration
    import harness.product.background_jobs as jobs
    import harness.product.documents as documents
    import harness.product.object_references as references
    import harness.knowledge as knowledge
    import harness.persistence.dialect as dialect
    from harness.persistence import revisions
    def forbidden(*args, **kwargs):
        raise AssertionError('A historical migration must not use live services or the evolving DDL compiler')
    with monkeypatch.context() as patch:
        for module in (administration, jobs, documents, references):
            patch.setattr(module, 'SCHEMA_SQL', 'CREATE TABLE forbidden_future_schema(x TEXT);')
        patch.setattr(knowledge, 'install_schema', forbidden)
        patch.setattr(knowledge, 'install_policies', forbidden)
        patch.setattr(dialect, 'compile_statement', forbidden)
        with migration_context():
            db = connect(tmp_path / 'product.sqlite3')
        db.close()
    with connect(tmp_path / 'product.sqlite3') as db:
        assert db.execute('SELECT version_num FROM alembic_version').fetchone()[0] == revisions.HEAD
        assert db.execute('SELECT count(*) FROM knowledge_dependencies').fetchone()[0] == 0


def test_head_two_upgrade_preserves_rows_and_fences_preopened_writer(tmp_path, settings, monkeypatch):
    path = tmp_path / 'product.sqlite3'
    db = head_two(path, settings, monkeypatch)
    with db:
        db.execute("INSERT INTO meta VALUES('schema_version','1')")
        db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)',
                   ('original-session', 'alice', 'space', 'codex', 'personal', 'Original title\nkept', 'binding', 'active', 123.5))
    db.close()
    if settings.mode == 'postgres':
        import psycopg2
        from psycopg2 import sql
        old = psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_DSN'])
        old.autocommit = True
        with old.cursor() as cursor:
            cursor.execute(sql.SQL('SET search_path TO {},pg_catalog').format(sql.Identifier(settings.database('product.sqlite3').schema)))
    else:
        old = sqlite3.connect(path)
        old.create_function('harness_writer_revision', 0, lambda: '0002_state_contracts')
    try:
        with migration_context():
            migrated = connect(path)
        migrated.close()
        with connect(path) as current:
            with current:
                if settings.mode == 'postgres':
                    current.execute("SELECT set_config('harness.service_scope','true',true)")
                row = current.execute('SELECT title,created_at FROM sessions WHERE id=?', ('original-session',)).fetchone()
                assert tuple(row) == ('Original title\nkept', 123.5)
                assert current.execute('SELECT count(*) FROM conversation_documents').fetchone()[0] == 0
        if settings.mode == 'postgres':
            with old.cursor() as cursor:
                cursor.execute('BEGIN')
                cursor.execute("SELECT set_config('harness.namespace',%s,true),set_config('harness.service_scope','true',true),set_config('harness.writer_revision','0002_state_contracts',true)",
                               (settings.database('product.sqlite3').schema,))
                with pytest.raises(Exception) as denied:
                    cursor.execute("INSERT INTO meta VALUES('obsolete','denied')")
                assert denied.value.pgcode == '23514'
                cursor.execute('ROLLBACK')
        else:
            with pytest.raises(sqlite3.DatabaseError, match='obsolete state writer'):
                old.execute("INSERT INTO meta VALUES('obsolete','denied')")
    finally:
        old.close()


def test_catalogue_head_two_upgrade_preserves_full_old_knowledge_without_certifying(tmp_path, settings, monkeypatch):
    from harness.relations import RelationStore
    path = tmp_path / 'data/catalog.sqlite3'
    path.parent.mkdir(parents=True)
    db = head_two(path, settings, monkeypatch, 'data/catalog.sqlite3')
    definition = {'schema_version': 1, 'name': 'Retained business rule',
        'source': 'data://source/main/orders', 'target': 'data://source/main/suppliers',
        'keys': [{'source': 'supplier_id', 'target': 'id'}, {'source': 'org', 'target': 'org'}],
        'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
            'right': {'type': 'boolean', 'value': False}},
        'temporal': {'at': {'side': 'source', 'column': 'effective_at'},
            'start': {'side': 'target', 'column': 'valid_from'}, 'end': {'side': 'target', 'column': 'valid_to'}},
        'provenance': {'ref': 'retained evidence', 'method': 'declared'}}
    with db:
        db.execute('''INSERT INTO resources(id,source,namespace,name,columns_json,observed_at)
            VALUES(?,?,?,?,?,?)''', ('data://source/main/orders', 'source', 'main', 'orders', '[]', '2026-01-01'))
        db.execute('INSERT INTO annotations VALUES(?,?,?,?,?,?,?)',
            ('old-annotation', 'data://source/main/orders', 'rule', 'Exact original\nannotation é',
             'confirmed', 'Old provenance preserved', '2026-01-01'))
        stored = RelationStore(db).put(definition, status='approved')
        old_definition = db.execute('SELECT definition_json FROM relation_revisions WHERE relation_id=?', (stored['id'],)).fetchone()[0]
    db.close()
    with migration_context():
        migrated = connect(path)
    migrated.close()
    with connect(path) as current:
        assert tuple(current.execute('SELECT text,status,provenance FROM annotations WHERE id=?', ('old-annotation',)).fetchone()) == (
            'Exact original\nannotation é', 'confirmed', 'Old provenance preserved')
        assert current.execute('SELECT definition_json FROM relation_revisions WHERE relation_id=?', (stored['id'],)).fetchone()[0] == old_definition
        assert current.execute('SELECT status FROM relation_definitions WHERE id=?', (stored['id'],)).fetchone()[0] == 'approved'
        assert current.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0] == 0
