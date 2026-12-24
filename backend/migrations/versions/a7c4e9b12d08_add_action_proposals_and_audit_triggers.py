"""add_action_proposals_and_audit_triggers

Revision ID: a7c4e9b12d08
Revises: 9c8e1d4a7b55
Create Date: 2026-12-24 18:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7c4e9b12d08"
down_revision: str | Sequence[str] | None = "9c8e1d4a7b55"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create action_proposals, proposal_audit_events, idempotency table, and DB triggers."""
    op.create_table(
        "action_proposals",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("source_investigation_id", sa.Uuid(), nullable=True),
        sa.Column("source_snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("action_type", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("target_branch", sa.String(length=255), nullable=False),
        sa.Column("base_commit_sha", sa.String(length=64), nullable=False),
        sa.Column(
            "payload_schema_version",
            sa.String(length=32),
            server_default=sa.text("'1.0'"),
            nullable=False,
        ),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("canonical_payload_snapshot", sa.Text(), nullable=True),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'DRAFT'"),
            nullable=False,
        ),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_comment", sa.Text(), nullable=True),
        sa.Column("approved_payload_sha256", sa.String(length=64), nullable=True),
        sa.Column("cancelled_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancellation_reason", sa.Text(), nullable=True),
        sa.Column("stale_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stale_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action_type IN ('CREATE_FILE', 'MODIFY_FILE', 'DELETE_FILE', 'CREATE_PULL_REQUEST')",
            name=op.f("ck_action_proposals_valid_action_type"),
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED', 'EXPIRED', 'CANCELLED', 'STALE')",
            name=op.f("ck_action_proposals_valid_status"),
        ),
        sa.CheckConstraint(
            "length(payload_sha256) = 64",
            name=op.f("ck_action_proposals_sha256_payload_hash_len"),
        ),
        sa.CheckConstraint(
            "(status != 'APPROVED') OR (approved_payload_sha256 IS NOT NULL AND approved_payload_sha256 = payload_sha256)",
            name=op.f("ck_action_proposals_approved_hash_matches_payload"),
        ),
        sa.CheckConstraint(
            "(status = 'DRAFT') OR (canonical_payload_snapshot IS NOT NULL AND submitted_at IS NOT NULL)",
            name=op.f("ck_action_proposals_submitted_requires_canonical_snapshot"),
        ),
        sa.ForeignKeyConstraint(
            ["cancelled_by_user_id"],
            ["users.id"],
            name=op.f("fk_action_proposals_cancelled_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_action_proposals_organization_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_action_proposals_org_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            ["repositories.organization_id", "repositories.project_id", "repositories.id"],
            name="fk_action_proposals_org_proj_repo",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "requested_by_user_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_action_proposals_org_requester_membership",
            ondelete="SET NULL (requested_by_user_id)",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "source_investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_action_proposals_org_proj_investigation",
            ondelete="SET NULL (source_investigation_id)",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "source_snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.project_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_action_proposals_org_proj_repo_snapshot",
            ondelete="SET NULL (source_snapshot_id)",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"],
            ["users.id"],
            name=op.f("fk_action_proposals_requested_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by_user_id"],
            ["users.id"],
            name=op.f("fk_action_proposals_reviewed_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_action_proposals")),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "id",
            name="uq_action_proposals_org_proj_id",
        ),
    )
    op.create_index(
        op.f("ix_action_proposals_organization_id"),
        "action_proposals",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_action_proposals_org_proj_created",
        "action_proposals",
        ["organization_id", "project_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_action_proposals_org_proj_status_exp",
        "action_proposals",
        ["organization_id", "project_id", "status", "expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_action_proposals_org_repo_status",
        "action_proposals",
        ["organization_id", "repository_id", "status"],
        unique=False,
    )

    op.create_table(
        "proposal_audit_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("previous_status", sa.String(length=32), nullable=True),
        sa.Column("new_status", sa.String(length=32), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "decision_metadata_json",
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
            name=op.f("ck_proposal_audit_events_positive_sequence_no"),
        ),
        sa.CheckConstraint(
            "event_type IN ('CREATED', 'SUBMITTED', 'APPROVED', 'REJECTED', 'CANCELLED', 'EXPIRED', 'MARKED_STALE')",
            name=op.f("ck_proposal_audit_events_valid_event_type"),
        ),
        sa.CheckConstraint(
            "previous_status IS NULL OR previous_status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED', 'EXPIRED', 'CANCELLED', 'STALE')",
            name=op.f("ck_proposal_audit_events_valid_previous_status"),
        ),
        sa.CheckConstraint(
            "new_status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED', 'EXPIRED', 'CANCELLED', 'STALE')",
            name=op.f("ck_proposal_audit_events_valid_new_status"),
        ),
        sa.CheckConstraint(
            "length(payload_sha256) = 64",
            name=op.f("ck_proposal_audit_events_sha256_event_hash_len"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_proposal_audit_events_actor_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_proposal_audit_org_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "proposal_id"],
            [
                "action_proposals.organization_id",
                "action_proposals.project_id",
                "action_proposals.id",
            ],
            name="fk_proposal_audit_org_proj_proposal",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_proposal_audit_events")),
        sa.UniqueConstraint(
            "proposal_id",
            "sequence_no",
            name="uq_proposal_audit_proposal_sequence",
        ),
    )
    op.create_index(
        "ix_proposal_audit_proposal_seq",
        "proposal_audit_events",
        ["organization_id", "project_id", "proposal_id", "sequence_no"],
        unique=False,
    )

    op.create_table(
        "proposal_idempotency_records",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("recorded_status", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_proposal_idempotency_records_actor_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "proposal_id"],
            [
                "action_proposals.organization_id",
                "action_proposals.project_id",
                "action_proposals.id",
            ],
            name="fk_proposal_idem_org_proj_proposal",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_proposal_idempotency_records")),
        sa.UniqueConstraint(
            "proposal_id",
            "actor_user_id",
            "operation",
            "idempotency_key",
            name="uq_proposal_idem_actor_op_key",
        ),
    )

    # Append-only database trigger protecting proposal_audit_events from UPDATE and direct DELETE.
    # Legitimate parent organization/project/repository deletion cascades remain allowed when parent row is already gone.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_proposal_audit_event_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                RAISE EXCEPTION 'proposal_audit_events is append-only: UPDATE operations are prohibited';
            END IF;
            IF TG_OP = 'DELETE' THEN
                IF EXISTS (SELECT 1 FROM organizations WHERE id = OLD.organization_id)
                   AND EXISTS (SELECT 1 FROM projects WHERE id = OLD.project_id)
                   AND EXISTS (SELECT 1 FROM action_proposals WHERE id = OLD.proposal_id) THEN
                    RAISE EXCEPTION 'proposal_audit_events is append-only: DELETE operations are prohibited';
                END IF;
                RETURN OLD;
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_prevent_proposal_audit_event_mutation
        BEFORE UPDATE OR DELETE ON proposal_audit_events
        FOR EACH ROW
        EXECUTE FUNCTION prevent_proposal_audit_event_mutation();
        """
    )

    # Trigger preventing direct deletion of action_proposals while parent repo/project/org exist,
    # and freezing payload/execution columns once a proposal leaves DRAFT.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_action_proposal_immutability()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF EXISTS (SELECT 1 FROM organizations WHERE id = OLD.organization_id)
                   AND EXISTS (SELECT 1 FROM projects WHERE id = OLD.project_id)
                   AND EXISTS (SELECT 1 FROM repositories WHERE id = OLD.repository_id) THEN
                    RAISE EXCEPTION 'action_proposals cannot be deleted directly while parent repository exists';
                END IF;
                RETURN OLD;
            END IF;

            IF TG_OP = 'UPDATE' AND OLD.status <> 'DRAFT' THEN
                IF NEW.organization_id IS DISTINCT FROM OLD.organization_id
                   OR NEW.project_id IS DISTINCT FROM OLD.project_id
                   OR NEW.repository_id IS DISTINCT FROM OLD.repository_id
                   OR NEW.source_investigation_id IS DISTINCT FROM OLD.source_investigation_id
                   OR NEW.source_snapshot_id IS DISTINCT FROM OLD.source_snapshot_id
                   OR NEW.action_type IS DISTINCT FROM OLD.action_type
                   OR NEW.title IS DISTINCT FROM OLD.title
                   OR NEW.description IS DISTINCT FROM OLD.description
                   OR NEW.target_branch IS DISTINCT FROM OLD.target_branch
                   OR NEW.base_commit_sha IS DISTINCT FROM OLD.base_commit_sha
                   OR NEW.payload_schema_version IS DISTINCT FROM OLD.payload_schema_version
                   OR NEW.payload_json IS DISTINCT FROM OLD.payload_json
                   OR NEW.canonical_payload_snapshot IS DISTINCT FROM OLD.canonical_payload_snapshot
                   OR NEW.payload_sha256 IS DISTINCT FROM OLD.payload_sha256
                   OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at THEN
                    RAISE EXCEPTION 'Submitted action_proposals payload and execution scope are immutable';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_enforce_action_proposal_immutability
        BEFORE UPDATE OR DELETE ON action_proposals
        FOR EACH ROW
        EXECUTE FUNCTION enforce_action_proposal_immutability();
        """
    )


def downgrade() -> None:
    """Drop action proposal triggers, functions, and governance tables."""
    op.execute(
        "DROP TRIGGER IF EXISTS trg_enforce_action_proposal_immutability ON action_proposals;"
    )
    op.execute("DROP FUNCTION IF EXISTS enforce_action_proposal_immutability();")
    op.execute(
        "DROP TRIGGER IF EXISTS trg_prevent_proposal_audit_event_mutation ON proposal_audit_events;"
    )
    op.execute("DROP FUNCTION IF EXISTS prevent_proposal_audit_event_mutation();")

    op.drop_table("proposal_idempotency_records")
    op.drop_index("ix_proposal_audit_proposal_seq", table_name="proposal_audit_events")
    op.drop_table("proposal_audit_events")
    op.drop_index("ix_action_proposals_org_repo_status", table_name="action_proposals")
    op.drop_index("ix_action_proposals_org_proj_status_exp", table_name="action_proposals")
    op.drop_index("ix_action_proposals_org_proj_created", table_name="action_proposals")
    op.drop_index(op.f("ix_action_proposals_organization_id"), table_name="action_proposals")
    op.drop_table("action_proposals")
