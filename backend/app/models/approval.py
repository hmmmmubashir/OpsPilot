"""Tenant-scoped SQLAlchemy 2 ORM models for human-in-the-loop action governance."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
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
    from app.models.execution import ActionExecution
    from app.models.investigation import Investigation
    from app.models.oske import RepositorySnapshot
    from app.models.project import Project
    from app.models.repository import Repository


class ProposalActionType(StrEnum):
    """Supported proposed repository modification action types (proposal-only in Milestone 1)."""

    CREATE_FILE = "CREATE_FILE"
    MODIFY_FILE = "MODIFY_FILE"
    DELETE_FILE = "DELETE_FILE"
    CREATE_PULL_REQUEST = "CREATE_PULL_REQUEST"


class ProposalStatus(StrEnum):
    """Explicit lifecycle states for ActionProposal records."""

    DRAFT = "DRAFT"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    STALE = "STALE"


class ProposalAuditEventType(StrEnum):
    """Append-only audit event types recorded on proposal state transitions."""

    CREATED = "CREATED"
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    MARKED_STALE = "MARKED_STALE"


TERMINAL_PROPOSAL_STATUSES: frozenset[str] = frozenset(
    {
        ProposalStatus.REJECTED.value,
        ProposalStatus.EXPIRED.value,
        ProposalStatus.CANCELLED.value,
        ProposalStatus.STALE.value,
    }
)


class ActionProposal(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Tenant-scoped, cryptographically bound code modification / PR proposal."""

    __tablename__ = "action_proposals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_action_proposals_organization_id",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_action_proposals_org_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            ["repositories.organization_id", "repositories.project_id", "repositories.id"],
            name="fk_action_proposals_org_proj_repo",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "requested_by_user_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_action_proposals_org_requester_membership",
            ondelete="SET NULL (requested_by_user_id)",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "source_investigation_id"],
            [
                "investigations.organization_id",
                "investigations.project_id",
                "investigations.id",
            ],
            name="fk_action_proposals_org_proj_investigation",
            ondelete="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "source_snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.project_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_action_proposals_org_proj_repo_snapshot",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "id",
            name="uq_action_proposals_org_proj_id",
        ),
        CheckConstraint(
            "action_type IN ('CREATE_FILE', 'MODIFY_FILE', 'DELETE_FILE', 'CREATE_PULL_REQUEST')",
            name="valid_action_type",
        ),
        CheckConstraint(
            "status IN ("
            "'DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED', "
            "'EXPIRED', 'CANCELLED', 'STALE')",
            name="valid_status",
        ),
        CheckConstraint("length(payload_sha256) = 64", name="sha256_payload_hash_len"),
        CheckConstraint(
            "(status != 'APPROVED') OR "
            "(approved_payload_sha256 IS NOT NULL AND approved_payload_sha256 = payload_sha256)",
            name="approved_hash_matches_payload",
        ),
        CheckConstraint(
            "(status = 'DRAFT') OR "
            "(canonical_payload_snapshot IS NOT NULL AND submitted_at IS NOT NULL)",
            name="submitted_requires_canonical_snapshot",
        ),
        CheckConstraint(
            "(status = 'DRAFT') OR (source_snapshot_id IS NOT NULL)",
            name="submitted_requires_snapshot",
        ),
        CheckConstraint(
            "(status NOT IN ('APPROVED', 'REJECTED')) OR (reviewed_at IS NOT NULL)",
            name="reviewed_requires_timestamp",
        ),
        CheckConstraint(
            "(status IN ('APPROVED', 'STALE')) OR (approved_payload_sha256 IS NULL)",
            name="approved_hash_only_when_approved_or_stale",
        ),
        CheckConstraint(
            "(status != 'CANCELLED') OR (cancelled_at IS NOT NULL)",
            name="cancelled_requires_timestamp",
        ),
        CheckConstraint(
            "(status != 'STALE') OR (stale_at IS NOT NULL)",
            name="stale_requires_timestamp",
        ),
        Index(
            "ix_action_proposals_org_proj_created",
            "organization_id",
            "project_id",
            "created_at",
        ),
        Index(
            "ix_action_proposals_org_proj_status_exp",
            "organization_id",
            "project_id",
            "status",
            "expires_at",
        ),
        Index(
            "ix_action_proposals_org_repo_status",
            "organization_id",
            "repository_id",
            "status",
        ),
        Index(
            "ix_action_proposals_org_proj_inv",
            "organization_id",
            "project_id",
            "source_investigation_id",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_investigation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    source_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    action_type: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    target_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    base_commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_schema_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="1.0",
        server_default=text("'1.0'"),
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    canonical_payload_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ProposalStatus.DRAFT.value,
        server_default=text("'DRAFT'"),
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_payload_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cancelled_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancellation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    stale_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stale_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    project: Mapped[Project] = relationship(
        foreign_keys=[organization_id, project_id],
        overlaps="repository,source_investigation,source_snapshot,audit_events,idempotency_records",
    )
    repository: Mapped[Repository] = relationship(
        foreign_keys=[organization_id, project_id, repository_id],
        overlaps="project,source_investigation,source_snapshot,audit_events,idempotency_records",
    )
    source_investigation: Mapped[Investigation | None] = relationship(
        foreign_keys=[organization_id, project_id, source_investigation_id],
        overlaps="project,repository,source_snapshot,audit_events,idempotency_records",
    )
    source_snapshot: Mapped[RepositorySnapshot | None] = relationship(
        foreign_keys=[organization_id, project_id, repository_id, source_snapshot_id],
        overlaps="project,repository,source_investigation,audit_events,idempotency_records",
    )
    audit_events: Mapped[list[ProposalAuditEvent]] = relationship(
        back_populates="proposal",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ProposalAuditEvent.sequence_no",
        overlaps="project,repository,source_investigation,source_snapshot",
    )
    idempotency_records: Mapped[list[ProposalIdempotencyRecord]] = relationship(
        back_populates="proposal",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="project,repository,source_investigation,source_snapshot,audit_events",
    )
    execution: Mapped[ActionExecution | None] = relationship(
        back_populates="proposal",
        uselist=False,
        passive_deletes=True,
        overlaps="project,repository,source_investigation,source_snapshot,audit_events,idempotency_records",
    )


class ProposalAuditEvent(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Append-only PostgreSQL trigger-protected audit trail for proposal lifecycle events."""

    __tablename__ = "proposal_audit_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_proposal_audit_org_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "proposal_id"],
            [
                "action_proposals.organization_id",
                "action_proposals.project_id",
                "action_proposals.id",
            ],
            name="fk_proposal_audit_org_proj_proposal",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "proposal_id",
            "sequence_no",
            name="uq_proposal_audit_proposal_sequence",
        ),
        CheckConstraint("sequence_no >= 1", name="positive_sequence_no"),
        CheckConstraint(
            "event_type IN ("
            "'CREATED', 'SUBMITTED', 'APPROVED', 'REJECTED', "
            "'CANCELLED', 'EXPIRED', 'MARKED_STALE')",
            name="valid_event_type",
        ),
        CheckConstraint(
            "previous_status IS NULL OR previous_status IN "
            "('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED', "
            "'EXPIRED', 'CANCELLED', 'STALE')",
            name="valid_previous_status",
        ),
        CheckConstraint(
            "new_status IN "
            "('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED', "
            "'EXPIRED', 'CANCELLED', 'STALE')",
            name="valid_new_status",
        ),
        CheckConstraint("length(payload_sha256) = 64", name="sha256_event_hash_len"),
        Index(
            "ix_proposal_audit_proposal_seq",
            "organization_id",
            "project_id",
            "proposal_id",
            "sequence_no",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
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
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    decision_metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    proposal: Mapped[ActionProposal] = relationship(
        back_populates="audit_events",
        foreign_keys=[organization_id, project_id, proposal_id],
        overlaps="idempotency_records,project,repository,source_investigation,source_snapshot",
    )


class ProposalIdempotencyRecord(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Per-proposal idempotency keys preventing duplicate or conflicting replay decisions."""

    __tablename__ = "proposal_idempotency_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id", "proposal_id"],
            [
                "action_proposals.organization_id",
                "action_proposals.project_id",
                "action_proposals.id",
            ],
            name="fk_proposal_idem_org_proj_proposal",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "proposal_id",
            "actor_user_id",
            "operation",
            "idempotency_key",
            name="uq_proposal_idem_actor_op_key",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    proposal_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_status: Mapped[str] = mapped_column(String(32), nullable=False)

    proposal: Mapped[ActionProposal] = relationship(
        back_populates="idempotency_records",
        foreign_keys=[organization_id, project_id, proposal_id],
        overlaps="audit_events,project,repository,source_investigation,source_snapshot",
    )
