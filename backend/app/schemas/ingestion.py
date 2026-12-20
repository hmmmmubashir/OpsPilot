"""Pydantic v2 schemas for repository synchronization jobs and synced file metadata."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.document import DocumentStatus
from app.models.ingestion_job import IngestionJobStatus, IngestionJobType


class RepositorySyncRequest(BaseModel):
    """Optional request payload to trigger repository synchronization."""

    force: bool = False


class IngestionJobResponse(BaseModel):
    """Sanitized PostgreSQL-backed ingestion job status response."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID | None
    job_type: IngestionJobType
    status: IngestionJobStatus
    target_commit_sha: str | None
    force_sync: bool
    total_items: int
    processed_items: int
    skipped_items: int
    failed_items: int
    attempt_count: int
    max_attempts: int
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    updated_at: datetime


class IngestionJobListResponse(BaseModel):
    """Paginated response of repository synchronization jobs."""

    items: list[IngestionJobResponse]
    total: int
    limit: int
    offset: int


class SyncedFileVersionResponse(BaseModel):
    """Current immutable version metadata for a synced repository source file."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version_number: int
    content_hash: str
    git_blob_sha: str | None
    commit_sha: str | None
    last_seen_commit_sha: str | None
    size_bytes: int
    line_count: int | None
    is_pinned: bool
    created_at: datetime


class SyncedRepositoryFileResponse(BaseModel):
    """Metadata-only summary of a synced repository file (omits full source content)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    file_path: str
    title: str
    mime_type: str
    language: str | None
    status: DocumentStatus
    last_commit_sha: str | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    current_version: SyncedFileVersionResponse | None = None


class SyncedRepositoryFileListResponse(BaseModel):
    """Paginated metadata response of files synced from a GitHub repository."""

    items: list[SyncedRepositoryFileResponse]
    total: int
    limit: int
    offset: int
