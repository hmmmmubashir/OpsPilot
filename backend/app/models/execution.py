"""Tenant-scoped SQLAlchemy 2 ORM models for controlled GitHub ActionExecution governance."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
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
    from app.models.approval import ActionProposal
    from app.models.ingestion_job import IngestionJob
    from app.models.project import Project
    from app.models.repository import Repository


class ExecutionStatus(StrEnum):
    """Explicit durable lifecycle states for an ActionExecution."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    NEEDS_RECONCILIATION = "NEEDS_RECONCILIATION"
    CANCELLED = "CANCELLED"


class ExecutionStage(StrEnum):
    """Staged execution checkpoints persisted before/after external GitHub operations."""

    QUEUED = "QUEUED"
    PREFLIGHT = "PREFLIGHT"
    BRANCH_OBJECTS_CREATED = "BRANCH_OBJECTS_CREATED"
    BRANCH_CREATED = "BRANCH_CREATED"
    PULL_REQUEST_CREATED = "PULL_REQUEST_CREATED"
    REMOTE_VERIFIED = "REMOTE_VERIFIED"
    COMPLETED = "COMPLETED"


class ExecutionAuditEventType(StrEnum):
    """Append-only audit event types tracking every ActionExecution transition."""

    EXECUTION_REQUESTED = "EXECUTION_REQUESTED"
    EXECUTION_STARTED = "EXECUTION_STARTED"
    STAGE_ADVANCED = "STAGE_ADVANCED"
    EXECUTION_SUCCEEDED = "EXECUTION_SUCCEEDED"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    NEEDS_RECONCILIATION = "NEEDS_RECONCILIATION"
    EXECUTION_RETRY_QUEUED = "EXECUTION_RETRY_QUEUED"
    EXECUTION_CANCELLED = "EXECUTION_CANCELLED"
    EXECUTION_RECONCILED = "EXECUTION_RECONCILED"


TERMINAL_EXECUTION_STATUSES: frozenset[str] = frozenset(
    {
        ExecutionStatus.SUCCEEDED.value,
        ExecutionStatus.CANCELLED.value,
    }
)


