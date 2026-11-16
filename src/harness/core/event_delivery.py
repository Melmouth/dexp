"""Durable, run-scoped consumers of the existing runtime event journal.

Only presentation/observability callbacks run during replay. No capability or
source action is retried. A cursor advances only after its callback completes;
external consumers own idempotent delivery of any individual output frames.
"""

from __future__ import annotations

from threading import RLock
import re


SCHEMA = """CREATE TABLE IF NOT EXISTS runtime_event_consumers(
 consumer_id TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
 last_sequence INTEGER NOT NULL DEFAULT 0 CHECK(last_sequence>=0),
 PRIMARY KEY(consumer_id,run_id))"""


class DurableEventConsumer:
    def __init__(self, store, consumer_id, callback, *, topic="*", authorize_run=None, run_id=None):
        if not isinstance(consumer_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", consumer_id):
            raise ValueError("A bounded trusted consumer identity is required")
        if not callable(callback) or authorize_run is None and run_id is None:
            raise ValueError("A durable consumer requires an explicit run boundary")
        if authorize_run is not None and not callable(authorize_run):
            raise TypeError("Run authorization must be trusted backend code")
        self.store, self.consumer_id, self.callback, self.topic = store, consumer_id, callback, topic
        self.authorize_run, self.run_id = authorize_run, run_id
        self._lock = RLock()
        with store._transaction() as db:
            db.execute(SCHEMA)

    def _authorize(self, run_id):
        if not isinstance(run_id, str) or not run_id or self.run_id is not None and run_id != self.run_id:
            raise PermissionError("The event belongs to another runtime run")
        if self.authorize_run is not None:
            self.authorize_run(run_id)

    def cursor(self, run_id):
        self._authorize(run_id)
        return self._cursor(run_id)

    def _cursor(self, run_id):
        with self.store._lock:
            row = self.store._connection.execute(
                "SELECT last_sequence FROM runtime_event_consumers WHERE consumer_id=? AND run_id=?",
                (self.consumer_id, run_id),
            ).fetchone()
        return row[0] if row else 0

    def replay(self, run_id):
        self._authorize(run_id)
        processed = 0
        with self._lock:
            after = self._cursor(run_id)
            while True:
                events = self.store.events(run_id, after=after, limit=256)
                if not events:
                    return processed
                for event in events:
                    accepted = getattr(self.callback, "event_topics", None)
                    if (self.topic == "*" or self.topic == event["topic"]) and (
                        accepted is None or event["topic"] in accepted
                    ):
                        self._authorize(run_id)
                        self.callback(event)
                    # No core writer transaction spans a callback that may write
                    # another journal. Product frame receipts handle a crash
                    # between that commit and this monotonic acknowledgement.
                    self._ack(run_id, event["sequence"])
                    after = event["sequence"]
                    processed += 1
                if len(events) < 256:
                    return processed

    def _ack(self, run_id, sequence):
        with self.store._transaction() as db:
            db.execute(
                """INSERT INTO runtime_event_consumers(consumer_id,run_id,last_sequence)
                VALUES(?,?,?) ON CONFLICT(consumer_id,run_id) DO UPDATE SET last_sequence=
                CASE WHEN runtime_event_consumers.last_sequence>excluded.last_sequence
                     THEN runtime_event_consumers.last_sequence ELSE excluded.last_sequence END""",
                (self.consumer_id, run_id, sequence),
            )

    def __call__(self, event):
        accepted = getattr(self.callback, "event_topics", None)
        if accepted is not None and event.get("topic") not in accepted:
            return
        run_id = event.get("run_id")
        if run_id is not None:
            self.replay(run_id)
