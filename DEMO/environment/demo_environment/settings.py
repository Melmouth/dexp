"""Operator configuration. Secret values never enter exported metadata."""
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
import hashlib
import json
import os
from pathlib import Path

from .calendar import period_metadata

CYCLES = 20
START_DATE = "2025-03-01"
DATABASES = ("bronze", "silver", "gold")


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class Settings:
    state: Path
    exports: Path
    dsns: dict[str, str]
    source_token: str
    operator_token: str
    api_url: str
    seed: int = 42
    orders_per_cycle: int = 1000
    orders_stddev: int = 200

    @classmethod
    def from_env(cls):
        settings = cls(
            Path(os.environ.get("DEMO_STATE", "/state/etl")).resolve(),
            Path(os.environ.get("DEMO_EXPORTS", "/exports")).resolve(),
            {name: os.environ.get(f"DEMO_{name.upper()}_DSN", "") for name in DATABASES},
            os.environ.get("DEMO_SOURCE_TOKEN", ""),
            os.environ.get("DEMO_OPERATOR_TOKEN", ""),
            os.environ.get("DEMO_API_URL", "http://127.0.0.1:8787").rstrip("/"),
            int(os.environ.get("DEMO_SEED", "42")),
            int(os.environ.get("DEMO_ORDERS_PER_CYCLE", "1000")),
            int(os.environ.get("DEMO_ORDERS_STDDEV", "200")),
        )
        if not 0 <= settings.orders_stddev <= settings.orders_per_cycle <= 10000:
            raise ValueError("Invalid configured arrival volume")
        if len(settings.source_token) < 24 or len(settings.operator_token) < 24:
            raise ValueError("Separate source/operator tokens of at least 24 characters are required")
        if settings.source_token == settings.operator_token:
            raise ValueError("Source and operator credentials must be distinct")
        return settings

    @property
    def identity(self):
        return {
            "seed": self.seed, "start_date": START_DATE, "cycles": CYCLES,
            "orders_per_cycle": self.orders_per_cycle, "orders_stddev": self.orders_stddev,
            "calendar": "civil-month-v1", "rules": "procurement-2025-v1",
        }

    def period(self, cycle):
        if not 0 <= cycle <= CYCLES:
            raise ValueError("The fixed environment contains exactly 20 cycles")
        return period_metadata(START_DATE, cycle, "month")

    def clock(self, cycle):
        period = self.period(max(1, cycle))
        day = date.fromisoformat(period["period_end"])
        return datetime.combine(day, time(23, 59, 59), timezone.utc).isoformat()
