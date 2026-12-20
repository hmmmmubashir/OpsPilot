"""Pydantic v2 schemas for GitHub repository discovery and project repository linking."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.repository import RepositoryIndexStatus


class GitHubDiscoveredRepositoryResponse(BaseModel):
    """Read-only repository metadata discovered from a GitHub App installation."""

    github_repo_id: int
    owner_name: str
    repo_name: str
    full_name: str
    default_branch: str
    is_private: bool
    description: str | None = None
    html_url: str


class GitHubDiscoveredRepositoryListResponse(BaseModel):
    """Paginated response of repositories accessible to an organization integration."""

    integration_id: uuid.UUID
    items: list[GitHubDiscoveredRepositoryResponse]
    total: int
    page: int
    per_page: int


class RepositoryConnectRequest(BaseModel):
    """Minimal authoritative identifier payload for linking a GitHub repository.

    Authoritative owner, name, default branch, visibility, description, and URL
    are always retrieved server-side from GitHub and never accepted from clients.
    """

    integration_id: uuid.UUID
    github_repo_id: int = Field(gt=0)


class RepositoryResponse(BaseModel):
    """Serialized OpsPilot project-linked repository record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    integration_id: uuid.UUID | None
    connected_by_user_id: uuid.UUID | None
    github_repo_id: int
    owner_name: str
    repo_name: str
    full_name: str
    default_branch: str
    is_private: bool
    html_url: str
    description: str | None
    index_status: RepositoryIndexStatus
    last_indexed_commit_sha: str | None = None
    last_error_message: str | None = None
    last_synced_at: datetime | None
    created_at: datetime
    updated_at: datetime


class RepositoryListResponse(BaseModel):
    """Paginated response of tenant-scoped Repository records."""

    items: list[RepositoryResponse]
    total: int
    limit: int
    offset: int
