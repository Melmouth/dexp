"""Offline operator KM reset, preserving sources, conversations and technical graph."""
from __future__ import annotations

from contextlib import ExitStack, closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from harness.config import Config
from harness.persistence.backup import (
    RESTORE_MARKER, _local_state_roots, _local_workspace_inventory, backup_sqlite_product,
)
from harness.persistence.revisions import HEAD
from harness.product_release import _atomic_json, digest, snapshot_sqlite_database
from .config import ProductConfig
from .store import ProductError, fingerprint


_EXCLUDED = {'workers', 'credentials', 'auth', 'secrets', '.codex', '.claude', '.ssh'}
_KM_AUTHORITIES = ('data/catalog.sqlite3', 'join_catalog.db', 'annotations.db',
    'legacy/catalog.sqlite3', 'legacy/join_catalog.db', 'legacy/annotations.db')
_ARCHIVES = {'backup', 'backups', 'archive', 'archives', 'snapshots', 'copies'}
_CANONICAL = {'knowledge_objects', 'knowledge_versions', 'knowledge_version_states', 'knowledge_policies',
    'knowledge_workspace_policies', 'knowledge_events', 'knowledge_receipts', 'knowledge_outbox',
    'knowledge_legacy_map', 'knowledge_validations', 'knowledge_identity_index', 'knowledge_assistance'}
_LEGACY = {'annotations', 'data_annotations', 'shared_annotation_map', 'join_catalog', 'shared_join_map',
    'shared_join_quarantine', 'relation_legacy_versions', 'relations', 'relation_definitions',
    'relation_revisions', 'relation_validations'}
_PRODUCT = {'knowledge_dependencies', 'knowledge_verifications', 'knowledge_verification_keys',
    'frontend_commands'}


def _quote(value):
    return '"' + value.replace('"', '""') + '"'


def _tables(db, schema='main'):
    return {row[0] for row in db.execute(f'SELECT name FROM {_quote(schema)}.sqlite_master WHERE type=\'table\'')}


def _safe_path(path):
    path = Path(path).absolute()
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise ProductError('knowledge_reset_unsafe_path', 'Une autorité de maintenance ne peut pas être un lien.', 409)
    if path.is_file() and path.stat().st_nlink != 1:
        raise ProductError('knowledge_reset_unsafe_path', 'Une autorité de maintenance ne peut pas partager ses données par lien physique.', 409)
    return path.resolve()


def _active_jobs(db):
    tables = _tables(db)
    for table in ('tasks', 'task_dispatch', 'native_login_dispatch'):
        if table in tables and db.execute(f'''SELECT 1 FROM {_quote(table)}
                WHERE status IN ('queued','running','waiting','finalizing') LIMIT 1''').fetchone():
            raise ProductError('knowledge_reset_busy', 'Des traitements sont encore actifs ; arrêtez les writers.', 409)
    if 'native_account_leases' in tables and db.execute('SELECT 1 FROM native_account_leases LIMIT 1').fetchone():
        raise ProductError('knowledge_reset_busy', 'Une exécution native conserve encore son bail.', 409)
    if 'catalog_refresh_jobs' in tables and db.execute(
            "SELECT 1 FROM catalog_refresh_jobs WHERE status='running' LIMIT 1").fetchone():
        raise ProductError('knowledge_reset_busy', 'Une maintenance du catalogue est encore active.', 409)


def _dependency_guard(db, workspace_id, *, reset_conversations=False):
    statement = 'SELECT 1 FROM knowledge_dependencies WHERE workspace_id=?'
    if reset_conversations:
        statement += ' AND session_id NOT IN (SELECT id FROM sessions WHERE workspace_id=?)'
    parameters = (workspace_id, workspace_id) if reset_conversations else (workspace_id,)
    if 'knowledge_dependencies' in _tables(db) and db.execute(statement + ' LIMIT 1', parameters).fetchone():
        # Removing dependency authority would broaden future sharing of old
        # private histories. Refuse until an explicit retirement policy exists.
        raise ProductError('knowledge_reset_dependencies_present',
            'Des historiques dépendent encore du KM ; leur autorité doit être conservée avant tout reset.', 409)


