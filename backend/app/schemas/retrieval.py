"""Pydantic v2 request and response schemas for tenant-scoped hybrid retrieval."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class KnowledgeSearchRequest(BaseModel):
    """Request payload for version-pinned hybrid retrieval across project code and docs."""

    query: str = Field(min_length=1, max_length=8000)
    limit: int | None = Field(default=None, ge=1, le=100)
    repository_id: uuid.UUID | None = None
    snapshot_id: uuid.UUID | None = None
    source_scope: Literal["all", "code", "docs"] = "all"
    language: str | None = Field(default=None, max_length=64)
    path_prefix: str | None = Field(default=None, max_length=256)


class RetrievedEvidenceResponse(BaseModel):
    """Canonical version-pinned retrieved evidence item without raw vectors or storage paths."""

    model_config = ConfigDict(from_attributes=True)

    evidence_id: uuid.UUID
    chunk_id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    repository_id: uuid.UUID | None = None
    repository_full_name: str | None = None
    repository_snapshot_id: uuid.UUID | None = None
    commit_sha: str | None = None
    tree_sha: str | None = None
    document_version_commit_sha: str | None = None
    git_blob_sha: str | None = None
    source_type: str
    file_path: str
    language: str | None = None
    chunk_kind: str
    section_path: str | None = None
    start_line: int
    end_line: int
    content: str
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    rrf_score: float
    dense_rank: int | None = None
    dense_distance: float | None = None
    lexical_rank: int | None = None
    lexical_score: float | None = None
    structural_rank: int | None = None
    matched_entity_ids: list[uuid.UUID] = Field(default_factory=list)
    matched_relationship_ids: list[uuid.UUID] = Field(default_factory=list)
    embedding_model: str
    embedding_model_revision: str
    chunker_version: str


class SelectedSnapshotTraceResponse(BaseModel):
    """Repository snapshot and OSKE run trace attached to retrieval responses."""

    repository_id: uuid.UUID
    repository_full_name: str
    snapshot_id: uuid.UUID
    commit_sha: str
    tree_sha: str
    snapshot_status: str
    newer_incomplete_exists: bool
    analysis_run_id: uuid.UUID | None = None
    analysis_run_status: str | None = None
    analysis_diagnostics_count: int = 0


class RetrievalLaneTraceResponse(BaseModel):
    """Diagnostics for an individual retrieval lane (dense, lexical, or structural)."""

    lane: Literal["dense", "lexical", "structural"]
    status: str
    candidate_count: int
    elapsed_ms: int
    warnings: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetrievalScopeTraceResponse(BaseModel):
    """Effective tenant and version scope applied across all retrieval lanes."""

    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID | None = None
    snapshot_id: uuid.UUID | None = None
    source_scope: Literal["all", "code", "docs"]
    language: str | None = None
    path_prefix: str | None = None
    eligible_version_count: int


class ActiveEmbeddingMetadataResponse(BaseModel):
    """Active embedding model/revision and chunker signature used during search."""

    embedding_model: str
    embedding_model_revision: str
    chunker_version: str


class KnowledgeSearchResponse(BaseModel):
    """Complete hybrid retrieval response with ranked evidence and retrieval trace."""

    query: str
    limit: int
    evidence: list[RetrievedEvidenceResponse]
    scope: RetrievalScopeTraceResponse
    selected_snapshots: list[SelectedSnapshotTraceResponse]
    active_embedding: ActiveEmbeddingMetadataResponse
    lane_traces: list[RetrievalLaneTraceResponse]
    rrf_k: int
    warnings: list[str] = Field(default_factory=list)
    elapsed_ms: int
