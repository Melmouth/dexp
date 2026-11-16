"""One durable server-owned greeting per main conversation, across providers."""
from __future__ import annotations

import json
import re
from uuid import uuid4

from harness.clients.hooks import _welcome_line as version_welcome_line

from .store import ProductError, encode, fingerprint

_KEY = 'harness:welcome:v1'
_OPERATION = 'conversation.welcome'
_LEGACY_LINE = re.compile(
    r'^\s*🔧\s*\*\*(?:Data Explorer|Harness|Harnais Data Analysis)\s+v[0-9][A-Za-z0-9.!+_-]{0,63}'
    r'\s*[—–-]\s*Bonjour(?: [^\n*]{1,100})?\s*!\*\*(?:\s|$)'
)


def _previous_welcome(db, session_id):
    # User text and arbitrary source/welcome flags cannot claim this receipt.
    rows = db.execute('''SELECT sequence,payload FROM events WHERE session_id=?
        AND type IN ('assistant.message','assistant.text','assistant.final') ORDER BY sequence''',
                      (session_id,))
    for row in rows:
        payload = json.loads(row['payload'])
        text = payload.get('text')
        if isinstance(text, str) and _LEGACY_LINE.match(text):
            return {'sequence': row['sequence'], 'message_id': payload.get('message_id'), 'existing': True}
    return None


def ensure_welcome(store, session_id, task_id, role):
    """Commit the greeting and its receipt together; callers already admitted the task.

    The normal product transaction serializes SQLite writers. PostgreSQL takes
    the same conversation lock as journal appends, before checking old receipts.
    No provider/model response or user-owned flag controls this lifecycle.
    """
    if role != 'main':
        return None
    with store.db() as db:
        if store.is_postgres:
            db.lock_resources([('conversation', session_id)])
        session = db.execute('SELECT status FROM sessions WHERE id=?', (session_id,)).fetchone()
        task = db.execute('''SELECT t.user_id,b.content FROM tasks t
            JOIN bindings b ON b.id=t.binding_id WHERE t.id=? AND t.session_id=?''',
                          (task_id, session_id)).fetchone()
        if session is None or session['status'] != 'active' or task is None:
            raise ProductError('welcome_context_invalid', 'Le contexte de la conversation est indisponible.', 409)
        if json.loads(task['content']).get('role', 'main') != 'main':
            return None
        user_id = task['user_id']
        request_hash = fingerprint({'session_id': session_id})
        previous = db.execute('''SELECT input_hash,response FROM frontend_commands
            WHERE session_id=? AND operation=?''', (session_id, _OPERATION)).fetchone()
        if previous is not None:
            if previous['input_hash'] != request_hash:
                raise ProductError('welcome_receipt_conflict', 'L’accueil doit être réconcilié.', 409)
            return json.loads(previous['response'])
        result = _previous_welcome(db, session_id)
        if result is None:
            message_id = 'welcome:' + session_id
            sequence = store._event(db, session_id, 'assistant.message', {
                'message_id': message_id, 'channel': 'commentary', 'source': 'harness',
                'complete': True, 'text': version_welcome_line(),
            }, task_id)
            result = {'sequence': sequence, 'message_id': message_id, 'existing': False}
        # Public rename keys share this existing table. They cannot impersonate
        # our operation or reserve its lifecycle by choosing our preferred key.
        key = _KEY
        if db.execute('''SELECT 1 FROM frontend_commands WHERE user_id=? AND session_id=? AND key=?''',
                      (user_id, session_id, key)).fetchone():
            key += ':' + uuid4().hex
        db.execute('''INSERT INTO frontend_commands(user_id,session_id,key,operation,input_hash,response)
            VALUES(?,?,?,?,?,?)''', (user_id, session_id, key, _OPERATION, request_hash, encode(result)))
        return result