def _separate_roots(roots, config, workspaces):
    members = {item.id: item for item in workspaces}
    items = list(roots.items())
    for index, (left_key, left) in enumerate(items):
        for right_key, right in items[index + 1:]:
            if not (left.is_relative_to(right) or right.is_relative_to(left)
                    or left.exists() and right.exists() and left.samefile(right)):
                continue
            parent_key, parent, child_key, child = ((left_key, left, right_key, right)
                if left_key == 'product' else (right_key, right, left_key, left))
            identity = child_key.removeprefix('workspace:')
            member = members.get(identity)
            expected = config.state / 'managed-workspaces' / hashlib.sha256(identity.encode()).hexdigest()
            if (parent_key == 'product' and member is not None and member.managed
                    and parent == config.state and child == expected / 'state'
                    and member.config_path == expected / 'config' / 'harness.toml'):
                continue
            raise ProductError('knowledge_reset_shared_state',
                'Les autorités physiques doivent être distinctes et sans imbrication hors espaces gérés canoniques.', 409)


def _discover(root, protected_sources, legacy_databases=()):
    """Admit declared internal authorities, never recursively adopt database copies."""
    found = []
    explicit = set()
    for value in legacy_databases:
        relative = Path(value)
        if (relative.is_absolute() or '..' in relative.parts or not relative.parts
                or any(part.lower() in _EXCLUDED | _ARCHIVES for part in relative.parts)
                or relative.suffix not in ('.db', '.sqlite', '.sqlite3')):
            raise ProductError('knowledge_reset_unsafe_path', 'Un catalogue adopté doit être un chemin interne explicite hors archives et secrets.', 409)
        explicit.add(relative.as_posix())
    for relative in sorted(set(_KM_AUTHORITIES) | explicit):
        path = _safe_path(root / relative)
        if not path.is_file():
            if relative in explicit:
                raise ProductError('knowledge_reset_catalogue_missing', 'Un catalogue explicitement adopté est absent.', 409)
            continue
        if path in protected_sources:
            raise ProductError('knowledge_reset_source_overlap', 'Une source ne peut pas servir d’autorité de maintenance.', 409)
        with path.open('rb') as stream:
            header = stream.read(16)
        if header != b'SQLite format 3\x00':
            raise ProductError('knowledge_reset_unreadable_state', 'Une base interne doit être vérifiée avant maintenance.', 409)
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            tables = _tables(db)
        if tables & (_CANONICAL | _LEGACY):
            found.append(path)
        elif relative in explicit:
            raise ProductError('knowledge_reset_catalogue_missing', 'Le catalogue adopté ne contient pas de connaissances reconnues.', 409)
    return found


def _protected_fingerprint(db, schema, tables, touched, *, retired_workspace=None):
    # Hash metadata and non-secret product records, never credential stores.
    protected = sorted(table for table in tables - touched if table in (
        'resources', 'knowledge_workspace_policies', 'relation_observations', 'sessions', 'tasks',
        'bindings', 'provider_accounts', 'native_session_state', 'events',
        'product_event_audiences', 'product_projection_receipts') or table.startswith('graph_'))
    result = {}
    for table in protected:
        statement = f'SELECT * FROM {_quote(schema)}.{_quote(table)}'
        args = ()
        if table == 'sessions' and retired_workspace is not None:
            # The reset may only change the status of sessions in this workspace.
            statement = '''SELECT id,user_id,workspace_id,provider,account_id,title,binding_id,
                CASE WHEN workspace_id=? THEN NULL ELSE status END,created_at FROM sessions'''
            args = (retired_workspace,)
        values = sorted(json.dumps(list(row), sort_keys=True, default=str) for row in
            db.execute(statement, args))
        result[table] = {'rows': len(values), 'sha256': hashlib.sha256(json.dumps(values).encode()).hexdigest()}
    if 'relation_definitions' in tables:
        prefix = _quote(schema) + '.'
        condition = "id LIKE 'observation:%'"
        if 'relation_observations' in tables:
            condition += f' OR id IN (SELECT relation_id FROM {prefix}relation_observations)'
        for table, where in (('relation_definitions', condition), ('relation_revisions',
                f'relation_id IN (SELECT id FROM {prefix}relation_definitions WHERE {condition})')):
            if table in tables:
                values = sorted(json.dumps(list(row), sort_keys=True, default=str) for row in
                    db.execute(f'SELECT * FROM {prefix}{table} WHERE {where}'))
                result['technical_' + table] = {'rows': len(values),
                    'sha256': hashlib.sha256(json.dumps(values).encode()).hexdigest()}
    return result


