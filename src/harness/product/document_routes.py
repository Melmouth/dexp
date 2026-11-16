"""Authenticated HTTP document operations over the canonical repository."""
from __future__ import annotations

import asyncio
from fastapi import Depends, Header, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from .documents import DocumentRepository, FORMAT_LIMITS


class ExtractionRetry(BaseModel):
    model_config = ConfigDict(extra='forbid')
    idempotency_key: str = Field(min_length=1, max_length=256)


def mount_document_routes(app, config, store, artifacts, principal, owned_session, runtime_factory=None,
                          *, create_job=None, authorize_action=None):
    repository = DocumentRepository(config, store, artifacts, create_job=create_job, authorize_action=authorize_action)

    @app.get('/api/v1/document-formats')
    def formats(user=Depends(principal)):
        notes = {
            'csv': ['Texte UTF-8 ; séparateur détecté parmi virgule, point-virgule et tabulation.'],
            'xlsx': ['Formules jamais exécutées ; une valeur en cache absente est signalée.',
                     'Macros et liaisons externes refusées.'],
            'md': ['Texte UTF-8 ; aucune ressource distante récupérée et aucun HTML exécuté.'],
            'pdf': ['PDF texte uniquement ; PDF scanné stockable mais non exploitable sans texte.',
                    'Aucun OCR ; fichiers chiffrés non exploitables.']}
        return {'formats': [{'format': kind, 'max_bytes': min(limit, artifacts.maximum),
                             'ocr': False, 'notes': notes[kind]} for kind, limit in FORMAT_LIMITS.items()],
                'max_files_per_message': 20}

    @app.get('/api/v1/sessions/{session_id}/documents')
    def documents(session_id: str, limit: int = Query(default=50, ge=1, le=100),
                  offset: int = Query(default=0, ge=0, le=1_000_000), user=Depends(principal)):
        owned_session(session_id, user)
        return repository.list(session_id, user.user_id, limit=limit, offset=offset)

    @app.post('/api/v1/sessions/{session_id}/documents', status_code=201)
    async def upload(session_id: str, request: Request, filename: str = Query(min_length=1, max_length=255),
                     idempotency_key: str = Header(alias='Idempotency-Key', min_length=1, max_length=256),
                     user=Depends(principal)):
        await asyncio.to_thread(owned_session, session_id, user)
        data = await request.body()
        document = await asyncio.to_thread(repository.upload, session_id, user.user_id, filename, data, idempotency_key)
        return {'document': document}

    @app.get('/api/v1/documents/{document_id}')
    def metadata(document_id: str, user=Depends(principal)):
        document=repository.metadata(document_id, user.user_id)
        owned_session(document['session_id'],user)
        return {'document': document}

    @app.get('/api/v1/documents/{document_id}/content')
    def content(document_id: str, user=Depends(principal)):
        from urllib.parse import quote
        document, data = repository.content(document_id, user.user_id)
        owned_session(document['session_id'],user)
        return Response(data, media_type='application/octet-stream', headers={
            'Content-Disposition': "attachment; filename*=utf-8''" + quote(document['name'], safe=''),
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @app.get('/api/v1/documents/{document_id}/extraction')
    def extraction(document_id: str, limit: int = Query(default=50, ge=1, le=100),
                   offset: int = Query(default=0, ge=0, le=1_000_000), user=Depends(principal)):
        document=repository.metadata(document_id,user.user_id)
        owned_session(document['session_id'],user)
        result=repository.extraction(document_id, user.user_id, limit=limit, offset=offset)
        owned_session(document['session_id'],user)
        return result

    @app.post('/api/v1/documents/{document_id}/extract', status_code=202)
    def retry(document_id: str, body: ExtractionRetry, user=Depends(principal)):
        document=repository.metadata(document_id,user.user_id)
        owned_session(document['session_id'],user)
        return {'document': repository.retry(document_id, user.user_id, body.idempotency_key)}

    return repository
