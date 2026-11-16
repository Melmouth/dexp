"""Source inspectors and explicit live samples through the same source policy."""
from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from .object_references import ObjectReferenceRepository


class SampleRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    limit: int = Field(default=20, ge=1, le=100)


def mount_object_reference_routes(app, config, store, artifacts, principal, owned_session, runtime_factory,
                                  *, authorize_action=None, knowledge_reader=None):
    repository = ObjectReferenceRepository(config, store, runtime_factory,
        authorize_action=authorize_action, knowledge_reader=knowledge_reader)

    @app.get('/api/v1/sessions/{session_id}/object-references/inspect')
    def inspect(session_id: str, resource: str = Query(min_length=1, max_length=2048), user=Depends(principal)):
        owned_session(session_id, user)
        return {'reference': repository.inspect(session_id, user, resource)}

    @app.get('/api/v1/object-references/{reference_id}')
    def reference(reference_id: str, user=Depends(principal)):
        reference=repository.get(reference_id,user)
        owned_session(reference['session_id'],user)
        return {'reference': reference}

    @app.post('/api/v1/object-references/{reference_id}/sample')
    def sample(reference_id: str, body: SampleRequest, user=Depends(principal)):
        reference=repository.get(reference_id,user)
        owned_session(reference['session_id'],user)
        result=repository.sample(reference_id, user, limit=body.limit)
        owned_session(reference['session_id'],user)
        return result

    return repository