def _inventory(db, schema, tables):
    prefix = _quote(schema) + '.'
    counts = {table: db.execute(f'SELECT count(*) FROM {prefix}{_quote(table)}').fetchone()[0]
              for table in sorted(tables & (_CANONICAL | _LEGACY))}
    groups = {}

    def record(table, source, provenance, technical=False):
        key = (table, source, hashlib.sha256(str(provenance).encode()).hexdigest(), technical)
        groups[key] = groups.get(key, 0) + 1

    if 'knowledge_versions' in tables:
        for sources, provenance in db.execute(f'SELECT sources_json,provenance_json FROM {prefix}knowledge_versions'):
            for source in json.loads(sources):
                record('knowledge_versions', source, provenance)
    if 'annotations' in tables:
        for resource, provenance in db.execute(f'SELECT resource,provenance FROM {prefix}annotations'):
            record('annotations', resource.split('/')[2] if resource.startswith('data://') else 'unspecified', provenance)
    if 'data_annotations' in tables:
        columns = {row[1] for row in db.execute(f'PRAGMA {schema}.table_info(data_annotations)')}
        if {'db', 'source'} <= columns:
            for source, provenance in db.execute(f'SELECT db,source FROM {prefix}data_annotations'):
                record('data_annotations', source, provenance)
    if 'relations' in tables:
        for identifier, source, kind, provenance in db.execute(f'SELECT id,source,kind,provenance FROM {prefix}relations'):
            record('relations', source, provenance, identifier.startswith('observation:') or kind in ('foreign_key', 'foreign-key'))
    if 'relation_revisions' in tables:
        for identifier, definition in db.execute(f'SELECT relation_id,definition_json FROM {prefix}relation_revisions'):
            content = json.loads(definition)
            record('relation_revisions', content.get('source', 'unspecified'),
                json.dumps(content.get('provenance'), sort_keys=True), identifier.startswith('observation:'))
    return {'counts': counts, 'source_provenance': [
        {'table': table, 'source': source, 'provenance_sha256': provenance, 'technical_observation': technical, 'rows': count}
        for (table, source, provenance, technical), count in sorted(groups.items())]}


def _fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _drop_triggers(db, schema, touched):
    rows = list(db.execute(f'''SELECT name,sql FROM {_quote(schema)}.sqlite_master
        WHERE type='trigger' ORDER BY name'''))
    selected = [(name, sql) for name, sql in rows if db.execute(
        f'SELECT tbl_name FROM {_quote(schema)}.sqlite_master WHERE name=?', (name,)).fetchone()[0] in touched]
    for name, _ in selected:
        db.execute(f'DROP TRIGGER {_quote(schema)}.{_quote(name)}')
    return selected


def _restore_triggers(db, schema, triggers):
    for name, statement in triggers:
        match = re.match(r'(?is)^(CREATE\s+TRIGGER\s+(?:IF\s+NOT\s+EXISTS\s+)?)(.*)$', statement)
        if not match:
            raise ProductError('knowledge_reset_trigger_invalid', 'Un garde de maintenance doit être réconcilié.', 409)
        db.execute(match[1] + schema + '.' + match[2])
        restored = db.execute(f'SELECT sql FROM {_quote(schema)}.sqlite_master WHERE type=\'trigger\' AND name=?', (name,)).fetchone()
        if restored is None or restored[0] != statement:
            raise ProductError('knowledge_reset_trigger_invalid', 'Un garde restauré diffère de son état initial.', 409)


