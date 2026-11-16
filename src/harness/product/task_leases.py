"""Durable dispatch, ownership and checkpoints shared by product processes.

The database is the authority. A process notification is only an optimisation.
An expired native computation is interrupted; it is never silently replayed.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import time


_LEASE = ContextVar("harness_product_task_lease", default=None)


def current_lease():
    return _LEASE.get()


@contextmanager
def execution_lease(store, task_id, owner, generation):
    token = _LEASE.set((store, task_id, owner, generation))
    try:
        yield
    finally:
        _LEASE.reset(token)


def check_lease_in_tx(db, store):
    lease = current_lease()
    if lease is not None and lease[0] is store:
        from harness.persistence.security import current_state_scope

        scope = current_state_scope()
        if store.is_postgres and scope.actor_id is not None and not scope.service:
            # Re-authorizing a worker as its user must not expose private
            # checkpoints or widen the transaction to coordinator authority.
            valid = db.execute(
                "SELECT harness_dispatch_lease_valid(?,?,?,?)", (*lease[1:], store.clock())
            ).fetchone()[0]
            if not valid:
                from .store import ProductError

                raise ProductError(
                    "task_ownership_lost", "Ce traitement ne possède plus son autorisation d’exécution.", 409
                )
        else:
            store._assert_dispatch(db, *lease[1:])


class DurableTaskMixin:
    def _native_family(self, db, row, owner, host_id, now):
        """Prove a direct child shares its own live worker's parent account slot."""
        if not row["account_scope"] or not host_id:
            return None
        if (
            len(
                db.execute(
                    "SELECT parent_task_id FROM delegations WHERE child_task_id=?", (row["task_id"],)
                ).fetchall()
            )
            != 1
        ):
            return None
        if db.execute(
            "SELECT 1 FROM native_account_quarantine WHERE scope=? AND cleared_at IS NULL",
            (row["account_scope"],),
        ).fetchone():
            return None
        parents = db.execute(
            """SELECT p.*,pt.user_id AS parent_actor,ct.user_id AS child_actor,
            ps.workspace_id AS parent_workspace,cs.workspace_id AS child_workspace,
            pb.content AS parent_binding,cb.content AS child_binding,
            a.task_id AS account_task,a.owner AS account_owner,a.generation AS account_generation,
            a.expires_at AS account_expires,
            pss.sources_json AS parent_sources,css.sources_json AS child_sources
            FROM delegations g JOIN task_dispatch p ON p.task_id=g.parent_task_id
            JOIN tasks pt ON pt.id=p.task_id JOIN tasks ct ON ct.id=g.child_task_id
            JOIN sessions ps ON ps.id=pt.session_id AND ps.binding_id=pt.binding_id
            JOIN sessions cs ON cs.id=ct.session_id AND cs.binding_id=ct.binding_id
            JOIN bindings pb ON pb.id=pt.binding_id JOIN bindings cb ON cb.id=ct.binding_id
            JOIN native_account_leases a ON a.scope=p.account_scope
            LEFT JOIN collab_session_scopes pss ON pss.session_id=pt.session_id
            LEFT JOIN collab_session_scopes css ON css.session_id=ct.session_id
            WHERE g.child_task_id=? AND p.session_id=pt.session_id AND pb.session_id=pt.session_id
            AND cb.session_id=ct.session_id AND ps.status='active' AND cs.status='active'
            AND pt.status IN ('queued','running','waiting','finalizing')""",
            (row["task_id"],),
        ).fetchall()
        if len(parents) != 1:
            return None
        parent = parents[0]
        if db.execute("SELECT 1 FROM delegations WHERE child_task_id=?", (parent["task_id"],)).fetchone():
            return None
        if (
            parent["status"] != "running"
            or parent["owner"] != owner
            or parent["host_id"] != host_id
            or parent["account_scope"] != row["account_scope"]
            or parent["expires_at"] <= now
            or parent["cancel_requested"]
            or parent["account_task"] != parent["task_id"]
            or parent["account_owner"] != owner
            or parent["account_generation"] != parent["generation"]
            or parent["account_expires"] <= now
            or parent["parent_actor"] != parent["child_actor"]
            or parent["parent_workspace"] != parent["child_workspace"]
        ):
            return None
        first, last = json.loads(parent["parent_binding"]), json.loads(parent["child_binding"])
        if (
            first.get("role", "main") != "main"
            or last.get("role") != "subagent"
            or last.get("parent_task_id") != parent["task_id"]
            or any(
                first.get(key) != last.get(key)
                for key in (
                    "user_id",
                    "workspace_id",
                    "provider",
                    "account_id",
                    "policy_version",
                    "connection_id",
                )
            )
            or json.loads(parent["parent_sources"] or "null") != json.loads(parent["child_sources"] or "null")
        ):
            return None
        return {
            "parent_task_id": parent["task_id"],
            "parent_generation": parent["generation"],
            "parent_owner": owner,
            "host_id": host_id,
            "account_scope": row["account_scope"],
        }

    def _durable_init(self, db):
        db.executescript("""
        CREATE TABLE IF NOT EXISTS task_dispatch(
            task_id TEXT PRIMARY KEY REFERENCES tasks(id),session_id TEXT NOT NULL,
            context TEXT NOT NULL,status TEXT NOT NULL,owner TEXT,
            generation INTEGER NOT NULL DEFAULT 0,expires_at REAL NOT NULL DEFAULT 0,
            host_id TEXT,account_scope TEXT,checkpoint TEXT,cancel_requested INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,updated_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS dispatch_claim ON task_dispatch(status,created_at);
        CREATE TABLE IF NOT EXISTS native_account_leases(
            scope TEXT PRIMARY KEY,task_id TEXT NOT NULL,owner TEXT NOT NULL,
            generation INTEGER NOT NULL,expires_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS private_auth_state(
            kind TEXT NOT NULL,key_hash TEXT NOT NULL,content TEXT NOT NULL,
            expires_at REAL NOT NULL,revision INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY(kind,key_hash));
        CREATE TABLE IF NOT EXISTS product_runtime_runs(
            scope_id TEXT NOT NULL,run_id TEXT NOT NULL,session_id TEXT NOT NULL,
            task_id TEXT NOT NULL REFERENCES tasks(id),root_task_id TEXT NOT NULL,
            actor_user_id TEXT NOT NULL,created_at REAL NOT NULL,
            PRIMARY KEY(scope_id,run_id));
        CREATE INDEX IF NOT EXISTS runtime_runs_task ON product_runtime_runs(root_task_id);
        CREATE TABLE IF NOT EXISTS product_storage_locations(
            location_key TEXT PRIMARY KEY,storage_id TEXT NOT NULL,created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS runtime_scope_admissions(
            id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,state_key TEXT NOT NULL,
            previous_scope_hash TEXT,scope_hash TEXT NOT NULL,operator_id TEXT NOT NULL,
            review_reference TEXT NOT NULL,created_at REAL NOT NULL);
        """)

    def admit_storage_location(self, key, identity):
        from .store import ProductError

        with self.db() as db:
            db.execute(
                "INSERT INTO product_storage_locations VALUES(?,?,?) ON CONFLICT(location_key) DO NOTHING",
                (key, identity, self.clock()),
            )
            row = db.execute(
                "SELECT storage_id FROM product_storage_locations WHERE location_key=?", (key,)
            ).fetchone()
            if row["storage_id"] != identity:
                raise ProductError(
                    "shared_storage_required",
                    "Ce serveur ne retrouve pas le stockage privé partagé de cet environnement.",
                    503,
                )

    def runtime_scope(self, state_key):
        with self.read_db() as db:
            row = db.execute("SELECT * FROM runtime_scopes WHERE state_path=?", (str(state_key),)).fetchone()
            return dict(row) if row else None

    def adopt_runtime_scope(
        self,
        workspace_id,
        state_key,
        scope_hash,
        *,
        operator_id,
        review_reference,
        expected_previous_scope=None,
    ):
        from .store import ProductError
        from uuid import uuid4
        import re

        if not re.fullmatch(r"[a-f0-9]{64}", scope_hash) or any(
            not isinstance(v, str) or not v or len(v) > 512 or any(ord(c) < 32 for c in v)
            for v in (operator_id, review_reference)
        ):
            raise ValueError("An explicit reviewed scope and operator identity are required")
        with self.db() as db:
            if db.execute(
                "SELECT 1 FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE s.workspace_id=? "
                "AND t.status IN ('queued','running','waiting','finalizing')",
                (workspace_id,),
            ).fetchone():
                raise ProductError(
                    "workspace_busy", "Arrêtez les traitements de cet espace avant son adoption.", 409
                )
            old = db.execute("SELECT * FROM runtime_scopes WHERE state_path=?", (str(state_key),)).fetchone()
            previous = old["scope_hash"] if old else None
            if old and old["workspace_id"] != workspace_id:
                raise ProductError("workspace_state_shared", "Cet état appartient à un autre espace.", 409)
            if previous == scope_hash:
                return {"status": "already_admitted", "replayed": True, "scope_hash": scope_hash}
            if previous != expected_previous_scope:
                raise ProductError(
                    "scope_revision_conflict", "Le périmètre a changé ; recommencez la vérification.", 409
                )
            db.execute(
                """INSERT INTO runtime_scopes VALUES(?,?,?,?) ON CONFLICT(state_path)
                DO UPDATE SET scope_hash=excluded.scope_hash,created_at=excluded.created_at""",
                (str(state_key), workspace_id, scope_hash, self.clock()),
            )
            db.execute(
                "INSERT INTO runtime_scope_admissions VALUES(?,?,?,?,?,?,?,?)",
                (
                    uuid4().hex,
                    workspace_id,
                    str(state_key),
                    previous,
                    scope_hash,
                    operator_id,
                    review_reference,
                    self.clock(),
                ),
            )
        return {
            "status": "admitted",
            "replayed": False,
            "scope_hash": scope_hash,
            "operator_review_required": True,
            "source_access_performed": False,
            "models_called": 0,
        }

    @staticmethod
    def _root_dispatch_task(db, task_id):
        from .store import ProductError

        seen = set()
        while True:
            if task_id in seen or len(seen) >= 16:
                raise ProductError(
                    "delegation_scope_invalid", "La portée de cette délégation est invalide.", 409
                )
            seen.add(task_id)
            parents = db.execute(
                "SELECT parent_task_id FROM delegations WHERE child_task_id=?", (task_id,)
            ).fetchall()
            if not parents:
                row = db.execute("SELECT id,session_id,user_id FROM tasks WHERE id=?", (task_id,)).fetchone()
                if row is None:
                    raise ProductError("not_found", "Travail introuvable.", 404)
                return row
            if len(parents) != 1:
                raise ProductError(
                    "delegation_scope_invalid", "Cette délégation possède une portée ambiguë.", 409
                )
            task_id = parents[0]["parent_task_id"]

    def bind_runtime_run(self, scope_id, run_id, binding):
        from .store import ProductError
        import re

        if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise ProductError(
                "run_scope_denied", "Cette exécution ne fait pas partie du traitement autorisé.", 403
            )
        with self.db() as db:
            session = self._visible_session_row(db, binding["session_id"], binding["user_id"])
            self._session_access(db, session, binding["user_id"], write=True)
            root = self._root_dispatch_task(db, binding["task_id"])
            db.execute(
                """INSERT INTO product_runtime_runs VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(scope_id,run_id) DO NOTHING""",
                (
                    scope_id,
                    run_id,
                    binding["session_id"],
                    binding["task_id"],
                    root["id"],
                    binding["user_id"],
                    self.clock(),
                ),
            )
            record = db.execute(
                "SELECT * FROM product_runtime_runs WHERE scope_id=? AND run_id=?", (scope_id, run_id)
            ).fetchone()
            if record["root_task_id"] != root["id"]:
                raise ProductError("run_scope_denied", "Cette exécution appartient à une autre demande.", 403)

    def authorize_runtime_run(self, scope_id, run_id, binding, *, for_execution=False):
        from .store import ProductError

        with self.db() as db:
            record = db.execute(
                "SELECT * FROM product_runtime_runs WHERE scope_id=? AND run_id=?", (scope_id, run_id)
            ).fetchone()
            if record is None:
                raise ProductError(
                    "run_scope_denied",
                    "Cette exécution ne fait pas partie de la conversation autorisée.",
                    403,
                )
            current = self._root_dispatch_task(db, binding["task_id"])
            original = self._root_dispatch_task(db, record["task_id"])
            if (
                current["id"] != original["id"]
                if for_execution
                else current["session_id"] != original["session_id"]
            ):
                raise ProductError(
                    "run_scope_denied", "Cette exécution appartient à une autre demande ou conversation.", 403
                )
            row = self._visible_session_row(db, original["session_id"], binding["user_id"])
            self._session_access(db, row, binding["user_id"])
            return dict(record)

    def _enqueue_dispatch(self, db, task_id, session_id, context):
        from .store import encode, ProductError

        if not isinstance(context, dict) or set(context) - {
            "principal",
            "native_host_id",
            "connection_mode",
            "account_scope",
        }:
            raise ProductError("dispatch_context_invalid", "Contexte de traitement invalide.", 400)
        if len(encode(context)) > 32768:
            raise ProductError("dispatch_context_invalid", "Contexte de traitement trop volumineux.", 400)
        principal = context.get("principal")
        if not isinstance(principal, dict) or not principal.get("user_id") or not principal.get("expires_at"):
            raise ProductError("dispatch_context_invalid", "Identité du traitement absente.", 400)
        host = context.get("native_host_id") if context.get("connection_mode") != "enterprise_api" else None
        account_scope = context.get("account_scope") if host is not None else None
        from .dispatch_repository import enqueue

        enqueue(db, task_id, session_id, encode(context), host, account_scope, self.clock())

    def enqueue_dispatch(self, task_id, context):
        """Explicit recovery/import helper; normal submission enqueues atomically."""
        with self.db() as db:
            task = db.execute("SELECT session_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                from .store import ProductError

                raise ProductError("not_found", "Travail introuvable.", 404)
            self._enqueue_dispatch(db, task_id, task["session_id"], context)

    def _assert_dispatch(self, db, task_id, owner, generation):
        from .store import ProductError

        if type(generation) is not int:
            raise ProductError(
                "task_ownership_lost", "La génération du bail de ce traitement est invalide.", 409
            )
        row = db.execute("SELECT * FROM task_dispatch WHERE task_id=?", (task_id,)).fetchone()
        if (
            row is None
            or row["owner"] != owner
            or row["generation"] != generation
            or row["status"] != "running"
            or row["expires_at"] <= self.clock()
            or row["cancel_requested"]
        ):
            raise ProductError(
                "task_ownership_lost", "Ce traitement ne possède plus son autorisation d’exécution.", 409
            )
        context = json.loads(row["context"])
        family = context.get("_native_family_lease")
        delegated = bool(
            row["account_scope"]
            and db.execute("SELECT 1 FROM delegations WHERE child_task_id=?", (task_id,)).fetchone()
        )
        if (
            delegated
            and family is None
            or family is not None
            and (
                not isinstance(family, dict)
                or type(family.get("parent_generation")) is not int
                or family != self._native_family(db, row, owner, row["host_id"], self.clock())
            )
        ):
            raise ProductError(
                "task_ownership_lost", "Le bail parent de cette lecture déléguée a changé.", 409
            )
        if row["account_scope"] and not delegated:
            slot = db.execute(
                """SELECT 1 FROM native_account_leases WHERE scope=? AND task_id=?
                AND owner=? AND generation=? AND expires_at>?""",
                (row["account_scope"], task_id, owner, generation, self.clock()),
            ).fetchone()
            quarantine = db.execute(
                "SELECT 1 FROM native_account_quarantine WHERE scope=? AND cleared_at IS NULL",
                (row["account_scope"],),
            ).fetchone()
            if family is not None or not slot or quarantine:
                raise ProductError(
                    "task_ownership_lost", "Le compte natif ne possède plus son bail exclusif.", 409
                )
        return row

    def assert_dispatch(self, task_id, owner, generation):
        with self.read_db() as db:
            return dict(self._assert_dispatch(db, task_id, owner, generation))

    def validate_dispatch(self, task_id, owner, generation):
        """Validate a worker's exact scoped lease without exposing private dispatch data."""
        from harness.persistence.security import current_state_scope
        from .store import ProductError

        scope = current_state_scope()
        if self.is_postgres and scope.actor_id is not None and not scope.service:
            lease = current_lease()
            if (
                lease is None
                or lease[0] is not self
                or type(generation) is not int
                or tuple(lease[1:]) != (task_id, owner, generation)
            ):
                raise ProductError(
                    "task_ownership_lost", "Ce traitement ne possède plus son autorisation d’exécution.", 409
                )
            with self.read_db() as db:
                valid = db.execute(
                    "SELECT harness_dispatch_lease_valid(?,?,?,?)", (task_id, owner, generation, self.clock())
                ).fetchone()[0]
            if not valid:
                raise ProductError(
                    "task_ownership_lost", "Ce traitement ne possède plus son autorisation d’exécution.", 409
                )
            return
        self.assert_dispatch(task_id, owner, generation)

    def _expire_dispatch(self, db):
        now = self.clock()
        rows = db.execute(
            "SELECT * FROM task_dispatch WHERE status='running' AND expires_at<=?", (now,)
        ).fetchall()
        for row in rows:
            task = db.execute("SELECT status FROM tasks WHERE id=?", (row["task_id"],)).fetchone()
            if task and task["status"] not in ("queued", "running", "waiting", "finalizing"):
                db.execute(
                    """UPDATE task_dispatch SET status=?,owner=NULL,expires_at=0,updated_at=?
                    WHERE task_id=? AND generation=? AND status='running' AND expires_at<=?""",
                    (task["status"], now, row["task_id"], row["generation"], now),
                )
                db.execute(
                    "DELETE FROM native_account_leases WHERE task_id=? AND generation=?",
                    (row["task_id"], row["generation"]),
                )
                continue
            # Checkpoints are resumable only when the API engine declares the
            # boundary safe. An arbitrary JSON checkpoint is not that guarantee.
            checkpoint = json.loads(row["checkpoint"]) if row["checkpoint"] else {}
            background = db.execute(
                "SELECT 1 FROM product_task_context WHERE task_id=? AND kind='document.extract'",
                (row["task_id"],),
            ).fetchone()
            resumable = (
                (checkpoint.get("resume_safe") is True or bool(background))
                and row["host_id"] is None
                and not row["cancel_requested"]
            )
            status = "queued" if resumable else "interrupted"
            changed = db.execute(
                """UPDATE task_dispatch SET status=?,owner=NULL,expires_at=0,updated_at=?
                WHERE task_id=? AND generation=? AND status='running' AND expires_at<=?""",
                (status, now, row["task_id"], row["generation"], now),
            )
            if not changed.rowcount:
                continue
            if row["account_scope"] and not resumable and hasattr(self, "_quarantine_native_login"):
                stored = db.execute(
                    """SELECT b.content FROM tasks t JOIN bindings b ON b.id=t.binding_id
                    WHERE t.id=?""",
                    (row["task_id"],),
                ).fetchone()
                if stored:
                    binding = json.loads(stored["content"])
                    self._quarantine_native_login(
                        db,
                        dict(
                            binding,
                            account_scope=row["account_scope"],
                            host_id=row["host_id"],
                            id="model:" + row["task_id"],
                            generation=row["generation"],
                        ),
                        "native_worker_owner_lost",
                    )
            db.execute(
                "DELETE FROM native_account_leases WHERE task_id=? AND generation=?",
                (row["task_id"], row["generation"]),
            )
            if resumable:
                db.execute(
                    "UPDATE tasks SET status='queued',error_code=NULL,updated_at=? WHERE id=? AND status IN ('queued','running','waiting','finalizing')",
                    (now, row["task_id"]),
                )
                self._event(
                    db,
                    row["session_id"],
                    "document.processing.updated" if background else "task.queued",
                    {"reason": "worker_reassigned"},
                    row["task_id"],
                )
            else:
                task = db.execute("SELECT status FROM tasks WHERE id=?", (row["task_id"],)).fetchone()
                if task and task["status"] in ("queued", "running", "waiting", "finalizing"):
                    db.execute(
                        "UPDATE tasks SET status='interrupted',error_code='worker_lost_reconciliation_required',updated_at=? WHERE id=?",
                        (now, row["task_id"]),
                    )
                    self._event(
                        db,
                        row["session_id"],
                        "task.interrupted",
                        {
                            "code": "worker_lost_reconciliation_required",
                            "message": "Le traitement a été interrompu. Les opérations déjà effectuées restent conservées ; vérifiez leur état avant de poursuivre.",
                        },
                        row["task_id"],
                    )

    def claim_dispatch(self, owner, host_id, *, ttl=30, background_only=False):
        if not owner or not host_id or not 5 <= ttl <= 300:
            raise ValueError("Invalid worker ownership")
        now = self.clock()
        with self.db() as db:
            self._expire_dispatch(db)
            if hasattr(self, "_expire_native_logins"):
                self._expire_native_logins(db)
            lock = " FOR UPDATE OF d SKIP LOCKED" if getattr(self, "is_postgres", False) else ""
            filter_jobs = (
                " AND EXISTS(SELECT 1 FROM product_task_context j WHERE j.task_id=t.id AND j.kind='document.extract')"
                if background_only
                else ""
            )
            rows = db.execute(
                """SELECT d.* FROM task_dispatch d JOIN tasks t ON t.id=d.task_id
                WHERE d.status='queued' AND d.cancel_requested=0 AND t.status='queued'
                AND (d.host_id IS NULL OR d.host_id=?)
                AND (d.account_scope IS NULL OR NOT EXISTS(SELECT 1 FROM native_account_quarantine q
                    WHERE q.scope=d.account_scope AND q.cleared_at IS NULL))
                AND (d.account_scope IS NULL OR NOT EXISTS(SELECT 1 FROM native_account_leases a
                    WHERE a.scope=d.account_scope AND a.expires_at>?)
                    OR EXISTS(SELECT 1 FROM delegations g JOIN task_dispatch p ON p.task_id=g.parent_task_id
                        JOIN native_account_leases a ON a.scope=p.account_scope
                        WHERE g.child_task_id=d.task_id AND p.owner=? AND p.host_id=d.host_id
                        AND p.account_scope=d.account_scope AND p.status='running' AND p.cancel_requested=0
                        AND p.expires_at>? AND a.task_id=p.task_id AND a.owner=p.owner
                        AND a.generation=p.generation AND a.expires_at>?))
                """
                + filter_jobs
                + " ORDER BY d.created_at,d.task_id LIMIT 32"
                + lock,
                (host_id, now, owner, now, now),
            ).fetchall()
            for row in rows:
                context = json.loads(row["context"])
                principal = context["principal"]
                if principal["expires_at"] <= now:
                    db.execute(
                        "UPDATE task_dispatch SET status='interrupted',updated_at=? WHERE task_id=?",
                        (now, row["task_id"]),
                    )
                    db.execute(
                        "UPDATE tasks SET status='interrupted',error_code='identity_expired',updated_at=? WHERE id=?",
                        (now, row["task_id"]),
                    )
                    self._event(
                        db,
                        row["session_id"],
                        "task.interrupted",
                        {"code": "identity_expired"},
                        row["task_id"],
                    )
                    continue
                generation = row["generation"] + 1
                if row["account_scope"]:
                    delegated = db.execute(
                        "SELECT 1 FROM delegations WHERE child_task_id=?", (row["task_id"],)
                    ).fetchone()
                    family = self._native_family(db, row, owner, host_id, now) if delegated else None
                    if delegated:
                        if family is None:
                            continue
                        context["_native_family_lease"] = family
                    else:
                        context.pop("_native_family_lease", None)
                        cur = db.execute(
                            """INSERT INTO native_account_leases(scope,task_id,owner,generation,expires_at)
                            VALUES(?,?,?,?,?) ON CONFLICT(scope) DO UPDATE SET
                            task_id=excluded.task_id,owner=excluded.owner,generation=excluded.generation,expires_at=excluded.expires_at
                            WHERE native_account_leases.expires_at<=?""",
                            (row["account_scope"], row["task_id"], owner, generation, now + ttl, now),
                        )
                        if not cur.rowcount:
                            continue
                from .store import encode

                db.execute(
                    "UPDATE task_dispatch SET status='running',owner=?,generation=?,expires_at=?,updated_at=? WHERE task_id=?",
                    (owner, generation, now + ttl, now, row["task_id"]),
                )
                db.execute(
                    "UPDATE task_dispatch SET context=? WHERE task_id=?", (encode(context), row["task_id"])
                )
                task = dict(db.execute("SELECT * FROM tasks WHERE id=?", (row["task_id"],)).fetchone())
                return {"task": task, "context": context, "owner": owner, "generation": generation}
        return None

    def renew_dispatch(self, task_id, owner, generation, *, ttl=30):
        with self.db() as db:
            self._assert_dispatch(db, task_id, owner, generation)
            db.execute(
                "UPDATE task_dispatch SET expires_at=?,updated_at=? WHERE task_id=? AND owner=? AND generation=?",
                (self.clock() + ttl, self.clock(), task_id, owner, generation),
            )
            db.execute(
                "UPDATE native_account_leases SET expires_at=? WHERE task_id=? AND owner=? AND generation=?",
                (self.clock() + ttl, task_id, owner, generation),
            )

    def finish_dispatch(self, task_id, owner, generation):
        with self.db() as db:
            row = db.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            cur = db.execute(
                "UPDATE task_dispatch SET status=?,expires_at=0,updated_at=? WHERE task_id=? AND owner=? AND generation=?",
                (row["status"] if row else "interrupted", self.clock(), task_id, owner, generation),
            )
            if cur.rowcount:
                db.execute(
                    "DELETE FROM native_account_leases WHERE task_id=? AND owner=? AND generation=?",
                    (task_id, owner, generation),
                )

    def cancel_dispatch(self, task_id):
        with self.db() as db:
            db.execute(
                "UPDATE task_dispatch SET cancel_requested=1,updated_at=? WHERE task_id=?",
                (self.clock(), task_id),
            )

    def dispatch_checkpoint(self, task_id, owner, generation, state):
        from .store import encode, ProductError

        serialized = encode(state)
        if len(serialized.encode()) > 4_000_000:
            raise ProductError("checkpoint_too_large", "Le contexte dépasse la capacité de reprise.", 413)
        with self.db() as db:
            self._assert_dispatch(db, task_id, owner, generation)
            db.execute(
                "UPDATE task_dispatch SET checkpoint=?,updated_at=? WHERE task_id=?",
                (serialized, self.clock(), task_id),
            )

    def load_dispatch_checkpoint(self, task_id):
        with self.read_db() as db:
            row = db.execute("SELECT checkpoint FROM task_dispatch WHERE task_id=?", (task_id,)).fetchone()
            return json.loads(row["checkpoint"]) if row and row["checkpoint"] else None


def native_account_scope(binding):
    values = [binding.get(k) for k in ("user_id", "workspace_id", "provider", "account_id")]
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()
