"""Pydantic v2 schemas for repository synchronization jobs and synced file metadata."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.document import DocumentSourceType, DocumentStatus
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
    document_id: uuid.UUID | None = None
    snapshot_id: uuid.UUID | None = None
    analysis_run_id: uuid.UUID | None = None
    job_type: IngestionJobType
    status: IngestionJobStatus
    target_commit_sha: str | None
    force_sync: bool
    rescan_requested: bool = False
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


class DocumentVersionResponse(BaseModel):
    """Current immutable extracted version metadata for a project document."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version_number: int
    content_hash: str
    git_blob_sha: str | None
    commit_sha: str | None
    last_seen_commit_sha: str | None
    size_bytes: int
    line_count: int | None
    page_count: int | None
    is_pinned: bool
    created_at: datetime


class DocumentResponse(BaseModel):
    """Sanitized document metadata response (never exposes raw_storage_key or paths)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID | None
    source_type: DocumentSourceType
    title: str
    filename: str
    mime_type: str
    language: str | None
    file_size_bytes: int | None
    raw_file_sha256: str | None
    status: DocumentStatus
    last_commit_sha: str | None
    error_code: str | None
    error_message: str | None
    created_by_user_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    current_version: DocumentVersionResponse | None = None


class DocumentDetailResponse(DocumentResponse):
    """Document detail response with opt-in 4,000-char truncated content preview."""

    preview: str | None = None
    preview_truncated: bool = False


class DocumentListResponse(BaseModel):
    """Paginated response of project documents."""

    items: list[DocumentResponse]
    total: int
    limit: int
    offset: int


class DocumentUploadResponse(BaseModel):
    """Accepted response returned immediately after persisting an upload and queueing extraction."""

    document: DocumentResponse
    ingestion_job: IngestionJobResponse


class KnowledgeIndexRequest(BaseModel):
    """Optional request payload to trigger chunking and embedding indexing."""

    force: bool = False


class KnowledgeIndexingStatusResponse(BaseModel):
    """Aggregated tenant-scoped knowledge indexing status without exposing vectors or raw text."""

    model_config = ConfigDict(from_attributes=True)

    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID | None = None
    total_eligible_documents: int
    indexed_documents: int
    unindexed_documents: int
    failed_documents: int
    total_chunks: int
    active_model: str
    active_model_revision: str
    active_chunker_version: str
