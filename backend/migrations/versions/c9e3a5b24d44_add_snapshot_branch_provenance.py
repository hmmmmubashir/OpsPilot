"""add_snapshot_branch_provenance

Revision ID: c9e3a5b24d44
Revises: b8d2f4a91c33
Create Date: 2026-12-25 15:25:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9e3a5b24d44"
down_revision: str | Sequence[str] | None = "b8d2f4a91c33"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Persist explicit snapshot branch provenance without inferring legacy rows."""
    op.add_column(
        "repository_snapshots",
        sa.Column("branch_name", sa.String(length=255), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_repository_snapshots_branch_name_non_empty"),
        "repository_snapshots",
        "branch_name IS NULL OR length(btrim(branch_name)) > 0",
    )
    op.drop_constraint(
        "uq_repository_snapshots_repo_commit_tree",
        "repository_snapshots",
        type_="unique",
    )
    op.create_index(
        "uq_repository_snapshots_repo_branch_commit_tree",
        "repository_snapshots",
        ["repository_id", "branch_name", "commit_sha", "tree_sha"],
        unique=True,
        postgresql_where=sa.text("branch_name IS NOT NULL"),
    )
    op.create_index(
        "uq_repository_snapshots_repo_legacy_commit_tree",
        "repository_snapshots",
        ["repository_id", "commit_sha", "tree_sha"],
        unique=True,
        postgresql_where=sa.text("branch_name IS NULL"),
    )
    op.create_index(
        "ix_repo_snapshots_org_proj_repo_branch_status_created",
        "repository_snapshots",
        [
            "organization_id",
            "project_id",
            "repository_id",
            "branch_name",
            "status",
            "created_at",
            "id",
        ],
        unique=False,
    )


def downgrade() -> None:
    """Remove snapshot branch provenance column and branch-scoped indexes."""
    op.drop_index(
        "ix_repo_snapshots_org_proj_repo_branch_status_created",
        table_name="repository_snapshots",
    )
    op.drop_index(
        "uq_repository_snapshots_repo_legacy_commit_tree",
        table_name="repository_snapshots",
    )
    op.drop_index(
        "uq_repository_snapshots_repo_branch_commit_tree",
        table_name="repository_snapshots",
    )
    op.create_unique_constraint(
        "uq_repository_snapshots_repo_commit_tree",
        "repository_snapshots",
        ["repository_id", "commit_sha", "tree_sha"],
    )
    op.drop_constraint(
        op.f("ck_repository_snapshots_branch_name_non_empty"),
        "repository_snapshots",
        type_="check",
    )
    op.drop_column("repository_snapshots", "branch_name")
