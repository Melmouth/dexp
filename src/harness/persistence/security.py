"""Trusted request/worker identity for relational state transactions.

The context is supplied by the server, never read from model tool arguments.
An absent actor is deliberately not an implicit service identity.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class StateScope:
    actor_id: str | None = None
    workspace_id: str | None = None
    service: bool = False

    def __post_init__(self):
        for name in ('actor_id', 'workspace_id'):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value
                    or len(value) > 512 or any(ord(char) < 32 for char in value)):
                raise ValueError('Invalid trusted state identity')
        if type(self.service) is not bool:
            raise ValueError('Service authority must be explicit')


_SCOPE = ContextVar('harness_relational_state_scope', default=StateScope())


def current_state_scope():
    return _SCOPE.get()


@contextmanager
def state_scope(actor_id=None, workspace_id=None, *, service=False):
    token = _SCOPE.set(StateScope(actor_id, workspace_id, service))
    try:
        yield _SCOPE.get()
    finally:
        _SCOPE.reset(token)


def apply_state_scope(connection):
    """Set identity only for the current transaction, including pooled reuse."""
    scope = current_state_scope()
    from .revisions import HEAD
    with connection._raw.cursor() as cursor:
        cursor.execute("SELECT set_config('harness.actor_id',%s,true), "
                       "set_config('harness.workspace_id',%s,true), "
                       "set_config('harness.service_scope',%s,true), "
                       "set_config('harness.writer_revision',%s,true)",
                       (scope.actor_id or '', scope.workspace_id or '',
                        'true' if scope.service else 'false', HEAD))
