"""Bounded logical history over the immutable product event journal.

The additive index contains only references and identities, never another chat
store. A snapshot always reduces original events up to its fixed sequence. New
deltas cannot change older pages, and replay never invokes a provider or tool.
"""
from __future__ import annotations

from contextlib import contextmanager
import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from pathlib import PurePosixPath
from urllib.parse import quote

from .store import ProductError, encode
from .tool_labels import tool_label
from .transactions import operation


PRESENTATION_VERSION = 2
MESSAGE_EVENTS = {'assistant.delta', 'assistant.message', 'assistant.final', 'assistant.text', 'user.message'}
FINAL_EVENTS = {'assistant.message', 'assistant.final', 'assistant.text'}
CANDIDATE_EVENTS = {'assistant.candidate.delta', 'assistant.candidate.message', 'assistant.candidate.discarded'}
PROMOTED_EVENT = 'assistant.candidate.promoted'
RECLASSIFIED_EVENT = 'assistant.candidates.reclassified'
TOOL_EVENTS = {'tool.started', 'tool.completed', 'tool.failed', 'tool.interrupted'}
VISIBLE_EVENTS = {'sources', 'source', 'error', 'projection.unavailable', 'activity',
                  'annotation.proposed', 'knowledge.proposed', 'annotation.recorded',
                  'knowledge.recorded', 'delegation.created', 'model.selection',
                  'usage.sample', 'quota.sample', 'context.usage', 'context.compaction', 'context.preflight',
                  'workflow.review'}
VISIBLE_EVENTS.add(RECLASSIFIED_EVENT)
TERMINAL_TASKS = {'task.completed', 'task.failed', 'task.interrupted'}


def logical_identity(event):
    kind, payload = event['type'], event['payload']
    task = event.get('task_id') or str(event['sequence'])
    if kind in CANDIDATE_EVENTS:
        return 'candidate', payload.get('message_id') or 'candidate-task:' + task
    if kind in MESSAGE_EVENTS or kind == PROMOTED_EVENT:
        role = 'user' if kind == 'user.message' else 'assistant'
        identity = payload.get('message_id')
        if not isinstance(identity, str) or not identity or len(identity) > 1024:
            identity = ('user:' if role == 'user' else 'legacy:') + task
        return 'message', identity
    if kind in TOOL_EVENTS:
        identity = payload.get('activity_id')
        if not isinstance(identity, str) or not identity or len(identity) > 1024:
            # Old events did not correlate starts and completions. Pairing them
            # by tool name would merge parallel calls and fabricate provenance.
            identity = 'legacy-activity:' + str(event['sequence'])
        return 'activity', identity
    if kind in VISIBLE_EVENTS or kind.startswith(('consent.', 'task.', 'session.')):
        return 'event', 'event:' + str(event['sequence'])
    return 'ignored', ''


def decode_event(row):
    value = dict(row)
    try:
        value['payload'] = json.loads(value['payload'])
    except (ValueError, TypeError):
        raise ProductError('history_event_invalid', 'Un événement de cet historique est illisible.', 409) from None
    if not isinstance(value['payload'], dict):
        raise ProductError('history_event_invalid', 'Un événement de cet historique est invalide.', 409)
    if value.get('type') in TOOL_EVENTS:
        from .projection import reader_presentation_payload, tool_failure_presentation_payload
        value['payload']=tool_failure_presentation_payload(reader_presentation_payload(value['payload']))
    if value.get('type') == 'user.message' and 'documents' in value['payload']:
        value['payload']['documents'] = _message_documents(value['payload'])
    value['presentation_version'] = PRESENTATION_VERSION
    if 'binding_revision' not in value:
        value['binding_revision'] = None
    return value


def _message_documents(payload):
    documents = payload.get('documents')
    if not isinstance(documents, list):
        return []
    return [{key: document[key] for key in ('id', 'name', 'format')}
            for document in documents[:20] if isinstance(document, dict)
            and all(isinstance(document.get(key), str) for key in ('id', 'name', 'format'))
            and re.fullmatch(r'[a-f0-9]{32}', document['id'])
            and 0 < len(document['name']) <= 255
            and document['format'] in {'csv', 'xlsx', 'md', 'pdf'}]


def document_activity(payload):
    if payload.get('document_details') is True:
        return True
    name = payload.get('name')
    if not isinstance(name, str):
        return False
    name = name.rsplit('__', 1)[-1].removeprefix('harness.').removeprefix('legacy.').replace('.', '_')
    if name in {'document_read', 'document_search', 'document_render'}:
        return True
    repository = {'repo_read', 'repo_list', 'repo_search', 'repository_read', 'repository_list', 'repository_search'}
    if name not in repository | {'file_read', 'file_search', 'file_inspect', 'file_write', 'file_join', 'export_query_to_file'}:
        return False
    details = payload.get('details')
    arguments = details.get('arguments') if isinstance(details, dict) else payload.get('arguments')
    path = arguments.get('path') if isinstance(arguments, dict) else None
    if not isinstance(path, str) or not path:
        return name in repository and name.endswith(('_list', '_search'))
    normalized = PurePosixPath(path.replace('\\', '/'))
    if name in {'file_write', 'file_join', 'export_query_to_file'}:
        return True
    if name in repository and name.endswith(('_list','_search')) and 'output' in normalized.parts:
        return True
    return (normalized.as_posix() == '.' or 'input' in normalized.parts
            or 'output' in normalized.parts
            or (len(normalized.parts) == 1 and re.fullmatch(r'[a-f0-9]{32}(?:\.extracted)?\.(?:csv|xlsx|md|pdf)', normalized.name) is not None))


