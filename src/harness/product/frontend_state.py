"""Additive presentation metadata; the business runtime remains separate."""
from __future__ import annotations

import json


class FrontendStateMixin:
    def _frontend_init(self, db):
        db.executescript('''
        CREATE TABLE IF NOT EXISTS conversation_titles(session_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,revision INTEGER NOT NULL,status TEXT NOT NULL,
            strategy TEXT,source_message_id TEXT,updated_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS frontend_commands(user_id TEXT NOT NULL,session_id TEXT NOT NULL,
            key TEXT NOT NULL,operation TEXT NOT NULL,input_hash TEXT NOT NULL,response TEXT NOT NULL,
            PRIMARY KEY(user_id,session_id,key));
        CREATE TABLE IF NOT EXISTS frontend_usage_samples(id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,task_id TEXT,binding_id TEXT NOT NULL,user_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL,provider_instance_id TEXT NOT NULL,account_id TEXT NOT NULL,
            source_key TEXT NOT NULL,kind TEXT NOT NULL,content TEXT NOT NULL,observed_at REAL NOT NULL,
            UNIQUE(binding_id,source_key,kind));
        CREATE INDEX IF NOT EXISTS frontend_context_lookup
            ON frontend_usage_samples(user_id,workspace_id,session_id,kind,id DESC);
        ''')
        # Existing titles have unknown provenance: never auto-rename them.
        db.execute('''INSERT OR IGNORE INTO conversation_titles
            SELECT id,'legacy',0,'ready',NULL,NULL,created_at FROM sessions''')

    def _session_view(self, db, row):
        item = dict(row)
        active = "('queued','running','waiting','finalizing')"
        count = db.execute(f'SELECT count(*) FROM tasks WHERE session_id=? AND status IN {active}',
                           (item['id'],)).fetchone()[0]
        linked = db.execute(f'''SELECT 1 FROM delegations d
            JOIN tasks p ON p.id=d.parent_task_id JOIN tasks c ON c.id=d.child_task_id
            WHERE (p.session_id=? OR c.session_id=?) AND
                (p.status IN {active} OR c.status IN {active})''',
                            (item['id'], item['id'])).fetchone()
        item.update(active_task_count=count, busy=bool(count or linked))
        metadata = db.execute('SELECT * FROM conversation_titles WHERE session_id=?', (item['id'],)).fetchone()
        item.update(title_source=metadata['source'] if metadata else 'legacy',
                    title_revision=metadata['revision'] if metadata else 0,
                    title_status=metadata['status'] if metadata else 'ready')
        binding = db.execute('SELECT content FROM bindings WHERE id=?', (item['binding_id'],)).fetchone()
        content = json.loads(binding['content']) if binding else {}
        selection = content.get('selection')
        item['selection'] = selection or {'status': 'legacy_unknown', 'requested': None, 'effective': None}
        if content.get('context_continuity'):
            item['context_continuity']=content['context_continuity']
        return item

    def _new_title(self, db, session_id, title, *, delegated=False):
        from .conversation_titles import clean_title
        source = 'auto' if title == 'Nouvelle conversation' or delegated else 'manual'
        title = clean_title(title)
        db.execute('UPDATE sessions SET title=? WHERE id=?', (title, session_id))
        db.execute('INSERT INTO conversation_titles VALUES(?,?,?,?,?,?,?)',
                   (session_id, source, 0, 'placeholder' if title == 'Nouvelle conversation' else 'ready',
                    'placeholder' if title == 'Nouvelle conversation' else 'provided', None, self.clock()))

    def _auto_title(self, db, session_id, text, source_message_id):
        from .conversation_titles import automatic_title
        metadata = db.execute('SELECT * FROM conversation_titles WHERE session_id=?', (session_id,)).fetchone()
        if not metadata or metadata['source'] != 'auto' or metadata['status'] != 'placeholder':
            return
        title = automatic_title(text)
        revision = metadata['revision'] + 1
        db.execute('UPDATE sessions SET title=? WHERE id=?', (title, session_id))
        db.execute('''UPDATE conversation_titles SET revision=?,status='ready',strategy='first_message',
            source_message_id=?,updated_at=? WHERE session_id=?''',
                   (revision, str(source_message_id), self.clock(), session_id))
        self._event(db, session_id, 'session.title.updated',
                    {'title': title, 'title_source': 'auto', 'title_revision': revision, 'title_status': 'ready'})

    def rename_session(self, session_id, user_id, title, expected_revision, idempotency_key):
        from .conversation_titles import clean_title
        from .store import ProductError, encode, fingerprint
        if type(expected_revision) is not int or expected_revision < 0:
            raise ProductError('invalid_title_revision', 'La révision du nom est invalide.')
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 256:
            raise ProductError('idempotency_key_required', 'Une clé de modification est requise.')
        original_title=title
        title = clean_title(title)
        request_hash = fingerprint({'title': original_title, 'expected_revision': expected_revision})
        with self.db() as db:
            row = db.execute('SELECT * FROM sessions WHERE id=? AND user_id=?', (session_id, user_id)).fetchone()
            if row is None or row['status'] != 'active':
                raise ProductError('not_found', 'Conversation introuvable.', 404)
            previous = db.execute('SELECT * FROM frontend_commands WHERE user_id=? AND session_id=? AND key=?',
                                  (user_id, session_id, idempotency_key)).fetchone()
            if previous:
                if previous['operation'] != 'session.rename' or previous['input_hash'] != request_hash:
                    raise ProductError('idempotency_conflict', 'Cette clé correspond à une autre modification.', 409)
                return json.loads(previous['response'])
            metadata = db.execute('SELECT * FROM conversation_titles WHERE session_id=?', (session_id,)).fetchone()
            if metadata is None or metadata['revision'] != expected_revision:
                raise ProductError('title_revision_conflict', 'Le nom a été modifié dans une autre vue. Votre brouillon est conservé.', 409)
            revision = expected_revision + 1
            db.execute('UPDATE sessions SET title=? WHERE id=?', (title, session_id))
            db.execute('''UPDATE conversation_titles SET source='manual',revision=?,status='ready',
                strategy='manual',updated_at=? WHERE session_id=?''', (revision, self.clock(), session_id))
            result = self._session_view(db, db.execute('SELECT * FROM sessions WHERE id=?', (session_id,)).fetchone())
            db.execute('INSERT INTO frontend_commands VALUES(?,?,?,?,?,?)',
                       (user_id, session_id, idempotency_key, 'session.rename', request_hash, encode(result)))
            self._event(db, session_id, 'session.title.updated',
                        {k: result[k] for k in ('title', 'title_source', 'title_revision', 'title_status')})
        return result

    def accept_native_title(self, session_id, user_id, title, *, expected_revision, source_message_id):
        """Optional native candidates cannot override manual/legacy titles or deleted sessions."""
        from .conversation_titles import clean_title
        with self.db() as db:
            row = db.execute('''SELECT s.* FROM sessions s JOIN conversation_titles t ON t.session_id=s.id
                WHERE s.id=? AND s.user_id=? AND s.status='active' AND t.source='auto'
                AND t.revision=? AND t.source_message_id=?''',
                             (session_id, user_id, expected_revision, str(source_message_id))).fetchone()
            if row is None:
                return False
            title = clean_title(title)
            db.execute('UPDATE sessions SET title=? WHERE id=?', (title, session_id))
            db.execute("UPDATE conversation_titles SET revision=revision+1,status='ready',strategy='native',updated_at=? WHERE session_id=?",
                       (self.clock(), session_id))
            self._event(db, session_id, 'session.title.updated', {'title': title, 'title_source': 'auto',
                         'title_revision': expected_revision + 1, 'title_status': 'ready'})
            return True
