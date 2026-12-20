"""External provider integration ORM model scoped to an Organization."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.organization import Organization
    from app.models.repository import Repository


class IntegrationProvider(StrEnum):
    """Supported external provider adapters."""

    GITHUB = "github"


class IntegrationStatus(StrEnum):
    """Lifecycle states for an organization's external integration."""

    ACTIVE = "active"
    SUSPENDED = "suspended"
    REVOKED = "revoked"
    ERROR = "error"


class Integration(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Stores organization-owned GitHub App installation metadata (zero stored tokens)."""

    __tablename__ = "integrations"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "provider",
            "installation_id",
            name="uq_integrations_org_provider_installation",
        ),
        # Enables composite FK (organization_id, integration_id) ->
        # integrations(organization_id, id)
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_integrations_organization_id_id",
        ),
        CheckConstraint(
            "provider IN ('github')",
            name="valid_provider",
        ),
        CheckConstraint(
            "external_account_type IN ('User', 'Organization')",
            name="valid_account_type",
        ),
        CheckConstraint(
            "repository_selection IN ('all', 'selected')",
            name="valid_repository_selection",
        ),
        CheckConstraint(
            "status IN ('active', 'suspended', 'revoked', 'error')",
            name="valid_status",
        ),
        Index("ix_integrations_organization_id_status", "organization_id", "status"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=IntegrationProvider.GITHUB.value,
        server_default=text("'github'"),
    )
    installation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    external_account_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    external_account_login: Mapped[str] = mapped_column(String(255), nullable=False)
    external_account_type: Mapped[str] = mapped_column(String(32), nullable=False)
    repository_selection: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="selected",
        server_default=text("'selected'"),
    )
    permissions_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=IntegrationStatus.ACTIVE.value,
        server_default=text("'active'"),
    )
    connected_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_validated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    organization: Mapped["Organization"] = relationship(back_populates="integrations")
    repositories: Mapped[list["Repository"]] = relationship(
        back_populates="integration",
        passive_deletes=True,
        overlaps="organization,project,repositories",
    )

    def __repr__(self) -> str:
        return (
            f"Integration(id={self.id!r}, organization_id={self.organization_id!r}, "
            f"provider={self.provider!r}, installation_id={self.installation_id!r}, "
            f"status={self.status!r})"
        )