def filter_document_metadata(items, can_read):
    """Apply the current document permission to a public projection in place."""
    attachments, publications, activities = [], [], []
    for item in items:
        payload = item.get('payload', {})
        if item.get('type') == 'user.message' and payload.get('documents'):
            attachments.append(payload)
        elif item.get('kind') == 'message' and item.get('role') == 'user' and item.get('documents'):
            attachments.append(item)
        if item.get('type') == 'artifact.ready':
            publications.append(item)
        activity = item if item.get('kind') == 'activity' else payload if item.get('type') in TOOL_EVENTS else None
        if activity is not None and document_activity(activity):
            activities.append(activity)
    if (attachments or publications or activities) and not can_read():
        for item in attachments:
            item.pop('documents', None)
        for item in publications:
            # Preserve the sequence so the caller advances its replay cursor.
            item['payload'] = {}
        for activity in activities:
            for key in ('arguments', 'result', 'details', 'content_url', 'content_cursor'):
                activity.pop(key, None)
            activity['content_state'] = 'unavailable'
            activity['history_notice'] = 'Le détail documentaire nécessite une autorisation de lecture.'


class ProviderMessages:
    """Canonical server identities; native item IDs are never used as UI text."""
    def __init__(self, task_id):
        self.task_id = task_id
        self.first = {}
        self.complete = set()

    def normalize(self, kind, payload):
        if kind not in MESSAGE_EVENTS | CANDIDATE_EVENTS | {PROMOTED_EVENT} or kind == 'user.message':
            return payload
        payload = dict(payload)
        native = payload.get('message_id')
        channel = payload.get('channel')
        native_present = isinstance(native, str) and bool(native)
        legacy = not native_present or channel not in ('commentary', 'final')
        if not native_present:
            native = 'legacy:' + str(channel or 'unknown')
        if legacy:
            channel = 'legacy'
        suffix = self.task_id + ':' + hashlib.sha256(native.encode()).hexdigest()[:32]
        identity = ('candidate:' if kind in CANDIDATE_EVENTS else 'message:') + suffix
        if kind == PROMOTED_EVENT:
            payload['candidate_id'] = 'candidate:' + suffix
            channel = 'commentary'
        payload.update(message_id=identity, channel=channel, legacy=legacy)
        if identity in self.first:
            payload['first_sequence'] = self.first[identity]
        if kind in FINAL_EVENTS or kind == PROMOTED_EVENT:
            payload['complete'] = True
            self.complete.add(identity)
        elif kind in {'assistant.candidate.message', 'assistant.candidate.discarded'}:
            self.complete.add(identity)
        elif identity in self.complete:
            # A final item is immutable. Keep the authoritative final, rather
            # than appending a late native transport fragment to its text.
            payload['late_after_final'] = True
        return payload

    def persisted(self, payload, sequence):
        identity = payload.get('message_id')
        if identity:
            self.first.setdefault(identity, sequence)


