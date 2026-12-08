"""Bounded measurements for spreadsheet phases, without document contents.

RSS is the process high-water mark observed at phase completion, not a phase's
exclusive allocation or the virtual address-space limit enforced by the worker.
"""

from __future__ import annotations

from contextlib import contextmanager
from time import perf_counter
import sys

try:
    import resource
except ImportError:
    resource = None


_PHASES = frozenset({"load", "transform", "serialize", "verify"})


def _process_peak_rss():
    if resource is None or sys.platform not in {"linux", "darwin"}:
        return None
    try:
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (AttributeError, OSError, ValueError):
        return None
    if not isinstance(value, (int, float)) or value < 0:
        return None
    return int(value * (1 if sys.platform == "darwin" else 1024))


class ExecutionProfile:
    """Aggregate a closed set of phases; operation count cannot grow the receipt."""

    def __init__(self):
        self._phases = {}
        self._started = perf_counter()

    @contextmanager
    def phase(self, name):
        if name not in _PHASES:
            raise ValueError("Unknown spreadsheet execution phase")
        started = perf_counter()
        try:
            yield
        finally:
            value = self._phases.setdefault(name, {"calls": 0, "elapsed_ms": 0.0,
                                                   "process_peak_rss_bytes": None})
            value["calls"] += 1
            value["elapsed_ms"] += max(0.0, (perf_counter() - started) * 1000)
            peak = _process_peak_rss()
            if peak is not None:
                value["process_peak_rss_bytes"] = max(value["process_peak_rss_bytes"] or 0, peak)

    def report(self):
        return {
            "schema_version": 1,
            "elapsed_ms": round(max(0.0, (perf_counter() - self._started) * 1000), 3),
            "memory_measurement": "process_rss_high_water_at_phase_completion",
            "phases": {name: {**value, "elapsed_ms": round(value["elapsed_ms"], 3)}
                       for name, value in self._phases.items()},
        }
