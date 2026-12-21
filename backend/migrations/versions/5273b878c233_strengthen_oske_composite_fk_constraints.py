"""strengthen_oske_composite_fk_constraints

Revision ID: 5273b878c233
Revises: 535587972524
Create Date: 2026-12-21 18:45:41.691210
"""

from collections.abc import Sequence

from alembic import op

revision: str = "5273b878c233"
down_revision: str | Sequence[str] | None = "535587972524"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply migration changes."""
    # 1. Parent-side unique constraints must exist before child composite foreign keys.
    op.create_unique_constraint(
        "uq_repositories_org_project_id",
        "repositories",
        ["organization_id", "project_id", "id"],
    )
    op.create_unique_constraint(
        "uq_documents_org_project_repo_id",
        "documents",
        ["organization_id", "project_id", "repository_id", "id"],
    )
    op.create_unique_constraint(
        "uq_document_versions_org_doc_id",
        "document_versions",
        ["organization_id", "document_id", "id"],
    )
    op.create_unique_constraint(
        "uq_repository_snapshots_org_proj_repo_id",
        "repository_snapshots",
        ["organization_id", "project_id", "repository_id", "id"],
    )
    op.create_unique_constraint(
        "uq_code_analysis_runs_org_proj_repo_snapshot_id",
        "code_analysis_runs",
        ["organization_id", "project_id", "repository_id", "snapshot_id", "id"],
    )

    # 2. Replace partial tenant FKs with full org/project/repo/snapshot/document composite FKs.
    op.drop_constraint(
        op.f("fk_repo_snapshots_org_repository_repositories"),
        "repository_snapshots",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_repo_snapshots_org_proj_repo_repositories",
        "repository_snapshots",
        "repositories",
        ["organization_id", "project_id", "repository_id"],
        ["organization_id", "project_id", "id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        op.f("fk_snapshot_files_org_repo_snapshot"),
        "repository_snapshot_files",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_snapshot_files_org_document"),
        "repository_snapshot_files",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_snapshot_files_org_document_version"),
        "repository_snapshot_files",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_snapshot_files_org_proj_repo_snapshot",
        "repository_snapshot_files",
        "repository_snapshots",
        ["organization_id", "project_id", "repository_id", "snapshot_id"],
        ["organization_id", "project_id", "repository_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_snapshot_files_org_proj_repo_document",
        "repository_snapshot_files",
        "documents",
        ["organization_id", "project_id", "repository_id", "document_id"],
        ["organization_id", "project_id", "repository_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_snapshot_files_org_doc_version",
        "repository_snapshot_files",
        "document_versions",
        ["organization_id", "document_id", "document_version_id"],
        ["organization_id", "document_id", "id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        op.f("fk_code_analysis_runs_org_repo_snapshot"),
        "code_analysis_runs",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_code_analysis_runs_org_proj_repo_snapshot",
        "code_analysis_runs",
        "repository_snapshots",
        ["organization_id", "project_id", "repository_id", "snapshot_id"],
        ["organization_id", "project_id", "repository_id", "id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        op.f("fk_code_entities_org_repository_repositories"),
        "code_entities",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_code_entities_org_snapshot_analysis_run"),
        "code_entities",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_code_entities_org_proj_repo_repositories",
        "code_entities",
        "repositories",
        ["organization_id", "project_id", "repository_id"],
        ["organization_id", "project_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_code_entities_org_proj_repo_snapshot_run",
        "code_entities",
        "code_analysis_runs",
        ["organization_id", "project_id", "repository_id", "snapshot_id", "analysis_run_id"],
        ["organization_id", "project_id", "repository_id", "snapshot_id", "id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        op.f("fk_code_relationships_org_repository_repositories"),
        "code_relationships",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_code_relationships_org_snapshot_run"),
        "code_relationships",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_code_relationships_org_proj_repo_repositories",
        "code_relationships",
        "repositories",
        ["organization_id", "project_id", "repository_id"],
        ["organization_id", "project_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_code_relationships_org_proj_repo_snapshot_run",
        "code_relationships",
        "code_analysis_runs",
        ["organization_id", "project_id", "repository_id", "snapshot_id", "analysis_run_id"],
        ["organization_id", "project_id", "repository_id", "snapshot_id", "id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    """Revert migration changes."""
    op.drop_constraint(
        "fk_code_relationships_org_proj_repo_snapshot_run",
        "code_relationships",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_code_relationships_org_proj_repo_repositories",
        "code_relationships",
        type_="foreignkey",
    )
    op.create_foreign_key(
        op.f("fk_code_relationships_org_snapshot_run"),
        "code_relationships",
        "code_analysis_runs",
        ["organization_id", "snapshot_id", "analysis_run_id"],
        ["organization_id", "snapshot_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_code_relationships_org_repository_repositories"),
        "code_relationships",
        "repositories",
        ["organization_id", "repository_id"],
        ["organization_id", "id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "fk_code_entities_org_proj_repo_snapshot_run",
        "code_entities",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_code_entities_org_proj_repo_repositories",
        "code_entities",
        type_="foreignkey",
    )
    op.create_foreign_key(
        op.f("fk_code_entities_org_snapshot_analysis_run"),
        "code_entities",
        "code_analysis_runs",
        ["organization_id", "snapshot_id", "analysis_run_id"],
        ["organization_id", "snapshot_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_code_entities_org_repository_repositories"),
        "code_entities",
        "repositories",
        ["organization_id", "repository_id"],
        ["organization_id", "id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "fk_code_analysis_runs_org_proj_repo_snapshot",
        "code_analysis_runs",
        type_="foreignkey",
    )
    op.create_foreign_key(
        op.f("fk_code_analysis_runs_org_repo_snapshot"),
        "code_analysis_runs",
        "repository_snapshots",
        ["organization_id", "repository_id", "snapshot_id"],
        ["organization_id", "repository_id", "id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "fk_snapshot_files_org_doc_version",
        "repository_snapshot_files",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_snapshot_files_org_proj_repo_document",
        "repository_snapshot_files",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_snapshot_files_org_proj_repo_snapshot",
        "repository_snapshot_files",
        type_="foreignkey",
    )
    op.create_foreign_key(
        op.f("fk_snapshot_files_org_document_version"),
        "repository_snapshot_files",
        "document_versions",
        ["organization_id", "document_version_id"],
        ["organization_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_snapshot_files_org_document"),
        "repository_snapshot_files",
        "documents",
        ["organization_id", "document_id"],
        ["organization_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_snapshot_files_org_repo_snapshot"),
        "repository_snapshot_files",
        "repository_snapshots",
        ["organization_id", "repository_id", "snapshot_id"],
        ["organization_id", "repository_id", "id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "fk_repo_snapshots_org_proj_repo_repositories",
        "repository_snapshots",
        type_="foreignkey",
    )
    op.create_foreign_key(
        op.f("fk_repo_snapshots_org_repository_repositories"),
        "repository_snapshots",
        "repositories",
        ["organization_id", "repository_id"],
        ["organization_id", "id"],
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "uq_code_analysis_runs_org_proj_repo_snapshot_id",
        "code_analysis_runs",
        type_="unique",
    )
    op.drop_constraint(
        "uq_repository_snapshots_org_proj_repo_id",
        "repository_snapshots",
        type_="unique",
    )
    op.drop_constraint(
        "uq_document_versions_org_doc_id",
        "document_versions",
        type_="unique",
    )
    op.drop_constraint(
        "uq_documents_org_project_repo_id",
        "documents",
        type_="unique",
    )
    op.drop_constraint(
        "uq_repositories_org_project_id",
        "repositories",
        type_="unique",
    )