def _catalogue(db, schema, tables, tenant_id, workspace_id):
    prefix = _quote(schema) + '.'
    counts = {}
    unknown = {table for table in tables if table.startswith('knowledge_')} - _CANONICAL
    if unknown:
        raise ProductError('knowledge_reset_unknown_schema', 'Le schéma KM exige une maintenance explicitement prise en charge.', 409)

    def delete(table, where='1', args=()):
        if table in tables:
            counts[table] = db.execute(f'DELETE FROM {prefix}{_quote(table)} WHERE {where}', args).rowcount

    objects = f'SELECT id FROM {prefix}knowledge_objects WHERE tenant_id=? AND workspace_id=?'
    scope = (tenant_id, workspace_id)
    delete('knowledge_assistance', 'tenant_id=? AND workspace_id=?', scope)
    delete('knowledge_identity_index', 'tenant_id=? AND workspace_id=?', scope)
    if 'knowledge_objects' in tables:
        # Unscoped retained tables are only safe in a dedicated workspace state.
        foreign = db.execute(f'''SELECT 1 FROM {prefix}knowledge_objects
            WHERE tenant_id<>? OR workspace_id<>? LIMIT 1''', scope).fetchone()
        if foreign and tables & _LEGACY:
            raise ProductError('knowledge_reset_shared_state', 'Les connaissances héritées partagent un autre espace ; séparez cette autorité.', 409)
        versions = f'SELECT id FROM {prefix}knowledge_versions WHERE object_id IN ({objects})'
        for table in ('knowledge_outbox', 'knowledge_events'):
            delete(table, 'tenant_id=? AND workspace_id=?', scope)
        for table in ('knowledge_validations', 'knowledge_legacy_map', 'knowledge_policies'):
            delete(table, f'object_id IN ({objects})', scope)
        delete('knowledge_version_states', f'version_id IN ({versions})', scope)
        delete('knowledge_versions', f'object_id IN ({objects})', scope)
        delete('knowledge_objects', 'tenant_id=? AND workspace_id=?', scope)
    for table in ('knowledge_receipts',):
        delete(table, 'tenant_id=? AND workspace_id=?', scope)
    # These retained stores are workspace-local. Technical graph observations
    # live in graph_* and observation: relation definitions and remain intact.
    for table in ('shared_annotation_map', 'shared_join_map', 'shared_join_quarantine', 'annotations',
                  'data_annotations', 'join_catalog', 'relation_legacy_versions'):
        delete(table)
    if 'relations' in tables:
        delete('relations', "id NOT LIKE 'observation:%' AND kind NOT IN ('foreign_key','foreign-key')")
    if 'relation_definitions' in tables:
        condition = "id NOT LIKE 'observation:%'"
        if 'relation_observations' in tables:
            condition += f' AND id NOT IN (SELECT relation_id FROM {prefix}relation_observations)'
        relation_ids = f'SELECT id FROM {prefix}relation_definitions WHERE {condition}'
        for table in ('relation_validations', 'relation_revisions'):
            delete(table, f'relation_id IN ({relation_ids})')
        delete('relation_definitions', condition)
    if 'data_annotations_fts' in tables:
        db.execute(f"INSERT INTO {prefix}data_annotations_fts(data_annotations_fts) VALUES('rebuild')")
    if {'resource_search_fts', 'annotations'} <= tables:
        # Annotation triggers were suspended for the atomic purge. Refresh only
        # their enrichment column; resource names, columns and documentation
        # retain their existing index values and technical provenance.
        db.execute(f'''UPDATE {prefix}resource_search_fts AS indexed SET annotations=COALESCE(
            (SELECT group_concat(a.text, ' ') FROM {prefix}annotations a
             WHERE a.resource=indexed.resource_id AND a.status='confirmed'), '')''')
    if {'relation_observations', 'relation_definitions'} <= tables and db.execute(f'''SELECT 1 FROM
            {prefix}relation_observations o LEFT JOIN {prefix}relation_definitions d ON d.id=o.relation_id
            WHERE d.id IS NULL LIMIT 1''').fetchone():
        raise ProductError('knowledge_reset_integrity_failed', 'Une observation technique ne possède plus sa relation.', 409)
    return counts


def _product(db, workspace_id, *, reset_conversations=False):
    tables = _tables(db)
    counts = {}

    def delete(table, where, args=(workspace_id,)):
        if table in tables:
            counts[table] = db.execute(f'DELETE FROM {_quote(table)} WHERE {where}', args).rowcount

    sessions = 'SELECT id FROM sessions WHERE workspace_id=?'
    delete('knowledge_verification_keys', 'verification_id IN (SELECT id FROM knowledge_verifications WHERE workspace_id=?)')
    delete('knowledge_verifications', 'workspace_id=?')
    delete('knowledge_dependencies', 'workspace_id=?')
    # The event ledger is evidence, not current KM. History/outbox projections
    # can legitimately pin its sequence numbers. Retain the complete ledger and
    # audiences; retiring the selected conversations closes their presentation.
    delete('frontend_commands', f'''((operation LIKE 'knowledge.%' OR key LIKE 'knowledge-outbox:%'
        OR key LIKE 'knowledge-object:%') AND session_id IN ({sessions})) OR session_id=?''',
        (workspace_id, 'knowledge-inbox:' + workspace_id))
    if reset_conversations:
        db.execute("""UPDATE decisions SET status='superseded',decided_at=?
            WHERE status='pending' AND session_id IN (SELECT id FROM sessions WHERE workspace_id=?)""",
            (datetime.now(timezone.utc).timestamp(), workspace_id))
        counts['sessions_retired'] = db.execute(
            "UPDATE sessions SET status='deleted' WHERE workspace_id=? AND status='active'", (workspace_id,)).rowcount
    return counts


