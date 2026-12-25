"""IngestionJob ORM model tracking durable background sync and document extraction jobs."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.document import Document
    from app.models.execution import ActionExecution
    from app.models.investigation import Investigation
    from app.models.repository import Repository


class IngestionJobType(StrEnum):
    """Supported asynchronous ingestion and execution job types."""

    REPO_SYNC = "repo_sync"
    DOC_EXTRACT = "doc_extract"
    KNOWLEDGE_INDEX = "knowledge_index"
    CODE_ANALYSIS = "code_analysis"
    INVESTIGATION = "investigation"
    ACTION_EXECUTE = "action_execute"


class IngestionJobStatus(StrEnum):
    """Authoritative PostgreSQL lifecycle states for background ingestion jobs."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class IngestionJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Authoritative PostgreSQL record and durable dispatch state for ingestion jobs."""

    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_ingestion_jobs_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_ingestion_jobs_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "repository_id"],
            ["repositories.organization_id", "repositories.id"],
            name="fk_ingestion_jobs_org_repository_repositories",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "document_id"],
            ["documents.organization_id", "documents.id"],
            name="fk_ingestion_jobs_org_document_documents",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "rescan_repository_id"],
            ["repositories.organization_id", "repositories.id"],
            name="fk_ingestion_jobs_org_rescan_repository",
            ondelete="SET NULL (rescan_repository_id)",
        ),
        ForeignKeyConstraint(
            ["organization_id", "repository_id", "snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_ingestion_jobs_org_repo_snapshot",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "snapshot_id", "analysis_run_id"],
            [
                "code_analysis_runs.organization_id",
                "code_analysis_runs.snapshot_id",
                "code_analysis_runs.id",
            ],
            name="fk_ingestion_jobs_org_snapshot_analysis_run",
            ondelete="SET NULL (analysis_run_id)",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_ingestion_jobs_org_proj_investigation",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "action_execution_id"],
            [
                "action_executions.organization_id",
                "action_executions.project_id",
                "action_executions.id",
            ],
            name="fk_ingestion_jobs_org_proj_action_execution",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "rescan_repository_id IS NULL OR job_type = 'knowledge_index'",
            name="rescan_repository_only_for_knowledge_index",
        ),
        CheckConstraint(
            "(snapshot_id IS NULL AND analysis_run_id IS NULL) OR job_type = 'code_analysis'",
            name="analysis_targets_only_for_code_analysis",
        ),
        CheckConstraint(
            "investigation_id IS NULL OR job_type = 'investigation'",
            name="investigation_target_only_for_investigation",
        ),
        CheckConstraint(
            "action_execution_id IS NULL OR job_type = 'action_execute'",
            name="action_execution_target_only_for_action_execute",
        ),
        CheckConstraint(
            "job_type IN ('repo_sync', 'doc_extract', 'knowledge_index', "
            "'code_analysis', 'investigation', 'action_execute')",
            name="valid_job_type",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'partial', 'failed', 'cancelled')",
            name="valid_status",
        ),
        CheckConstraint(
            "(job_type = 'repo_sync' AND repository_id IS NOT NULL AND document_id IS NULL) OR "
            "(job_type = 'doc_extract' AND document_id IS NOT NULL AND repository_id IS NULL) OR "
            "(job_type = 'code_analysis' AND repository_id IS NOT NULL AND document_id IS NULL) OR "
            "(job_type = 'investigation' AND investigation_id IS NOT NULL "
            "AND document_id IS NULL) OR "
            "(job_type = 'action_execute' AND action_execution_id IS NOT NULL "
            "AND repository_id IS NOT NULL AND document_id IS NULL) OR "
            "(job_type = 'knowledge_index' AND "
            "NOT (repository_id IS NOT NULL AND document_id IS NOT NULL))",
            name="valid_job_target",
        ),
        CheckConstraint("total_items >= 0", name="non_negative_total_items"),
        CheckConstraint("processed_items >= 0", name="non_negative_processed_items"),
        CheckConstraint("skipped_items >= 0", name="non_negative_skipped_items"),
        CheckConstraint("failed_items >= 0", name="non_negative_failed_items"),
        CheckConstraint("attempt_count >= 0", name="non_negative_attempt_count"),
        CheckConstraint("max_attempts >= 1", name="positive_max_attempts"),
        Index(
            "uq_ingestion_jobs_active_repo_sync",
            "repository_id",
            unique=True,
            postgresql_where=text("job_type = 'repo_sync' AND status IN ('queued', 'running')"),
        ),
        Index(
            "uq_ingestion_jobs_active_doc_extract",
            "document_id",
            unique=True,
            postgresql_where=text("job_type = 'doc_extract' AND status IN ('queued', 'running')"),
        ),
        Index(
            "uq_ingestion_jobs_active_code_analysis",
            "repository_id",
            "snapshot_id",
            unique=True,
            postgresql_where=text("job_type = 'code_analysis' AND status IN ('queued', 'running')"),
        ),
        Index(
            "uq_ingestion_jobs_active_investigation",
            "investigation_id",
            unique=True,
            postgresql_where=text("job_type = 'investigation' AND status IN ('queued', 'running')"),
        ),
        Index(
            "uq_ingestion_jobs_active_action_execute",
            "action_execution_id",
            unique=True,
            postgresql_where=text(
                "job_type = 'action_execute' AND status IN ('queued', 'running')"
            ),
        ),
        Index(
            "ix_ingestion_jobs_org_project_created",
            "organization_id",
            "project_id",
            "created_at",
        ),
        Index(
            "ix_ingestion_jobs_durable_queue",
            "status",
            "dispatched_at",
            "created_at",
        ),
        Index(
            "ix_ingestion_jobs_dispatch_claim",
            "status",
            "dispatch_claim_expires_at",
            "dispatched_at",
            "created_at",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    triggered_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=IngestionJobStatus.QUEUED.value,
        server_default=text("'queued'"),
    )
    target_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    force_sync: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    rescan_requested: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    rescan_repository_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    analysis_run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    investigation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    action_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    total_items: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    processed_items: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    skipped_items: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    failed_items: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=3,
        server_default=text("3"),
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    dispatch_claimed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    dispatch_claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    celery_task_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    repository: Mapped["Repository | None"] = relationship(
        back_populates="ingestion_jobs",
        foreign_keys=[organization_id, repository_id],
        overlaps="document,ingestion_jobs",
    )
    document: Mapped["Document | None"] = relationship(
        back_populates="ingestion_jobs",
        foreign_keys=[organization_id, document_id],
        overlaps="repository,investigation,ingestion_jobs",
    )
    investigation: Mapped["Investigation | None"] = relationship(
        back_populates="ingestion_jobs",
        foreign_keys=[organization_id, project_id, investigation_id],
        overlaps="repository,document,ingestion_jobs,action_execution",
    )
    action_execution: Mapped["ActionExecution | None"] = relationship(
        back_populates="ingestion_jobs",
        foreign_keys=[organization_id, project_id, action_execution_id],
        overlaps="repository,document,investigation,ingestion_jobs",
    )

    def __repr__(self) -> str:
        return (
            f"IngestionJob(id={self.id!r}, job_type={self.job_type!r}, "
            f"status={self.status!r}, attempts={self.attempt_count!r})"
        )
