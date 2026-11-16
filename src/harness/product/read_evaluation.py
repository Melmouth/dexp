"""Share read connections only within one synchronous authorization guard.

An exact scope owns its own read transaction. This module grants no authority:
callers must close the unit before fresh permission/lease revalidation and must
not publish results, await, or commit an action inside it.
"""
from contextlib import ExitStack,contextmanager
from contextvars import ContextVar
from dataclasses import dataclass,field
from threading import get_ident


@dataclass
class ReadUnit:
    thread: int
    active: bool = True
    stack: ExitStack = field(default_factory=ExitStack)
    connections: dict = field(default_factory=dict)


_CURRENT=ContextVar('harness_product_read_unit',default=None)


def _async_loop_active():
    import asyncio
    try:asyncio.get_running_loop()
    except RuntimeError:return False
    return True


def current():
    value=_CURRENT.get()
    if (value is None or not value.active or value.thread!=get_ident()
            or _async_loop_active()):return None
    return value


@contextmanager
def unit():
    if _async_loop_active():
        raise RuntimeError('A read evaluation requires a synchronous worker thread')
    frame=ReadUnit(get_ident());token=_CURRENT.set(frame)
    try:yield frame
    finally:
        # A copied ContextVar must never keep a closed snapshot alive, even if
        # the executor later reuses this exact thread identifier.
        frame.active=False
        _CURRENT.reset(token)
        try:frame.stack.close()
        finally:frame.connections.clear()


@contextmanager
def fresh():
    """Disable every inherited unit while final live facts are revalidated."""
    token=_CURRENT.set(None)
    try:yield
    finally:_CURRENT.reset(token)


def borrow(store):
    frame=current()
    if frame is None:return None
    from harness.persistence.security import current_state_scope
    from .task_leases import current_lease
    from .native_login_dispatch import _NATIVE_LOGIN_LEASE
    key=(store,current_state_scope(),current_lease(),_NATIVE_LOGIN_LEASE.get())
    if key not in frame.connections:
        # _read_transaction owns URI read-only admission, actor/service GUCs,
        # and both execution fences. Never obtain or reuse store.db here.
        frame.connections[key]=frame.stack.enter_context(store._read_transaction())
    return frame.connections[key]
