"""Trusted KM identity. Only server adapters install this context."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


class KnowledgeError(ValueError):
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


@dataclass(frozen=True)
class VerificationTarget:
    """Exact initial version selected by the server's verification command."""
    object_id: str
    version_id: str
    state_revision: int
    revision: str
    kind: str
    category: str
    scope_json: str
    sources: tuple[str, ...]
    roles: tuple[str, str] | tuple = ()
    historical: bool = False

    def __post_init__(self):
        import json
        for value in (self.object_id, self.version_id, self.revision):
            if not isinstance(value,str) or not value or len(value)>512 or any(ord(c)<32 for c in value):
                raise ValueError('Invalid trusted verification version')
        if (type(self.state_revision) is not int or self.state_revision<1
                or self.kind not in ('annotation','relation') or type(self.historical) is not bool
                or not isinstance(self.category,str) or len(self.category)>512
                or not isinstance(self.scope_json,str) or len(self.scope_json)>16384):
            raise ValueError('Invalid trusted verification target')
        if not isinstance(json.loads(self.scope_json),dict):
            raise ValueError('Invalid trusted verification scope')
        if (not isinstance(self.sources,tuple) or not self.sources or any(
                not isinstance(value,str) or not value or len(value)>512 or any(ord(c)<32 for c in value)
                for value in self.sources)):
            raise ValueError('Invalid trusted verification sources')
        if (not isinstance(self.roles,tuple) or len(self.roles)!=(2 if self.kind=='relation' else 0)
                or any(not isinstance(value,str) or not value or len(value)>512 for value in self.roles)):
            raise ValueError('Invalid trusted verification relation roles')


@dataclass(frozen=True)
class KnowledgeContext:
    tenant_id: str
    workspace_id: str
    actor_id: str
    sources: frozenset[str]
    permissions: frozenset[str]
    session_id: str = ''
    task_id: str = ''
    shared: bool = False
    authz_revision: int | str = 0
    caller: str = 'human'
    verification_origin: tuple[str,str] = ()
    verification_target: VerificationTarget | None = None

    def __post_init__(self):
        for name in ('tenant_id', 'workspace_id', 'actor_id'):
            value = getattr(self, name)
            if (not isinstance(value, str) or not value or len(value) > 512
                    or any(ord(c) < 32 for c in value)):
                raise ValueError('Invalid trusted knowledge identity')
        for name in ('session_id', 'task_id'):
            value = getattr(self, name)
            if not isinstance(value, str) or len(value) > 512 or any(ord(c) < 32 for c in value):
                raise ValueError('Invalid knowledge origin')
        for name in ('sources', 'permissions'):
            value = getattr(self, name)
            if not isinstance(value, (tuple, list, set, frozenset)) or any(
                    not isinstance(v, str) or not v or len(v) > 512 or any(ord(c) < 32 for c in v)
                    for v in value):
                raise ValueError('Invalid trusted knowledge grants')
            object.__setattr__(self, name, frozenset(value))
        if self.caller not in ('human', 'model', 'operator') or type(self.shared) is not bool:
            raise ValueError('Invalid trusted knowledge caller')
        if (not isinstance(self.verification_origin,tuple) or len(self.verification_origin) not in (0,2)
                or any(not isinstance(value,str) or not value or len(value)>512
                    or any(ord(c)<32 for c in value) for value in self.verification_origin)):
            raise ValueError('Invalid trusted verification origin')
        if self.verification_target is not None and (not isinstance(self.verification_target,VerificationTarget)
                or self.verification_origin!=(self.verification_target.object_id,self.verification_target.version_id)):
            raise ValueError('Invalid trusted verification target binding')
        if (isinstance(self.authz_revision, bool) or not isinstance(self.authz_revision, (int, str))
                or isinstance(self.authz_revision, int) and self.authz_revision < 0
                or isinstance(self.authz_revision, str) and not 1 <= len(self.authz_revision) <= 512):
            raise ValueError('Invalid trusted authorization revision')

    def allows(self, permission):
        return permission in self.permissions


_CONTEXT = ContextVar('harness_knowledge_actor', default=None)


def peek_context():
    return _CONTEXT.get()


def current_context():
    context = peek_context()
    if context is None:
        raise KnowledgeError('knowledge_context_required', 'Authenticated knowledge context is required.', 403)
    return context


def apply_context(connection, context=None):
    """Reset the transaction identity even when a pooled connection is reused."""
    if not getattr(connection, 'is_postgres', False):
        return
    import json
    ctx = context if context is not None else peek_context()
    values = {'tenant': ctx.tenant_id if ctx else '', 'workspace': ctx.workspace_id if ctx else '',
        'actor': ctx.actor_id if ctx else '', 'sources': json.dumps(sorted(ctx.sources)) if ctx else '[]',
        'permissions': json.dumps(sorted(ctx.permissions)) if ctx else '[]',
        'caller': ctx.caller if ctx else '', 'shared': 'true' if ctx and ctx.shared else 'false',
        'session': ctx.session_id if ctx else '', 'task': ctx.task_id if ctx else ''}
    for key, value in values.items():
        connection.execute('SELECT set_config(?, ?, true)', ('harness.km_' + key, value))


@contextmanager
def knowledge_scope(context):
    if not isinstance(context, KnowledgeContext):
        raise TypeError('Knowledge identity must come from a trusted server adapter')
    token = _CONTEXT.set(context)
    try:
        yield context
    finally:
        _CONTEXT.reset(token)
