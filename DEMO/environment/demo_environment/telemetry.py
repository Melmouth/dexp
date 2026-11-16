"""Real execution observations, kept distinct from the replayed business calendar."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import time

VOLATILE_FIELDS=frozenset({"generated_at","invocation_id","created_at","observed_at",
    "started_at","finished_at","elapsed_time","execution_time","duration_seconds",
    "collected_at","recorded_at"})


def start():
    return datetime.now(timezone.utc).isoformat(),time.monotonic()


def finish(timer):
    # Monotonic elapsed protects real duration observations against WSL clock corrections.
    return (datetime.fromisoformat(timer[0])+timedelta(seconds=time.monotonic()-timer[1])).isoformat()


def now():
    return datetime.now(timezone.utc).isoformat()


def analytical(value):
    if isinstance(value,list):return [analytical(item) for item in value]
    if not isinstance(value,dict):return value
    if set(value)=={"text","sha256"}:
        try:content=json.loads(value["text"])
        except (TypeError,ValueError):return value
        text=json.dumps(analytical(content),sort_keys=True,ensure_ascii=False,separators=(",",":"))
        return {"text":text,"sha256":hashlib.sha256(text.encode()).hexdigest()}
    return {key:analytical(item) for key,item in value.items() if key not in VOLATILE_FIELDS}
