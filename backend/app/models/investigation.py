"""Tenant-scoped SQLAlchemy 2 ORM models for multi-agent OpsPilot investigations."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAtMixin, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.ingestion_job import IngestionJob
    from app.models.project import Project
    from app.models.repository import Repository


class InvestigationStatus(StrEnum):
    """Authoritative PostgreSQL lifecycle states for AI investigations."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class InvestigationEventType(StrEnum):
    """Allowlisted durable lifecycle progress events emitted for SSE replay and live tracking."""

    INVESTIGATION_QUEUED = "investigation.queued"
    INVESTIGATION_STARTED = "investigation.started"
    AGENT_STARTED = "agent.started"
    AGENT_COMPLETED = "agent.completed"
    AGENT_FAILED = "agent.failed"
    INVESTIGATION_COMPLETED = "investigation.completed"
    INVESTIGATION_PARTIAL = "investigation.partial"
    INVESTIGATION_FAILED = "investigation.failed"


class Investigation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persistent root record for an asynchronous multi-agent repository investigation."""

    __tablename__ = "investigations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_investigations_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_investigations_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            ["repositories.organization_id", "repositories.project_id", "repositories.id"],
            name="fk_investigations_org_proj_repo_repositories",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.project_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_investigations_org_proj_repo_snapshot",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "resolved_snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.project_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_investigations_org_proj_repo_resolved_snapshot",
            ondelete="SET NULL (resolved_snapshot_id)",
        ),
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_investigations_organization_id_id",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "id",
            name="uq_investigations_org_project_id",
        ),
        CheckConstraint(
            "source_scope IN ('all', 'code', 'docs')",
            name="valid_source_scope",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'partial', 'failed', 'cancelled')",
            name="valid_status",
        ),
        CheckConstraint(
            "snapshot_id IS NULL OR repository_id IS NOT NULL",
            name="snapshot_requires_repository",
        ),
        Index(
            "ix_investigations_org_project_created",
            "organization_id",
            "project_id",
            "created_at",
        ),
        Index(
            "ix_investigations_org_project_status",
            "organization_id",
            "project_id",
            "status",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    resolved_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    resolved_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    source_scope: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="all",
        server_default=text("'all'"),
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=InvestigationStatus.QUEUED.value,
        server_default=text("'queued'"),
    )
    plan_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    report_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    final_report_md: Mapped[str | None] = mapped_column(Text, nullable=True)
    uncertainties_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    execution_metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    warnings_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    project: Mapped[Project] = relationship(
        foreign_keys=[organization_id, project_id],
        overlaps="repository,evidence_items,findings,agent_steps,ingestion_jobs",
    )
    repository: Mapped[Repository | None] = relationship(
        foreign_keys=[organization_id, project_id, repository_id],
        overlaps="project,evidence_items,findings,agent_steps,ingestion_jobs",
    )
    evidence_items: Mapped[list[InvestigationEvidence]] = relationship(
        back_populates="investigation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="InvestigationEvidence.evidence_ref",
        overlaps="project,repository",
    )
    findings: Mapped[list[InvestigationFinding]] = relationship(
        back_populates="investigation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="InvestigationFinding.finding_order",
        overlaps="project,repository",
    )
    agent_steps: Mapped[list[InvestigationAgentStep]] = relationship(
        back_populates="investigation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="InvestigationAgentStep.step_order",
        overlaps="project,repository",
    )
    events: Mapped[list[InvestigationEvent]] = relationship(
        back_populates="investigation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="InvestigationEvent.sequence_no",
        overlaps="project,repository",
    )
    ingestion_jobs: Mapped[list[IngestionJob]] = relationship(
        back_populates="investigation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="project,repository,document,ingestion_jobs",
    )


class InvestigationEvidence(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Run-scoped immutable evidence catalogue entry with exact file/version provenance."""

    __tablename__ = "investigation_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id", "investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_inv_evidence_org_proj_investigation",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "document_id"],
            ["documents.organization_id", "documents.id"],
            name="fk_inv_evidence_org_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "document_id", "document_version_id"],
            [
                "document_versions.organization_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_inv_evidence_org_doc_version",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "repository_id", "repository_snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_inv_evidence_org_repo_snapshot",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "investigation_id",
            "evidence_ref",
            name="uq_inv_evidence_investigation_ref",
        ),
        CheckConstraint("start_line >= 1", name="positive_start_line"),
        CheckConstraint("end_line >= start_line", name="valid_line_range"),
        Index("ix_inv_evidence_investigation", "investigation_id", "evidence_ref"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    investigation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(16), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_chunk_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_chunks.id", ondelete="SET NULL"),
        nullable=True,
    )
    repository_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    repository_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    git_blob_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    excerpt: Mapped[str] = mapped_column(Text, nullable=False)
    rrf_score: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0.0,
        server_default=text("0.0"),
    )
    retrieval_lanes_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    matched_entity_ids_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    matched_relationship_ids_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )

    investigation: Mapped[Investigation] = relationship(
        back_populates="evidence_items",
        foreign_keys=[organization_id, project_id, investigation_id],
        overlaps="findings,agent_steps,ingestion_jobs",
    )


