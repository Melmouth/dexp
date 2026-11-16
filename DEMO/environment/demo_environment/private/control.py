"""Private operator authority; this database is never an analytical source."""
from contextlib import contextmanager
import json
import sqlite3

from ..settings import canonical, fingerprint


class Control:
    def __init__(self, settings):
        self.settings = settings
        settings.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = settings.state / "control.sqlite3"
        with self.connect() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS configuration(singleton INTEGER PRIMARY KEY, value TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS progress(singleton INTEGER PRIMARY KEY, cycle INTEGER NOT NULL,
                serving_cycle INTEGER NOT NULL, generated_cycle INTEGER NOT NULL, status TEXT NOT NULL,
                publication TEXT, error_code TEXT);
              CREATE TABLE IF NOT EXISTS source_event(sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL, available_cycle INTEGER NOT NULL, event_id TEXT NOT NULL,
                delivery_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL);
              CREATE INDEX IF NOT EXISTS delivery ON source_event(source, available_cycle, sequence);
              CREATE TABLE IF NOT EXISTS checkpoints(source TEXT PRIMARY KEY, cursor INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS cycles(cycle INTEGER PRIMARY KEY, result TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS attempts(cycle INTEGER NOT NULL, source TEXT NOT NULL,
                count INTEGER NOT NULL, PRIMARY KEY(cycle,source));
              CREATE TABLE IF NOT EXISTS source_failures(cycle INTEGER NOT NULL,source TEXT NOT NULL,
                errors INTEGER NOT NULL,PRIMARY KEY(cycle,source));
              CREATE TABLE IF NOT EXISTS oracle(case_id TEXT PRIMARY KEY, value TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS operations(idempotency_key TEXT PRIMARY KEY, request TEXT NOT NULL,
                status TEXT NOT NULL, result TEXT);
            """)
            previous = db.execute("SELECT value FROM configuration WHERE singleton=1").fetchone()
            expected = canonical(settings.identity)
            if previous and previous[0] != expected:
                raise ValueError("This environment has different immutable parameters; explicit reset required")
            db.execute("INSERT OR IGNORE INTO configuration VALUES(1,?)", (expected,))
            db.execute("INSERT OR IGNORE INTO progress VALUES(1,0,0,0,'ready',NULL,NULL)")
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def progress(self):
        with self.connect() as db:
            return dict(db.execute("SELECT * FROM progress WHERE singleton=1").fetchone())

    def schedule(self, rows):
        with self.connect() as db:
            db.executemany("INSERT INTO source_event(source,available_cycle,event_id,delivery_key,payload) SELECT ?,?,?,?,? WHERE NOT EXISTS(SELECT 1 FROM source_event WHERE delivery_key=?)", [(*row,row[3]) for row in rows])

    def request_attempt(self,source):
        cycle=self.progress()["serving_cycle"]
        with self.connect() as db:
            db.execute("INSERT INTO attempts VALUES(?,?,1) ON CONFLICT(cycle,source) DO UPDATE SET count=count+1",(cycle,source))
            return cycle,db.execute("SELECT count FROM attempts WHERE cycle=? AND source=?",(cycle,source)).fetchone()[0]

    def page(self, source, cursor, limit):
        serving = self.progress()["serving_cycle"]
        with self.connect() as db:
            rows = db.execute("""SELECT payload,available_cycle*1000000000+sequence AS cursor
                FROM source_event WHERE source=? AND available_cycle<=?
                AND available_cycle*1000000000+sequence>? ORDER BY available_cycle,sequence LIMIT ?""",
                (source, serving, cursor, limit+1)).fetchall()
        page = rows[:limit]
        events = [dict(json.loads(row["payload"]), delivery_cursor=row["cursor"]) for row in page]
        next_cursor = page[-1]["cursor"] if page else cursor
        body = {"source": source, "records": events, "cursor": next_cursor, "has_more": len(rows)>limit}
        return dict(body, page_sha256=fingerprint(body))

    def checkpoint(self, source):
        with self.connect() as db:
            row = db.execute("SELECT cursor FROM checkpoints WHERE source=?", (source,)).fetchone()
        return row[0] if row else 0

    def source_failure(self,cycle,source):
        with self.connect() as db:
            db.execute("INSERT INTO source_failures VALUES(?,?,1) ON CONFLICT(cycle,source) DO UPDATE SET errors=errors+1",(cycle,source))

    def source_errors(self,cycle):
        with self.connect() as db:
            return dict(db.execute("SELECT source,errors FROM source_failures WHERE cycle=?",(cycle,)).fetchall())

    def save_checkpoint(self, source, cursor):
        with self.connect() as db:
            db.execute("INSERT INTO checkpoints VALUES(?,?) ON CONFLICT(source) DO UPDATE SET cursor=max(cursor,excluded.cursor)", (source,cursor))

    def save_cycle(self, cycle, result):
        with self.connect() as db:
            db.execute("INSERT INTO cycles VALUES(?,?) ON CONFLICT(cycle) DO UPDATE SET result=excluded.result", (cycle,canonical(result)))
            db.execute("UPDATE progress SET cycle=?,serving_cycle=?,status='ready',publication=?,error_code=NULL WHERE singleton=1", (cycle,cycle,result["publication_id"]))

    def results(self):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT result FROM cycles ORDER BY cycle")]
