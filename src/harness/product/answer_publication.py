"""Commit a final answer only under the turn's current server authority.

This guard uses the event writer's connection. Reads, identity admission and
document version checks made before the writer opens cannot authorize its commit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .store import ProductError
from .turn_authority import turn_deadline


@dataclass(frozen=True)
class AnswerPublicationPrecondition:
    binding: dict[str, Any]
    admin: Any
    store: Any
    document_guard: Callable[[Any], None] | None = None

    @property
    def shared_resources(self):
        resources = (
            ("identity", self.binding["user_id"]),
            ("registry", "connections"),
            ("registry", "product-administration"),
        )
        return tuple(dict.fromkeys((*resources, *getattr(self.document_guard, "shared_resources", ()))))

    def __call__(self, database):
        actor, workspace, session = (self.binding[key] for key in ("user_id", "workspace_id", "session_id"))
        effective = self.admin.require_in_transaction(database, actor, workspace, "connection.use")
        if not {"conversation.read", "conversation.execute"} <= effective["permissions"]:
            raise ProductError(
                "permission_denied", "Vos droits actuels ne permettent plus cette publication.", 403
            )
        connection = self.binding.get("connection_id")
        if connection and connection not in effective["connections"]:
            raise ProductError("connection_denied", "Cette connexion n’est plus autorisée.", 403)
        # This is the shared conversation/source access implementation. It does
        # not grant or require a document permission for an ordinary answer.
        self.store._artifact_access(
            database, session, actor, write=True, iam_in_transaction=self.admin.require_in_transaction
        )
        if connection:
            self.store._connection_scope_in_db(database, actor, workspace, connection)
        current = database.execute("SELECT binding_id FROM sessions WHERE id=?", (session,)).fetchone()
        if current is None or current["binding_id"] != self.binding["binding_id"]:
            raise ProductError("binding_expired", "La liaison de cette conversation a changé.", 409)
        revoked = database.execute(
            "SELECT before_time FROM revoked_users WHERE user_id=?", (actor,)
        ).fetchone()
        if revoked and self.binding.get("principal_issued_at", 0) <= revoked["before_time"]:
            code = "identity_revoked" if "turn_expires_at" in self.binding else "identity_expired"
            raise ProductError(code, "Votre connexion a été révoquée.", 401)
        if self.store.clock() >= turn_deadline(self.binding):
            code = "deadline_exceeded" if "turn_expires_at" in self.binding else "identity_expired"
            raise ProductError(code, "Le travail a atteint son échéance serveur.", 409)
        if self.document_guard is not None:
            self.document_guard(database)


def publication_precondition(binding, verdict, admin, store):
    from .file_subjects import publication_precondition as file_precondition

    return AnswerPublicationPrecondition(
        dict(binding), admin, store, file_precondition(binding, verdict, admin, store)
    )