class InvestigationFinding(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Structured validated finding, hypothesis, or inference attached to an investigation."""

    __tablename__ = "investigation_findings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id", "investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_inv_findings_org_proj_investigation",
            ondelete="CASCADE",
        ),
        CheckConstraint("finding_order >= 0", name="non_negative_finding_order"),
        CheckConstraint(
            "finding_type IN ('verified_finding', 'hypothesis', 'inference')",
            name="valid_finding_type",
        ),
        CheckConstraint(
            "support_status IN ('supported', 'partially_supported', 'unsupported', 'contradicted')",
            name="valid_support_status",
        ),
        CheckConstraint(
            "severity IN ('critical', 'high', 'medium', 'low', 'info')",
            name="valid_severity",
        ),
        CheckConstraint(
            "confidence_score >= 0.0 AND confidence_score <= 1.0",
            name="valid_confidence_score",
        ),
        Index("ix_inv_findings_investigation_order", "investigation_id", "finding_order"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    investigation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    finding_order: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    finding_type: Mapped[str] = mapped_column(String(32), nullable=False)
    support_status: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence_score: Mapped[float] = mapped_column(Float, nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    observed_facts_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    inferred_explanations_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    verification_notes: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default=text("''"),
    )
    citations_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )

    investigation: Mapped[Investigation] = relationship(
        back_populates="findings",
        foreign_keys=[organization_id, project_id, investigation_id],
        overlaps="evidence_items,agent_steps,ingestion_jobs",
    )


class InvestigationAgentStep(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Bounded operational trace of each LangGraph agent step inside an investigation."""

    __tablename__ = "investigation_agent_steps"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id", "investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_inv_steps_org_proj_investigation",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "investigation_id",
            "step_order",
            name="uq_inv_steps_investigation_order",
        ),
        CheckConstraint("step_order >= 0", name="non_negative_step_order"),
        CheckConstraint("iteration_number >= 0", name="non_negative_iteration_number"),
        CheckConstraint(
            "status IN ('completed', 'partial', 'failed', 'skipped')",
            name="valid_step_status",
        ),
        CheckConstraint("tool_calls_count >= 0", name="non_negative_tool_calls"),
        CheckConstraint("prompt_tokens >= 0", name="non_negative_prompt_tokens"),
        CheckConstraint("completion_tokens >= 0", name="non_negative_completion_tokens"),
        CheckConstraint("duration_ms >= 0", name="non_negative_duration_ms"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    investigation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    agent_name: Mapped[str] = mapped_column(String(64), nullable=False)
    iteration_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    tool_calls_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    prompt_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    completion_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    duration_ms: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    warnings_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )

    investigation: Mapped[Investigation] = relationship(
        back_populates="agent_steps",
        foreign_keys=[organization_id, project_id, investigation_id],
        overlaps="evidence_items,findings,events,ingestion_jobs",
    )


class InvestigationEvent(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Durable replayable progress event emitted during investigation queuing and execution."""

    __tablename__ = "investigation_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id", "investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_inv_events_org_proj_investigation",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "investigation_id",
            "sequence_no",
            name="uq_inv_events_investigation_seq",
        ),
        CheckConstraint("sequence_no >= 1", name="positive_sequence_no"),
        CheckConstraint("iteration_number >= 0", name="non_negative_iteration_number"),
        CheckConstraint(
            "event_type IN ("
            "'investigation.queued', 'investigation.started', "
            "'agent.started', 'agent.completed', 'agent.failed', "
            "'investigation.completed', 'investigation.partial', 'investigation.failed')",
            name="valid_event_type",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'partial', 'failed', 'skipped')",
            name="valid_event_status",
        ),
        Index("ix_inv_events_investigation_seq", "investigation_id", "sequence_no"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    investigation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    iteration_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    investigation: Mapped[Investigation] = relationship(
        back_populates="events",
        foreign_keys=[organization_id, project_id, investigation_id],
        overlaps="evidence_items,findings,agent_steps,ingestion_jobs",
    )