class ActionExecution(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Durable single-per-proposal execution record for an APPROVED ActionProposal."""

    __tablename__ = "action_executions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_action_executions_organization_id",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_action_executions_org_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "proposal_id"],
            [
                "action_proposals.organization_id",
                "action_proposals.project_id",
                "action_proposals.id",
            ],
            name="fk_action_executions_org_proj_proposal",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            ["repositories.organization_id", "repositories.project_id", "repositories.id"],
            name="fk_action_executions_org_proj_repo",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "requested_by_user_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_action_executions_org_requester_membership",
            ondelete="SET NULL (requested_by_user_id)",
        ),
        UniqueConstraint(
            "proposal_id",
            name="uq_action_executions_proposal_id",
        ),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_action_executions_org_idempotency_key",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "id",
            name="uq_action_executions_org_proj_id",
        ),
        CheckConstraint(
            "status IN ("
            "'QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'NEEDS_RECONCILIATION', 'CANCELLED')",
            name="valid_status",
        ),
        CheckConstraint(
            "current_stage IN ("
            "'QUEUED', 'PREFLIGHT', 'BRANCH_OBJECTS_CREATED', 'BRANCH_CREATED', "
            "'PULL_REQUEST_CREATED', 'REMOTE_VERIFIED', 'COMPLETED')",
            name="valid_stage",
        ),
        CheckConstraint("length(approved_payload_sha256) = 64", name="sha256_approved_hash_len"),
        CheckConstraint("attempt_count >= 0", name="non_negative_attempt_count"),
        CheckConstraint(
            "(status != 'SUCCEEDED') OR "
            "(current_stage = 'COMPLETED' AND resulting_commit_sha IS NOT NULL "
            "AND created_pull_request_number IS NOT NULL AND pull_request_url IS NOT NULL "
            "AND completed_at IS NOT NULL)",
            name="succeeded_requires_remote_artifacts",
        ),
        CheckConstraint(
            "(status != 'CANCELLED') OR (cancelled_at IS NOT NULL)",
            name="cancelled_requires_timestamp",
        ),
        Index(
            "ix_action_executions_org_proj_status",
            "organization_id",
            "project_id",
            "status",
        ),
        Index(
            "ix_action_executions_org_repo_status",
            "organization_id",
            "repository_id",
            "status",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    proposal_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    approved_payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ExecutionStatus.QUEUED.value,
        server_default=text("'QUEUED'"),
    )
    current_stage: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ExecutionStage.QUEUED.value,
        server_default=text("'QUEUED'"),
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_repository_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    github_branch_name: Mapped[str] = mapped_column(String(255), nullable=False)
    target_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    base_commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    resulting_tree_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resulting_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_pull_request_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pull_request_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    remote_verification_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    last_reconciled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cancelled_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancellation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    project: Mapped[Project] = relationship(
        foreign_keys=[organization_id, project_id],
        overlaps="proposal,repository,audit_events,ingestion_jobs",
    )
    proposal: Mapped[ActionProposal] = relationship(
        back_populates="execution",
        foreign_keys=[organization_id, project_id, proposal_id],
        overlaps="project,repository,audit_events,ingestion_jobs",
    )
    repository: Mapped[Repository] = relationship(
        foreign_keys=[organization_id, project_id, repository_id],
        overlaps="project,proposal,audit_events,ingestion_jobs",
    )
    audit_events: Mapped[list[ActionExecutionAuditEvent]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ActionExecutionAuditEvent.sequence_no",
        overlaps="project,proposal,repository",
    )
    ingestion_jobs: Mapped[list[IngestionJob]] = relationship(
        back_populates="action_execution",
        foreign_keys=(
            "[IngestionJob.organization_id, IngestionJob.project_id, "
            "IngestionJob.action_execution_id]"
        ),
        overlaps="project,proposal,repository,audit_events",
    )


class ActionExecutionAuditEvent(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Append-only PostgreSQL trigger-protected audit trail for ActionExecution lifecycle."""

    __tablename__ = "action_execution_audit_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_action_exec_audit_org_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "execution_id"],
            [
                "action_executions.organization_id",
                "action_executions.project_id",
                "action_executions.id",
            ],
            name="fk_action_exec_audit_org_proj_exec",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "proposal_id"],
            [
                "action_proposals.organization_id",
                "action_proposals.project_id",
                "action_proposals.id",
            ],
            name="fk_action_exec_audit_org_proj_proposal",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "execution_id",
            "sequence_no",
            name="uq_action_exec_audit_exec_seq",
        ),
        CheckConstraint("sequence_no >= 1", name="positive_sequence_no"),
        CheckConstraint(
            "event_type IN ("
            "'EXECUTION_REQUESTED', 'EXECUTION_STARTED', 'STAGE_ADVANCED', "
            "'EXECUTION_SUCCEEDED', 'EXECUTION_FAILED', 'NEEDS_RECONCILIATION', "
            "'EXECUTION_RETRY_QUEUED', 'EXECUTION_CANCELLED', 'EXECUTION_RECONCILED')",
            name="valid_event_type",
        ),
        CheckConstraint(
            "previous_status IS NULL OR previous_status IN "
            "('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'NEEDS_RECONCILIATION', 'CANCELLED')",
            name="valid_previous_status",
        ),
        CheckConstraint(
            "new_status IN "
            "('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'NEEDS_RECONCILIATION', 'CANCELLED')",
            name="valid_new_status",
        ),
        CheckConstraint(
            "new_stage IN ("
            "'QUEUED', 'PREFLIGHT', 'BRANCH_OBJECTS_CREATED', 'BRANCH_CREATED', "
            "'PULL_REQUEST_CREATED', 'REMOTE_VERIFIED', 'COMPLETED')",
            name="valid_new_stage",
        ),
        CheckConstraint("length(approved_payload_sha256) = 64", name="sha256_approved_hash_len"),
        Index(
            "ix_action_exec_audit_exec_seq",
            "organization_id",
            "project_id",
            "execution_id",
            "sequence_no",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    execution_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    proposal_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    previous_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_status: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_stage: Mapped[str] = mapped_column(String(32), nullable=False)
    approved_payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    execution: Mapped[ActionExecution] = relationship(
        back_populates="audit_events",
        foreign_keys=[organization_id, project_id, execution_id],
        overlaps="project,proposal,repository,ingestion_jobs",
    )
