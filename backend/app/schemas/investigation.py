"""Pydantic v2 request and response schemas for OpsPilot multi-agent investigations."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class InvestigationCreateRequest(BaseModel):
    """Payload to initiate an asynchronous evidence-grounded repository investigation."""

    question: str = Field(min_length=3, max_length=2000)
    repository_id: uuid.UUID | None = None
    snapshot_id: uuid.UUID | None = None
    source_scope: Literal["all", "code", "docs"] = "all"

    @model_validator(mode="after")
    def validate_scope(self) -> InvestigationCreateRequest:
        if not self.question.strip():
            raise ValueError("Investigation question must not be blank.")
        if self.snapshot_id is not None and self.repository_id is None:
            raise ValueError("snapshot_id requires repository_id to be specified.")
        return self


class ValidatedCitationResponse(BaseModel):
    """Authoritative resolved citation reference inside a finding."""

    evidence_ref: str
    evidence_item_id: uuid.UUID
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    repository_id: uuid.UUID | None = None
    repository_snapshot_id: uuid.UUID | None = None
    file_path: str
    source_type: str
    language: str | None = None
    start_line: int
    end_line: int
    commit_sha: str | None = None
    git_blob_sha: str | None = None
    relevance_note: str = ""


class InvestigationEvidenceResponse(BaseModel):
    """Catalogued evidence item persisted for a single investigation run."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    evidence_ref: str
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    document_chunk_id: uuid.UUID | None = None
    repository_id: uuid.UUID | None = None
    repository_snapshot_id: uuid.UUID | None = None
    file_path: str
    source_type: str
    language: str | None = None
    start_line: int
    end_line: int
    commit_sha: str | None = None
    git_blob_sha: str | None = None
    excerpt: str
    rrf_score: float
    retrieval_lanes: list[str] = Field(default_factory=list)


class InvestigationFindingResponse(BaseModel):
    """Validated investigation finding or hypothesis paired with authoritative citations."""

    id: uuid.UUID
    finding_order: int
    title: str
    finding_type: str
    support_status: str
    severity: str
    confidence_score: float
    statement: str
    observed_facts: list[str] = Field(default_factory=list)
    inferred_explanations: list[str] = Field(default_factory=list)
    verification_notes: str = ""
    citations: list[ValidatedCitationResponse] = Field(default_factory=list)


class InvestigationAgentStepResponse(BaseModel):
    """Operational telemetry record for one LangGraph node execution."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    step_order: int
    agent_name: str
    iteration_number: int
    status: str
    summary: str
    tool_calls_count: int
    prompt_tokens: int
    completion_tokens: int
    duration_ms: int
    warnings: list[str] = Field(default_factory=list)
    created_at: datetime


class InvestigationProgressEventResponse(BaseModel):
    """Allowlisted replayable progress event emitted during an investigation run."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sequence_no: int
    event_type: str
    agent_name: str | None = None
    iteration_number: int = 0
    status: str
    message: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class InvestigationResponse(BaseModel):
    """Status and summary response for a single investigation."""

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID | None = None
    snapshot_id: uuid.UUID | None = None
    resolved_snapshot_id: uuid.UUID | None = None
    resolved_commit_sha: str | None = None
    created_by_user_id: uuid.UUID | None = None
    question: str
    source_scope: Literal["all", "code", "docs"]
    status: str
    current_stage: str | None = None
    evidence_count: int = 0
    finding_count: int = 0
    supported_finding_count: int = 0
    duration_ms: int | None = None
    retryable: bool = False
    job_id: uuid.UUID | None = None
    job_status: str | None = None
    attempt_count: int = 0
    max_attempts: int = 3
    error_code: str | None = None
    error_message: str | None = None
    execution_metadata: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class InvestigationListResponse(BaseModel):
    """Paginated investigation list response."""

    items: list[InvestigationResponse]
    total: int
    limit: int
    offset: int


class InvestigationStepsResponse(BaseModel):
    """Detailed execution run trace, durable progress events, and LangGraph step breakdown."""

    investigation_id: uuid.UUID
    status: str
    job_id: uuid.UUID | None = None
    job_status: str | None = None
    attempt_count: int = 0
    max_attempts: int = 3
    execution_metadata: dict[str, Any] = Field(default_factory=dict)
    steps: list[InvestigationAgentStepResponse] = Field(default_factory=list)
    events: list[InvestigationProgressEventResponse] = Field(default_factory=list)


class InvestigationReportResponse(BaseModel):
    """Complete completed/partial investigation report with evidence catalogue and citations."""

    investigation: InvestigationResponse
    executive_summary: str
    reasoning_summary: str = ""
    final_report_md: str
    plan: dict[str, Any] | None = None
    findings: list[InvestigationFindingResponse] = Field(default_factory=list)
    evidence: list[InvestigationEvidenceResponse] = Field(default_factory=list)
    agent_steps: list[InvestigationAgentStepResponse] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
