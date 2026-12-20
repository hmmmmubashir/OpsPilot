"""Pydantic v2 schemas for organization-scoped GitHub App integrations."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class GitHubAuthorizeResponse(BaseModel):
    """Response containing the single-use Stage 1 GitHub App installation URL."""

    authorize_url: str


class IntegrationResponse(BaseModel):
    """Safe serialized metadata for a connected organization GitHub App installation."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    provider: str
    installation_id: int
    external_account_id: int
    external_account_login: str
    external_account_type: str
    repository_selection: str
    permissions: dict[str, str] = Field(default_factory=dict)
    status: str
    last_validated_at: datetime | None
    repository_count: int = 0
    created_at: datetime
    updated_at: datetime
