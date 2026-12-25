"""add_action_executions_and_audit

Revision ID: d4f8a1e7c210
Revises: c9e3a5b24d44
Create Date: 2026-12-25 19:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4f8a1e7c210"
down_revision: str | Sequence[str] | None = "c9e3a5b24d44"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create action_executions, audit trail, triggers, and ACTION_EXECUTE job tracking."""
    op.create_table(
        "action_executions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("approved_payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'QUEUED'"),
            nullable=False,
        ),
        sa.Column(
            "current_stage",
            sa.String(length=32),
            server_default=sa.text("'QUEUED'"),
            nullable=False,
        ),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_code", sa.String(length=64), nullable=True),
        sa.Column("failure_message", sa.Text(), nullable=True),
        sa.Column("github_repository_id", sa.BigInteger(), nullable=False),
        sa.Column("github_branch_name", sa.String(length=255), nullable=False),
        sa.Column("target_branch", sa.String(length=255), nullable=False),
        sa.Column("base_commit_sha", sa.String(length=64), nullable=False),
        sa.Column("resulting_tree_sha", sa.String(length=64), nullable=True),
        sa.Column("resulting_commit_sha", sa.String(length=64), nullable=True),
        sa.Column("created_pull_request_number", sa.Integer(), nullable=True),
        sa.Column("pull_request_url", sa.Text(), nullable=True),
        sa.Column(
            "remote_verification_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancellation_reason", sa.Text(), nullable=True),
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
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'NEEDS_RECONCILIATION', 'CANCELLED')",
            name=op.f("ck_action_executions_valid_status"),
        ),
        sa.CheckConstraint(
            "current_stage IN ('QUEUED', 'PREFLIGHT', 'BRANCH_OBJECTS_CREATED', "
            "'BRANCH_CREATED', 'PULL_REQUEST_CREATED', 'REMOTE_VERIFIED', 'COMPLETED')",
            name=op.f("ck_action_executions_valid_stage"),
        ),
        sa.CheckConstraint(
            "length(approved_payload_sha256) = 64",
            name=op.f("ck_action_executions_sha256_approved_hash_len"),
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name=op.f("ck_action_executions_non_negative_attempt_count"),
        ),
        sa.CheckConstraint(
            "(status != 'SUCCEEDED') OR "
            "(current_stage = 'COMPLETED' AND resulting_commit_sha IS NOT NULL "
            "AND created_pull_request_number IS NOT NULL AND pull_request_url IS NOT NULL "
            "AND completed_at IS NOT NULL)",
            name=op.f("ck_action_executions_succeeded_requires_remote_artifacts"),
        ),
        sa.CheckConstraint(
            "(status != 'CANCELLED') OR (cancelled_at IS NOT NULL)",
            name=op.f("ck_action_executions_cancelled_requires_timestamp"),
        ),
        sa.ForeignKeyConstraint(
            ["cancelled_by_user_id"],
            ["users.id"],
            name=op.f("fk_action_executions_cancelled_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_action_executions_organization_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_action_executions_org_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "proposal_id"],
            [
                "action_proposals.organization_id",
                "action_proposals.project_id",
                "action_proposals.id",
            ],
            name="fk_action_executions_org_proj_proposal",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            ["repositories.organization_id", "repositories.project_id", "repositories.id"],
            name="fk_action_executions_org_proj_repo",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "requested_by_user_id"],
            ["memberships.organization_id", "memberships.user_id"],
            name="fk_action_executions_org_requester_membership",
            ondelete="SET NULL (requested_by_user_id)",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"],
            ["users.id"],
            name=op.f("fk_action_executions_requested_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_action_executions")),
        sa.UniqueConstraint("proposal_id", name="uq_action_executions_proposal_id"),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_action_executions_org_idempotency_key",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "project_id",
            "id",
            name="uq_action_executions_org_proj_id",
        ),
    )
    op.create_index(
        op.f("ix_action_executions_organization_id"),
        "action_executions",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_action_executions_org_proj_status",
        "action_executions",
        ["organization_id", "project_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_action_executions_org_repo_status",
        "action_executions",
        ["organization_id", "repository_id", "status"],
        unique=False,
    )

    op.create_table(
        "action_execution_audit_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("previous_status", sa.String(length=32), nullable=True),
        sa.Column("new_status", sa.String(length=32), nullable=False),
        sa.Column("previous_stage", sa.String(length=32), nullable=True),
        sa.Column("new_stage", sa.String(length=32), nullable=False),
        sa.Column("approved_payload_sha256", sa.String(length=64), nullable=False),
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
            name=op.f("ck_action_execution_audit_events_positive_sequence_no"),
        ),
        sa.CheckConstraint(
            "event_type IN ('EXECUTION_REQUESTED', 'EXECUTION_STARTED', 'STAGE_ADVANCED', "
            "'EXECUTION_SUCCEEDED', 'EXECUTION_FAILED', 'NEEDS_RECONCILIATION', "
            "'EXECUTION_RETRY_QUEUED', 'EXECUTION_CANCELLED', 'EXECUTION_RECONCILED')",
            name=op.f("ck_action_execution_audit_events_valid_event_type"),
        ),
        sa.CheckConstraint(
            "previous_status IS NULL OR previous_status IN "
            "('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'NEEDS_RECONCILIATION', 'CANCELLED')",
            name=op.f("ck_action_execution_audit_events_valid_previous_status"),
        ),
        sa.CheckConstraint(
            "new_status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'NEEDS_RECONCILIATION', 'CANCELLED')",
            name=op.f("ck_action_execution_audit_events_valid_new_status"),
        ),
        sa.CheckConstraint(
            "new_stage IN ('QUEUED', 'PREFLIGHT', 'BRANCH_OBJECTS_CREATED', "
            "'BRANCH_CREATED', 'PULL_REQUEST_CREATED', 'REMOTE_VERIFIED', 'COMPLETED')",
            name=op.f("ck_action_execution_audit_events_valid_new_stage"),
        ),
        sa.CheckConstraint(
            "length(approved_payload_sha256) = 64",
            name=op.f("ck_action_execution_audit_events_sha256_approved_hash_len"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_action_execution_audit_events_actor_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_action_exec_audit_org_project",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "execution_id"],
            [
                "action_executions.organization_id",
                "action_executions.project_id",
                "action_executions.id",
            ],
            name="fk_action_exec_audit_org_proj_exec",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "proposal_id"],
            [
                "action_proposals.organization_id",
                "action_proposals.project_id",
                "action_proposals.id",
            ],
            name="fk_action_exec_audit_org_proj_proposal",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_action_execution_audit_events")),
        sa.UniqueConstraint("execution_id", "sequence_no", name="uq_action_exec_audit_exec_seq"),
    )
    op.create_index(
        "ix_action_exec_audit_exec_seq",
        "action_execution_audit_events",
        ["organization_id", "project_id", "execution_id", "sequence_no"],
        unique=False,
    )

    op.add_column("ingestion_jobs", sa.Column("action_execution_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_ingestion_jobs_org_proj_action_execution",
        "ingestion_jobs",
        "action_executions",
        ["organization_id", "project_id", "action_execution_id"],
        ["organization_id", "project_id", "id"],
        ondelete="CASCADE",
    )
    op.drop_constraint(op.f("ck_ingestion_jobs_valid_job_type"), "ingestion_jobs", type_="check")
    op.drop_constraint(op.f("ck_ingestion_jobs_valid_job_target"), "ingestion_jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_action_execution_target_only_for_action_execute"),
        "ingestion_jobs",
        "action_execution_id IS NULL OR job_type = 'action_execute'",
    )
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_valid_job_type"),
        "ingestion_jobs",
        "job_type IN ('repo_sync', 'doc_extract', 'knowledge_index', "
        "'code_analysis', 'investigation', 'action_execute')",
    )
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_valid_job_target"),
        "ingestion_jobs",
        "(job_type = 'repo_sync' AND repository_id IS NOT NULL AND document_id IS NULL) OR "
        "(job_type = 'doc_extract' AND document_id IS NOT NULL AND repository_id IS NULL) OR "
        "(job_type = 'code_analysis' AND repository_id IS NOT NULL AND document_id IS NULL) OR "
        "(job_type = 'investigation' AND investigation_id IS NOT NULL AND document_id IS NULL) OR "
        "(job_type = 'action_execute' AND action_execution_id IS NOT NULL "
        "AND repository_id IS NOT NULL AND document_id IS NULL) OR "
        "(job_type = 'knowledge_index' AND NOT (repository_id IS NOT NULL AND document_id IS NOT NULL))",
    )
    op.create_index(
        "uq_ingestion_jobs_active_action_execute",
        "ingestion_jobs",
        ["action_execution_id"],
        unique=True,
        postgresql_where=sa.text("job_type = 'action_execute' AND status IN ('queued', 'running')"),
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_action_execution_audit_event_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                RAISE EXCEPTION 'action_execution_audit_events is append-only: UPDATE operations are prohibited';
            END IF;
            IF TG_OP = 'DELETE' THEN
                IF EXISTS (SELECT 1 FROM organizations WHERE id = OLD.organization_id)
                   AND EXISTS (SELECT 1 FROM projects WHERE id = OLD.project_id)
                   AND EXISTS (SELECT 1 FROM action_proposals WHERE id = OLD.proposal_id)
                   AND EXISTS (SELECT 1 FROM action_executions WHERE id = OLD.execution_id) THEN
                    RAISE EXCEPTION 'action_execution_audit_events is append-only: DELETE operations are prohibited';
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
        CREATE TRIGGER trg_prevent_action_execution_audit_event_mutation
        BEFORE UPDATE OR DELETE ON action_execution_audit_events
        FOR EACH ROW
        EXECUTE FUNCTION prevent_action_execution_audit_event_mutation();
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_action_execution_immutability()
        RETURNS TRIGGER AS $$
        DECLARE
            transition_allowed BOOLEAN := FALSE;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.status <> 'QUEUED' OR NEW.current_stage <> 'QUEUED' THEN
                    RAISE EXCEPTION 'action_executions must start in QUEUED state and QUEUED stage';
                END IF;
                IF NEW.resulting_commit_sha IS NOT NULL
                   OR NEW.created_pull_request_number IS NOT NULL
                   OR NEW.pull_request_url IS NOT NULL
                   OR NEW.cancelled_at IS NOT NULL
                   OR NEW.completed_at IS NOT NULL THEN
                    RAISE EXCEPTION 'New QUEUED action_executions cannot pre-populate completion or cancellation artifacts';
                END IF;
                RETURN NEW;
            END IF;

            IF TG_OP = 'DELETE' THEN
                IF EXISTS (SELECT 1 FROM organizations WHERE id = OLD.organization_id)
                   AND EXISTS (SELECT 1 FROM projects WHERE id = OLD.project_id)
                   AND EXISTS (SELECT 1 FROM repositories WHERE id = OLD.repository_id)
                   AND EXISTS (SELECT 1 FROM action_proposals WHERE id = OLD.proposal_id) THEN
                    RAISE EXCEPTION 'action_executions cannot be deleted directly while parent records exist';
                END IF;
                RETURN OLD;
            END IF;

            -- Immutable scope, approved payload digest, and deterministic branch identity
            IF NEW.organization_id IS DISTINCT FROM OLD.organization_id
               OR NEW.project_id IS DISTINCT FROM OLD.project_id
               OR NEW.proposal_id IS DISTINCT FROM OLD.proposal_id
               OR NEW.repository_id IS DISTINCT FROM OLD.repository_id
               OR NEW.approved_payload_sha256 IS DISTINCT FROM OLD.approved_payload_sha256
               OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
               OR NEW.github_repository_id IS DISTINCT FROM OLD.github_repository_id
               OR NEW.github_branch_name IS DISTINCT FROM OLD.github_branch_name
               OR NEW.target_branch IS DISTINCT FROM OLD.target_branch
               OR NEW.base_commit_sha IS DISTINCT FROM OLD.base_commit_sha THEN
                RAISE EXCEPTION 'action_executions scope, approved hash, and target branch metadata are immutable';
            END IF;

            IF NEW.requested_by_user_id IS DISTINCT FROM OLD.requested_by_user_id THEN
                IF NEW.requested_by_user_id IS NOT NULL OR EXISTS (
                    SELECT 1 FROM memberships m
                    WHERE m.organization_id = OLD.organization_id
                      AND m.user_id = OLD.requested_by_user_id
                ) THEN
                    RAISE EXCEPTION 'requested_by_user_id is immutable outside membership deletion';
                END IF;
            END IF;

            IF OLD.status IN ('SUCCEEDED', 'CANCELLED') THEN
                IF NEW.status IS DISTINCT FROM OLD.status
                   OR NEW.current_stage IS DISTINCT FROM OLD.current_stage
                   OR NEW.resulting_tree_sha IS DISTINCT FROM OLD.resulting_tree_sha
                   OR NEW.resulting_commit_sha IS DISTINCT FROM OLD.resulting_commit_sha
                   OR NEW.created_pull_request_number IS DISTINCT FROM OLD.created_pull_request_number
                   OR NEW.pull_request_url IS DISTINCT FROM OLD.pull_request_url THEN
                    RAISE EXCEPTION 'Terminal action_executions in % state are immutable', OLD.status;
                END IF;
            END IF;

            IF NEW.status IS DISTINCT FROM OLD.status THEN
                transition_allowed := (
                    (OLD.status = 'QUEUED' AND NEW.status IN ('RUNNING', 'FAILED'))
                    OR (OLD.status = 'QUEUED' AND NEW.status = 'CANCELLED' AND OLD.current_stage = 'QUEUED')
                    OR (OLD.status = 'RUNNING' AND NEW.status IN ('SUCCEEDED', 'FAILED', 'NEEDS_RECONCILIATION'))
                    OR (OLD.status = 'FAILED' AND NEW.status IN ('QUEUED', 'NEEDS_RECONCILIATION'))
                    OR (OLD.status = 'NEEDS_RECONCILIATION' AND NEW.status IN ('QUEUED', 'SUCCEEDED', 'FAILED'))
                );
                IF NOT transition_allowed THEN
                    RAISE EXCEPTION 'Invalid action_executions status transition from % to % (stage %)',
                        OLD.status, NEW.status, OLD.current_stage;
                END IF;
            END IF;

            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_enforce_action_execution_immutability
        BEFORE INSERT OR UPDATE OR DELETE ON action_executions
        FOR EACH ROW
        EXECUTE FUNCTION enforce_action_execution_immutability();
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION verify_action_execution_audit_on_commit()
        RETURNS TRIGGER AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM action_executions WHERE id = NEW.id) THEN
                RETURN NULL;
            END IF;

            IF TG_OP = 'INSERT' THEN
                IF NOT EXISTS (
                    SELECT 1
                    FROM action_execution_audit_events e
                    WHERE e.execution_id = NEW.id
                      AND e.organization_id = NEW.organization_id
                      AND e.project_id = NEW.project_id
                      AND e.proposal_id = NEW.proposal_id
                      AND e.event_type = 'EXECUTION_REQUESTED'
                      AND e.previous_status IS NULL
                      AND e.new_status = 'QUEUED'
                      AND e.new_stage = 'QUEUED'
                      AND e.approved_payload_sha256 = NEW.approved_payload_sha256
                ) THEN
                    RAISE EXCEPTION 'Transaction aborted: missing EXECUTION_REQUESTED audit event for action_execution %', NEW.id;
                END IF;
                RETURN NULL;
            END IF;

            IF TG_OP = 'UPDATE' AND (
                NEW.status IS DISTINCT FROM OLD.status
                OR NEW.current_stage IS DISTINCT FROM OLD.current_stage
            ) THEN
                IF NOT EXISTS (
                    SELECT 1
                    FROM action_execution_audit_events e
                    WHERE e.execution_id = NEW.id
                      AND e.organization_id = NEW.organization_id
                      AND e.project_id = NEW.project_id
                      AND e.proposal_id = NEW.proposal_id
                      AND e.new_status = NEW.status
                      AND e.new_stage = NEW.current_stage
                      AND e.approved_payload_sha256 = NEW.approved_payload_sha256
                ) THEN
                    RAISE EXCEPTION 'Transaction aborted: execution transition %/% -> %/% on % lacks matching audit event',
                        OLD.status, OLD.current_stage, NEW.status, NEW.current_stage, NEW.id;
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_verify_action_execution_audit_on_commit
        AFTER INSERT OR UPDATE ON action_executions
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW
        EXECUTE FUNCTION verify_action_execution_audit_on_commit();
        """
    )


def downgrade() -> None:
    """Drop action execution tables, triggers, and ACTION_EXECUTE job constraints."""
    op.execute(
        "DROP TRIGGER IF EXISTS trg_verify_action_execution_audit_on_commit ON action_executions;"
    )
    op.execute("DROP FUNCTION IF EXISTS verify_action_execution_audit_on_commit();")
    op.execute(
        "DROP TRIGGER IF EXISTS trg_enforce_action_execution_immutability ON action_executions;"
    )
    op.execute("DROP FUNCTION IF EXISTS enforce_action_execution_immutability();")
    op.execute(
        "DROP TRIGGER IF EXISTS trg_prevent_action_execution_audit_event_mutation ON action_execution_audit_events;"
    )
    op.execute("DROP FUNCTION IF EXISTS prevent_action_execution_audit_event_mutation();")

    op.drop_index("uq_ingestion_jobs_active_action_execute", table_name="ingestion_jobs")
    op.drop_constraint(op.f("ck_ingestion_jobs_valid_job_target"), "ingestion_jobs", type_="check")
    op.drop_constraint(op.f("ck_ingestion_jobs_valid_job_type"), "ingestion_jobs", type_="check")
    op.drop_constraint(
        op.f("ck_ingestion_jobs_action_execution_target_only_for_action_execute"),
        "ingestion_jobs",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_valid_job_type"),
        "ingestion_jobs",
        "job_type IN ('repo_sync', 'doc_extract', 'knowledge_index', 'code_analysis', 'investigation')",
    )
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_valid_job_target"),
        "ingestion_jobs",
        "(job_type = 'repo_sync' AND repository_id IS NOT NULL AND document_id IS NULL) OR "
        "(job_type = 'doc_extract' AND document_id IS NOT NULL AND repository_id IS NULL) OR "
        "(job_type = 'code_analysis' AND repository_id IS NOT NULL AND document_id IS NULL) OR "
        "(job_type = 'investigation' AND investigation_id IS NOT NULL AND document_id IS NULL) OR "
        "(job_type = 'knowledge_index' AND NOT (repository_id IS NOT NULL AND document_id IS NOT NULL))",
    )
    op.drop_constraint(
        "fk_ingestion_jobs_org_proj_action_execution",
        "ingestion_jobs",
        type_="foreignkey",
    )
    op.drop_column("ingestion_jobs", "action_execution_id")

    op.drop_index("ix_action_exec_audit_exec_seq", table_name="action_execution_audit_events")
    op.drop_table("action_execution_audit_events")
    op.drop_index("ix_action_executions_org_repo_status", table_name="action_executions")
    op.drop_index("ix_action_executions_org_proj_status", table_name="action_executions")
    op.drop_index(op.f("ix_action_executions_organization_id"), table_name="action_executions")
    op.drop_table("action_executions")
