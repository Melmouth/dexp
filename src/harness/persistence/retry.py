"""Bounded retry for transient SQLite writer contention."""
from __future__ import annotations
import sqlite3
import time
from typing import Callable, TypeVar
T = TypeVar('T')
_MAX_ATTEMPTS = 4
_BASE_DELAY_S = 0.05

def with_retry(fn: Callable[[], T], attempts: int=_MAX_ATTEMPTS) -> T:
    """Exécute *fn* en retentant sur ``database is locked``.

    Toute autre ``sqlite3.OperationalError`` (schéma invalide, colonne
    inconnue...) n'est pas retryable et remonte immédiatement — retenter ne
    changerait rien à une erreur qui n'est pas de la contention.
    """
    last_exc: sqlite3.OperationalError | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if 'locked' not in str(exc).lower():
                raise
            last_exc = exc
            if attempt < attempts - 1:
                time.sleep(_BASE_DELAY_S * 2 ** attempt)
    assert last_exc is not None
    raise last_exc
