"""Action-scoped consent, separate from capability permissions and idempotence.

Only trusted application code may construct an action context or issue consent.
Neither operation is a model capability. A transport obtains a decision through
its authenticated user channel and then calls the local runtime API. The runtime
database and this API must remain outside the agent's writable environment.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import re
import time
from typing import TYPE_CHECKING
from uuid import uuid4

from .store import StoreError, digest, encode, redact

if TYPE_CHECKING:
    from .contracts import Capability
    from .store import Store


MUTATION_CLASSES = frozenset({'knowledge', 'artifact', 'technical', 'configuration'})
SERVER_POLICY_ACTOR = 'runtime:server-policy'
_CAPABILITY_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,127}\Z')


def _identity(value, field_name, *, maximum=256):
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or len(value) > maximum or any(ord(character) < 32 for character in value)):
        raise ValueError(f'{field_name} must be a bounded nonempty identifier')
    return value


@dataclass(frozen=True)
class ActionContext:
    """Caller identity supplied by a trusted adapter, never by tool arguments.

    ``request_id`` identifies the applicable user request or transport approval
    scope. Adapters preserve it for an exact retry; another request has another
    scope. A delegated caller cannot turn itself into the main caller.
    """

    actor_id: str
    request_id: str
    agent_role: str = 'main'

    def __post_init__(self):
        _identity(self.actor_id, 'actor_id')
        _identity(self.request_id, 'request_id')
        _identity(self.agent_role, 'agent_role', maximum=64)


@dataclass(frozen=True)
class AuthorizationPolicy:
    """Portable policy; technical automation is an exact, explicit allow-list.

    ``trusted`` is for an operator-owned local API or an explicitly configured
    trusted automation. It must not be selected from a model's tool arguments.
    The deployed application defaults to ``required``.
    """

    mode: str = 'required'
    technical_capabilities: tuple[str, ...] = ()
    grant_ttl_seconds: int = 900

    def __post_init__(self):
        if self.mode not in ('required', 'trusted'):
            raise ValueError('authorization.mode must be required or trusted')
        if not isinstance(self.technical_capabilities, (tuple, list)) or any(
                not isinstance(name, str) or not _CAPABILITY_NAME.fullmatch(name)
                for name in self.technical_capabilities):
            raise ValueError('technical_capabilities must contain exact capability names')
        if len(self.technical_capabilities) > 100 or len(set(self.technical_capabilities)) != len(self.technical_capabilities):
            raise ValueError('technical_capabilities must be a bounded unique list')
        if type(self.grant_ttl_seconds) is not int or not 1 <= self.grant_ttl_seconds <= 86400:
            raise ValueError('grant_ttl_seconds must be an integer between 1 and 86400')
        object.__setattr__(self, 'technical_capabilities', tuple(self.technical_capabilities))

    def requires(self, capability: Capability) -> bool:
        if capability.read_only or self.mode == 'trusted':
            return False
        return not (capability.mutation_class == 'technical'
                    and capability.name in self.technical_capabilities)

    def to_dict(self):
        return {'mode': self.mode, 'technical_capabilities': list(self.technical_capabilities),
                'grant_ttl_seconds': self.grant_ttl_seconds}


def parse_authorization_policy(value=None) -> AuthorizationPolicy:
    if isinstance(value, AuthorizationPolicy):
        return value
    if value is None:
        return AuthorizationPolicy()
    if not isinstance(value, dict) or set(value) - {'mode', 'technical_capabilities', 'grant_ttl_seconds'}:
        raise ValueError('authorization must contain only mode, technical_capabilities and grant_ttl_seconds')
    return AuthorizationPolicy(**value)


@dataclass(frozen=True)
class ActionRequest:
    """Immutable exact operation shown to the trusted approval component.

    Argument bytes are kept only in memory here. The authorization table stores
    hashes, not content, user identifiers, or idempotency keys. This descriptor is
    not a bearer token and does not itself authorize an operation.
    """

    capability: str
    mutation_class: str
    context: ActionContext = field(repr=False)
    arguments_json: str = field(repr=False)
    idempotency_key: str = field(repr=False)

    def __post_init__(self):
        if not isinstance(self.capability, str) or not _CAPABILITY_NAME.fullmatch(self.capability):
            raise ValueError('Invalid action capability')
        if not isinstance(self.mutation_class, str) or self.mutation_class not in MUTATION_CLASSES:
            raise ValueError('Invalid action mutation class')
        if not isinstance(self.context, ActionContext):
            raise ValueError('Action context must come from a trusted adapter')
        if self.context.agent_role != 'main':
            raise StoreError('authorization_denied', 'Delegated agents cannot authorize or perform modifying actions')
        if not isinstance(self.idempotency_key, str) or not 1 <= len(self.idempotency_key) <= 256:
            raise ValueError('Invalid action idempotency key')
        arguments = json.loads(self.arguments_json)
        if not isinstance(arguments, dict) or encode(arguments) != self.arguments_json:
            raise ValueError('Action arguments must be a canonical JSON object')

    @property
    def arguments(self):
        return json.loads(self.arguments_json)

    @property
    def request_hash(self):
        return digest({'capability': self.capability, 'arguments': self.arguments})

    @property
    def actor_hash(self):
        return digest(self.context.actor_id)

    @property
    def request_scope_hash(self):
        return digest(self.context.request_id)

    @property
    def idempotency_hash(self):
        return digest(self.idempotency_key)

    @property
    def scope_hash(self):
        return action_scope_hash(self.capability, self.request_hash, self.context,
                                 self.mutation_class, self.idempotency_key)

    def to_dict(self):
        """Safe preview for a user interface; consent still comes from that UI."""
        return {'schema_version': 1, 'capability': self.capability,
                'mutation_class': self.mutation_class, 'arguments': redact(self.arguments),
                'action_fingerprint': self.scope_hash}


def action_scope_hash(capability, request_hash, context, mutation_class, idempotency_key):
    """Identify consent without reopening the inputs of a completed operation."""
    return digest({'capability': capability, 'request_hash': request_hash,
                   'actor': digest(context.actor_id), 'request': digest(context.request_id),
                   'role': context.agent_role, 'mutation_class': mutation_class,
                   'idempotency': digest(idempotency_key)})


def _existing_write(db, request):
    existing = db.execute('SELECT * FROM idempotency WHERE capability=? AND key=?',
                          (request.capability, request.idempotency_key)).fetchone()
    if existing is not None and existing['request_hash'] != request.request_hash:
        raise StoreError('idempotency_conflict', 'Key already belongs to different arguments')
    return existing


def _existing_receipt_authorized(db, request, existing):
    """A completed receipt is reusable only within its original approval scope."""
    row = db.execute('SELECT id FROM action_authorizations WHERE claimed_call_id=? AND scope_hash=?',
                     (existing['call_id'], request.scope_hash)).fetchone()
    if row is None:
        raise StoreError('authorization_scope_mismatch',
                         'The previous action belongs to another authorization scope')
    if existing['status'] != 'completed':
        raise StoreError('outcome_unknown', 'Previous write is running or uncertain; reconcile before retrying')
    return row['id']


def _available_grant(db, request, now):
    return db.execute('''SELECT * FROM action_authorizations WHERE scope_hash=?
        AND claimed_call_id IS NULL AND revoked_at IS NULL AND expires_at>?
        ORDER BY created_at DESC,id DESC LIMIT 1''', (request.scope_hash, now)).fetchone()


def authorization_exists(store: Store, request: ActionRequest) -> bool:
    """Read the current decision; final consumption is transactional at execution."""
    with store._lock:
        db = store._connection
        existing = _existing_write(db, request)
        if existing is not None:
            _existing_receipt_authorized(db, request, existing)
            return True
        return _available_grant(db, request, time.time()) is not None


def issue_authorization(store: Store, request: ActionRequest, *, approved_by: str,
                        ttl_seconds: int) -> str:
    """Trusted local API after an authenticated user/operator decision.

    It does not parse user prose or treat a model-provided flag as consent. The
    approval adapter must own the authority to call this function.
    """
    _identity(approved_by, 'approved_by')
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 86400:
        raise ValueError('Authorization TTL must be an integer between 1 and 86400')
    if not isinstance(request, ActionRequest):
        raise ValueError('A validated action request is required')
    with store._transaction() as db:
        now = time.time()
        existing = _existing_write(db, request)
        if existing is not None:
            return _existing_receipt_authorized(db, request, existing)
        known = _available_grant(db, request, now)
        if known is not None:
            return known['id']
        identifier = uuid4().hex
        db.execute('''INSERT INTO action_authorizations
            (id,scope_hash,capability,request_hash,actor_hash,request_scope_hash,idempotency_hash,
             mutation_class,approved_by_hash,created_at,expires_at,revoked_at,claimed_call_id,claimed_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)''',
            (identifier, request.scope_hash, request.capability, request.request_hash,
             request.actor_hash, request.request_scope_hash, request.idempotency_hash,
             request.mutation_class, digest(approved_by), now, now + ttl_seconds))
        db.execute('INSERT INTO events(topic,run_id,call_id,payload,created_at) VALUES (?,NULL,NULL,?,?)',
                   ('action.authorization_issued', encode({'authorization_id': identifier,
                     'capability': request.capability, 'scope_hash': request.scope_hash,
                     'mutation_class': request.mutation_class, 'expires_at': now + ttl_seconds,
                     'authority': 'server_policy' if approved_by == SERVER_POLICY_ACTOR else 'human'}), now))
    return identifier


def revoke_authorization(store: Store, identifier: str, *, revoked_by: str) -> None:
    """Prevent an unused authorization from starting an effect; preserve history."""
    _identity(revoked_by, 'revoked_by')
    if not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{32}', identifier):
        raise ValueError('Invalid authorization identifier')
    with store._transaction() as db:
        now = time.time()
        row = db.execute('SELECT * FROM action_authorizations WHERE id=?', (identifier,)).fetchone()
        if row is None:
            raise StoreError('unknown_authorization', 'Authorization does not exist')
        if row['revoked_at'] is not None:
            return
        db.execute('UPDATE action_authorizations SET revoked_at=? WHERE id=?', (now, identifier))
        db.execute('INSERT INTO events(topic,run_id,call_id,payload,created_at) VALUES (?,NULL,NULL,?,?)',
                   ('action.authorization_revoked', encode({'authorization_id': identifier,
                     'revoked_by_hash': digest(revoked_by), 'already_claimed': row['claimed_call_id'] is not None}), now))


def check_claim(db, request: ActionRequest, existing, now: float) -> str:
    """Check consent inside the same write transaction as the idempotency claim."""
    if not isinstance(request, ActionRequest) or not math.isfinite(now):
        raise StoreError('authorization_invalid', 'A validated action authorization is required')
    if existing is not None:
        return _existing_receipt_authorized(db, request, existing)
    row = _available_grant(db, request, now)
    if row is None:
        previous = db.execute('SELECT expires_at,revoked_at FROM action_authorizations WHERE scope_hash=? '
                              'ORDER BY created_at DESC,id DESC LIMIT 1', (request.scope_hash,)).fetchone()
        if previous is not None and previous['revoked_at'] is not None:
            raise StoreError('authorization_revoked', 'The authorization for this action was revoked')
        if previous is not None and previous['expires_at'] <= now:
            raise StoreError('authorization_expired', 'The authorization for this action expired')
        raise StoreError('authorization_required', 'This modifying action requires applicable user authorization')
    return row['id']


def consume_claim(db, identifier, request, run_id, call_id, now):
    """Bind the exact authorization once; the caller has already inserted the call."""
    changed = db.execute('''UPDATE action_authorizations SET claimed_call_id=?,claimed_at=?
        WHERE id=? AND scope_hash=? AND claimed_call_id IS NULL
          AND revoked_at IS NULL AND expires_at>?''',
        (call_id, now, identifier, request.scope_hash, now)).rowcount
    if changed != 1:
        raise StoreError('authorization_unavailable', 'The action authorization is no longer available')
    db.execute('INSERT INTO events(topic,run_id,call_id,payload,created_at) VALUES (?,?,?,?,?)',
               ('action.authorized', run_id, call_id, encode({'authorization_id': identifier,
                 'capability': request.capability, 'scope_hash': request.scope_hash,
                 'mutation_class': request.mutation_class}), now))
