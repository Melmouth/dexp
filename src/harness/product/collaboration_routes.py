"""Authenticated collaboration control plane, never a second MCP catalog."""
from __future__ import annotations

from typing import Literal

from fastapi import Depends, Query
from pydantic import Field

from .models import ClosedModel
from .store import ProductError


class MembershipChange(ClosedModel):
    role: Literal['viewer', 'analyst', 'curator', 'owner']
    sources: list[str] = Field(max_length=1024)
    connections: list[str] = Field(default_factory=list, max_length=1024)
    expected_revision: int = Field(ge=0, strict=True)
    active: bool = Field(default=True, strict=True)


class ParticipantChange(ClosedModel):
    role: Literal['reader', 'contributor']
    expected_revision: int = Field(ge=0, strict=True)
    active: bool = Field(default=True, strict=True)


class ParticipantCreate(ParticipantChange):
    user_id: str = Field(min_length=1, max_length=256)


class SourceActivation(ClosedModel):
    confirm: Literal['HERE BE DRAGONS']
    ttl_seconds: int = Field(default=300, ge=1, le=3600, strict=True)
    expected_revision: int = Field(ge=0, strict=True)
    session_id: str = Field(min_length=1, max_length=256)


def mount_collaboration_routes(app, store, principal, workspace_for, *, max_token_age_seconds=3600,
                               authorize_share=None):
    def managed_workspace(user, workspace_id):
        workspace = workspace_for(user, workspace_id)
        if not getattr(workspace, 'managed', False) or not store.collaboration_enabled(workspace_id):
            raise ProductError('workspace_not_managed', 'La collaboration doit être configurée pour cet espace.', 409)
        return workspace

    def owned_sharing_session(session_id, user):
        session = store.session(session_id, user.user_id)
        managed_workspace(user, session['workspace_id'])
        if session['user_id'] != user.user_id:
            raise ProductError('conversation_share_denied', 'Seul le créateur peut gérer le partage de sa conversation.', 403)
        return session

    @app.get('/api/v1/workspaces/{workspace_id}/access')
    def access(workspace_id: str, user=Depends(principal)):
        workspace = managed_workspace(user, workspace_id)
        return store.authorize_workspace(workspace_id, user.user_id) | {'sources': list(workspace.sources)}

    @app.get('/api/v1/workspaces/{workspace_id}/members')
    def members(workspace_id: str, user=Depends(principal)):
        managed_workspace(user, workspace_id)
        if hasattr(store,'admin'):store.admin.require(user.user_id,workspace_id,'identity.manage')
        return {'members': store.members(workspace_id, user.user_id)}

    @app.get('/api/v1/workspaces/{workspace_id}/directory')
    def directory(workspace_id:str,user=Depends(principal)):
        workspace_for(user,workspace_id)
        if not hasattr(store,'admin'):
            raise ProductError('administration_unavailable','L’annuaire de cet espace est indisponible.',503)
        return {'members':store.admin.directory(user.user_id,workspace_id)}

    @app.put('/api/v1/workspaces/{workspace_id}/members/{user_id:path}')
    def membership(workspace_id: str, user_id: str, body: MembershipChange, user=Depends(principal)):
        managed_workspace(user, workspace_id)
        if hasattr(store,'admin'):
            raise ProductError('administration_route_required', 'Modifiez les profils et accès depuis Administration.',409)
        return store.set_member(workspace_id, user.user_id, user_id, **body.model_dump())

    @app.get('/api/v1/sessions/{session_id}/participants')
    def participants(session_id: str, user=Depends(principal)):
        owned_sharing_session(session_id, user)
        return {'participants': store.session_shares(session_id, user.user_id)}

    @app.post('/api/v1/sessions/{session_id}/participants')
    def participant_create(session_id: str, body: ParticipantCreate, user=Depends(principal)):
        owned_sharing_session(session_id, user)
        if body.active and authorize_share is not None:authorize_share(session_id,user)
        return store.share_session(session_id, user.user_id, **body.model_dump())

    @app.put('/api/v1/sessions/{session_id}/participants/{user_id:path}')
    def participant_update(session_id: str, user_id: str, body: ParticipantChange, user=Depends(principal)):
        owned_sharing_session(session_id, user)
        if body.active and authorize_share is not None:authorize_share(session_id,user)
        return store.share_session(session_id, user.user_id, user_id, **body.model_dump())

    @app.delete('/api/v1/sessions/{session_id}/participants/{user_id:path}')
    def participant_delete(session_id: str, user_id: str,
                           expected_revision: int = Query(ge=0), user=Depends(principal)):
        owned_sharing_session(session_id, user)
        current = next((item for item in store.session_shares(session_id, user.user_id)
                        if item['user_id'] == user_id), None)
        if current is None:
            raise ProductError('not_found', 'Partage introuvable.', 404)
        return store.share_session(session_id, user.user_id, user_id, current['role'],
                                   expected_revision=expected_revision, active=False)

    @app.delete('/api/v1/sessions/{session_id}/participation')
    def leave(session_id: str, expected_revision: int = Query(ge=0), user=Depends(principal)):
        return store.leave_session(session_id, user.user_id, expected_revision=expected_revision)

    @app.get('/api/v1/workspaces/{workspace_id}/sources/{source_id}/activation')
    def source_status(workspace_id: str, source_id: str,
                      session_id: str = Query(min_length=1, max_length=256), user=Depends(principal)):
        workspace = managed_workspace(user, workspace_id)
        if source_id not in workspace.sources:
            raise ProductError('source_scope_denied', 'Cette source n’appartient pas à votre périmètre.', 403)
        return store.source_activation(workspace_id, user.user_id, source_id, session_id=session_id)

    @app.post('/api/v1/workspaces/{workspace_id}/sources/{source_id}/activation')
    def source_activate(workspace_id: str, source_id: str, body: SourceActivation, user=Depends(principal)):
        workspace = managed_workspace(user, workspace_id)
        if hasattr(store,'admin'):store.admin.require(user.user_id,workspace_id,'source.activate')
        if source_id not in workspace.sources:
            raise ProductError('source_scope_denied', 'Cette source n’appartient pas à votre périmètre.', 403)
        # The authenticated caller controls the activation. Neither body nor
        # model arguments can nominate another user or another tenant.
        expiry = min(user.expires_at, user.issued_at + max_token_age_seconds)
        ttl = min(body.ttl_seconds, int(expiry - store.clock()))
        if ttl < 1:
            raise ProductError('authentication_expired', 'Votre connexion a expiré.', 401)
        return store.activate_source(workspace_id, user.user_id, source_id,
                                     ttl_seconds=ttl, expected_revision=body.expected_revision, session_id=body.session_id)

    @app.delete('/api/v1/workspaces/{workspace_id}/sources/{source_id}/activation')
    def source_deactivate(workspace_id: str, source_id: str,
                          expected_revision: int = Query(ge=0),
                          session_id: str = Query(min_length=1, max_length=256), user=Depends(principal)):
        workspace = managed_workspace(user, workspace_id)
        if hasattr(store,'admin'):store.admin.require(user.user_id,workspace_id,'source.activate')
        if source_id not in workspace.sources:
            raise ProductError('source_scope_denied', 'Cette source n’appartient pas à votre périmètre.', 403)
        return store.deactivate_source(workspace_id, user.user_id, source_id,
                                       expected_revision=expected_revision, session_id=session_id)
