"""SQLAlchemy engines for state authorities, never customer data sources.

Pools are shared by authorities on the same database/role in one process. A
namespace is admitted again on every checkout; no identity survives checkin.
"""
from __future__ import annotations

import hashlib
import os
import sys
from threading import RLock


_ENGINES = {}
_LOCK = RLock()


def engine_for(dsn: str, *, pool_size=10, max_overflow=20, pool_timeout=15):
    from sqlalchemy import create_engine, event
    if not isinstance(dsn, str) or not dsn:
        raise ValueError('A private state database connection is required')
    # Credentials are not part of an Engine URL, a repr, log or exception.
    # Rotating a referenced credential creates a new engine, rather than
    # silently retaining the previous connection identity.
    key = (os.getpid(), hashlib.sha256(dsn.encode()).digest(), pool_size,
           max_overflow, pool_timeout)
    with _LOCK:
        engine = _ENGINES.get(key)
        if engine is not None:
            return engine
        import psycopg2
        engine = create_engine('postgresql+psycopg2://',
            creator=lambda: psycopg2.connect(dsn, connect_timeout=5),
            pool_size=pool_size, max_overflow=max_overflow,
            pool_timeout=pool_timeout, pool_pre_ping=True,
            isolation_level='AUTOCOMMIT', pool_reset_on_return=None,
            hide_parameters=True, echo=False)

        @event.listens_for(engine, 'connect')
        def connected(_connection, record):
            record.info['harness_process_id'] = os.getpid()

        @event.listens_for(engine, 'checkout')
        def checkout(_connection, record, proxy):
            if record.info.get('harness_process_id') != os.getpid():
                from sqlalchemy.exc import DisconnectionError
                record.dbapi_connection = proxy.dbapi_connection = None
                raise DisconnectionError('A state connection cannot cross process ownership')

        @event.listens_for(engine, 'reset')
        def reset(dbapi_connection, _record, reset_state):
            if reset_state.terminate_only or sys.is_finalizing() or dbapi_connection.closed:
                return
            # Retained repositories use explicit BEGIN SQL. Roll back that
            # transaction before clearing all session-local namespace and actor
            # settings, including after an exception or abandoned cursor.
            with dbapi_connection.cursor() as cursor:
                cursor.execute('ROLLBACK')
                cursor.execute('RESET ALL')
            dbapi_connection.rollback()

        _ENGINES[key] = engine
        return engine


def dispose_engines():
    """Explicit process shutdown/test cleanup; active services own their pools."""
    with _LOCK:
        engines = tuple(_ENGINES.items())
        _ENGINES.clear()
    for key, engine in engines:
        engine.dispose(close=key[0] == os.getpid())


def pool_inventory():
    """Bounded operational counters without connection references or secrets."""
    with _LOCK:
        engines = tuple(engine for key, engine in _ENGINES.items() if key[0] == os.getpid())
    return [{'size': engine.pool.size(), 'checked_out': engine.pool.checkedout(),
             'overflow': engine.pool.overflow()} for engine in engines]
