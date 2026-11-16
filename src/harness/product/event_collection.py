"""One bounded public event read, followed by fresh identity and access fences."""

from .access_evaluation import current, signature
from .read_evaluation import fresh
from .store import ProductError, fingerprint


def _conversation_scope(session):
    return fingerprint(
        {key: session.get(key) for key in ("id", "user_id", "workspace_id", "binding_id", "status", "access")}
    )


def collect_events(
    session_id,
    user,
    after,
    *,
    admin,
    owned_session,
    recover_session,
    history,
    present_documents,
    require_identity,
):
    """Share reads only inside this synchronous request, never between clients.

    IAM's evaluation owns scoped read connections and rechecks its complete
    facts on exit. Conversation sharing, object access and identity have an
    additional fresh check outside that evaluation before returning any rows.
    """
    if current(admin) is not None:
        raise RuntimeError("Public event collection must own its authorization evaluation")
    with admin.evaluation():
        session = owned_session(session_id, user)
        authority = signature(admin.effective(user.user_id, session["workspace_id"]))
        scope = _conversation_scope(session)
        recover_session(session_id, user.user_id)
        rows = history.stream_events(session_id, after, actor_id=user.user_id)
        present_documents(rows, session, user)
    # Do not move these checks into the evaluation: sharing/object policy and
    # token revocation are separate from workspace IAM revisions.
    with fresh():
        current_session = owned_session(session_id, user)
        effective = admin.effective(user.user_id, current_session["workspace_id"])
        require_identity(user)
        if scope != _conversation_scope(current_session) or authority != signature(effective):
            raise ProductError(
                "authorization_changed",
                "Le périmètre de cette conversation a changé pendant sa lecture.",
                403,
            )
    return {"events": rows, "cursor": rows[-1]["sequence"] if rows else after}
