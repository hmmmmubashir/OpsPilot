"""Pydantic v2 request and response DTOs for OSKE snapshots, entities, and relationships."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.models.oske import (
    CodeAnalysisStatus,
    CodeEntityType,
    CodeRelationshipType,
    RelationshipProvenance,
    RelationshipResolutionStatus,
    RepositorySnapshotStatus,
)
from app.schemas.ingestion import IngestionJobResponse


class CodeAnalysisTriggerRequest(BaseModel):
    """Payload to trigger Tree-sitter OSKE analysis on a synchronized snapshot."""

    snapshot_id: uuid.UUID | None = None
    force: bool = False


class RepositorySnapshotResponse(BaseModel):
    """Sanitized immutable repository commit snapshot metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    branch_name: str | None = None
    commit_sha: str
    tree_sha: str
    status: RepositorySnapshotStatus
    file_count: int
    expected_file_count: int
    created_at: datetime


class RepositorySnapshotListResponse(BaseModel):
    """Paginated immutable repository snapshot listing."""

    items: list[RepositorySnapshotResponse]
    total: int
    limit: int
    offset: int


class CodeAnalysisRunResponse(BaseModel):
    """Versioned Tree-sitter AST analysis generation metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    snapshot_id: uuid.UUID
    parser_version: str
    grammar_fingerprint: str
    status: CodeAnalysisStatus
    files_total: int
    files_parsed: int
    files_failed: int
    entities_count: int
    relationships_count: int
    error_code: str | None
    error_message: str | None
    diagnostics_json: list[dict[str, Any]]
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CodeAnalysisRunListResponse(BaseModel):
    """Paginated code analysis generation listing."""

    items: list[CodeAnalysisRunResponse]
    total: int
    limit: int
    offset: int


class CodeStructureStatusResponse(BaseModel):
    """Repository OSKE readiness, parser fingerprint, snapshot, and job state."""

    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    parser_version: str
    grammar_fingerprint: str
    supported_languages: list[str]
    latest_snapshot: RepositorySnapshotResponse | None = None
    latest_complete_snapshot: RepositorySnapshotResponse | None = None
    latest_completed_run: CodeAnalysisRunResponse | None = None
    active_job: IngestionJobResponse | None = None
    recent_jobs: list[IngestionJobResponse]


class CodeStructureSummaryResponse(BaseModel):
    """Aggregated structural graph metrics for a completed analysis run."""

    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    snapshot_id: uuid.UUID
    analysis_run_id: uuid.UUID
    parser_version: str
    grammar_fingerprint: str
    files_total: int
    files_parsed: int
    files_failed: int
    entities_count: int
    relationships_count: int
    entity_counts_by_type: dict[str, int]
    entity_counts_by_language: dict[str, int]
    relationship_counts_by_type: dict[str, int]
    relationship_counts_by_status: dict[str, int]
    relationship_counts_by_provenance: dict[str, int]


class CodeEntitySummaryResponse(BaseModel):
    """Compact OSKE node summary used for lineage, children, and edge endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    entity_type: CodeEntityType
    name: str
    qualified_name: str
    path: str
    language: str | None
    start_line: int | None
    end_line: int | None
    signature: str | None


class CodeEntityResponse(BaseModel):
    """Normalized structural code entity persisted by OSKE."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    snapshot_id: uuid.UUID
    analysis_run_id: uuid.UUID
    parent_entity_id: uuid.UUID | None
    source_document_version_id: uuid.UUID | None
    entity_type: CodeEntityType
    name: str
    qualified_name: str
    path: str
    language: str | None
    start_line: int | None
    end_line: int | None
    start_byte: int | None
    end_byte: int | None
    signature: str | None
    docstring: str | None
    content_hash: str | None
    metadata_json: dict[str, Any]
    created_at: datetime


class CodeEntityDetailResponse(CodeEntityResponse):
    """Entity detail response enriched with root-to-parent ancestors and direct children."""

    ancestors: list[CodeEntitySummaryResponse]
    children: list[CodeEntitySummaryResponse]


class CodeEntityListResponse(BaseModel):
    """Paginated structural code entities scoped to one analysis run."""

    analysis_run_id: uuid.UUID
    snapshot_id: uuid.UUID
    items: list[CodeEntityResponse]
    total: int
    limit: int
    offset: int


class CodeRelationshipResponse(BaseModel):
    """Directed structural relationship edge with resolution provenance."""

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    snapshot_id: uuid.UUID
    analysis_run_id: uuid.UUID
    relationship_type: CodeRelationshipType
    source_entity_id: uuid.UUID
    target_entity_id: uuid.UUID | None
    target_name: str
    source_path: str
    start_line: int | None
    end_line: int | None
    start_byte: int | None
    end_byte: int | None
    resolution_status: RelationshipResolutionStatus
    resolution_provenance: RelationshipProvenance
    metadata_json: dict[str, Any]
    source_entity: CodeEntitySummaryResponse
    target_entity: CodeEntitySummaryResponse | None = None
    created_at: datetime


class CodeRelationshipListResponse(BaseModel):
    """Paginated relationships anchored to a single OSKE entity."""

    entity_id: uuid.UUID
    analysis_run_id: uuid.UUID
    direction: Literal["outgoing", "incoming", "both"]
    items: list[CodeRelationshipResponse]
    total: int
    limit: int
    offset: int
