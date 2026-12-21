"""Repository ORM model strictly scoped to an Organization, Project, and optional Integration."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.document import Document
    from app.models.ingestion_job import IngestionJob
    from app.models.integration import Integration
    from app.models.organization import Organization
    from app.models.project import Project


class RepositoryIndexStatus(StrEnum):
    """Ingestion lifecycle states for a linked GitHub repository."""

    PENDING = "pending"
    INDEXING = "indexing"
    READY = "ready"
    FAILED = "failed"


class Repository(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Links an external GitHub repository to an OpsPilot project with composite tenant FKs."""

    __tablename__ = "repositories"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_repositories_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_repositories_org_project_projects",
            ondelete="CASCADE",
        ),
        # Column-specific PostgreSQL SET NULL (integration_id) keeps organization_id NOT NULL
        # when an org disconnects an integration while preserving linked project repo metadata.
        ForeignKeyConstraint(
            ["organization_id", "integration_id"],
            ["integrations.organization_id", "integrations.id"],
            name="fk_repositories_org_integration_integrations",
            ondelete="SET NULL (integration_id)",
        ),
        UniqueConstraint(
            "project_id",
            "github_repo_id",
            name="uq_repositories_project_github_repo_id",
        ),
        # Enables composite FK (organization_id, repository_id) -> repositories(organization_id, id)
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_repositories_organization_id_id",
        ),
        # Enables composite FK (organization_id, project_id, repository_id) ->
        # repositories(organization_id, project_id, id)
        UniqueConstraint(
            "organization_id",
            "project_id",
            "id",
            name="uq_repositories_org_project_id",
        ),
        CheckConstraint(
            "index_status IN ('pending', 'indexing', 'ready', 'failed')",
            name="valid_index_status",
        ),
        Index("ix_repositories_org_project", "organization_id", "project_id"),
        Index("ix_repositories_org_integration", "organization_id", "integration_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
    )
    integration_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    connected_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    github_repo_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    owner_name: Mapped[str] = mapped_column(String(255), nullable=False)
    repo_name: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(512), nullable=False)
    default_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    is_private: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    html_url: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    index_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RepositoryIndexStatus.PENDING.value,
        server_default=text("'pending'"),
    )
    last_indexed_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    organization: Mapped["Organization"] = relationship(
        back_populates="repositories",
        overlaps="project,repositories,integration",
    )
    project: Mapped["Project"] = relationship(
        back_populates="repositories",
        foreign_keys=[organization_id, project_id],
        overlaps="organization,repositories",
    )
    integration: Mapped["Integration | None"] = relationship(
        back_populates="repositories",
        foreign_keys=[organization_id, integration_id],
        overlaps="organization,project,repositories",
    )
    documents: Mapped[list["Document"]] = relationship(
        back_populates="repository",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="organization,project",
    )
    ingestion_jobs: Mapped[list["IngestionJob"]] = relationship(
        back_populates="repository",
        foreign_keys="[IngestionJob.organization_id, IngestionJob.repository_id]",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="document,ingestion_jobs",
    )

    def __repr__(self) -> str:
        return (
            f"Repository(id={self.id!r}, organization_id={self.organization_id!r}, "
            f"project_id={self.project_id!r}, full_name={self.full_name!r})"
        )
