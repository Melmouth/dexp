"""Authenticated human KM API; no model decision endpoints are exposed by MCP."""
from __future__ import annotations

import asyncio
import inspect
from typing import Literal

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import AliasChoices, Field

from harness.knowledge import KnowledgeError, knowledge_scope
from .models import ClosedModel


class VersionCommand(ClosedModel):
    expected_revision: int = Field(ge=1, strict=True)
    version_id: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=256)


class DecisionCommand(VersionCommand):
    decision: Literal['accept', 'refuse', 'archive', 'withdraw'] = Field(validation_alias=AliasChoices('decision', 'action'))
    reason: str = Field(default='', max_length=4096)


class CertificationCommand(VersionCommand):
    decision: Literal['certify', 'reject', 'withdraw'] = Field(default='certify', validation_alias=AliasChoices('decision', 'action'))
    reason: str = Field(default='', max_length=4096)
    policy: dict[str, list[str]] | None = None


class PolicyCommand(VersionCommand):
    policy: dict[str, list[str]]


class CorrectionCommand(VersionCommand):
    reason: str = Field(min_length=1, max_length=4096)


def mount_knowledge_routes(app, authority, principal, verify_callback):
    def human_result(workspace_id, context, result):
        if result.get('replayed'):
            # Receipts remain immutable idempotency evidence, never a stale
            # certification or audience to put back on the user's screen.
            with knowledge_scope(context):
                current = authority.service(workspace_id).get(result['id'], version_id=result['version_id'], context=context)
            result = dict(current, replayed=True)
        return {'item': authority.decorate(result, context)}

    @app.exception_handler(KnowledgeError)
    async def knowledge_error(_request: Request, error: KnowledgeError):
        return JSONResponse(status_code=error.status,
            content={'detail': {'code': error.code, 'message': error.message}})

    @app.get('/api/v1/workspaces/{workspace_id}/knowledge')
    def listing(workspace_id: str, view: str = 'all', kind: str = '', status: str = '',
                session_id: str = '', limit: int = Query(default=50, ge=1, le=200), cursor: str = '',
                q: str = '', category: str = '', source: str = '', requester_id: str = '', steward_id: str = '',
                created_after: str = '', created_before: str = '', scope: str = '', sort: str = 'created_at',
                user=Depends(principal)):
        context = authority.context(user, workspace_id, session_id)
        with knowledge_scope(context):
            result = authority.service(workspace_id).list(view=view, kind=kind, status=status, session_id=session_id,
                limit=limit, cursor=cursor, q=q, category=category, source=source, requester_id=requester_id,
                steward_id=steward_id, created_after=created_after, created_before=created_before,
                scope=scope, sort=sort, context=context)
        return dict(result, items=[authority.decorate(item, context) for item in result['items']])

    @app.get('/api/v1/workspaces/{workspace_id}/knowledge/inbox')
    def inbox(workspace_id: str, limit: int = Query(default=50, ge=1, le=200), user=Depends(principal)):
        return authority.inbox(user, workspace_id, limit=limit)

    @app.get('/api/v1/workspaces/{workspace_id}/knowledge/{item_id}')
    def item(workspace_id: str, item_id: str, version_id: str = '', user=Depends(principal)):
        context = authority.context(user, workspace_id)
        with knowledge_scope(context):
            result = authority.service(workspace_id).get(item_id, version_id=version_id, context=context)
        return {'item': authority.decorate(result, context)}

    @app.get('/api/v1/workspaces/{workspace_id}/knowledge/{item_id}/history')
    def history(workspace_id: str, item_id: str, user=Depends(principal)):
        context = authority.context(user, workspace_id)
        with knowledge_scope(context):
            return authority.service(workspace_id).history(item_id, context=context)

    @app.post('/api/v1/workspaces/{workspace_id}/knowledge/{item_id}/decisions')
    def decide(workspace_id: str, item_id: str, body: DecisionCommand, user=Depends(principal)):
        context = authority.context(user, workspace_id)
        with knowledge_scope(context):
            result = authority.service(workspace_id).decide(item_id, **body.model_dump(), context=context)
        authority.flush(context)
        return human_result(workspace_id, context, result)

    @app.post('/api/v1/workspaces/{workspace_id}/knowledge/{item_id}/certification')
    def certify(workspace_id: str, item_id: str, body: CertificationCommand, user=Depends(principal)):
        context = authority.context(user, workspace_id)
        with knowledge_scope(context):
            result = authority.service(workspace_id).certify(item_id, **body.model_dump(), context=context)
        authority.flush(context)
        return human_result(workspace_id, context, result)

    @app.put('/api/v1/workspaces/{workspace_id}/knowledge/{item_id}/policy')
    def policy(workspace_id: str, item_id: str, body: PolicyCommand, user=Depends(principal)):
        context = authority.context(user, workspace_id)
        with knowledge_scope(context):
            result = authority.service(workspace_id).change_policy(item_id, **body.model_dump(), context=context)
        authority.flush(context)
        return human_result(workspace_id, context, result)

    @app.post('/api/v1/workspaces/{workspace_id}/knowledge/{item_id}/correction')
    def correction(workspace_id: str, item_id: str, body: CorrectionCommand, user=Depends(principal)):
        context = authority.context(user, workspace_id)
        with knowledge_scope(context):
            result = authority.service(workspace_id).request_correction(item_id, **body.model_dump(), context=context)
        authority.flush(context)
        return human_result(workspace_id, context, result)

    @app.post('/api/v1/workspaces/{workspace_id}/knowledge/{item_id}/verify')
    async def verify(workspace_id: str, item_id: str, body: VersionCommand, user=Depends(principal)):
        def validate():
            context = authority.context(user, workspace_id)
            service = authority.service(workspace_id)
            with knowledge_scope(context):
                candidate = service.get(item_id, version_id=body.version_id, context=context)
                own=candidate['requester_id']==context.actor_id
                reassess=candidate.get('legacy_review_required') and {'knowledge.review','knowledge.propose'}<=context.permissions
                if (not (own or reassess) or 'conversation.execute' not in context.permissions
                        or 'knowledge.accept' not in context.permissions):
                    raise KnowledgeError('knowledge_verification_denied', 'Vous ne pouvez pas vérifier cette proposition.', 403)
        await asyncio.to_thread(validate)
        result = verify_callback(workspace_id, item_id, user, body.model_dump())
        return await result if inspect.isawaitable(result) else result

    return authority
