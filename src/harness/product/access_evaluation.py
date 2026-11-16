"""Reuse IAM facts inside one synchronous guard, then revalidate before use.

This is an operation-local evaluation, never an authorization TTL or a session
cache. No fact survives the guard or crosses a thread. The final live read must
finish before the caller commits an event, returns data or starts an action.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
import hashlib
import json
from threading import get_ident


@dataclass
class Evaluation:
    service: object
    thread: int
    active: bool = True
    facts: dict = field(default_factory=dict)
    workspaces: dict = field(default_factory=dict)


_CURRENT = ContextVar('harness_access_evaluation', default=None)


def current(service):
    value = _CURRENT.get()
    return value if value is not None and value.active and value.service is service and value.thread == get_ident() else None


@contextmanager
def fresh():
    """Disable inherited IAM facts and read connections for a live fence."""
    from .read_evaluation import fresh as fresh_reads
    token=_CURRENT.set(None)
    try:
        with fresh_reads():yield
    finally:_CURRENT.reset(token)


def signature(value):
    content = {**value, 'permissions': sorted(value['permissions']),
               'workspace': asdict(value['workspace'])}
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str,
        separators=(',', ':')).encode()).hexdigest()


@contextmanager
def evaluate(service):
    if current(service) is not None:
        yield
        return
    frame = Evaluation(service, get_ident())
    token = _CURRENT.set(frame)
    try:
        from .read_evaluation import unit
        with unit():
            yield
    finally:
        frame.active = False
        _CURRENT.reset(token)
    # Deliberately outside the frame: these are fresh database/configuration
    # reads, including membership and connection ceilings, not cached results.
    from .read_evaluation import fresh
    with fresh():
        checked_workspaces = {}
        for (actor, workspace), (_facts, expected) in frame.facts.items():
            live = service._effective(actor, workspace)
            if signature(live) != expected:
                from .store import ProductError
                raise ProductError('authorization_changed', 'Vos droits ont changé pendant cette opération.', 403)
            checked_workspaces[workspace] = live['workspace']
        for workspace, expected in frame.workspaces.items():
            # The complete Workspace is already covered by the fact signature.
            # A workspace-only lookup still receives its own fresh read.
            live = checked_workspaces[workspace] if workspace in checked_workspaces else service.workspace(workspace)
            if live != expected:
                from .store import ProductError
                raise ProductError('authorization_changed', 'Les droits de cet espace ont changé.', 403)
