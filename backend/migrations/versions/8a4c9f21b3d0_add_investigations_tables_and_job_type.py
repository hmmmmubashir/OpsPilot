"""add_investigations_tables_and_job_type

Revision ID: 8a4c9f21b3d0
Revises: 5273b878c233
Create Date: 2026-12-22 23:35:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "8a4c9f21b3d0"
down_revision: str | Sequence[str] | None = "5273b878c233"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create investigations persistence tables and wire IngestionJob investigation targets."""
    op.create_table(
        "investigations",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=True),
        sa.Column("snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("resolved_snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("resolved_commit_sha", sa.String(length=64), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("source_scope", sa.String(length=16), server_default=sa.text("'all'"), nullable=False),
        sa.Column("status", sa.String(length=32), server_default=sa.text("'queued'"), nullable=False),
        sa.Column("plan_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("report_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("final_report_md", sa.Text(), nullable=True),
        sa.Column(
            "uncertainties_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "execution_metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "warnings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("source_scope IN ('all', 'code', 'docs')", name=op.f("ck_investigations_valid_source_scope")),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'partial', 'failed', 'cancelled')",
            name=op.f("ck_investigations_valid_status"),
        ),
        sa.CheckConstraint(
            "snapshot_id IS NULL OR repository_id IS NOT NULL",
            name=op.f("ck_investigations_snapshot_requires_repository"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name=op.f("fk_investigations_created_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_investigations_organization_id_organizations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_investigations_org_project_projects",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            ["repositories.organization_id", "repositories.project_id", "repositories.id"],
            name="fk_investigations_org_proj_repo_repositories",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.project_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_investigations_org_proj_repo_snapshot",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "resolved_snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.project_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_investigations_org_proj_repo_resolved_snapshot",
            ondelete="SET NULL (resolved_snapshot_id)",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_investigations")),
        sa.UniqueConstraint("organization_id", "id", name="uq_investigations_organization_id_id"),
        sa.UniqueConstraint("organization_id", "project_id", "id", name="uq_investigations_org_project_id"),
    )
    op.create_index(op.f("ix_investigations_organization_id"), "investigations", ["organization_id"], unique=False)
    op.create_index("ix_investigations_org_project_created", "investigations", ["organization_id", "project_id", "created_at"], unique=False)
    op.create_index("ix_investigations_org_project_status", "investigations", ["organization_id", "project_id", "status"], unique=False)

    op.create_table(
        "investigation_evidence",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_ref", sa.String(length=16), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("document_chunk_id", sa.Uuid(), nullable=True),
        sa.Column("repository_id", sa.Uuid(), nullable=True),
        sa.Column("repository_snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("file_path", sa.String(length=1024), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("language", sa.String(length=64), nullable=True),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("commit_sha", sa.String(length=64), nullable=True),
        sa.Column("git_blob_sha", sa.String(length=64), nullable=True),
        sa.Column("excerpt", sa.Text(), nullable=False),
        sa.Column("rrf_score", sa.Float(), server_default=sa.text("0.0"), nullable=False),
        sa.Column(
            "retrieval_lanes_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "matched_entity_ids_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "matched_relationship_ids_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("start_line >= 1", name=op.f("ck_investigation_evidence_positive_start_line")),
        sa.CheckConstraint("end_line >= start_line", name=op.f("ck_investigation_evidence_valid_line_range")),
        sa.ForeignKeyConstraint(
            ["document_chunk_id"],
            ["document_chunks.id"],
            name=op.f("fk_investigation_evidence_document_chunk_id_document_chunks"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_inv_evidence_org_proj_investigation",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "document_id"],
            ["documents.organization_id", "documents.id"],
            name="fk_inv_evidence_org_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "document_id", "document_version_id"],
            ["document_versions.organization_id", "document_versions.document_id", "document_versions.id"],
            name="fk_inv_evidence_org_doc_version",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "repository_id", "repository_snapshot_id"],
            ["repository_snapshots.organization_id", "repository_snapshots.repository_id", "repository_snapshots.id"],
            name="fk_inv_evidence_org_repo_snapshot",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_investigation_evidence")),
        sa.UniqueConstraint("investigation_id", "evidence_ref", name="uq_inv_evidence_investigation_ref"),
    )
    op.create_index("ix_inv_evidence_investigation", "investigation_evidence", ["investigation_id", "evidence_ref"], unique=False)

    op.create_table(
        "investigation_findings",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=False),
        sa.Column("finding_order", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("finding_type", sa.String(length=32), nullable=False),
        sa.Column("support_status", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=32), nullable=False),
        sa.Column("confidence_score", sa.Float(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column(
            "observed_facts_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "inferred_explanations_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("verification_notes", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "citations_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("finding_order >= 0", name=op.f("ck_investigation_findings_non_negative_finding_order")),
        sa.CheckConstraint(
            "finding_type IN ('verified_finding', 'hypothesis', 'inference')",
            name=op.f("ck_investigation_findings_valid_finding_type"),
        ),
        sa.CheckConstraint(
            "support_status IN ('supported', 'partially_supported', 'unsupported', 'contradicted')",
            name=op.f("ck_investigation_findings_valid_support_status"),
        ),
        sa.CheckConstraint(
            "severity IN ('critical', 'high', 'medium', 'low', 'info')",
            name=op.f("ck_investigation_findings_valid_severity"),
        ),
        sa.CheckConstraint(
            "confidence_score >= 0.0 AND confidence_score <= 1.0",
            name=op.f("ck_investigation_findings_valid_confidence_score"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_inv_findings_org_proj_investigation",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_investigation_findings")),
    )
    op.create_index("ix_inv_findings_investigation_order", "investigation_findings", ["investigation_id", "finding_order"], unique=False)

    op.create_table(
        "investigation_agent_steps",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=False),
        sa.Column("step_order", sa.Integer(), nullable=False),
        sa.Column("agent_name", sa.String(length=64), nullable=False),
        sa.Column("iteration_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("tool_calls_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("duration_ms", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "warnings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("step_order >= 0", name=op.f("ck_investigation_agent_steps_non_negative_step_order")),
        sa.CheckConstraint("iteration_number >= 0", name=op.f("ck_investigation_agent_steps_non_negative_iteration_number")),
        sa.CheckConstraint(
            "status IN ('completed', 'partial', 'failed', 'skipped')",
            name=op.f("ck_investigation_agent_steps_valid_step_status"),
        ),
        sa.CheckConstraint("tool_calls_count >= 0", name=op.f("ck_investigation_agent_steps_non_negative_tool_calls")),
        sa.CheckConstraint("prompt_tokens >= 0", name=op.f("ck_investigation_agent_steps_non_negative_prompt_tokens")),
        sa.CheckConstraint("completion_tokens >= 0", name=op.f("ck_investigation_agent_steps_non_negative_completion_tokens")),
        sa.CheckConstraint("duration_ms >= 0", name=op.f("ck_investigation_agent_steps_non_negative_duration_ms")),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "investigation_id"],
            ["investigations.organization_id", "investigations.project_id", "investigations.id"],
            name="fk_inv_steps_org_proj_investigation",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_investigation_agent_steps")),
        sa.UniqueConstraint("investigation_id", "step_order", name="uq_inv_steps_investigation_order"),
    )

    op.add_column("ingestion_jobs", sa.Column("investigation_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_ingestion_jobs_org_proj_investigation",
        "ingestion_jobs",
        "investigations",
        ["organization_id", "project_id", "investigation_id"],
        ["organization_id", "project_id", "id"],
        ondelete="CASCADE",
    )
    op.drop_constraint(op.f("ck_ingestion_jobs_valid_job_type"), "ingestion_jobs", type_="check")
    op.drop_constraint(op.f("ck_ingestion_jobs_valid_job_target"), "ingestion_jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_investigation_target_only_for_investigation"),
        "ingestion_jobs",
        "investigation_id IS NULL OR job_type = 'investigation'",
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
    op.create_index(
        "uq_ingestion_jobs_active_investigation",
        "ingestion_jobs",
        ["investigation_id"],
        unique=True,
        postgresql_where=sa.text("job_type = 'investigation' AND status IN ('queued', 'running')"),
    )


def downgrade() -> None:
    """Revert investigation tables and IngestionJob constraints."""
    op.drop_index("uq_ingestion_jobs_active_investigation", table_name="ingestion_jobs")
    op.drop_constraint(op.f("ck_ingestion_jobs_valid_job_target"), "ingestion_jobs", type_="check")
    op.drop_constraint(op.f("ck_ingestion_jobs_valid_job_type"), "ingestion_jobs", type_="check")
    op.drop_constraint(op.f("ck_ingestion_jobs_investigation_target_only_for_investigation"), "ingestion_jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_valid_job_type"),
        "ingestion_jobs",
        "job_type IN ('repo_sync', 'doc_extract', 'knowledge_index', 'code_analysis')",
    )
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_valid_job_target"),
        "ingestion_jobs",
        "(job_type = 'repo_sync' AND repository_id IS NOT NULL AND document_id IS NULL) OR "
        "(job_type = 'doc_extract' AND document_id IS NOT NULL AND repository_id IS NULL) OR "
        "(job_type = 'code_analysis' AND repository_id IS NOT NULL AND document_id IS NULL) OR "
        "(job_type = 'knowledge_index' AND NOT (repository_id IS NOT NULL AND document_id IS NOT NULL))",
    )
    op.drop_constraint("fk_ingestion_jobs_org_proj_investigation", "ingestion_jobs", type_="foreignkey")
    op.drop_column("ingestion_jobs", "investigation_id")

    op.drop_table("investigation_agent_steps")
    op.drop_index("ix_inv_findings_investigation_order", table_name="investigation_findings")
    op.drop_table("investigation_findings")
    op.drop_index("ix_inv_evidence_investigation", table_name="investigation_evidence")
    op.drop_table("investigation_evidence")
    op.drop_index("ix_investigations_org_project_status", table_name="investigations")
    op.drop_index("ix_investigations_org_project_created", table_name="investigations")
    op.drop_index(op.f("ix_investigations_organization_id"), table_name="investigations")
    op.drop_table("investigations")
