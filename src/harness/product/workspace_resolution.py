"""Operator resolution shares the server's persisted workspace authority."""
from harness.persistence.security import state_scope


def resolve_workspace(config,store,workspace_id,*,connector_registry=None):
    workspace=config.workspace(workspace_id)
    if workspace is not None:return workspace
    from .admin_service import resolve_persisted_workspace
    with state_scope(service=True),store.read_db() as db:
        row=db.execute('SELECT * FROM authz_workspaces WHERE id=?',(workspace_id,)).fetchone()
    return resolve_persisted_workspace(config,row,connector_registry=connector_registry) if row else None
