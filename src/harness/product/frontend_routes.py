"""Additive presentation/control-plane routes; no new model-facing tools."""
from __future__ import annotations

from fastapi import Depends, Query

from .frontend_catalog import model_catalog
from .frontend_usage import usage_summary
from .models import ConversationRename
from .store import ProductError


# Separate permission from business capabilities: self-owned presentation only.
CONTROL_PLANE_PERMISSIONS = {
    'conversation.rename': {'scope':'own_session','effect':'presentation','idempotent':True},
    'conversation.delete': {'scope':'own_session','effect':'visibility','idempotent':True},
}


def authorize_conversation_permission(permission, user, session, workspace):
    allowed_statuses = ('active', 'deleted') if permission == 'conversation.delete' else ('active',)
    if (permission not in CONTROL_PLANE_PERMISSIONS or session['user_id']!=user.user_id
            or session['workspace_id']!=workspace.id or session['status'] not in allowed_statuses):
        raise ProductError('conversation_permission_denied','Cette modification de conversation n’est pas autorisée.',403)


def mount_frontend_routes(app, config, store, providers, principal, workspace_for, owned_session):
    @app.delete('/api/v1/sessions/{session_id}')
    def delete(session_id:str,user=Depends(principal)):
        # Self-service control-plane admission, like renaming. Business/source
        # grants do not control ownership of a user's own conversation list.
        session=store.session(session_id,user.user_id,include_deleted=True)
        workspace=workspace_for(user,session['workspace_id'])
        if hasattr(store,'admin'):store.admin.require(user.user_id,workspace.id,'conversation.delete')
        authorize_conversation_permission('conversation.delete',user,session,workspace)
        return store.delete_session(session_id,user.user_id)

    @app.get('/api/v1/model-catalog')
    def catalogue(workspace_id:str=Query(min_length=1,max_length=128), user=Depends(principal)):
        workspace_for(user,workspace_id)
        return model_catalog(providers,user.user_id,workspace_id)

    @app.get('/api/v1/usage')
    def usage(workspace_id:str=Query(min_length=1,max_length=128), session_id:str|None=Query(default=None,max_length=128),
              account_id:str|None=Query(default=None,max_length=128),provider_instance_id:str|None=Query(default=None,max_length=128),
              user=Depends(principal)):
        workspace_for(user,workspace_id)
        if session_id:
            session=owned_session(session_id,user)
            if session['workspace_id']!=workspace_id:
                raise ProductError('not_found','Conversation introuvable.',404)
        return usage_summary(store,user.user_id,workspace_id,session_id=session_id,
                             account_id=account_id,provider_instance_id=provider_instance_id)

    @app.post('/api/v1/sessions/{session_id}/title')
    def rename(session_id:str,body:ConversationRename,user=Depends(principal)):
        session=owned_session(session_id,user)
        workspace=workspace_for(user,session['workspace_id'])
        if hasattr(store,'admin'):store.admin.require(user.user_id,workspace.id,'conversation.rename')
        authorize_conversation_permission('conversation.rename',user,session,workspace)
        return store.rename_session(session_id,user.user_id,body.title,body.expected_revision,body.idempotency_key)