def preview_reset(config_path, workspace_id, *, connector_registry=None):
    """Read the named local authorities without acquiring a write lock."""
    config = ProductConfig.load(Path(config_path))
    if config.persistence is not None and config.persistence.mode != 'sqlite':
        raise ProductError('knowledge_reset_mode_unsupported', 'Le reset est réservé aux autorités SQLite arrêtées.', 409)
    primary = _safe_path(config.state / 'product.sqlite3')
    with closing(sqlite3.connect(primary.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        workspaces, _, _ = _local_workspace_inventory(config, db,connector_registry=connector_registry)
        conversations = db.execute("SELECT count(*) FROM sessions WHERE workspace_id=? AND status='active'",
                                   (workspace_id,)).fetchone()[0]
    roots = _local_state_roots(config, workspaces,connector_registry=connector_registry)
    target = roots.get('workspace:' + workspace_id)
    if target is None:
        raise ProductError('workspace_not_found', 'Espace configuré introuvable.', 404)
    sources = set()
    for workspace in workspaces:
        if workspace.config_path:
            base = Config.load(workspace.config_path,connector_registry=connector_registry)
            sources.update((base.workspace / item['location']).resolve() for item in base.sources.values()
                           if item.get('driver') == 'sqlite' and isinstance(item.get('location'), str))
    inventory = {}
    for path in _discover(_safe_path(target), sources):
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            tables = sorted(_tables(db) & (_CANONICAL | _LEGACY))
            inventory[str(path)] = {table: db.execute(f'SELECT count(*) FROM {_quote(table)}').fetchone()[0]
                                    for table in tables}
    return {'status': 'preview', 'workspace_id': workspace_id, 'active_sessions': conversations,
            'catalogue_inventory': inventory, 'source_copied': False, 'sources_contacted': False}


def reset_knowledge(config_path, workspace_id, *, operator_id, idempotency_key, backup_output,
                    quiescent=False, confirm_reset_knowledge=False, legacy_databases=(), reset_conversations=False,
                    connector_registry=None):
    """Explicit destructive maintenance; never registered as a model capability."""
    if not quiescent or not confirm_reset_knowledge or not operator_id or not idempotency_key:
        raise ProductError('knowledge_reset_confirmation_required', 'Confirmez la maintenance arrêtée et fournissez une identité et une clé.', 409)
    if any(not isinstance(value, str) or len(value) > 512 or any(ord(c) < 32 for c in value)
           for value in (operator_id, idempotency_key)):
        raise ProductError('knowledge_reset_invalid', 'Identité ou clé de maintenance invalide.', 400)
    config = ProductConfig.load(Path(config_path))
    if config.persistence is not None and config.persistence.mode != 'sqlite':
        raise ProductError('knowledge_reset_mode_unsupported', 'Le reset KM prend uniquement en charge les autorités SQLite arrêtées.', 409)
    root = _safe_path(config.state)
    primary = _safe_path(root / 'product.sqlite3')
    backup_output = _safe_path(backup_output)
    parameters = {'tenant_id': config.tenant_id, 'state': str(root), 'workspace_id': workspace_id,
        'operator_id': operator_id, 'backup_output': str(backup_output),
        'legacy_databases': sorted(str(value) for value in legacy_databases)}
    if reset_conversations:
        parameters['reset_conversations'] = True
    request = fingerprint(parameters)
    journal = _safe_path(root / 'knowledge-reset-log' / (hashlib.sha256(idempotency_key.encode()).hexdigest() + '.json'))
    marker = root / RESTORE_MARKER
    if journal.exists():
        saved = json.loads(journal.read_text())
        if saved['request_hash'] != request:
            raise ProductError('idempotency_conflict', 'Cette clé désigne un autre reset KM.', 409)
        if saved['status'] == 'completed' and not marker.exists():
            return dict(saved['result'], replayed=True)
        raise ProductError('knowledge_reset_recovery_required', 'Une maintenance incomplète exige une vérification opérateur.', 409)
    if marker.exists() or marker.is_symlink():
        raise ProductError('knowledge_reset_recovery_required', 'Une maintenance incomplète exige une vérification opérateur.', 409)
    if not primary.is_file() or backup_output.exists():
        raise ProductError('knowledge_reset_backup_required', 'L’autorité doit exister et la destination de sauvegarde doit être nouvelle.', 409)
    with closing(sqlite3.connect(primary.as_uri() + '?mode=ro', uri=True)) as probe:
        probe.row_factory = sqlite3.Row
        workspaces, _, _ = _local_workspace_inventory(config, probe,connector_registry=connector_registry)
        _active_jobs(probe)
        _dependency_guard(probe, workspace_id, reset_conversations=reset_conversations)
    workspace = next((item for item in workspaces if item.id == workspace_id), None)
    if workspace is None or workspace.config_path is None:
        raise ProductError('workspace_not_found', 'Espace configuré introuvable.', 404)
    roots = {key: _safe_path(value) for key, value in _local_state_roots(config, workspaces,connector_registry=connector_registry).items()}
    target_root = roots['workspace:' + workspace_id]
    _separate_roots(roots, config, workspaces)
    if any(backup_output.is_relative_to(value) for value in roots.values()):
        raise ProductError('knowledge_reset_backup_required', 'La sauvegarde doit être hors des autorités actives.', 409)
    base = Config.load(workspace.config_path,connector_registry=connector_registry)
    if base.persistence.mode != 'sqlite':
        raise ProductError('knowledge_reset_mode_unsupported', 'L’autorité métier doit être SQLite.', 409)
    protected_sources = set()
    for current in workspaces:
        if current.config_path:
            configured = Config.load(current.config_path,connector_registry=connector_registry)
            protected_sources.update((configured.workspace / source['location']).resolve()
                for source in configured.sources.values()
                if source.get('driver') == 'sqlite' and isinstance(source.get('location'), str))
    if any(source.is_relative_to(state) or state.is_relative_to(source)
            for source in protected_sources for state in roots.values()):
        raise ProductError('knowledge_reset_source_overlap', 'Les sources SQLite doivent être séparées des autorités internes.', 409)
    paths = _discover(target_root, protected_sources, legacy_databases)
    if any(source.exists() and source.samefile(authority)
            for source in protected_sources for authority in [primary, *paths]):
        raise ProductError('knowledge_reset_source_overlap', 'Une autorité et une source partagent le même fichier physique.', 409)
    if not paths:
        raise ProductError('knowledge_reset_catalogue_missing', 'Aucun catalogue KM interne initialisé.', 409)
    if len(paths) > 10:
        raise ProductError('knowledge_reset_atomic_limit', 'Trop d’autorités pour une transaction atomique SQLite unique.', 409)
    with ExitStack() as stack:
        import fcntl
        locks = []
        for state in sorted(set(roots.values())):
            lock_path = _safe_path(state / '.owner.lock')
            stream = stack.enter_context(lock_path.open('a+b'))
            try:
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ProductError('knowledge_reset_busy', 'Arrêtez le serveur avant le reset KM.', 409) from None
            locks.append(stream)
        backup = backup_sqlite_product(config, backup_output, quiescent=True,connector_registry=connector_registry)
        extras = backup_output / 'knowledge-reset-extra'
        extras.mkdir(mode=0o700)
        extra_inventory = []
        for index, path in enumerate(paths):
            target = extras / (str(index) + '.sqlite3')
            snapshot_sqlite_database(path, target)
            extra_inventory.append({'path': str(path), 'archive': str(target.relative_to(backup_output)), 'sha256': digest(target)})
        _atomic_json(extras / 'manifest.json', {'databases': extra_inventory, 'source_copied': False})
        for stream in locks:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ProductError('knowledge_reset_busy', 'Un autre opérateur conserve une lecture de cet état.', 409) from None
        # In-process operator callers may retain idle SQLite pool handles after
        # shutting down their store. They must release WAL readers as well.
        from harness.persistence.sqlite_core import dispose_sqlite_engines
        dispose_sqlite_engines()
        started = datetime.now(timezone.utc).isoformat()
        receipt = {'operation': 'knowledge.reset', 'workspace_id': workspace_id, 'operator_id': operator_id,
            'request_hash': request, 'started_at': started, 'backup': str(backup_output), 'status': 'prepared'}
        receipt['backup_manifest_sha256']=digest(backup_output/'manifest.json')
        receipt['extra_manifest_sha256']=digest(extras/'manifest.json')
        receipt['catalogue_authorities']=sorted(str(path) for path in paths)
        journal.parent.mkdir(mode=0o700, exist_ok=True)
        _atomic_json(journal, receipt)
        _atomic_json(marker, {'operation': 'knowledge.reset', 'journal': str(journal), 'backup': str(backup_output)})
        _fsync_directory(root)
        modes = {}
        with closing(sqlite3.connect(primary, isolation_level=None, timeout=0.2)) as db:
            db.create_function('harness_writer_revision', 0, lambda: HEAD)
            db.execute('PRAGMA foreign_keys=ON')
            attached = [('main', primary)]
            for index, path in enumerate(paths):
                schema = 'km' + str(index)
                db.execute('ATTACH DATABASE ? AS ' + schema, (str(path),))
                attached.append((schema, path))
            try:
                for schema, _ in attached:
                    modes[schema] = db.execute(f'PRAGMA {schema}.journal_mode').fetchone()[0]
                    try:
                        journal_mode = db.execute(f'PRAGMA {schema}.journal_mode=DELETE').fetchone()[0]
                    except sqlite3.OperationalError:
                        raise ProductError('knowledge_reset_busy', f'Une autorité interne ({schema}) conserve une connexion active.', 409) from None
                    if journal_mode != 'delete':
                        raise ProductError('knowledge_reset_busy', 'Le journal atomique exige l’arrêt complet des writers.', 409)
                    db.execute(f'PRAGMA {schema}.synchronous=FULL')
                db.execute('BEGIN EXCLUSIVE')
                _active_jobs(db)
                _dependency_guard(db, workspace_id, reset_conversations=reset_conversations)
                changes = {}
                preservation = {}
                inventory = {str(path): _inventory(db, schema, _tables(db, schema)) for schema, path in attached if schema != 'main'}
                receipt['inventory'] = inventory
                _atomic_json(journal, receipt)
                for schema, path in attached:
                    tables = _tables(db, schema)
                    touched = (tables & _PRODUCT) if schema == 'main' else (tables & ((_CANONICAL - {'knowledge_workspace_policies'}) | _LEGACY))
                    retired_workspace = workspace_id if reset_conversations and schema == 'main' else None
                    before = _protected_fingerprint(db, schema, tables, touched, retired_workspace=retired_workspace)
                    preservation[str(path)] = before
                    triggers = _drop_triggers(db, schema, touched)
                    changed = (_product(db, workspace_id, reset_conversations=reset_conversations) if schema == 'main'
                               else _catalogue(db, schema, tables, config.tenant_id, workspace_id))
                    _restore_triggers(db, schema, triggers)
                    if before != _protected_fingerprint(db, schema, tables, touched, retired_workspace=retired_workspace):
                        raise ProductError('knowledge_reset_preservation_failed', 'Une métadonnée technique a changé ; maintenance annulée.', 409)
                    if db.execute(f'PRAGMA {schema}.foreign_key_check').fetchone() is not None:
                        raise ProductError('knowledge_reset_integrity_failed', 'Une dépendance interdit ce reset ; maintenance annulée.', 409)
                    changes[str(path)] = changed
                db.commit()
            except BaseException:
                if db.in_transaction:
                    db.rollback()
                _atomic_json(journal, dict(receipt, status='failed_requires_review'))
                raise
            finally:
                for schema, mode in modes.items():
                    if mode not in ('delete', 'wal', 'truncate', 'persist'):
                        continue
                    db.execute(f'PRAGMA {schema}.journal_mode={mode}')
        result = {'status': 'completed', 'workspace_id': workspace_id, 'operator_id': operator_id,
            'reset_at': datetime.now(timezone.utc).isoformat(), 'backup': str(backup_output), 'changes': changes,
            'inventory': inventory,
            'preserved': preservation,
            'source_copied': False, 'sources_contacted': False, 'models_called': 0, 'replayed': False,
            'backup_databases': backup['databases'], 'extra_backup_databases': len(extra_inventory)}
        result['extra_restore_plan'] = str(extras / 'manifest.json')
        result['standard_restore_includes_extra_databases'] = False
        _atomic_json(journal, dict(receipt, status='completed', result=result))
        _fsync_directory(journal.parent)
        marker.unlink()
        _fsync_directory(root)
        return result
