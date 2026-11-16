"""Explicit per-call state for telemetry and standalone catalogue adapters."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TelemetryContext:
    workspace: Path
    state: Path
    actor_id: str = 'unknown'
    session_id: str = ''
    call_id: str = ''
    transcript_root: Path | None = None


_CURRENT = ContextVar('harness_telemetry_context', default=None)


def current_context():
    return _CURRENT.get()


@contextmanager
def context_scope(value):
    if not isinstance(value, TelemetryContext):
        raise TypeError('Trusted telemetry context required')
    token = _CURRENT.set(value)
    try:
        yield value
    finally:
        _CURRENT.reset(token)


def current_actor():
    from harness.knowledge.context import peek_context as knowledge_context
    knowledge = knowledge_context()
    if knowledge is not None:
        return knowledge.actor_id
    context = current_context()
    return context.actor_id if context is not None else 'unknown'


def state_path(name):
    context = current_context()
    if context is None:
        raise ValueError('An explicit telemetry state scope is required')
    return context.state / name


def current_session():
    context = current_context()
    return context.session_id if context is not None else ''


def transcript_root():
    context = current_context()
    if context is None or context.transcript_root is None:
        raise ValueError('An explicit authorized transcript root is required')
    return context.transcript_root
