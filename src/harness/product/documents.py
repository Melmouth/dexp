"""Immutable conversation inputs and bounded, durable document extraction.

The relational schema is installed only by the explicit state migration. Object
bytes and private input snapshots precede the ready reference; workers consume
the existing product dispatch queue through the injected job allocator.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from uuid import uuid4
import zipfile

from .transactions import operation
from .store import ProductError


MIB = 1024 * 1024
FORMAT_LIMITS = {'csv': 50 * MIB, 'xlsx': 30 * MIB, 'md': 8 * MIB, 'pdf': 64 * MIB}
PARSER_VERSION = 'harness-documents-1'
MAX_SEGMENTS = 2000
MAX_TEXT = 2 * MIB
MAX_SEGMENT_TEXT = 8192
DOCUMENT_REFERENCE = re.compile(r'(?:^|[\s(])@\{((?:\\.|[^}\\\r\n]){1,1024})\}')
MAX_CELLS = 100_000
MAX_PAGES = 500
PRODUCT_TABLES = {'conversation_documents': 'session_id', 'document_segments': 'session_id'}
SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS conversation_documents(
 id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES sessions(id),actor_user_id TEXT NOT NULL,
 name TEXT NOT NULL,format TEXT NOT NULL,object_key TEXT NOT NULL UNIQUE,sha256 TEXT NOT NULL,
 bytes INTEGER NOT NULL,version INTEGER NOT NULL DEFAULT 1,upload_status TEXT NOT NULL,
 extraction_status TEXT NOT NULL,error_code TEXT,parser_version TEXT,extraction_truncated INTEGER NOT NULL DEFAULT 0,
 extraction_key TEXT,extraction_job_id TEXT,receipt_key TEXT NOT NULL,created_at REAL NOT NULL,updated_at REAL NOT NULL,
 UNIQUE(session_id,receipt_key));
CREATE INDEX IF NOT EXISTS conversation_document_session ON conversation_documents(session_id,created_at,id);
CREATE TABLE IF NOT EXISTS document_segments(
 document_id TEXT NOT NULL REFERENCES conversation_documents(id),session_id TEXT NOT NULL REFERENCES sessions(id),
 ordinal INTEGER NOT NULL,text TEXT NOT NULL,locator_json TEXT NOT NULL,
 PRIMARY KEY(document_id,ordinal));
CREATE TRIGGER IF NOT EXISTS conversation_document_identity_immutable
 BEFORE UPDATE ON conversation_documents WHEN
 NEW.id<>OLD.id OR NEW.session_id<>OLD.session_id OR NEW.actor_user_id<>OLD.actor_user_id
 OR NEW.name<>OLD.name OR NEW.format<>OLD.format OR NEW.object_key<>OLD.object_key
 OR NEW.sha256<>OLD.sha256 OR NEW.bytes<>OLD.bytes OR NEW.version<>OLD.version
 OR NEW.receipt_key<>OLD.receipt_key OR NEW.created_at<>OLD.created_at
 OR (OLD.extraction_status='ready' AND COALESCE(NEW.parser_version,'')<>COALESCE(OLD.parser_version,''))
 BEGIN SELECT RAISE(ABORT,'Document input identity and published parser version are immutable'); END;
CREATE TRIGGER IF NOT EXISTS conversation_document_no_delete BEFORE DELETE ON conversation_documents
 BEGIN SELECT RAISE(ABORT,'Document history requires reviewed retention'); END;
CREATE TRIGGER IF NOT EXISTS document_segment_no_update BEFORE UPDATE ON document_segments
 BEGIN SELECT RAISE(ABORT,'Document extraction history is immutable'); END;
CREATE TRIGGER IF NOT EXISTS document_segment_no_delete BEFORE DELETE ON document_segments
 BEGIN SELECT RAISE(ABORT,'Document extraction history is immutable'); END;
'''


def install_schema(db):
    """Called by the reviewed Alembic migration, never by a repository constructor."""
    from harness.persistence.connection import _MIGRATING, MigrationRequired
    if not _MIGRATING.get():
        raise MigrationRequired('Document schema installation requires an explicit migration')
    previous = getattr(db, 'schema_guard', None)
    if hasattr(db, 'schema_guard'):
        db.schema_guard = None
    try:
        db.executescript(SCHEMA_SQL)
    finally:
        if hasattr(db, 'schema_guard'):
            db.schema_guard = previous


def _error(code, message, status=400):
    return ProductError(code, message, status)


def _name_format(name, data):
    if (not isinstance(name, str) or not name.strip() or len(name) > 255
            or any(c in name for c in '/\\') or any(ord(c) < 32 for c in name)):
        raise _error('invalid_document_name', 'Le nom du document est invalide.')
    kind = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    if kind not in FORMAT_LIMITS:
        raise _error('unsupported_document_format', 'Formats autorisés : CSV, XLSX, MD et PDF.')
    if not isinstance(data, bytes) or not data:
        raise _error('empty_document', 'Le document est vide.')
    if len(data) > FORMAT_LIMITS[kind]:
        raise _error('document_too_large', 'Le document dépasse la limite de son format.', 413)
    if kind == 'pdf' and not data[:1024].lstrip().startswith(b'%PDF-'):
        raise _error('document_type_mismatch', 'Le contenu ne correspond pas au format PDF.')
    if kind == 'xlsx' and not data.startswith(b'PK\x03\x04'):
        raise _error('document_type_mismatch', 'Le contenu ne correspond pas au format XLSX.')
    if kind in {'csv', 'md'}:
        try:
            text = data.decode('utf-8-sig', errors='strict')
        except UnicodeDecodeError:
            raise _error('document_invalid_encoding', 'Ce fichier texte doit être encodé en UTF-8.') from None
        if '\x00' in text or data.startswith((b'PK\x03\x04', b'%PDF-')):
            raise _error('document_type_mismatch', 'Ce document ne contient pas le texte attendu.')
    return kind


def _receipt(key):
    if not isinstance(key, str) or not 1 <= len(key) <= 256 or any(ord(c) < 32 for c in key):
        raise _error('document_receipt_required', 'Une clé de requête est nécessaire.')
    return key


def _dto(row):
    return {key: row[key] for key in ('id', 'session_id', 'name', 'format', 'sha256', 'bytes',
            'version', 'upload_status', 'extraction_status', 'error_code', 'created_at')} | {
        'direction': 'input', 'path': 'input/' + row['id'] + '.' + row['format'],
        'url': '/api/v1/documents/' + row['id'] + '/content',
        'extraction_url': '/api/v1/documents/' + row['id'] + '/extraction'}


class DocumentRepository:
    def __init__(self, config, store, artifacts, *, create_job=None, authorize_action=None):
        self.config, self.store, self.artifacts = config, store, artifacts
        self.create_job, self.authorize_action = create_job, authorize_action

    def _access(self, session_id, actor, permission, *, write=False, db=None):
        if db is not None and self.store.is_postgres:
            db.lock_resources([('registry','product-administration')],shared=True)
        access = (self.store._artifact_access(db, session_id, actor, write=write) if db is not None
                  else self.store.authorize_session(session_id, actor, write=write))
        workspace_id = access['workspace_id'] if isinstance(access, dict) else access.workspace_id
        if self.authorize_action is None:
            raise _error('document_policy_unavailable', 'La politique documentaire est indisponible.', 503)
        # The transaction already validates the conversation using its own
        # connection. The full dependency guard runs at the surrounding service
        # boundary, avoiding a nested session writer while this writer is held.
        self.authorize_action(SimpleNamespace(user_id=actor), workspace_id, permission,
                              session_id=session_id if db is None else '')
        return workspace_id

    def _materialize(self, row, data, actor):
        from .file_scope import conversation_directory
        from harness.compat.file_actions import _destination_directory
        workspace = self.config.workspace(self.store.session(row['session_id'], actor)['workspace_id'])
        if workspace is None:
            raise _error('document_workspace_unavailable', 'Cet espace est indisponible.', 503)
        root = workspace.conversation_files_root or self.config.state / 'private' / 'conversations'
        private = conversation_directory(root, workspace.id, self.store.file_session_scope(row['session_id'], actor))
        name = row['id'] + '.' + row['format']

        def verify(directory):
            existing = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(existing, 'rb') as source:
                import stat
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode) or source.read(len(data) + 1) != data:
                    raise _error('document_integrity_failed', 'La copie privée du document est incohérente.', 503)

        with _destination_directory(private, ('input',)) as directory:
            try:
                verify(directory)
                return
            except FileNotFoundError:
                pass
            temporary = '.input-' + uuid4().hex
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=directory)
            try:
                with os.fdopen(fd, 'wb') as target:
                    target.write(data)
                    target.flush()
                    os.fsync(target.fileno())
                try:
                    os.link(temporary,name,src_dir_fd=directory,dst_dir_fd=directory,follow_symlinks=False)
                except FileExistsError:
                    verify(directory)
                os.fsync(directory)
            finally:
                os.unlink(temporary, dir_fd=directory)

    @operation(actor='actor')
    def upload(self, session_id, actor, name, data, key):
        kind, key = _name_format(name, data), _receipt(key)
        if len(data) > self.artifacts.maximum:
            raise _error('document_too_large', 'Le document dépasse la limite du stockage.', 413)
        self._access(session_id, actor, 'document.upload', write=True)
        digest = hashlib.sha256(data).hexdigest()
        duplicate = None
        with self.store.db() as db:
            self._access(session_id, actor, 'document.upload', write=True, db=db)
            old = db.execute('SELECT * FROM conversation_documents WHERE session_id=? AND receipt_key=?',
                             (session_id, key)).fetchone()
            if old:
                if old['actor_user_id'] != actor or old['name'] != name or old['sha256'] != digest:
                    raise _error('document_receipt_conflict', 'Cette requête correspond à un autre document.', 409)
                if old['upload_status'] == 'ready':
                    return _dto(old)
                row = dict(old)
            else:
                # The store serializes writers for this conversation on both
                # backends. Check the bytes, including uploads still in progress.
                duplicate = db.execute('''SELECT * FROM conversation_documents
                    WHERE session_id=? AND sha256=? ORDER BY created_at,id LIMIT 1''',
                    (session_id,digest)).fetchone()
                if duplicate is None:
                    now = self.store.clock()
                    row = {'id': uuid4().hex, 'session_id': session_id, 'actor_user_id': actor, 'name': name,
                           'format': kind, 'object_key': uuid4().hex, 'sha256': digest, 'bytes': len(data),
                           'version': 1, 'upload_status': 'staged', 'extraction_status': 'queued', 'error_code': None,
                           'parser_version': None, 'extraction_truncated': 0, 'extraction_key': None, 'extraction_job_id': None,
                           'receipt_key': key, 'created_at': now, 'updated_at': now}
                    columns = tuple(row)
                    db.execute('INSERT INTO conversation_documents (' + ','.join(columns) + ') VALUES (' +
                               ','.join('?' for _ in columns) + ')', tuple(row[c] for c in columns))
        if duplicate is not None:
            if duplicate['upload_status']=='ready' or duplicate['actor_user_id']!=actor:
                self._duplicate(duplicate,actor)
            # Resume this actor's reserved immutable content after a storage
            # interruption, including after a browser reload lost the old key.
            row=dict(duplicate)
        try:
            self.artifacts.backend.put(row['object_key'], data)
        except FileExistsError:
            if self.artifacts.backend.get(row['object_key'], len(data)) != data:
                raise _error('document_integrity_failed', 'La publication du document a échoué.', 503) from None
        except Exception:
            raise _error('document_storage_unavailable', 'Le stockage du document est indisponible.', 503) from None
        try:
            self._materialize(row, data, actor)
        except OSError:
            raise _error('document_storage_unavailable', 'La copie privée du document est indisponible.', 503) from None
        self._access(session_id, actor, 'document.upload', write=True)
        with self.store.db() as db:
            self._access(session_id, actor, 'document.upload', write=True, db=db)
            current = db.execute('SELECT * FROM conversation_documents WHERE id=?', (row['id'],)).fetchone()
            if current['upload_status'] != 'ready':
                if self.create_job is None:
                    raise _error('document_dispatch_unavailable', 'Le traitement documentaire est indisponible.', 503)
                job = self.create_job(session_id=session_id, actor_user_id=actor, job_kind='document.extract',
                                      payload={'document_id': row['id'], 'user_id': actor, 'session_id': session_id},
                                      idempotency_key='document:' + row['id'] + ':initial', db=db)
                db.execute("UPDATE conversation_documents SET upload_status='ready',extraction_job_id=?,updated_at=? WHERE id=?",
                           (job['task_id'], self.store.clock(), row['id']))
            row = db.execute('SELECT * FROM conversation_documents WHERE id=?', (row['id'],)).fetchone()
        self._access(session_id, actor, 'document.upload', write=True)
        if duplicate is not None:
            self._duplicate(row,actor)
        return _dto(row)

    def _duplicate(self,row,actor):
        details=None
        try:
            self._access(row['session_id'],actor,'document.read')
            details={'document':_dto(self._present_row(dict(row)))}
        except ProductError as error:
            if error.code!='permission_denied':
                raise
        raise ProductError('document_already_uploaded','Ce document est déjà présent dans la conversation.',409,details)

    def _row(self, identity, actor, permission='document.read', *, write=False):
        with self.store.read_db() as db:
            row = db.execute("SELECT * FROM conversation_documents WHERE id=? AND upload_status='ready'", (identity,)).fetchone()
        if row is None:
            raise _error('not_found', 'Document introuvable.', 404)
        self._access(row['session_id'], actor, permission, write=write)
        return self._present_row(dict(row))

    def _present_row(self, row):
        if row['extraction_status'] in {'queued', 'running'} and row['extraction_job_id']:
            with self.store.read_db() as db:
                current = db.execute('''SELECT d.*,t.status AS extraction_job_status
                    FROM conversation_documents d LEFT JOIN tasks t ON t.id=d.extraction_job_id
                    WHERE d.id=?''', (row['id'],)).fetchone()
            if current is None:
                return row
            row=dict(current)
            status=row.pop('extraction_job_status')
            if row['extraction_status'] in {'queued','running'} and status in {'failed', 'cancelled', 'interrupted', 'completed'}:
                row = dict(row, extraction_status='failed', error_code='document_job_interrupted')
        return row

    @operation(actor='actor')
    def metadata(self, identity, actor):
        return _dto(self._row(identity, actor))

    @operation(actor='actor')
    def list(self, session_id, actor, *, limit=50, offset=0):
        _page(limit, offset)
        self._access(session_id, actor, 'document.read')
        with self.store.read_db() as db:
            rows = db.execute("SELECT * FROM conversation_documents WHERE session_id=? AND upload_status='ready' "
                              'ORDER BY created_at,id LIMIT ? OFFSET ?', (session_id, limit + 1, offset)).fetchall()
        self._access(session_id, actor, 'document.read')
        return {'documents': [_dto(self._present_row(dict(row))) for row in rows[:limit]],
                'outputs': self.store.artifacts_for_session(session_id, actor) if offset == 0 else [],
                'next_offset': offset + limit if len(rows) > limit else None}

    @operation(actor='actor')
    def content(self, identity, actor):
        row = self._row(identity, actor)
        data = self.artifacts.backend.get(row['object_key'], min(row['bytes'], self.artifacts.maximum))
        if len(data) != row['bytes'] or hashlib.sha256(data).hexdigest() != row['sha256']:
            raise _error('document_integrity_failed', 'Le document ne correspond pas à sa version.', 503)
        self._access(row['session_id'], actor, 'document.read')
        return _dto(row), data

    @operation(actor='actor')
    def extraction(self, identity, actor, *, limit=50, offset=0):
        _page(limit, offset)
        row = self._row(identity, actor)
        with self.store.read_db() as db:
            segments = db.execute('SELECT text,locator_json FROM document_segments WHERE document_id=? '
                                  'ORDER BY ordinal LIMIT ? OFFSET ?', (identity, limit + 1, offset)).fetchall()
        self._access(row['session_id'], actor, 'document.read')
        return {'document_id': identity, 'status': row['extraction_status'], 'error_code': row['error_code'],
                'parser_version': row['parser_version'], 'truncated': bool(row['extraction_truncated']),
                'segments': [{'text': item['text'], 'locator': json.loads(item['locator_json'])} for item in segments[:limit]],
                'next_offset': offset + limit if len(segments) > limit else None}

    @operation(actor='actor')
    def retry(self, identity, actor, key):
        key = _receipt(key)
        row = self._row(identity, actor, 'document.extract', write=True)
        with self.store.db() as db:
            self._access(row['session_id'], actor, 'document.extract', write=True, db=db)
            current = db.execute('SELECT * FROM conversation_documents WHERE id=?', (identity,)).fetchone()
            if current['extraction_key'] == key or current['extraction_status'] == 'ready':
                return _dto(current)
            if current['extraction_status'] in {'queued', 'running'}:
                previous = db.execute('SELECT status FROM tasks WHERE id=?', (current['extraction_job_id'],)).fetchone()
                if previous is None or previous['status'] not in {'failed', 'cancelled', 'interrupted', 'completed'}:
                    return _dto(current)
            if self.create_job is None:
                raise _error('document_dispatch_unavailable', 'Le traitement documentaire est indisponible.', 503)
            job = self.create_job(session_id=row['session_id'], actor_user_id=actor, job_kind='document.extract',
                                  payload={'document_id': identity, 'user_id': actor, 'session_id': row['session_id']},
                                  idempotency_key='document:' + identity + ':' + key, db=db)
            db.execute("UPDATE conversation_documents SET extraction_status='queued',error_code=NULL,extraction_key=?,extraction_job_id=?,updated_at=? WHERE id=?",
                       (key, job['task_id'], self.store.clock(), identity))
            return _dto(db.execute('SELECT * FROM conversation_documents WHERE id=?', (identity,)).fetchone())

    @operation(actor='actor')
    def resolve_references(self, session_id, actor, text, document_ids):
        """Bind typed document names to current, authorized immutable inputs."""
        names = list(dict.fromkeys(re.sub(r'\\([}\\])',r'\1',value)
                                   for value in DOCUMENT_REFERENCE.findall(text)))
        if not names:
            return document_ids
        self._access(session_id, actor, 'document.read')
        selected = list(document_ids)
        with self.store.read_db() as db:
            for name in names:
                candidates = [row['id'] for row in db.execute(
                    """SELECT id FROM conversation_documents WHERE session_id=? AND name=? AND upload_status='ready'
                    ORDER BY created_at,id""", (session_id, name))]
                explicit = [identity for identity in selected if identity in candidates]
                if len(explicit)==1:
                    continue
                if not candidates:
                    raise ProductError('document_reference_not_found',
                        'Le document « ' + name + ' » est introuvable dans cette conversation.', 400)
                if len(candidates) > 1:
                    raise ProductError('document_reference_ambiguous',
                        'Plusieurs documents portent le nom « ' + name + ' ». Choisissez le document dans la liste.', 400)
                if candidates[0] not in selected:
                    selected.append(candidates[0])
        if len(selected) > 20:
            raise ProductError('invalid_message_documents','Choisissez au plus vingt documents distincts.',400)
        self._access(session_id, actor, 'document.read')
        return selected

    @operation(actor='actor')
    def prepare_message(self, session_id, actor, document_ids):
        """Freeze server hashes and paths; client names or hashes grant nothing."""
        if (not isinstance(document_ids, (list, tuple)) or len(document_ids) > 20
                or any(not isinstance(value, str) for value in document_ids)
                or len(set(document_ids)) != len(document_ids)):
            raise _error('invalid_message_documents', 'Choisissez au plus vingt documents distincts.')
        self._access(session_id, actor, 'document.read')
        result = []
        for identity in document_ids:
            row = self._row(identity, actor)
            if row['session_id'] != session_id:
                raise _error('document_scope_denied', 'Une pièce jointe appartient à une autre conversation.', 403)
            if row['extraction_status'] != 'ready':
                raise _error('document_not_ready', 'Attendez la lecture du document ou retirez-le de l’envoi.', 409)
            _, data = self.content(identity, actor)
            self._materialize(row, data, actor)
            with self.store.read_db() as db:
                segments = db.execute('SELECT text,locator_json FROM document_segments WHERE document_id=? ORDER BY ordinal',
                                      (identity,)).fetchall()
            excerpt = '\n\n'.join('[' + item['locator_json'] + ']\n' + item['text'] for item in segments).encode('utf-8')
            self._materialize(dict(row, id=identity + '.extracted', format='md'), excerpt, actor)
            result.append({'id': identity, 'sha256': row['sha256'], 'name': row['name'], 'format': row['format'],
                           'extraction_version': row['parser_version'], 'path': 'input/' + identity + '.' + row['format'],
                           'excerpt_path': 'input/' + identity + '.extracted.md',
                           'truncated': bool(row['extraction_truncated'])})
        self._access(session_id, actor, 'document.read')
        return result

    @operation(actor='actor')
    def search(self, identity, actor, query, *, limit=20):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 512:
            raise _error('invalid_document_query', 'La recherche doit contenir entre 1 et 512 caractères.')
        _page(limit, 0)
        row = self._row(identity, actor)
        if row['extraction_status'] != 'ready':
            raise _error('document_not_ready', 'Ce document ne dispose pas encore de texte exploitable.', 409)
        with self.store.read_db() as db:
            segments = db.execute('SELECT text,locator_json FROM document_segments WHERE document_id=? ORDER BY ordinal LIMIT ?',
                                  (identity, MAX_SEGMENTS)).fetchall()
        matches = [{'text': item['text'], 'locator': json.loads(item['locator_json'])}
                   for item in segments if query.casefold() in item['text'].casefold()]
        self._access(row['session_id'], actor, 'document.read')
        return {'document_id': identity, 'sha256': row['sha256'], 'matches': matches[:limit],
                'truncated': len(matches) > limit or bool(row['extraction_truncated'])}

    def capabilities(self, session_id, actor):
        """Named reads for the same private MCP, bound by the trusted server."""
        from harness.core import Capability
        properties = {'document_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                      'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 20}}

        def read(arguments, context):
            context.check_cancelled()
            row = self.metadata(arguments['document_id'], actor)
            if row['session_id'] != session_id:
                raise _error('document_scope_denied', 'Ce document appartient à une autre conversation.', 403)
            value = self.extraction(row['id'], actor, limit=arguments.get('limit', 20), offset=arguments.get('offset', 0))
            context.record_evidence(value, source='document.read', resources=['document:' + row['id']])
            return value

        def search(arguments, context):
            context.check_cancelled()
            row = self.metadata(arguments['document_id'], actor)
            if row['session_id'] != session_id:
                raise _error('document_scope_denied', 'Ce document appartient à une autre conversation.', 403)
            value = self.search(row['id'], actor, arguments['query'], limit=arguments.get('limit', 20))
            context.record_evidence(value, source='document.search', resources=['document:' + row['id']])
            return value

        return {
            'document.read': Capability('document.read', 'Read bounded document excerpts with original locators', read,
                input_schema={'type': 'object', 'properties': dict(properties, offset={'type': 'integer', 'minimum': 0, 'maximum': 1_000_000}),
                              'required': ['document_id'], 'additionalProperties': False}),
            'document.search': Capability('document.search', 'Search an authorized conversation input and preserve its locators', search,
                input_schema={'type': 'object', 'properties': dict(properties, query={'type': 'string', 'minLength': 1, 'maxLength': 512}),
                              'required': ['document_id', 'query'], 'additionalProperties': False}),
        }

    def authorize_path(self, session_id, actor, path):
        """The product mounts this on existing repository and legacy file reads."""
        normalized = Path(path)
        value = normalized.as_posix()
        parts=normalized.parts
        if value == '.' or 'input' in parts:
            self._access(session_id, actor, 'document.read')
        if 'output' in parts:
            self._access(session_id, actor, 'document.read')
        match = re.search(r'(?:^|/)([a-f0-9]{32})(?:\.extracted)?\.(?:csv|xlsx|md|pdf)$', value)
        if match and ('/input/' in value or value.startswith('input/') or '/' not in value):
            row = self.metadata(match.group(1), actor)
            if row['session_id'] != session_id:
                raise _error('document_scope_denied', 'Ce document appartient à une autre conversation.', 403)

    def intercept_file_call(self, name, arguments, session, actor):
        """Extend the established file readers for indexed MD/PDF inputs only."""
        short_name = name.removeprefix('legacy.')
        if short_name not in {'file_inspect', 'file_read', 'file_search'}:
            return False, None
        path = arguments.get('path', '')
        raw_path = Path(path) if isinstance(path, str) else None
        if raw_path is None or (not raw_path.is_absolute() and len(raw_path.parts)>1 and raw_path.parts[0]!='input'):
            return False, None
        match = re.search(r'(?:^|/)([a-f0-9]{32})\.(md|pdf)$', str(path))
        if not match:
            return False, None
        session_id = session['id'] if isinstance(session, dict) else session
        actor_id = actor.user_id if hasattr(actor, 'user_id') else actor
        metadata = self.metadata(match.group(1), actor_id)
        if metadata['session_id'] != session_id:
            raise _error('document_scope_denied', 'Ce document appartient à une autre conversation.', 403)
        if raw_path.is_absolute():
            from .file_scope import conversation_directory
            workspace=self.config.workspace(self.store.session(session_id,actor_id)['workspace_id'])
            root=workspace.conversation_files_root or self.config.state/'private'/'conversations'
            private=conversation_directory(root,workspace.id,self.store.file_session_scope(session_id,actor_id))
            if raw_path.resolve()!=(private/metadata['path']).resolve():
                raise _error('document_scope_denied','Le chemin ne désigne pas cet input autorisé.',403)
        if metadata['format'] in {'csv', 'xlsx'}:
            # Preserve the existing table tools' sheet/column/range semantics;
            # their isolated worker receives a verified immutable input copy.
            return False, None
        if short_name == 'file_search':
            result = self.search(metadata['id'], actor_id, arguments.get('query', ''), limit=arguments.get('limit', 20))
        else:
            result = self.extraction(metadata['id'], actor_id, limit=min(arguments.get('limit', 50), 100),
                                     offset=arguments.get('offset', 0))
        result = dict(result, path='input/' + metadata['id'] + '.' + metadata['format'], format=metadata['format'],
                      sha256=metadata['sha256'])
        result['text'] = json.dumps(result, ensure_ascii=False)
        return True, result


def _page(limit, offset):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise _error('invalid_document_page', 'La fenêtre demandée est invalide.')


class ExtractionError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def parse_document(data, kind):
    """Pure bounded parser, also used inside the isolated extraction subprocess."""
    _name_format('document.' + kind, data)
    segments, total, truncated = [], 0, False

    def add(text, locator):
        nonlocal total, truncated
        text = str(text)
        if not text.strip():
            return True
        if len(segments) >= MAX_SEGMENTS or total >= MAX_TEXT:
            truncated = True
            return False
        remaining = min(MAX_SEGMENT_TEXT, MAX_TEXT - total)
        encoded = text.encode('utf-8')
        if len(encoded) > remaining:
            truncated = True
        text = encoded[:remaining].decode('utf-8', errors='ignore')
        segments.append({'text': text, 'locator': locator})
        total += len(text.encode('utf-8'))
        return True

    if kind == 'md':
        section = ''
        for line, text in enumerate(data.decode('utf-8-sig').splitlines(), 1):
            if text.startswith('#'):
                section = text.lstrip('#').strip()[:256]
            if not add(text, {'kind': 'section', 'line': line, 'section': section}):
                break
    elif kind == 'csv':
        # Keep the historical dialect conventions while decoding strictly.
        from harness.files.io import _sniff_dialect
        text = data.decode('utf-8-sig')
        csv.field_size_limit(MIB)
        reader = csv.reader(io.StringIO(text, newline=''), _sniff_dialect(text[:4096]))
        cells = 0
        for row_number, values in enumerate(reader, 1):
            cells += len(values)
            if cells > MAX_CELLS:
                truncated = True
                break
            if not add(json.dumps(values, ensure_ascii=False), {'kind': 'line', 'row': row_number, 'line': reader.line_num}):
                break
    elif kind == 'xlsx':
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if (len(entries) > 10_000 or sum(item.file_size for item in entries) > 128 * MIB
                    or any(item.flag_bits & 1 or item.file_size > 64 * MIB for item in entries)):
                raise ExtractionError('document_archive_limit')
            names = {item.filename for item in entries}
            if not {'[Content_Types].xml', 'xl/workbook.xml'} <= names:
                raise ExtractionError('document_type_mismatch')
            if any('vbaproject' in name.lower() or name.startswith('xl/externalLinks/') for name in names):
                raise ExtractionError('document_active_content')
        import openpyxl
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        values_book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            cells = 0
            if len(book.worksheets) > 100:
                raise ExtractionError('document_sheet_limit')
            for sheet in book.worksheets:
                if sheet.max_row and sheet.max_column and sheet.max_row * sheet.max_column > MAX_CELLS:
                    truncated = True
                cached = values_book[sheet.title]
                for row in sheet.iter_rows():
                    for cell in row:
                        cells += 1
                        if cells > MAX_CELLS:
                            truncated = True
                            break
                        value = cell.value
                        if cell.data_type == 'f':
                            value = cached[cell.coordinate].value
                            if value is None:
                                value = '[Valeur de formule non disponible]'
                        if value is not None and not add(value, {'kind': 'cell', 'sheet': sheet.title, 'cell': cell.coordinate}):
                            break
                    if cells > MAX_CELLS or len(segments) >= MAX_SEGMENTS:
                        break
                if cells > MAX_CELLS or len(segments) >= MAX_SEGMENTS:
                    break
        finally:
            book.close()
            values_book.close()
    elif kind == 'pdf':
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise ExtractionError('document_encrypted')
        if len(reader.pages) > MAX_PAGES:
            raise ExtractionError('document_page_limit')
        for page, content in enumerate(reader.pages, 1):
            if not add(content.extract_text() or '', {'kind': 'page', 'page': page}):
                break
        if not segments:
            raise ExtractionError('document_no_extractable_text')
    return {'segments': segments, 'truncated': truncated, 'parser_version': PARSER_VERSION}


def isolated_parse(data, kind):
    """No credentials, network fetching, shell or model code in the parser process."""
    with tempfile.TemporaryDirectory(prefix='harness-document-') as temporary:
        path = Path(temporary) / ('input.' + kind)
        path.write_bytes(data)
        output = Path(temporary) / 'extraction.json'
        environment = {'PATH': os.defpath, 'LANG': 'C.UTF-8', 'PYTHONIOENCODING': 'utf-8',
                       'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1'}
        try:
            process = subprocess.run([sys.executable, '-I', '-m', 'harness.product.documents', '--parse',
                                      str(path), kind, str(output)], cwd=temporary, env=environment,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25, check=False)
        except subprocess.TimeoutExpired:
            raise ExtractionError('document_extraction_timeout') from None
        if not output.is_file() or output.stat().st_size > 8 * MIB:
            raise ExtractionError('document_extraction_failed')
        value = json.loads(output.read_text())
        if process.returncode or 'error_code' in value:
            raise ExtractionError(value.get('error_code', 'document_extraction_failed'))
        return value


class DocumentProcessor:
    def __init__(self, repository, *, parser=isolated_parse):
        self.repository, self.parser = repository, parser

    @operation(actor='actor')
    def _process(self, identity, actor, session_id):
        repository, store = self.repository, self.repository.store
        row = repository._row(identity, actor, 'document.extract', write=True)
        if row['session_id'] != session_id:
            raise _error('document_scope_denied', 'Ce document ne relève pas de cette conversation.', 403)
        with store.db() as db:
            repository._access(session_id, actor, 'document.extract', write=True, db=db)
            current = db.execute('SELECT * FROM conversation_documents WHERE id=?', (identity,)).fetchone()
            attempt = current['extraction_key']
            if current['extraction_status'] == 'ready':
                return {'document_id': identity, 'status': 'ready', 'replayed': True}
            db.execute("UPDATE conversation_documents SET extraction_status='running',error_code=NULL,updated_at=? WHERE id=?",
                       (store.clock(), identity))
        try:
            _, data = repository.content(identity, actor)
            parsed = self.parser(data, row['format'])
            error_code = None
        except ExtractionError as error:
            parsed, error_code = None, error.code
        except (ValueError, OSError, ImportError):
            parsed, error_code = None, 'document_extraction_failed'
        with store.db() as db:
            repository._access(session_id, actor, 'document.extract', write=True, db=db)
            current = db.execute('SELECT extraction_key FROM conversation_documents WHERE id=?', (identity,)).fetchone()
            if current['extraction_key'] != attempt:
                raise _error('document_attempt_expired', 'Une nouvelle tentative a remplacé cette extraction.', 409)
            db.execute('DELETE FROM document_segments WHERE document_id=?', (identity,))
            if parsed is not None:
                for ordinal, segment in enumerate(parsed['segments']):
                    db.execute('INSERT INTO document_segments VALUES(?,?,?,?,?)',
                               (identity, session_id, ordinal, segment['text'], json.dumps(segment['locator'], ensure_ascii=False)))
            status = 'ready' if parsed is not None else 'failed'
            db.execute('UPDATE conversation_documents SET extraction_status=?,error_code=?,parser_version=?,extraction_truncated=?,updated_at=? WHERE id=?',
                       (status, error_code, PARSER_VERSION, int(parsed['truncated']) if parsed else 0, store.clock(), identity))
        return {'document_id': identity, 'status': status, 'error_code': error_code}

    def handle(self, job):
        payload = job.get('payload', job)
        return self._process(payload['document_id'], payload['user_id'], payload['session_id'])


def _parse_main():
    import resource
    # Parsing untrusted archives cannot monopolize the worker or produce an
    # unlimited extraction. These are parser bounds, not a model sandbox.
    resource.setrlimit(resource.RLIMIT_AS, (768 * MIB, 768 * MIB))
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    resource.setrlimit(resource.RLIMIT_FSIZE, (8 * MIB, 8 * MIB))
    source, kind, target = Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
    try:
        result = parse_document(source.read_bytes(), kind)
    except Exception as error:
        result = {'error_code': error.code if isinstance(error, ExtractionError) else 'document_extraction_failed'}
    target.write_text(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    _parse_main()
