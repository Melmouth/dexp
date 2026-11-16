"""Encrypted, expiring identity state shared by API replicas.

OAuth access tokens and one-time login verifiers never enter the public journal.
The encryption key is supplied by the operator, separately from PostgreSQL.
"""
from __future__ import annotations

from collections.abc import MutableMapping
from dataclasses import asdict, is_dataclass
import hashlib
import json
import os

from cryptography.fernet import Fernet, InvalidToken


from .store import ProductError


class StateConflict(ProductError):
    def __init__(self, message='Authentication state changed concurrently'):
        super().__init__('login_state_conflict', 'Cette connexion a changé ; recommencez la connexion.', 409)


class _StoredKey(str):
    """A digest obtained internally, never a bearer value supplied by a client."""


def _encode(value):
    if is_dataclass(value):
        return {'$record': type(value).__name__, 'value': asdict(value)}
    raise TypeError('Unsupported private authentication record')


def _decode(value):
    if set(value) == {'$record', 'value'}:
        if value['$record'] == 'Principal':
            from .auth import Principal
            fields = value['value']
            fields['groups'] = tuple(fields['groups'])
            return Principal(**fields)
        if value['$record'] == 'LoginState':
            from .login import LoginState
            return LoginState(**value['value'])
    return value


class _Record(dict):
    def __init__(self, value, commit):
        super().__init__(value)
        self._commit = commit

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self._commit(self)

    def __delitem__(self, key):
        super().__delitem__(key)
        self._commit(self)

    def update(self, *args, **kwargs):
        super().update(*args, **kwargs)
        self._commit(self)

    def pop(self, key, *default):
        value = super().pop(key, *default)
        self._commit(self)
        return value


class EncryptedStateMap(MutableMapping):
    def __init__(self, store, kind, key_env):
        if not key_env or not os.environ.get(key_env):
            raise ValueError('Shared authentication requires an operator-owned encryption key')
        try:
            self.cipher = Fernet(os.environ[key_env].encode())
        except (ValueError, TypeError):
            raise ValueError('Invalid authentication encryption key') from None
        self.store, self.kind = store, kind

    @staticmethod
    def _hash(key):
        # Internal iteration yields digests rather than reconstructing a secret.
        if isinstance(key, _StoredKey):
            return str(key)
        return hashlib.sha256(key.encode()).hexdigest()

    def __getitem__(self, key):
        hashed = self._hash(key)
        with self.store.read_db() as db:
            row = db.execute('SELECT * FROM private_auth_state WHERE kind=? AND key_hash=? AND expires_at>?',
                             (self.kind, hashed, self.store.clock())).fetchone()
        if row is None:
            raise KeyError(key)
        try:
            value = json.loads(self.cipher.decrypt(row['content'].encode()), object_hook=_decode)
        except (ValueError, InvalidToken):
            raise ValueError('Authentication state cannot be decrypted with the configured key') from None
        if self.kind == 'desktop':
            revision = [row['revision']]
            def commit(record):
                revision[0] = self._put(key, dict(record), expected=revision[0])
            return _Record(value, commit)
        return tuple(value) if self.kind == 'cookie' else value

    @staticmethod
    def _expiry(value):
        if hasattr(value, 'expires'):
            return value.expires
        if isinstance(value, dict):
            return value['expires_at']
        return value[1]

    def _put(self, key, value, *, expected=None):
        serialized = json.dumps(value, default=_encode, separators=(',', ':'), allow_nan=False)
        content = self.cipher.encrypt(serialized.encode()).decode()
        expiry = self._expiry(value)
        with self.store.db() as db:
            if expected is None:
                cur = db.execute('''INSERT INTO private_auth_state(kind,key_hash,content,expires_at,revision)
                    VALUES(?,?,?,?,1) ON CONFLICT(kind,key_hash) DO NOTHING''',
                    (self.kind, self._hash(key), content, expiry))
                revision = 1
            else:
                cur = db.execute('''UPDATE private_auth_state SET content=?,expires_at=?,revision=revision+1
                    WHERE kind=? AND key_hash=? AND revision=? AND expires_at>?''',
                    (content, expiry, self.kind, self._hash(key), expected, self.store.clock()))
                revision = expected + 1
            if cur.rowcount != 1:
                raise StateConflict('Authentication state changed concurrently')
        return revision

    def __setitem__(self, key, value):
        self._put(key, value)

    def __delitem__(self, key):
        with self.store.db() as db:
            cur = db.execute('DELETE FROM private_auth_state WHERE kind=? AND key_hash=?', (self.kind, self._hash(key)))
            if cur.rowcount != 1:
                raise KeyError(key)

    def pop(self, key, *default):
        # Claim one-time states in a transaction, including between API replicas.
        with self.store.db() as db:
            lock = ' FOR UPDATE' if getattr(self.store, 'is_postgres', False) else ''
            row = db.execute('SELECT content,expires_at FROM private_auth_state WHERE kind=? AND key_hash=?' + lock,
                             (self.kind, self._hash(key))).fetchone()
            if row is None or row['expires_at'] <= self.store.clock():
                if default:
                    return default[0]
                raise KeyError(key)
            db.execute('DELETE FROM private_auth_state WHERE kind=? AND key_hash=?', (self.kind, self._hash(key)))
            try:
                value = json.loads(self.cipher.decrypt(row['content'].encode()), object_hook=_decode)
            except (ValueError, InvalidToken):
                raise ValueError('Authentication state cannot be decrypted') from None
            return tuple(value) if self.kind == 'cookie' else value

    def __iter__(self):
        with self.store.read_db() as db:
            rows = db.execute('SELECT key_hash FROM private_auth_state WHERE kind=? AND expires_at>?',
                              (self.kind, self.store.clock())).fetchall()
        return iter(_StoredKey(row['key_hash']) for row in rows)

    def __len__(self):
        with self.store.read_db() as db:
            return db.execute('SELECT count(*) FROM private_auth_state WHERE kind=? AND expires_at>?',
                              (self.kind, self.store.clock())).fetchone()[0]

    def prune(self):
        with self.store.db() as db:
            db.execute('DELETE FROM private_auth_state WHERE kind=? AND expires_at<=?', (self.kind, self.store.clock()))


def configure_shared_login(manager, store, key_env):
    for attribute, kind in (('pending', 'oidc'), ('cookies', 'cookie'), ('desktop', 'desktop')):
        setattr(manager, attribute, EncryptedStateMap(store, kind, key_env))
