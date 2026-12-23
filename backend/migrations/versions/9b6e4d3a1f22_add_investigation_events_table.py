"""add_investigation_events_table

Revision ID: 9b6e4d3a1f22
Revises: 8a4c9f21b3d0
Create Date: 2026-12-23 17:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "9b6e4d3a1f22"
down_revision: str | Sequence[str] | None = "8a4c9f21b3d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create durable investigation_events table for replayable live SSE progress."""
    op.create_table(
        "investigation_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("agent_name", sa.String(length=64), nullable=True),
        sa.Column("iteration_number", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "sequence_no >= 1",
            name=op.f("ck_investigation_events_positive_sequence_no"),
        ),
        sa.CheckConstraint(
            "iteration_number >= 0",
            name=op.f("ck_investigation_events_non_negative_iteration_number"),
        ),
        sa.CheckConstraint(
            "event_type IN ("
            "'investigation.queued', 'investigation.started', "
            "'agent.started', 'agent.completed', 'agent.failed', "
            "'investigation.completed', 'investigation.partial', 'investigation.failed')",
            name=op.f("ck_investigation_events_valid_event_type"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'partial', 'failed', 'skipped')",
            name=op.f("ck_investigation_events_valid_event_status"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_inv_events_org_proj_investigation",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_investigation_events")),
        sa.UniqueConstraint(
            "investigation_id",
            "sequence_no",
            name="uq_inv_events_investigation_seq",
        ),
    )
    op.create_index(
        "ix_inv_events_investigation_seq",
        "investigation_events",
        ["investigation_id", "sequence_no"],
        unique=False,
    )


def downgrade() -> None:
    """Drop durable investigation_events table."""
    op.drop_index("ix_inv_events_investigation_seq", table_name="investigation_events")
    op.drop_table("investigation_events")
