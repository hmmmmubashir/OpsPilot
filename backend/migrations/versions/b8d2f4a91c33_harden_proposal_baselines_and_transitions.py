"""harden_proposal_baselines_and_transitions

Revision ID: b8d2f4a91c33
Revises: a7c4e9b12d08
Create Date: 2026-12-25 00:35:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b8d2f4a91c33"
down_revision: str | Sequence[str] | None = "a7c4e9b12d08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Enforce submitted snapshot baselines, DB state transitions, reviewer metadata, and audit triggers."""
    op.drop_constraint(
        "fk_action_proposals_org_proj_repo_snapshot",
        "action_proposals",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_action_proposals_org_proj_repo_snapshot",
        "action_proposals",
        "repository_snapshots",
        ["organization_id", "project_id", "repository_id", "source_snapshot_id"],
        ["organization_id", "project_id", "repository_id", "id"],
        ondelete="CASCADE",
    )

    op.create_check_constraint(
        op.f("ck_action_proposals_submitted_requires_snapshot"),
        "action_proposals",
        "(status = 'DRAFT') OR (source_snapshot_id IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_action_proposals_reviewed_requires_timestamp"),
        "action_proposals",
        "(status NOT IN ('APPROVED', 'REJECTED')) OR (reviewed_at IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_action_proposals_approved_hash_only_when_approved_or_stale"),
        "action_proposals",
        "(status IN ('APPROVED', 'STALE')) OR (approved_payload_sha256 IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_action_proposals_cancelled_requires_timestamp"),
        "action_proposals",
        "(status != 'CANCELLED') OR (cancelled_at IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_action_proposals_stale_requires_timestamp"),
        "action_proposals",
        "(status != 'STALE') OR (stale_at IS NOT NULL)",
    )

    op.execute(
        "DROP TRIGGER IF EXISTS trg_enforce_action_proposal_immutability ON action_proposals;"
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_action_proposal_immutability()
        RETURNS TRIGGER AS $$
        DECLARE
            transition_allowed BOOLEAN := FALSE;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.status <> 'DRAFT' THEN
                    RAISE EXCEPTION 'action_proposals must be inserted in DRAFT state (got %)', NEW.status;
                END IF;
                IF NEW.approved_payload_sha256 IS NOT NULL
                   OR NEW.reviewed_by_user_id IS NOT NULL
                   OR NEW.reviewed_at IS NOT NULL
                   OR NEW.canonical_payload_snapshot IS NOT NULL THEN
                    RAISE EXCEPTION 'New DRAFT action_proposals cannot pre-populate submission or review metadata';
                END IF;
                RETURN NEW;
            END IF;

            IF TG_OP = 'DELETE' THEN
                IF EXISTS (SELECT 1 FROM organizations WHERE id = OLD.organization_id)
                   AND EXISTS (SELECT 1 FROM projects WHERE id = OLD.project_id)
                   AND EXISTS (SELECT 1 FROM repositories WHERE id = OLD.repository_id)
                   AND (
                       OLD.source_snapshot_id IS NULL
                       OR EXISTS (
                           SELECT 1 FROM repository_snapshots WHERE id = OLD.source_snapshot_id
                       )
                   ) THEN
                    RAISE EXCEPTION 'action_proposals cannot be deleted directly while parent records exist';
                END IF;
                RETURN OLD;
            END IF;

            -- UPDATE checks: enforce strict state-machine DAG
            IF NEW.status IS DISTINCT FROM OLD.status THEN
                transition_allowed := (
                    (OLD.status = 'DRAFT' AND NEW.status IN ('PENDING_APPROVAL', 'CANCELLED'))
                    OR (
                        OLD.status = 'PENDING_APPROVAL'
                        AND NEW.status IN ('APPROVED', 'REJECTED', 'EXPIRED', 'CANCELLED', 'STALE')
                    )
                    OR (OLD.status = 'APPROVED' AND NEW.status = 'STALE')
                );
                IF NOT transition_allowed THEN
                    RAISE EXCEPTION 'Invalid action_proposals status transition from % to %', OLD.status, NEW.status;
                END IF;

                IF NEW.status IN ('APPROVED', 'REJECTED') THEN
                    IF NEW.reviewed_by_user_id IS NULL OR NEW.reviewed_at IS NULL THEN
                        RAISE EXCEPTION 'Transition to % requires reviewed_by_user_id and reviewed_at metadata', NEW.status;
                    END IF;
                END IF;

                IF NEW.status = 'APPROVED' THEN
                    IF NEW.approved_payload_sha256 IS NULL OR NEW.approved_payload_sha256 <> NEW.payload_sha256 THEN
                        RAISE EXCEPTION 'APPROVED proposals require approved_payload_sha256 equal to payload_sha256';
                    END IF;
                    IF NEW.requested_by_user_id IS NULL OR NEW.reviewed_by_user_id = NEW.requested_by_user_id THEN
                        RAISE EXCEPTION 'Self-approval or missing requester is prohibited at database level';
                    END IF;
                END IF;
            END IF;

            IF NEW.requested_by_user_id IS DISTINCT FROM OLD.requested_by_user_id THEN
                IF NEW.requested_by_user_id IS NOT NULL OR EXISTS (
                    SELECT 1 FROM memberships m
                    WHERE m.organization_id = OLD.organization_id
                      AND m.user_id = OLD.requested_by_user_id
                ) THEN
                    RAISE EXCEPTION 'requested_by_user_id is immutable after creation outside membership deletion';
                END IF;
            END IF;

            IF OLD.status <> 'DRAFT' THEN
                IF OLD.status IN ('APPROVED', 'REJECTED') THEN
                    IF NEW.reviewed_at IS DISTINCT FROM OLD.reviewed_at
                       OR NEW.approved_payload_sha256 IS DISTINCT FROM OLD.approved_payload_sha256
                       OR NEW.decision_comment IS DISTINCT FROM OLD.decision_comment
                       OR (
                           NEW.reviewed_by_user_id IS DISTINCT FROM OLD.reviewed_by_user_id
                           AND (
                               NEW.reviewed_by_user_id IS NOT NULL
                               OR EXISTS (SELECT 1 FROM users u WHERE u.id = OLD.reviewed_by_user_id)
                           )
                       ) THEN
                        RAISE EXCEPTION 'Decision reviewer metadata is immutable once decided';
                    END IF;
                END IF;

                IF NEW.organization_id IS DISTINCT FROM OLD.organization_id
                   OR NEW.project_id IS DISTINCT FROM OLD.project_id
                   OR NEW.repository_id IS DISTINCT FROM OLD.repository_id
                   OR NEW.source_investigation_id IS DISTINCT FROM OLD.source_investigation_id
                   OR (
                       NEW.source_snapshot_id IS DISTINCT FROM OLD.source_snapshot_id
                       AND (
                           NEW.source_snapshot_id IS NOT NULL
                           OR EXISTS (SELECT 1 FROM repository_snapshots s WHERE s.id = OLD.source_snapshot_id)
                       )
                   )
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
        BEFORE INSERT OR UPDATE OR DELETE ON action_proposals
        FOR EACH ROW
        EXECUTE FUNCTION enforce_action_proposal_immutability();
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION verify_proposal_audit_event_on_commit()
        RETURNS TRIGGER AS $$
        DECLARE
            expected_event TEXT;
        BEGIN
            -- If the proposal row was deleted before commit (e.g. parent cascade), nothing to check.
            IF NOT EXISTS (SELECT 1 FROM action_proposals WHERE id = NEW.id) THEN
                RETURN NULL;
            END IF;

            IF TG_OP = 'INSERT' THEN
                IF NOT EXISTS (
                    SELECT 1
                    FROM proposal_audit_events e
                    WHERE e.proposal_id = NEW.id
                      AND e.organization_id = NEW.organization_id
                      AND e.project_id = NEW.project_id
                      AND e.event_type = 'CREATED'
                      AND e.previous_status IS NULL
                      AND e.new_status = 'DRAFT'
                ) THEN
                    RAISE EXCEPTION 'Transaction aborted: missing CREATED audit event for action_proposal %', NEW.id;
                END IF;
                RETURN NULL;
            END IF;

            IF TG_OP = 'UPDATE' AND NEW.status IS DISTINCT FROM OLD.status THEN
                expected_event := CASE NEW.status
                    WHEN 'PENDING_APPROVAL' THEN 'SUBMITTED'
                    WHEN 'APPROVED' THEN 'APPROVED'
                    WHEN 'REJECTED' THEN 'REJECTED'
                    WHEN 'CANCELLED' THEN 'CANCELLED'
                    WHEN 'EXPIRED' THEN 'EXPIRED'
                    WHEN 'STALE' THEN 'MARKED_STALE'
                    ELSE NULL
                END;

                IF expected_event IS NULL OR NOT EXISTS (
                    SELECT 1
                    FROM proposal_audit_events e
                    WHERE e.proposal_id = NEW.id
                      AND e.organization_id = NEW.organization_id
                      AND e.project_id = NEW.project_id
                      AND e.event_type = expected_event
                      AND e.previous_status = OLD.status
                      AND e.new_status = NEW.status
                      AND e.payload_sha256 = NEW.payload_sha256
                      AND (
                          NEW.status NOT IN ('APPROVED', 'REJECTED')
                          OR e.actor_user_id IS NOT DISTINCT FROM NEW.reviewed_by_user_id
                      )
                ) THEN
                    RAISE EXCEPTION 'Transaction aborted: transition % -> % on action_proposal % lacks matching % audit event',
                        OLD.status, NEW.status, NEW.id, COALESCE(expected_event, 'UNKNOWN');
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_verify_proposal_audit_event_on_commit
        AFTER INSERT OR UPDATE ON action_proposals
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW
        EXECUTE FUNCTION verify_proposal_audit_event_on_commit();
        """
    )


def downgrade() -> None:
    """Revert deferred audit trigger, state transition checks, and snapshot FK change."""
    op.execute(
        "DROP TRIGGER IF EXISTS trg_verify_proposal_audit_event_on_commit ON action_proposals;"
    )
    op.execute("DROP FUNCTION IF EXISTS verify_proposal_audit_event_on_commit();")
    op.execute(
        "DROP TRIGGER IF EXISTS trg_enforce_action_proposal_immutability ON action_proposals;"
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_action_proposal_immutability()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF EXISTS (SELECT 1 FROM organizations WHERE id = OLD.organization_id)
                   AND EXISTS (SELECT 1 FROM projects WHERE id = OLD.project_id)
                   AND EXISTS (SELECT 1 FROM repositories WHERE id = OLD.repository_id)
                   AND (
                       OLD.source_snapshot_id IS NULL
                       OR EXISTS (
                           SELECT 1 FROM repository_snapshots WHERE id = OLD.source_snapshot_id
                       )
                   ) THEN
                    RAISE EXCEPTION 'action_proposals cannot be deleted directly while parent records exist';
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

    op.drop_constraint(
        op.f("ck_action_proposals_stale_requires_timestamp"),
        "action_proposals",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_action_proposals_cancelled_requires_timestamp"),
        "action_proposals",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_action_proposals_approved_hash_only_when_approved_or_stale"),
        "action_proposals",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_action_proposals_reviewed_requires_timestamp"),
        "action_proposals",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_action_proposals_submitted_requires_snapshot"),
        "action_proposals",
        type_="check",
    )
    op.drop_constraint(
        "fk_action_proposals_org_proj_repo_snapshot",
        "action_proposals",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_action_proposals_org_proj_repo_snapshot",
        "action_proposals",
        "repository_snapshots",
        ["organization_id", "project_id", "repository_id", "source_snapshot_id"],
        ["organization_id", "project_id", "repository_id", "id"],
        ondelete="SET NULL (source_snapshot_id)",
    )
