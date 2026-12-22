"""Typed Pydantic v2 contracts for multi-agent investigation inputs, outputs, and citations."""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.ai.retrieval.models import SourceScope


class SupportClassification(StrEnum):
    """Canonical verification verdicts distinguishing verified proof from speculation."""

    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"


class InvestigationScope(BaseModel):
    """Immutable tenant, project, repository, and snapshot boundary enforced across all nodes."""

    model_config = {"frozen": True}

    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID | None = None
    snapshot_id: uuid.UUID | None = None
    source_scope: SourceScope = "all"


class InvestigationBounds(BaseModel):
    """Resource and execution limits bounding LangGraph agents, context, and retrieval."""

    max_duration_seconds: float = Field(default=180.0, ge=5.0, le=600.0)
    max_research_iterations: int = Field(default=2, ge=1, le=5)
    max_retrieval_calls: int = Field(default=8, ge=1, le=20)
    max_planner_queries: int = Field(default=4, ge=1, le=10)
    max_evidence_items: int = Field(default=16, ge=1, le=40)
    max_context_chars: int = Field(default=12_000, ge=512, le=48_000)
    max_agent_retries: int = Field(default=1, ge=0, le=3)


class EvidenceCitationRef(BaseModel):
    """Reference emitted by an LLM node pointing to a catalog evidence_ref (never raw proof)."""

    evidence_ref: str = Field(min_length=2, max_length=32)
    claimed_file_path: str | None = Field(default=None, max_length=1024)
    claimed_start_line: int | None = Field(default=None, ge=1)
    claimed_end_line: int | None = Field(default=None, ge=1)
    relevance_note: str = Field(default="", max_length=500)


class EvidenceCatalogItem(BaseModel):
    """Server-authoritative retrieved evidence item assigned a stable ref (E1, E2, ...)."""

    evidence_ref: str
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
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    excerpt: str
    rrf_score: float = 0.0
    retrieval_lanes: list[str] = Field(default_factory=list)
    matched_entity_ids: list[uuid.UUID] = Field(default_factory=list)
    matched_relationship_ids: list[uuid.UUID] = Field(default_factory=list)


class ValidatedCitation(BaseModel):
    """Deterministically validated citation resolved strictly from the run's EvidenceCatalog."""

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
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    commit_sha: str | None = None
    git_blob_sha: str | None = None
    relevance_note: str = ""


class PlannedSearchQuery(BaseModel):
    """Bounded investigation sub-query produced by Planner or Verifier."""

    query: str = Field(min_length=2, max_length=500)
    rationale: str = Field(default="", max_length=500)
    source_scope: SourceScope = "all"
    language: str | None = Field(default=None, max_length=64)
    path_prefix: str | None = Field(default=None, max_length=256)


class PlannerOutput(BaseModel):
    """Structured output contract for the Investigation Planner agent."""

    problem_summary: str = Field(min_length=1, max_length=1500)
    search_queries: list[PlannedSearchQuery] = Field(min_length=1, max_length=10)
    target_symbols: list[str] = Field(default_factory=list, max_length=20)
    doc_topics: list[str] = Field(default_factory=list, max_length=20)
    reasoning_summary: str = Field(default="", max_length=1000)


class CandidateHypothesis(BaseModel):
    """Candidate root cause or flow explanation distinguishing facts from inference."""

    hypothesis_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=255)
    explanation: str = Field(min_length=1, max_length=2000)
    observed_facts: list[str] = Field(default_factory=list, max_length=20)
    inferred_explanations: list[str] = Field(default_factory=list, max_length=20)
    cited_evidence: list[EvidenceCitationRef] = Field(default_factory=list)
    dependencies_identified: list[str] = Field(default_factory=list, max_length=20)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class AnalystOutput(BaseModel):
    """Structured output contract for the Hypothesis Analyst agent."""

    hypotheses: list[CandidateHypothesis] = Field(default_factory=list, max_length=10)
    identified_gaps: list[str] = Field(default_factory=list, max_length=15)
    reasoning_summary: str = Field(default="", max_length=1000)


