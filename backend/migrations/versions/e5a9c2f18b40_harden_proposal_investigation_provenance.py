"""harden_proposal_investigation_provenance

Revision ID: e5a9c2f18b40
Revises: d4f8a1e7c210
Create Date: 2026-12-26 23:30:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e5a9c2f18b40"
down_revision: str | Sequence[str] | None = "d4f8a1e7c210"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add investigation-filter index and block investigation deletion when referenced by proposals."""
    op.create_index(
        "ix_action_proposals_org_proj_inv",
        "action_proposals",
        ["organization_id", "project_id", "source_investigation_id"],
        unique=False,
    )

    op.drop_constraint(
        "fk_action_proposals_org_proj_investigation",
        "action_proposals",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_action_proposals_org_proj_investigation",
        "action_proposals",
        "investigations",
        ["organization_id", "project_id", "source_investigation_id"],
        ["organization_id", "project_id", "id"],
        ondelete="NO ACTION",
    )

    # Block direct deletion of investigations referenced by any ActionProposal so
    # source_investigation_id and payload_sha256 provenance remain intact, while allowing
    # legitimate parent organization/project deletion cascades when the parent row is gone.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_investigation_deletion_with_proposals()
        RETURNS TRIGGER AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM organizations WHERE id = OLD.organization_id)
               AND EXISTS (SELECT 1 FROM projects WHERE id = OLD.project_id)
               AND EXISTS (
                   SELECT 1
                   FROM action_proposals
                   WHERE organization_id = OLD.organization_id
                     AND project_id = OLD.project_id
                     AND source_investigation_id = OLD.id
               ) THEN
                RAISE EXCEPTION
                    'investigations cannot be deleted while referenced by action_proposals';
            END IF;
            RETURN OLD;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_prevent_investigation_deletion_with_proposals
        BEFORE DELETE ON investigations
        FOR EACH ROW
        EXECUTE FUNCTION prevent_investigation_deletion_with_proposals();
        """
    )


def downgrade() -> None:
    """Remove investigation deletion protection trigger and index."""
    op.execute(
        "DROP TRIGGER IF EXISTS trg_prevent_investigation_deletion_with_proposals ON investigations;"
    )
    op.execute("DROP FUNCTION IF EXISTS prevent_investigation_deletion_with_proposals();")

    op.drop_constraint(
        "fk_action_proposals_org_proj_investigation",
        "action_proposals",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_action_proposals_org_proj_investigation",
        "action_proposals",
        "investigations",
        ["organization_id", "project_id", "source_investigation_id"],
        ["organization_id", "project_id", "id"],
        ondelete="SET NULL (source_investigation_id)",
    )
    op.drop_index("ix_action_proposals_org_proj_inv", table_name="action_proposals")
