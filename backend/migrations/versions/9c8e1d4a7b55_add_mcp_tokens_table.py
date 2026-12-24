"""add_mcp_tokens_table

Revision ID: 9c8e1d4a7b55
Revises: 9b6e4d3a1f22
Create Date: 2026-12-24 17:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "9c8e1d4a7b55"
down_revision: str | Sequence[str] | None = "9b6e4d3a1f22"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create scoped personal read-only mcp_tokens table."""
    op.create_table(
        "mcp_tokens",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_prefix", sa.String(length=24), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "scopes_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text(
                '\'["knowledge:read", "oske:read", "investigations:read"]\'::jsonb'
            ),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name=op.f("ck_mcp_tokens_expires_after_creation"),
        ),
        sa.CheckConstraint(
            "length(token_prefix) >= 8",
            name=op.f("ck_mcp_tokens_min_token_prefix_len"),
        ),
        sa.CheckConstraint(
            "length(token_hash) = 64",
            name=op.f("ck_mcp_tokens_sha256_token_hash_len"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_mcp_tokens_org_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_mcp_tokens_org_membership",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_mcp_tokens_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_mcp_tokens_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mcp_tokens")),
    )
    op.create_index(
        op.f("ix_mcp_tokens_organization_id"),
        "mcp_tokens",
        ["organization_id"],
        unique=False,
    )
    op.create_index(op.f("ix_mcp_tokens_project_id"), "mcp_tokens", ["project_id"], unique=False)
    op.create_index(op.f("ix_mcp_tokens_token_hash"), "mcp_tokens", ["token_hash"], unique=True)
    op.create_index(op.f("ix_mcp_tokens_user_id"), "mcp_tokens", ["user_id"], unique=False)
    op.create_index(
        "ix_mcp_tokens_user_org_project",
        "mcp_tokens",
        ["user_id", "organization_id", "project_id"],
        unique=False,
    )


def downgrade() -> None:
    """Drop mcp_tokens table."""
    op.drop_index("ix_mcp_tokens_user_org_project", table_name="mcp_tokens")
    op.drop_index(op.f("ix_mcp_tokens_user_id"), table_name="mcp_tokens")
    op.drop_index(op.f("ix_mcp_tokens_token_hash"), table_name="mcp_tokens")
    op.drop_index(op.f("ix_mcp_tokens_project_id"), table_name="mcp_tokens")
    op.drop_index(op.f("ix_mcp_tokens_organization_id"), table_name="mcp_tokens")
    op.drop_table("mcp_tokens")
