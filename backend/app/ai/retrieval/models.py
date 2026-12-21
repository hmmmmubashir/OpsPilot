"""Typed internal contracts and exceptions for the hybrid retrieval engine."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

SourceScope = Literal["all", "code", "docs"]
LaneName = Literal["dense", "lexical", "structural"]


class LaneStatus(StrEnum):
    """Execution status for an individual retrieval lane."""

    AVAILABLE = "available"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"
    SKIPPED = "skipped"


class RetrievalError(Exception):
    """Base error for hybrid retrieval failures."""


class RetrievalValidationError(RetrievalError):
    """Raised when a retrieval request has invalid query or filter parameters."""


class RetrievalProjectNotFoundError(RetrievalError):
    """Raised when project does not exist in authorized organization."""


class RetrievalRepositoryNotFoundError(RetrievalError):
    """Raised when repository does not exist in authorized project."""


class RetrievalSnapshotNotFoundError(RetrievalError):
    """Raised when requested snapshot does not exist in authorized project/repository."""


class RetrievalSnapshotIncompleteError(RetrievalError):
    """Raised when explicit historical retrieval targets an incomplete snapshot."""


class RetrievalAllLanesFailedError(RetrievalError):
    """Raised when every applicable retrieval lane fails during search execution."""


@dataclass(frozen=True, slots=True)
class EligibleVersionContext:
    """Resolved source version metadata pinned to current upload or exact COMPLETE snapshot."""

    organization_id: uuid.UUID
    project_id: uuid.UUID
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    source_type: str
    file_path: str
    title: str
    language: str | None
    repository_id: uuid.UUID | None = None
    repository_full_name: str | None = None
    repository_snapshot_id: uuid.UUID | None = None
    snapshot_commit_sha: str | None = None
    snapshot_tree_sha: str | None = None
    document_version_commit_sha: str | None = None
    git_blob_sha: str | None = None
    page_count: int | None = None
    version_number: int = 1


@dataclass(frozen=True, slots=True)
class SelectedSnapshotInfo:
    """Trace record describing the resolved COMPLETE snapshot & OSKE run for a repository."""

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


@dataclass(frozen=True, slots=True)
class SelectedAnalysisRun:
    """Snapshot-pinned OSKE analysis generation eligible for structural retrieval."""

    repository_id: uuid.UUID
    repository_full_name: str
    snapshot_id: uuid.UUID
    analysis_run_id: uuid.UUID
    status: str
    diagnostics_count: int = 0


@dataclass(frozen=True, slots=True)
class ResolvedRetrievalScope:
    """Canonical version-pinned scope shared across Dense, Lexical, and Structural lanes."""

    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID | None
    snapshot_id: uuid.UUID | None
    source_scope: SourceScope
    language: str | None
    path_prefix: str | None
    eligible_versions: dict[uuid.UUID, EligibleVersionContext]
    eligible_version_ids: tuple[uuid.UUID, ...]
    selected_snapshots: tuple[SelectedSnapshotInfo, ...]
    usable_analysis_runs: tuple[SelectedAnalysisRun, ...]
    structural_unavailable_repos: tuple[str, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ChunkRowSnapshot:
    """Sanitized chunk projection loaded from PostgreSQL (excludes raw vector floats)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    chunk_index: int
    chunk_kind: str
    section_path: str | None
    language: str | None
    start_line: int
    end_line: int
    token_count: int
    content: str
    metadata_json: dict[str, Any]
    embedding_model: str
    embedding_model_revision: str
    chunker_version: str


@dataclass(frozen=True, slots=True)
class LaneCandidate:
    """Single ranked candidate emitted by one retrieval lane."""

    chunk: ChunkRowSnapshot
    rank: int
    score: float
    matched_entity_ids: tuple[uuid.UUID, ...] = ()
    matched_relationship_ids: tuple[uuid.UUID, ...] = ()
    notes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LaneResult:
    """Execution summary and ranked candidates returned by one retrieval lane."""

    lane: LaneName
    status: str
    candidates: list[LaneCandidate] = field(default_factory=list)
    candidate_count: int = 0
    elapsed_ms: int = 0
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class FusedChunkCandidate:
    """Deduplicated chunk combined across contributing retrieval lanes using RRF."""

    chunk: ChunkRowSnapshot
    rrf_score: float
    dense_rank: int | None = None
    dense_distance: float | None = None
    lexical_rank: int | None = None
    lexical_score: float | None = None
    structural_rank: int | None = None
    structural_score: float | None = None
    matched_entity_ids: tuple[uuid.UUID, ...] = ()
    matched_relationship_ids: tuple[uuid.UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class RetrievedEvidence:
    """Canonical version-pinned and citation-ready evidence item returned to callers."""

    evidence_id: uuid.UUID
    chunk_id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    repository_id: uuid.UUID | None
    repository_full_name: str | None
    repository_snapshot_id: uuid.UUID | None
    commit_sha: str | None
    tree_sha: str | None
    document_version_commit_sha: str | None
    git_blob_sha: str | None
    source_type: str
    file_path: str
    language: str | None
    chunk_kind: str
    section_path: str | None
    start_line: int
    end_line: int
    content: str
    metadata_json: dict[str, Any]
    rrf_score: float
    dense_rank: int | None
    dense_distance: float | None
    lexical_rank: int | None
    lexical_score: float | None
    structural_rank: int | None
    matched_entity_ids: tuple[uuid.UUID, ...]
    matched_relationship_ids: tuple[uuid.UUID, ...]
    embedding_model: str
    embedding_model_revision: str
    chunker_version: str


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    """Complete hybrid retrieval response paired with trace and diagnostics metadata."""

    query: str
    limit: int
    evidence: list[RetrievedEvidence]
    scope: ResolvedRetrievalScope
    lane_results: list[LaneResult]
    rrf_k: int
    embedding_model: str
    embedding_model_revision: str
    chunker_version: str
    warnings: list[str]
    elapsed_ms: int