class VerifiedHypothesisReview(BaseModel):
    """Evidence Verifier assessment of one candidate hypothesis."""

    hypothesis_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=255)
    support_status: SupportClassification
    critique: str = Field(default="", max_length=1500)
    cited_evidence: list[EvidenceCitationRef] = Field(default_factory=list)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class VerifierOutput(BaseModel):
    """Structured output contract for the Evidence Verifier agent."""

    reviews: list[VerifiedHypothesisReview] = Field(default_factory=list, max_length=12)
    needs_additional_research: bool = False
    follow_up_queries: list[PlannedSearchQuery] = Field(default_factory=list, max_length=5)
    contradictions_detected: list[str] = Field(default_factory=list, max_length=10)
    reasoning_summary: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def normalize_follow_up_flag(self) -> VerifierOutput:
        if not self.follow_up_queries:
            self.needs_additional_research = False
        return self


class ReportFindingDraft(BaseModel):
    """Structured finding draft emitted by the Report Composer before citation gating."""

    title: str = Field(min_length=1, max_length=255)
    finding_type: Literal["verified_finding", "hypothesis", "inference"]
    support_status: SupportClassification
    severity: Literal["critical", "high", "medium", "low", "info"] = "medium"
    confidence_score: float = Field(default=0.5, ge=0.0, le=1.0)
    statement: str = Field(min_length=1, max_length=2500)
    observed_facts: list[str] = Field(default_factory=list, max_length=20)
    inferred_explanations: list[str] = Field(default_factory=list, max_length=20)
    verification_notes: str = Field(default="", max_length=1500)
    cited_evidence: list[EvidenceCitationRef] = Field(default_factory=list)


class InvestigationReportDraft(BaseModel):
    """Structured output contract for the Report Composer agent."""

    executive_summary: str = Field(min_length=1, max_length=3000)
    findings: list[ReportFindingDraft] = Field(default_factory=list, max_length=15)
    uncertainties_and_limitations: list[str] = Field(default_factory=list, max_length=15)
    reasoning_summary: str = Field(default="", max_length=1000)


class ValidatedFinding(BaseModel):
    """Post-validation investigation finding with authoritative catalog citations."""

    finding_order: int = Field(ge=0)
    title: str
    finding_type: Literal["verified_finding", "hypothesis", "inference"]
    support_status: SupportClassification
    severity: Literal["critical", "high", "medium", "low", "info"]
    confidence_score: float = Field(ge=0.0, le=1.0)
    statement: str
    observed_facts: list[str] = Field(default_factory=list)
    inferred_explanations: list[str] = Field(default_factory=list)
    verification_notes: str = ""
    validated_citations: list[ValidatedCitation] = Field(default_factory=list)


class AgentStepRecord(BaseModel):
    """Bounded operational trace for one LangGraph node execution."""

    step_order: int = Field(ge=0)
    agent_name: Literal[
        "request_validator",
        "planner",
        "researcher",
        "hypothesis_analyst",
        "evidence_verifier",
        "report_composer",
    ]
    iteration_number: int = Field(default=0, ge=0)
    status: Literal["completed", "partial", "failed", "skipped"]
    summary: str
    tool_calls_count: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    warnings: list[str] = Field(default_factory=list)


class RetrievalTraceRecord(BaseModel):
    """Bounded trace of one hybrid retrieval execution inside the Researcher node."""

    query: str
    iteration_number: int = Field(ge=1)
    result_count: int = Field(ge=0)
    elapsed_ms: int = Field(ge=0)
    lane_statuses: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class FinalInvestigationOutcome(BaseModel):
    """Complete deterministic output emitted by an OpsPilot LangGraph investigation run."""

    status: Literal["completed", "partial"]
    scope: InvestigationScope
    resolved_snapshot_id: uuid.UUID | None = None
    resolved_commit_sha: str | None = None
    plan: PlannerOutput
    evidence_catalog: list[EvidenceCatalogItem] = Field(default_factory=list)
    findings: list[ValidatedFinding] = Field(default_factory=list)
    executive_summary: str
    uncertainties_and_limitations: list[str] = Field(default_factory=list)
    reasoning_summary: str = ""
    final_report_md: str
    agent_steps: list[AgentStepRecord] = Field(default_factory=list)
    retrieval_traces: list[RetrievalTraceRecord] = Field(default_factory=list)
    execution_metadata: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
