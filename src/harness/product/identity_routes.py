"""Human account management, separate from workspace grants and model credentials."""
from __future__ import annotations

from fastapi import Depends
from pydantic import ConfigDict, Field, SecretStr

from .models import ClosedModel


class IdentityCommand(ClosedModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    expected_revision: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=256)


class LocalIdentityCreate(IdentityCommand):
    username: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=200)
    password: SecretStr = Field(min_length=1, max_length=1024)
    force_change: bool = True


class LocalIdentityUpdate(IdentityCommand):
    username: str | None = Field(default=None, min_length=1, max_length=128)
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    enabled: bool | None = None


class LocalPasswordReset(IdentityCommand):
    password: SecretStr = Field(min_length=1, max_length=1024)
    force_change: bool = True


class PersonalPasswordChange(ClosedModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    current_password: SecretStr = Field(min_length=1, max_length=1024)
    new_password: SecretStr = Field(min_length=1, max_length=1024)
    idempotency_key: str = Field(min_length=1, max_length=256)


def mount_identity_routes(app, identity, principal):
    """Authorization, revisions and secret-free audit are owned by the service."""

    @app.get('/api/v1/admin/identities')
    def identities(user=Depends(principal)):
        return identity.state(user)

    @app.post('/api/v1/admin/identities', status_code=201)
    def create(body: LocalIdentityCreate, user=Depends(principal)):
        return identity.create_local(body.username, body.password.get_secret_value(), body.display_name,
            actor=user, force_change=body.force_change, expected_revision=body.expected_revision,
            idempotency_key=body.idempotency_key)

    @app.put('/api/v1/admin/identities/{user_id:path}')
    def update(user_id: str, body: LocalIdentityUpdate, user=Depends(principal)):
        return identity.update_local(user, user_id, **body.model_dump(exclude_unset=True))

    @app.post('/api/v1/admin/identities/{user_id:path}/password')
    def reset(user_id: str, body: LocalPasswordReset, user=Depends(principal)):
        return identity.reset_password(user, user_id, body.password.get_secret_value(),
            force_change=body.force_change, expected_revision=body.expected_revision,
            idempotency_key=body.idempotency_key)

    @app.post('/api/v1/me/password')
    def change(body: PersonalPasswordChange, user=Depends(principal)):
        identity.change_password(user, body.current_password.get_secret_value(),
            body.new_password.get_secret_value(), idempotency_key=body.idempotency_key)
        # The operation revokes existing credentials, including this session.
        # A fresh login proves possession of the newly selected password.
        return {'status': 'password_changed', 'reauthentication_required': True}