class PresentationHistory:
    def __init__(self, store, *, clock=time.time, cursor_ttl=900, max_page_bytes=512_000,
                 max_item_bytes=256_000, max_item_events=20_000):
        self.store, self.clock, self.cursor_ttl = store, clock, cursor_ttl
        self.max_page_bytes, self.max_item_bytes = max_page_bytes, max_item_bytes
        self.max_item_events = max_item_events
        self._lock = threading.RLock()
        with store.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS presentation_items(
                session_id TEXT NOT NULL,kind TEXT NOT NULL,item_id TEXT NOT NULL,
                first_sequence INTEGER NOT NULL,PRIMARY KEY(session_id,kind,item_id));
                CREATE INDEX IF NOT EXISTS presentation_items_page ON presentation_items(session_id,first_sequence);
                CREATE TABLE IF NOT EXISTS presentation_index(
                sequence INTEGER PRIMARY KEY,session_id TEXT NOT NULL,kind TEXT NOT NULL,item_id TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS presentation_index_item ON presentation_index(session_id,kind,item_id,sequence);
                CREATE INDEX IF NOT EXISTS presentation_task_events ON events(session_id,task_id,sequence);''')
            db.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('presentation_cursor_key',?)",
                       (base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),))
            row = db.execute("SELECT value FROM meta WHERE key='presentation_cursor_key'").fetchone()
            self._key = base64.urlsafe_b64decode(row['value'])
            db.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('presentation_index_sequence','0')")

    @contextmanager
    def read(self):
        with self.store.read_db() as db:
            if not getattr(self.store, 'is_postgres', False):
                db.execute('BEGIN')
            yield db

    def stream_events(self, session_id, after=0, limit=500, *, actor_id=None):
        with self.read() as db:
            rows = db.execute('''SELECT e.*,t.binding_id,b.revision AS binding_revision
                FROM events e LEFT JOIN tasks t ON t.id=e.task_id
                LEFT JOIN bindings b ON b.id=t.binding_id
                WHERE e.session_id=? AND e.sequence>? AND NOT EXISTS(
                    SELECT 1 FROM product_event_audiences a WHERE a.sequence=e.sequence AND a.actor_id<>?)
                ORDER BY e.sequence LIMIT ?''',
                (session_id, after, actor_id or self._actor(), limit))
            values, size = [], 0
            for row in rows:
                values.append(decode_event(row))
                size += len(row['payload'].encode())
                if size >= 2_000_000:
                    break
            for event in values:
                if event['type'] not in TOOL_EVENTS:
                    continue
                payload = event['payload']
                if not payload.get('name') and isinstance(payload.get('activity_id'),str):
                    # Older completions can omit the name. Find their start
                    # across an SSE/page boundary without loading source data.
                    row=db.execute('''SELECT payload FROM events e WHERE session_id=? AND type='tool.started'
                        AND COALESCE(e.task_id,'')=?
                        AND sequence<=? AND CASE WHEN json_valid(payload) THEN
                          json_extract(payload,'$.activity_id') ELSE NULL END=?
                        AND NOT EXISTS(SELECT 1 FROM product_event_audiences a
                            WHERE a.sequence=e.sequence AND a.actor_id<>?)
                        ORDER BY sequence DESC LIMIT 1''',
                        (session_id,event.get('task_id') or '',event['sequence'],payload['activity_id'],actor_id or self._actor())).fetchone()
                    if row:
                        from .projection import reader_presentation_payload
                        original=json.loads(row['payload'])
                        named={**payload,'name':original.get('name')}
                        sanitized=reader_presentation_payload(named)
                        if sanitized is not named or document_activity(named):
                            event['payload']=payload=sanitized
                # A completion can omit its name. Do not replace the precise
                # label already projected from its start with an unknown action.
                if payload.get('name'):
                    payload['label'] = tool_label(payload['name'], payload.get('label'))
                elif payload.get('label') in {'Consulter les informations', 'Consultation des informations'}:
                    payload.pop('label')
                if not event.get('task_id'):
                    continue
                terminal = self._terminal(db, session_id, event['task_id'], event['sequence'] - 1)
                if terminal:
                    payload = event['payload']
                    payload.update(observed_status=payload.get('status'), late_result=True,
                                   terminal_sequence=terminal['sequence'],
                                   task_status=terminal['type'].removeprefix('task.'),
                                   status='interrupted' if terminal['type'] == 'task.interrupted' else 'incomplete')
        return values

    @staticmethod
    def _actor():
        from harness.persistence.security import current_state_scope
        return current_state_scope().actor_id or ''

    @staticmethod
    def _terminal(db, session_id, task_id, snapshot):
        return db.execute("""SELECT sequence,type FROM events WHERE session_id=? AND task_id=?
            AND sequence<=? AND type IN ('task.completed','task.failed','task.interrupted')
            ORDER BY sequence DESC LIMIT 1""", (session_id, task_id, snapshot)).fetchone()

    def validate_event_cursor(self, session_id, after):
        if not after:
            return
        with self.read() as db:
            bounds = db.execute('SELECT MIN(sequence),MAX(sequence) FROM events WHERE session_id=?', (session_id,)).fetchone()
            if bounds[0] is not None and after < bounds[0]:
                raise ProductError('event_cursor_expired', 'Le flux précédent n’est plus conservé. Rechargez l’historique.', 410)
            if db.execute('SELECT 1 FROM events WHERE session_id=? AND sequence=?', (session_id, after)).fetchone() is None:
                raise ProductError('event_cursor_invalid', 'Le curseur ne correspond pas à cette conversation.', 400)

    def _synchronize(self, snapshot, session_id=None):
        from harness.persistence.security import state_scope
        indexed = 0
        scoped = getattr(self.store, 'is_postgres', False)
        if session_id is None:
            raise ValueError('History indexing requires a conversation scope')
        # Older watermarks may have advanced under one participant's filtered
        # view. A separate derived-index generation rebuilds those references
        # idempotently; the immutable event journal is never rewritten.
        key = 'presentation_index_sequence:canonical:' + session_id
        with self._lock:
            while True:
                # Only this bounded indexer sees the complete conversation.
                # The caller's actor scope resumes before any page is read.
                with state_scope(service=True), self.store.db() as db:
                    db.execute('INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)', (key, '0'))
                    suffix = ' FOR UPDATE' if scoped else ''
                    start = int(db.execute('SELECT value FROM meta WHERE key=?' + suffix, (key,)).fetchone()['value'])
                    if start >= snapshot:
                        return
                    rows = db.execute('SELECT * FROM events WHERE session_id=? AND sequence>? AND sequence<=? ORDER BY sequence LIMIT 2000',
                                      (session_id, start, snapshot))
                    end, batch_count = start, 0
                    for row in rows:
                        try:
                            event = decode_event(row)
                            kind, identity = logical_identity(event)
                        except ProductError as error:
                            if error.code != 'history_event_invalid':
                                raise
                            # Keep corruption addressable without rewriting the
                            # original event or blocking another conversation.
                            event = dict(row)
                            kind, identity = 'invalid', 'event:' + str(event['sequence'])
                        db.execute('INSERT OR IGNORE INTO presentation_index VALUES(?,?,?,?)',
                                   (event['sequence'], event['session_id'], kind, identity))
                        if kind != 'ignored':
                            db.execute('''INSERT INTO presentation_items VALUES(?,?,?,?)
                                ON CONFLICT(session_id,kind,item_id) DO UPDATE SET
                                first_sequence=CASE WHEN presentation_items.first_sequence<=excluded.first_sequence
                                    THEN presentation_items.first_sequence ELSE excluded.first_sequence END''',
                                (event['session_id'], kind, identity, event['sequence']))
                        end, batch_count = event['sequence'], batch_count + 1
                    if not batch_count:
                        end = snapshot
                    db.execute('UPDATE meta SET value=? WHERE key=?', (str(end), key))
                if not batch_count or end >= snapshot:
                    return
                indexed += batch_count
                if indexed >= 100_000:
                    raise ProductError('history_preparing', 'L’historique est en cours de préparation. Réessayez.', 503)

    def _sign(self, value):
        value = {**value, 'v': PRESENTATION_VERSION, 'expires': int(self.clock()) + self.cursor_ttl}
        raw = encode(value).encode()
        body = base64.urlsafe_b64encode(raw).decode().rstrip('=')
        mac = hmac.new(self._key, raw, hashlib.sha256).hexdigest()
        return body + '.' + mac

    def _verify(self, token, session_id, actor_id, kind):
        try:
            if not isinstance(token, str) or len(token) > 4096:
                raise ValueError()
            body, mac = token.split('.')
            raw = base64.urlsafe_b64decode(body + '=' * (-len(body) % 4))
            if not hmac.compare_digest(hmac.new(self._key, raw, hashlib.sha256).hexdigest(), mac):
                raise ValueError()
            value = json.loads(raw)
            if (value.get('v') != PRESENTATION_VERSION or value.get('session') != session_id
                    or value.get('actor') != actor_id or value.get('kind') != kind):
                raise ValueError()
            if type(value.get('expires')) is not int or value['expires'] <= self.clock():
                raise ProductError('history_cursor_expired', 'La page d’historique a expiré. Rechargez la conversation.', 410)
            return value
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise ProductError('history_cursor_invalid', 'Le curseur d’historique est invalide.', 400) from None

    @staticmethod
    def _window(db, session_id, snapshot=None):
        if snapshot is None:
            snapshot = db.execute('SELECT COALESCE(MAX(sequence),0) FROM events WHERE session_id=?',
                                  (session_id,)).fetchone()[0]
        row = db.execute('SELECT COUNT(*),MIN(sequence) FROM events WHERE session_id=? AND sequence<=?',
                         (session_id, snapshot)).fetchone()
        return {'snapshot': snapshot, 'count': row[0], 'floor': row[1]}

    def _check_window(self, db, session_id, state):
        current = self._window(db, session_id, state['snapshot'])
        if current != {key: state[key] for key in ('snapshot', 'count', 'floor')}:
            raise ProductError('history_retention_changed', 'La conservation de cet historique a changé. Rechargez la conversation.', 410)

    def _frames(self, db, session_id, kind, identity, snapshot):
        rows = db.execute('''SELECT e.* FROM presentation_index p JOIN events e ON e.sequence=p.sequence
            WHERE p.session_id=? AND p.kind=? AND p.item_id=? AND p.sequence<=?
            AND NOT EXISTS(SELECT 1 FROM product_event_audiences a WHERE a.sequence=e.sequence AND a.actor_id<>?)
            ORDER BY p.sequence LIMIT ?''', (session_id, kind, identity, snapshot, self._actor(), self.max_item_events + 1))
        values, size = [], 0
        for row in rows:
            size += len(row['payload'].encode())
            if len(values) >= self.max_item_events or size > 8_000_000:
                raise ProductError('history_item_too_large', 'Cet élément dépasse la fenêtre de lecture détaillée.', 413)
            values.append(decode_event(row))
        return values

    def _candidate_item(self, db, session_id, indexed, snapshot):
        """One replaceable preview, never conversational or model history."""
        recent = db.execute('''SELECT e.* FROM events e JOIN presentation_index p ON p.sequence=e.sequence
            WHERE p.session_id=? AND p.kind='candidate' AND p.item_id=? AND e.sequence<=?
            ORDER BY e.sequence DESC LIMIT ?''', (session_id,indexed['item_id'],snapshot,self.max_item_events))
        last=next((row for row in recent if not decode_event(row)['payload'].get('late_after_final')),None)
        base={'id':indexed['item_id'],'kind':'event','first_sequence':indexed['first_sequence'],
              'last_sequence':last['sequence'] if last else indexed['first_sequence'],
              'task_id':last['task_id'] if last else None}
        def discarded(reason):
            return {**base,'type':'assistant.candidate.discarded','payload':{'reason':reason}}
        if last is None:return discarded('unavailable')
        value=decode_event(last)
        if value['type']=='assistant.candidate.discarded':return discarded('review_continuation')
        task=last['task_id'];identity=value['payload'].get('message_id')
        ready = (value['payload'].get('publication_ready') is True
            and value['payload'].get('answer_id') == 'answer:' + str(task))
        newer=db.execute('''SELECT payload FROM events WHERE session_id=? AND task_id=? AND sequence>? AND sequence<=?
            AND type IN ('assistant.candidate.delta','assistant.candidate.message','assistant.candidate.discarded')
            ORDER BY sequence DESC LIMIT ?''', (session_id,task,last['sequence'],snapshot,self.max_item_events))
        latest=next((json.loads(row['payload']) for row in newer
                     if not json.loads(row['payload']).get('late_after_final')),None)
        if latest is not None and latest.get('message_id')!=identity:return discarded('superseded')
        terminal = self._terminal(db,session_id,task,snapshot)
        if terminal and not ready:return discarded('task_terminal')
        if db.execute("SELECT 1 FROM events WHERE session_id=? AND task_id=? AND sequence<=? "
                      "AND (type='assistant.final' OR type='assistant.message' AND json_extract(payload,'$.channel')='final') LIMIT 1",
                      (session_id,task,snapshot)).fetchone():return discarded('accepted')
        for row in db.execute('SELECT payload FROM events WHERE session_id=? AND task_id=? AND sequence<=? AND type=?',
                              (session_id,task,snapshot,PROMOTED_EVENT)):
            if json.loads(row['payload']).get('candidate_id')==identity:return discarded('promoted')
        frames=db.execute('''SELECT e.* FROM events e JOIN presentation_index p ON p.sequence=e.sequence
            WHERE p.session_id=? AND p.kind='candidate' AND p.item_id=? AND e.sequence<=?
              AND json_extract(e.payload,'$.message_id')=? ORDER BY e.sequence''',
            (session_id,indexed['item_id'],snapshot,identity))
        text='';first=None
        for row in frames:
            event=decode_event(row);part=event['payload'];first=first or event['sequence']
            if part.get('late_after_final'):continue
            if event['type']=='assistant.candidate.delta':text+=part.get('text','')
            elif event['type']=='assistant.candidate.message':text=part.get('text',text)
            if len(text.encode())>self.max_item_bytes:return discarded('preview_too_large')
        return {**base,'type':'assistant.candidate.message','payload':{'message_id':identity,
            'channel':'final','candidate_state':value['payload'].get('candidate_state','streaming'),
            'text':text,'complete':False,'first_sequence':first,
            'publication_ready':ready,'answer_id':value['payload'].get('answer_id') if ready else None,
            'interrupted':bool(terminal)}}

    def _item(self, db, session_id, indexed, snapshot):
        identity, kind = indexed['item_id'], indexed['kind']
        if kind == 'candidate':
            return self._candidate_item(db, session_id, indexed, snapshot)
        if kind == 'message':
            for row in db.execute('''SELECT payload FROM events e WHERE session_id=? AND sequence<=? AND type=?
                AND NOT EXISTS(SELECT 1 FROM product_event_audiences a WHERE a.sequence=e.sequence AND a.actor_id<>?)''',
                                  (session_id, snapshot, RECLASSIFIED_EVENT,self._actor())):
                if identity in json.loads(row['payload']).get('message_ids', []):
                    return {'id':identity,'kind':'event','first_sequence':indexed['first_sequence'],
                        'last_sequence':indexed['first_sequence'],'type':RECLASSIFIED_EVENT,
                        'payload':{'message_ids':[identity],'status':'unreviewed'}}
        frames = self._frames(db, session_id, kind, identity, snapshot)
        if not frames:
            return {'id': identity, 'kind': kind, 'first_sequence': indexed['first_sequence'],
                    'last_sequence': indexed['first_sequence'], 'content_state': 'unavailable',
                    'history_notice': 'Cet élément n’est plus conservé.'}
        first, last = frames[0], frames[-1]
        value = {'id': identity, 'kind': kind, 'first_sequence': indexed['first_sequence'],
                 'last_sequence': last['sequence'], 'task_id': first.get('task_id'), 'content_state': 'ready'}
        if kind == 'event':
            return {**value, 'type': last['type'], 'payload': last['payload']}
        if kind == 'message':
            binding = db.execute('''SELECT t.binding_id,b.revision,b.content FROM tasks t
                JOIN bindings b ON b.id=t.binding_id WHERE t.id=? AND t.session_id=?''',
                (first.get('task_id'), session_id)).fetchone()
            value.update(binding_id=binding['binding_id'] if binding else None,
                         binding_revision=binding['revision'] if binding else None,
                         selection=json.loads(binding['content']).get('selection') if binding else None)
            observed = db.execute("""SELECT payload FROM events WHERE session_id=? AND task_id=?
                AND sequence<=? AND type='model.selection' ORDER BY sequence DESC LIMIT 1""",
                (session_id, first.get('task_id'), snapshot)).fetchone()
            value['selection_effective'] = json.loads(observed['payload']) if observed else None
            payload = first['payload']
            role = 'user' if first['type'] == 'user.message' else 'assistant'
            if role == 'user' and (documents := payload.get('documents')):
                value['documents'] = documents
            legacy = (bool(payload.get('legacy')) or not payload.get('message_id')
                      or role == 'assistant' and payload.get('channel') not in ('commentary', 'final'))
            channel = 'user' if role == 'user' else payload.get('channel', 'legacy')
            text, complete, sources = '', role == 'user', []
            for event in frames:
                part = event['payload']
                if part.get('channel') in ('user', 'commentary', 'final', 'legacy'):
                    channel = part['channel']
                if event['type'] == 'assistant.delta':
                    if not complete and not part.get('late_after_final'):
                        text += part.get('text', '') if isinstance(part.get('text'), str) else ''
                else:
                    text = part.get('text', text) if isinstance(part.get('text', text), str) else text
                    complete = True
                if isinstance(part.get('sources'), list):
                    sources = part['sources']
            terminal = db.execute('''SELECT type FROM events WHERE session_id=? AND task_id=?
                AND sequence<=? AND type IN ('task.completed','task.failed','task.interrupted')
                ORDER BY sequence DESC LIMIT 1''', (session_id, first.get('task_id'), snapshot)).fetchone()
            if legacy and terminal and terminal['type'] == 'task.completed':
                complete = True
            if first['sequence'] > indexed['first_sequence'] and not any(event['type'] in FINAL_EVENTS for event in frames):
                value.update(content_state='unavailable', history_notice='Le début de cet échange n’est plus conservé.')
                complete = False
            return {**value, 'role': role, 'channel': channel, 'text': text, 'complete': complete,
                    'legacy': legacy, 'sources': sources,
                    'task_status': terminal['type'].removeprefix('task.') if terminal else 'running'}
        payload = {}
        for event in frames:
            payload.update(event['payload'])
        from .projection import reader_presentation_payload
        payload=reader_presentation_payload(payload)
        status = payload.get('status')
        if last['type'] == 'tool.started':
            status = 'running'
        elif last['type'] == 'tool.interrupted':
            status = 'interrupted'
        elif last['type'] == 'tool.failed' or payload.get('error') is True:
            status = 'failed'
        elif status not in {'completed', 'failed', 'interrupted', 'incomplete'}:
            status = 'incomplete'
        terminal = self._terminal(db, session_id, first.get('task_id'), snapshot)
        if terminal:
            value.update(task_status=terminal['type'].removeprefix('task.'), terminal_sequence=terminal['sequence'])
            if status == 'running' or last['sequence'] > terminal['sequence']:
                value.update(observed_status=status, late_result=last['sequence'] > terminal['sequence'],
                             last_sequence=max(last['sequence'], terminal['sequence']))
                status = 'interrupted' if terminal['type'] == 'task.interrupted' else 'incomplete'
        return {**payload, **value, 'id': identity, 'kind': 'activity', 'activity_id': identity,
                'group_id': payload.get('group_id') or first.get('task_id'),
                'parent_id': payload.get('parent_id'), 'status': status,
                'name': payload.get('name', ''), 'label': tool_label(payload.get('name'), payload.get('label')),
                'legacy': not bool(payload.get('activity_id'))}

    def _unavailable_item(self, db, session_id, candidate, snapshot, error):
        base = {'id': candidate['item_id'], 'kind': candidate['kind'],
                'first_sequence': candidate['first_sequence'], 'last_sequence': candidate['first_sequence'],
                'content_state': 'unavailable', 'content_error': error.code, 'history_notice': error.message}
        query = '''SELECT e.* FROM presentation_index p JOIN events e ON e.sequence=p.sequence
            WHERE p.session_id=? AND p.kind=? AND p.item_id=? AND p.sequence<=? ORDER BY p.sequence {} LIMIT 1'''
        params = (session_id, candidate['kind'], candidate['item_id'], snapshot)
        first = db.execute(query.format('ASC'), params).fetchone()
        last = db.execute(query.format('DESC'), params).fetchone()
        if first is None or last is None:
            return base
        first, last = decode_event(first), decode_event(last)
        base.update(task_id=first.get('task_id'), first_sequence=first['sequence'], last_sequence=last['sequence'])
        if candidate['kind'] == 'message':
            base.update(role='user' if first['type'] == 'user.message' else 'assistant',
                        channel=last['payload'].get('channel', first['payload'].get('channel', 'legacy')),
                        complete=last['type'] in FINAL_EVENTS or last['type'] == 'user.message',
                        legacy=bool(first['payload'].get('legacy')) or not first['payload'].get('message_id'))
            if base['role'] == 'user' and (documents := first['payload'].get('documents')):
                base['documents'] = documents
        elif candidate['kind'] == 'activity':
            payload = {**first['payload'], **last['payload']}
            for key in ('activity_id', 'group_id', 'parent_id', 'name', 'label', 'status', 'error_code', 'origin'):
                if key in payload:
                    base[key] = payload[key]
            base['label'] = tool_label(payload.get('name'), payload.get('label'))
            terminal = self._terminal(db, session_id, first.get('task_id'), snapshot)
            if terminal and (payload.get('status') == 'running' or last['sequence'] > terminal['sequence']):
                base.update(status='interrupted' if terminal['type'] == 'task.interrupted' else 'incomplete',
                            observed_status=payload.get('status'), late_result=last['sequence'] > terminal['sequence'],
                            terminal_sequence=terminal['sequence'], last_sequence=max(last['sequence'], terminal['sequence']),
                            task_status=terminal['type'].removeprefix('task.'))
        return base

    @operation(actor='actor_id')
    def page(self, session_id, actor_id, *, cursor=None, limit=100):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ProductError('history_limit_invalid', 'La taille de page doit être comprise entre 1 et 200.', 400)
        if cursor:
            state = self._verify(cursor, session_id, actor_id, 'page')
        else:
            with self.read() as db:
                state = self._window(db, session_id)
            state.update(session=session_id, actor=actor_id, kind='page', before=state['snapshot'] + 1)
        self._synchronize(state['snapshot'], session_id)
        with self.read() as db:
            self._check_window(db, session_id, state)
            candidates = db.execute('''SELECT * FROM presentation_items p WHERE session_id=?
                AND first_sequence<? AND first_sequence<=?
                AND NOT EXISTS(SELECT 1 FROM product_event_audiences a WHERE a.sequence=p.first_sequence AND a.actor_id<>?)
                ORDER BY first_sequence DESC LIMIT ?''',
                (session_id, state['before'], state['snapshot'], actor_id, limit + 1)).fetchall()
            items, size, older_boundary = [], 0, state['before']
            for candidate in candidates[:limit]:
                try:
                    item = self._item(db, session_id, candidate, state['snapshot'])
                except ProductError as error:
                    if error.code != 'history_item_too_large':
                        raise
                    item = self._unavailable_item(db, session_id, candidate, state['snapshot'], error)
                raw_size = len(encode(item).encode())
                if raw_size > self.max_item_bytes:
                    keep = ('id', 'kind', 'first_sequence', 'last_sequence', 'task_id', 'binding_id', 'binding_revision',
                            'role', 'channel', 'complete', 'legacy', 'selection', 'selection_effective', 'documents', 'activity_id', 'group_id', 'parent_id',
                            'name', 'label', 'status', 'error_code', 'error', 'code', 'origin', 'authority', 'replayed',
                            'task_status', 'terminal_sequence', 'observed_status', 'late_result', 'document_details',
                            'admission_refused', 'handler_executed', 'call_allocated', 'counts_as_operation')
                    content_cursor = self._sign({**state, 'kind': 'content', 'item': item['id'], 'offset': 0})
                    document_details = item['kind'] == 'activity' and document_activity(item)
                    item = {key: item[key] for key in keep if key in item} | {
                        'content_state': 'too_large', 'content_complete': False,
                        'content_cursor': content_cursor,
                        'content_url': f'/api/v1/sessions/{session_id}/history/items/{quote(item["id"],safe="")}/content?cursor={quote(content_cursor,safe="")}' }
                    if document_details:
                        item['document_details'] = True
                    raw_size = len(encode(item).encode())
                if items and size + raw_size > self.max_page_bytes:
                    break
                items.append(item)
                size += raw_size
                older_boundary = candidate['first_sequence']
            has_more = len(candidates) > len(items)
            next_cursor = self._sign({**state, 'before': older_boundary}) if has_more and items else None
            identifiers, known, metadata_bytes = [], set(), 0
            for row in db.execute("""SELECT payload FROM events e WHERE session_id=? AND sequence<=? AND type='internal_identifiers'
                AND NOT EXISTS(SELECT 1 FROM product_event_audiences a WHERE a.sequence=e.sequence AND a.actor_id<>?) ORDER BY sequence""",
                                  (session_id, state['snapshot'],actor_id)):
                payload = json.loads(row['payload'])
                values = payload.get('internal_identifiers', payload.get('values', []))
                if not isinstance(values, list):
                    continue
                for value in values:
                    if isinstance(value, str) and len(value) <= 1024 and value not in known:
                        identifiers.append(value)
                        known.add(value)
                        metadata_bytes += len(value.encode()) + 4
                        if metadata_bytes > 256_000:
                            raise ProductError('history_metadata_too_large', 'Les métadonnées de cette fenêtre dépassent sa limite de lecture.', 413)
            initial = db.execute("SELECT 1 FROM events WHERE session_id=? AND sequence<=? AND type='session.created' LIMIT 1",
                                 (session_id, state['snapshot'])).fetchone()
            missing = db.execute('''SELECT 1 FROM presentation_index p WHERE p.session_id=? AND p.sequence<=?
                AND NOT EXISTS(SELECT 1 FROM events e WHERE e.sequence=p.sequence) LIMIT 1''',
                (session_id, state['snapshot'])).fetchone()
        return {'presentation_version': PRESENTATION_VERSION, 'snapshot_sequence': state['snapshot'],
                'items': list(reversed(items)), 'has_more': has_more, 'next_cursor': next_cursor,
                'internal_identifiers': list(dict.fromkeys(identifiers)),
                'retention_state': 'complete' if (initial or not state['count']) and not missing else 'partial'}

    @operation(actor='actor_id')
    def model_messages(self, session_id, actor_id, *, exclude_task=None, max_chars=16*1024*1024):
        """Assemble complete visible messages independently of UI tool paging.

        The UI's last 200 items can contain only tools. They are never mistaken
        for the complete conversational context of a new API turn.
        """
        self.store.authorize_session(session_id,actor_id)
        with self.read() as db:
            state=self._window(db,session_id)
        self._synchronize(state['snapshot'],session_id)
        messages=[]
        size=0
        with self.read() as db:
            self._check_window(db,session_id,state)
            rows=db.execute("SELECT * FROM presentation_items WHERE session_id=? AND kind='message' AND first_sequence<=? ORDER BY first_sequence",
                            (session_id,state['snapshot']))
            for row in rows:
                item=self._item(db,session_id,row,state['snapshot'])
                if item.get('task_id')==exclude_task or item.get('channel')=='commentary':
                    continue
                if item.get('role') not in ('user','assistant'):
                    continue
                text=item.get('text')
                if item.get('content_state')!='ready' or not isinstance(text,str):
                    raise ProductError('api_history_incomplete','Un échange antérieur est indisponible. Le contexte ne peut pas être repris intégralement.',409)
                size+=len(text)
                if size>max_chars or len(messages)>=10000:
                    raise ProductError('api_history_too_large','Cette conversation dépasse la capacité de contexte configurée.',413)
                messages.append({'role':item['role'],'text':text})
            missing=db.execute('''SELECT 1 FROM presentation_index p WHERE p.session_id=? AND p.sequence<=?
                AND NOT EXISTS(SELECT 1 FROM events e WHERE e.sequence=p.sequence) LIMIT 1''',
                (session_id,state['snapshot'])).fetchone()
            if missing:
                raise ProductError('api_history_incomplete','Une partie des échanges précédents n’est plus conservée.',409)
        self.store.authorize_session(session_id,actor_id)
        return {'messages':messages,'coverage':'complete','snapshot_sequence':state['snapshot']}

    @operation(actor='actor_id')
    def content(self, session_id, actor_id, item_id, *, cursor=None, limit=64_000, can_read_documents=None):
        if type(limit) is not int or not 1 <= limit <= 64_000:
            raise ProductError('history_limit_invalid', 'La fenêtre de contenu est invalide.', 400)
        if cursor:
            state = self._verify(cursor, session_id, actor_id, 'content')
            if state.get('item') != item_id:
                raise ProductError('history_cursor_invalid', 'Ce curseur appartient à un autre élément.', 400)
        else:
            with self.read() as db:
                state = self._window(db, session_id)
            state.update(session=session_id, actor=actor_id, kind='content', item=item_id, offset=0)
        self._synchronize(state['snapshot'], session_id)
        with self.read() as db:
            self._check_window(db, session_id, state)
            indexed = db.execute('''SELECT * FROM presentation_items p WHERE session_id=? AND item_id=? AND first_sequence<=?
                AND NOT EXISTS(SELECT 1 FROM product_event_audiences a WHERE a.sequence=p.first_sequence AND a.actor_id<>?)''',
                                 (session_id, item_id, state['snapshot'],actor_id)).fetchone()
            if indexed is None:
                raise ProductError('not_found', 'Élément d’historique introuvable.', 404)
            item = self._item(db, session_id, indexed, state['snapshot'])
            if item.get('content_state') == 'unavailable':
                raise ProductError('history_content_unavailable', 'Le contenu complet de cet échange n’est plus conservé.', 410)
        if (can_read_documents is not None and item['kind'] == 'activity'
                and document_activity(item) and not can_read_documents()):
            raise ProductError('permission_denied', 'Le détail documentaire nécessite une autorisation de lecture.', 403)
        text = item['text'] if item['kind'] == 'message' else encode(item)
        offset = state['offset']
        part = text[offset:offset + limit]
        has_more = offset + len(part) < len(text)
        return {'presentation_version': PRESENTATION_VERSION, 'item_id': item_id,
                'snapshot_sequence': state['snapshot'], 'content_type': 'text/plain' if item['kind'] == 'message' else 'application/json',
                'text': part, 'offset': offset, 'offset_unit': 'unicode_codepoints', 'total_characters': len(text),
                'has_more': has_more, 'next_cursor': self._sign({**state, 'offset': offset + len(part)}) if has_more else None}
