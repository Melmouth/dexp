"""Closed, versioned HTTP contracts. Provider events are not chat messages."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class ClosedModel(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class SessionCreate(ClosedModel):
    workspace_id: str = Field(min_length=1, max_length=128)
    provider: str | None = Field(default=None, min_length=1, max_length=128)
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    connection_id: str | None = Field(default=None, min_length=1, max_length=128)
    title: str = Field(default='Nouvelle conversation', min_length=1, max_length=256)
    provider_instance_id: str | None = Field(default=None, min_length=1, max_length=128)
    model_id: str | None = Field(default=None, min_length=1, max_length=256)
    model_options: dict[str, str | int | float | bool] | None = None
    catalog_revision: str | None = Field(default=None, min_length=1, max_length=128)


class MessageCreate(ClosedModel):
    text: str = Field(min_length=1, max_length=100000)
    idempotency_key: str = Field(min_length=1, max_length=256)
    document_ids: list[str] = Field(default_factory=list, max_length=20)

    @field_validator('document_ids')
    @classmethod
    def distinct_documents(cls, value):
        if len(set(value)) != len(value) or any(not item or len(item) > 128 for item in value):
            raise ValueError('Choose distinct document identifiers')
        return value


class DecisionCreate(ClosedModel):
    decision: Literal['accept', 'decline', 'cancel']
    fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')


class SessionRevision(ClosedModel):
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    connection_id: str | None = Field(default=None, min_length=1, max_length=128)
    policy_version: str | None = Field(default=None, min_length=1, max_length=128)
    provider_instance_id: str | None = Field(default=None, min_length=1, max_length=128)
    model_id: str | None = Field(default=None, min_length=1, max_length=256)
    model_options: dict[str, str | int | float | bool] | None = None
    catalog_revision: str | None = Field(default=None, min_length=1, max_length=128)


class ConversationRename(ClosedModel):
    title: str = Field(min_length=1, max_length=256)
    expected_revision: int = Field(ge=0, strict=True)
    idempotency_key: str = Field(min_length=1, max_length=256)


class RevokeUser(ClosedModel):
    user_id: str = Field(min_length=1, max_length=256)


class RuntimeToolCall(ClosedModel):
    """Internal host transport. This endpoint is never part of the model catalog."""
    name: str = Field(min_length=1, max_length=128)
    arguments: dict = Field(default_factory=dict)
    run_id: str | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=256)

    @field_validator('name')
    @classmethod
    def bounded_name(cls, value):
        if not all(c.isalnum() or c in '._' for c in value):
            raise ValueError('Invalid capability name')
        return value
