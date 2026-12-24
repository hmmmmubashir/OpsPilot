"""Project-scoped personal read-only MCP access token ORM model."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.organization import Organization
    from app.models.project import Project
    from app.models.user import User

ALLOWED_MCP_READ_SCOPES: tuple[str, ...] = (
    "knowledge:read",
    "oske:read",
    "investigations:read",
)


class MCPToken(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Stores SHA-256 digests of project-scoped personal read-only MCP tokens."""

    __tablename__ = "mcp_tokens"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_mcp_tokens_org_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_mcp_tokens_org_membership",
            ondelete="CASCADE",
        ),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint("length(token_prefix) >= 8", name="min_token_prefix_len"),
        CheckConstraint("length(token_hash) = 64", name="sha256_token_hash_len"),
        Index(
            "ix_mcp_tokens_user_org_project",
            "user_id",
            "organization_id",
            "project_id",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    token_hash: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )
    scopes_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: list(ALLOWED_MCP_READ_SCOPES),
        server_default=text('\'["knowledge:read", "oske:read", "investigations:read"]\'::jsonb'),
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped["User"] = relationship(back_populates="mcp_tokens")
    organization: Mapped["Organization"] = relationship()
    project: Mapped["Project"] = relationship(overlaps="organization")

    def __repr__(self) -> str:
        return (
            f"MCPToken(id={self.id!r}, user_id={self.user_id!r}, "
            f"project_id={self.project_id!r}, prefix={self.token_prefix!r}, "
            f"revoked={self.revoked_at is not None!r})"
        )
