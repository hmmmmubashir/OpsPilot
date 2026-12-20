"""Project ORM model scoped to an Organization."""

import uuid
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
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
    from app.models.organization import Organization
    from app.models.repository import Repository


class ProjectStatus(StrEnum):
    """Allowed lifecycle states for an OpsPilot project."""

    ACTIVE = "active"
    ARCHIVED = "archived"


class Project(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Organization-owned workspace scope for repositories, docs, investigations, and OSKE."""

    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "slug",
            name="uq_projects_organization_id_slug",
        ),
        # Enables composite FKs (organization_id, project_id) -> projects(organization_id, id)
        # on future project-owned resources (repositories, documents, investigations, OSKE).
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_projects_organization_id_id",
        ),
        CheckConstraint(
            "status IN ('active', 'archived')",
            name="valid_status",
        ),
        Index("ix_projects_organization_id_status", "organization_id", "status"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ProjectStatus.ACTIVE.value,
        server_default=text("'active'"),
    )

    organization: Mapped["Organization"] = relationship(back_populates="projects")
    repositories: Mapped[list["Repository"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="organization,repositories",
    )
    documents: Mapped[list["Document"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="organization,documents",
    )

    def __repr__(self) -> str:
        return (
            f"Project(id={self.id!r}, organization_id={self.organization_id!r}, "
            f"slug={self.slug!r}, status={self.status!r})"
        )
