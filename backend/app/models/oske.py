"""OSKE PostgreSQL ORM models: repository snapshots, analysis runs, code entities, and edges."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAtMixin, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.document import Document, DocumentVersion
    from app.models.repository import Repository


class RepositorySnapshotStatus(StrEnum):
    """Completeness status for an immutable repository commit snapshot."""

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"


class CodeAnalysisStatus(StrEnum):
    """Lifecycle states for a Tree-sitter structural analysis execution."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CodeEntityType(StrEnum):
    """Normalized structural entity categories in OpsPilot's knowledge graph."""

    REPOSITORY = "repository"
    DIRECTORY = "directory"
    PACKAGE = "package"
    MODULE = "module"
    FILE = "file"
    CLASS = "class"
    INTERFACE = "interface"
    ENUM = "enum"
    RECORD = "record"
    TYPE_ALIAS = "type_alias"
    FUNCTION = "function"
    METHOD = "method"
    CONSTRUCTOR = "constructor"
    ARROW_FUNCTION = "arrow_function"
    IMPORT = "import"
    EXPORT = "export"


class CodeRelationshipType(StrEnum):
    """Normalized directed relationship edges between OSKE entities."""

    IMPORTS = "IMPORTS"
    CALLS = "CALLS"
    EXTENDS = "EXTENDS"
    IMPLEMENTS = "IMPLEMENTS"
    REFERENCES = "REFERENCES"
    DEPENDS_ON = "DEPENDS_ON"


class RelationshipResolutionStatus(StrEnum):
    """Target linkage resolution outcomes."""

    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"


class RelationshipProvenance(StrEnum):
    """Provenance classification distinguishing static certainty from heuristic links."""

    STATICALLY_RESOLVED = "statically_resolved"
    HEURISTICALLY_INFERRED = "heuristically_inferred"
    UNRESOLVED = "unresolved"


class RepositorySnapshot(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Immutable commit- and tree-pinned manifest snapshot of a synced repository."""

    __tablename__ = "repository_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_repo_snapshots_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_repo_snapshots_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            ["repositories.organization_id", "repositories.project_id", "repositories.id"],
            name="fk_repo_snapshots_org_proj_repo_repositories",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_repository_snapshots_org_id",
        ),
        UniqueConstraint(
            "organization_id",
            "repository_id",
            "id",
            name="uq_repository_snapshots_org_repo_id",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "repository_id",
            "id",
            name="uq_repository_snapshots_org_proj_repo_id",
        ),
        CheckConstraint(
            "status IN ('complete', 'incomplete')",
            name="valid_snapshot_status",
        ),
        CheckConstraint(
            "branch_name IS NULL OR length(btrim(branch_name)) > 0",
            name="branch_name_non_empty",
        ),
        CheckConstraint("file_count >= 0", name="non_negative_file_count"),
        CheckConstraint("expected_file_count >= 0", name="non_negative_expected_file_count"),
        Index(
            "uq_repository_snapshots_repo_branch_commit_tree",
            "repository_id",
            "branch_name",
            "commit_sha",
            "tree_sha",
            unique=True,
            postgresql_where=text("branch_name IS NOT NULL"),
        ),
        Index(
            "uq_repository_snapshots_repo_legacy_commit_tree",
            "repository_id",
            "commit_sha",
            "tree_sha",
            unique=True,
            postgresql_where=text("branch_name IS NULL"),
        ),
        Index(
            "ix_repo_snapshots_org_repo_created",
            "organization_id",
            "repository_id",
            "created_at",
        ),
        Index(
            "ix_repo_snapshots_org_proj_repo_branch_status_created",
            "organization_id",
            "project_id",
            "repository_id",
            "branch_name",
            "status",
            "created_at",
            "id",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    branch_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    tree_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RepositorySnapshotStatus.COMPLETE.value,
        server_default=text("'complete'"),
    )
    file_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    expected_file_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    repository: Mapped[Repository] = relationship(
        foreign_keys=[organization_id, project_id, repository_id],
        overlaps="snapshot_files,analysis_runs",
    )
    snapshot_files: Mapped[list[RepositorySnapshotFile]] = relationship(
        back_populates="snapshot",
        foreign_keys="RepositorySnapshotFile.snapshot_id",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="repository",
    )
    analysis_runs: Mapped[list[CodeAnalysisRun]] = relationship(
        back_populates="snapshot",
        foreign_keys="CodeAnalysisRun.snapshot_id",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="repository",
    )


class RepositorySnapshotFile(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Exact manifest mapping between a RepositorySnapshot file path and its DocumentVersion."""

    __tablename__ = "repository_snapshot_files"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_snapshot_files_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_snapshot_files_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.project_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_snapshot_files_org_proj_repo_snapshot",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "document_id"],
            [
                "documents.organization_id",
                "documents.project_id",
                "documents.repository_id",
                "documents.id",
            ],
            name="fk_snapshot_files_org_proj_repo_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "document_id", "document_version_id"],
            [
                "document_versions.organization_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_snapshot_files_org_doc_version",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "snapshot_id",
            "file_path",
            name="uq_snapshot_files_snapshot_path",
        ),
        UniqueConstraint(
            "organization_id",
            "snapshot_id",
            "document_version_id",
            name="uq_snapshot_files_org_snapshot_version",
        ),
        Index(
            "ix_snapshot_files_snapshot_lang",
            "snapshot_id",
            "language",
        ),
        Index(
            "ix_snapshot_files_doc_version",
            "organization_id",
            "document_version_id",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    git_blob_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)

    snapshot: Mapped[RepositorySnapshot] = relationship(
        back_populates="snapshot_files",
        foreign_keys=[snapshot_id],
        overlaps="repository",
    )
    document: Mapped[Document] = relationship(
        foreign_keys=[organization_id, project_id, repository_id, document_id],
        overlaps="snapshot,snapshot_files",
    )
    document_version: Mapped[DocumentVersion] = relationship(
        foreign_keys=[organization_id, document_id, document_version_id],
        overlaps="document,snapshot,snapshot_files",
    )


class CodeAnalysisRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Versioned AST analysis generation targeting one immutable RepositorySnapshot."""

    __tablename__ = "code_analysis_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_code_analysis_runs_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_code_analysis_runs_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "snapshot_id"],
            [
                "repository_snapshots.organization_id",
                "repository_snapshots.project_id",
                "repository_snapshots.repository_id",
                "repository_snapshots.id",
            ],
            name="fk_code_analysis_runs_org_proj_repo_snapshot",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_code_analysis_runs_org_id",
        ),
        UniqueConstraint(
            "organization_id",
            "snapshot_id",
            "id",
            name="uq_code_analysis_runs_org_snapshot_id",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "repository_id",
            "snapshot_id",
            "id",
            name="uq_code_analysis_runs_org_proj_repo_snapshot_id",
        ),
        UniqueConstraint(
            "organization_id",
            "analysis_key",
            name="uq_code_analysis_runs_org_key",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'partial', 'failed', 'cancelled')",
            name="valid_analysis_status",
        ),
        CheckConstraint("files_total >= 0", name="non_negative_files_total"),
        CheckConstraint("files_parsed >= 0", name="non_negative_files_parsed"),
        CheckConstraint("files_failed >= 0", name="non_negative_files_failed"),
        CheckConstraint("entities_count >= 0", name="non_negative_entities_count"),
        CheckConstraint("relationships_count >= 0", name="non_negative_relationships_count"),
        Index(
            "uq_code_analysis_runs_active_snapshot_parser",
            "snapshot_id",
            "parser_version",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        Index(
            "ix_code_analysis_runs_org_repo_created",
            "organization_id",
            "repository_id",
            "created_at",
        ),
        Index(
            "ix_code_analysis_runs_snapshot_parser",
            "snapshot_id",
            "parser_version",
            "grammar_fingerprint",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    parser_version: Mapped[str] = mapped_column(String(64), nullable=False)
    grammar_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    analysis_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=CodeAnalysisStatus.QUEUED.value,
        server_default=text("'queued'"),
    )
    files_total: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    files_parsed: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    files_failed: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    entities_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    relationships_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    diagnostics_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    snapshot: Mapped[RepositorySnapshot] = relationship(
        back_populates="analysis_runs",
        foreign_keys=[snapshot_id],
        overlaps="repository",
    )
    entities: Mapped[list[CodeEntity]] = relationship(
        back_populates="analysis_run",
        foreign_keys="CodeEntity.analysis_run_id",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="snapshot",
    )


class CodeEntity(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Normalized structural code entity bound to one snapshot and analysis generation."""

    __tablename__ = "code_entities"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_code_entities_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_code_entities_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            ["repositories.organization_id", "repositories.project_id", "repositories.id"],
            name="fk_code_entities_org_proj_repo_repositories",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "snapshot_id", "analysis_run_id"],
            [
                "code_analysis_runs.organization_id",
                "code_analysis_runs.project_id",
                "code_analysis_runs.repository_id",
                "code_analysis_runs.snapshot_id",
                "code_analysis_runs.id",
            ],
            name="fk_code_entities_org_proj_repo_snapshot_run",
            ondelete="CASCADE",
        ),
        # Enforces parent entity cannot belong to another org or another analysis run.
        ForeignKeyConstraint(
            ["organization_id", "analysis_run_id", "parent_entity_id"],
            ["code_entities.organization_id", "code_entities.analysis_run_id", "code_entities.id"],
            name="fk_code_entities_same_run_parent_entity",
            ondelete="CASCADE",
        ),
        # Enforces source_document_version_id (when present) belongs to the exact snapshot manifest.
        ForeignKeyConstraint(
            ["organization_id", "snapshot_id", "source_document_version_id"],
            [
                "repository_snapshot_files.organization_id",
                "repository_snapshot_files.snapshot_id",
                "repository_snapshot_files.document_version_id",
            ],
            name="fk_code_entities_snapshot_manifest_version",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "analysis_run_id",
            "id",
            name="uq_code_entities_org_run_id",
        ),
        UniqueConstraint(
            "analysis_run_id",
            "entity_fingerprint",
            name="uq_code_entities_run_fingerprint",
        ),
        CheckConstraint(
            "entity_type IN ("
            "'repository', 'directory', 'package', 'module', 'file', "
            "'class', 'interface', 'enum', 'record', 'type_alias', "
            "'function', 'method', 'constructor', 'arrow_function', 'import', 'export'"
            ")",
            name="valid_entity_type",
        ),
        CheckConstraint("start_line IS NULL OR start_line >= 1", name="positive_start_line"),
        CheckConstraint(
            "start_line IS NULL OR end_line IS NULL OR end_line >= start_line",
            name="valid_line_range",
        ),
        CheckConstraint("start_byte IS NULL OR start_byte >= 0", name="non_negative_start_byte"),
        CheckConstraint(
            "start_byte IS NULL OR end_byte IS NULL OR end_byte >= start_byte",
            name="valid_byte_range",
        ),
        CheckConstraint(
            "parent_entity_id IS NULL OR parent_entity_id <> id",
            name="no_self_parent",
        ),
        Index("ix_code_entities_snapshot_type", "snapshot_id", "entity_type"),
        Index("ix_code_entities_run_type", "analysis_run_id", "entity_type"),
        Index("ix_code_entities_run_path", "analysis_run_id", "path"),
        Index("ix_code_entities_run_qname", "analysis_run_id", "qualified_name"),
        Index("ix_code_entities_run_parent", "analysis_run_id", "parent_entity_id"),
        Index(
            "ix_code_entities_org_repo_run",
            "organization_id",
            "repository_id",
            "analysis_run_id",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    analysis_run_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    parent_entity_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    source_document_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )

    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    qualified_name: Mapped[str] = mapped_column(String(1024), nullable=False)
    entity_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    path: Mapped[str] = mapped_column(String(1024), nullable=False)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)

    start_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_byte: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_byte: Mapped[int | None] = mapped_column(Integer, nullable=True)

    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    docstring: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    analysis_run: Mapped[CodeAnalysisRun] = relationship(
        back_populates="entities",
        foreign_keys=[analysis_run_id],
        overlaps="entities,parent",
    )


class CodeRelationship(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Directed structural edge between two OSKE entities (or unresolved target name)."""

    __tablename__ = "code_relationships"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_code_relationships_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_code_relationships_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            ["repositories.organization_id", "repositories.project_id", "repositories.id"],
            name="fk_code_relationships_org_proj_repo_repositories",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id", "snapshot_id", "analysis_run_id"],
            [
                "code_analysis_runs.organization_id",
                "code_analysis_runs.project_id",
                "code_analysis_runs.repository_id",
                "code_analysis_runs.snapshot_id",
                "code_analysis_runs.id",
            ],
            name="fk_code_relationships_org_proj_repo_snapshot_run",
            ondelete="CASCADE",
        ),
        # Source & optional target entity MUST belong to the same org & analysis run.
        ForeignKeyConstraint(
            ["organization_id", "analysis_run_id", "source_entity_id"],
            ["code_entities.organization_id", "code_entities.analysis_run_id", "code_entities.id"],
            name="fk_code_relationships_source_entity_same_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "analysis_run_id", "target_entity_id"],
            ["code_entities.organization_id", "code_entities.analysis_run_id", "code_entities.id"],
            name="fk_code_relationships_target_entity_same_run",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "analysis_run_id",
            "relationship_fingerprint",
            name="uq_code_relationships_run_fingerprint",
        ),
        CheckConstraint(
            "relationship_type IN ("
            "'IMPORTS', 'CALLS', 'EXTENDS', 'IMPLEMENTS', 'REFERENCES', 'DEPENDS_ON'"
            ")",
            name="valid_relationship_type",
        ),
        CheckConstraint(
            "resolution_status IN ('resolved', 'ambiguous', 'unresolved')",
            name="valid_resolution_status",
        ),
        CheckConstraint(
            "resolution_provenance IN "
            "('statically_resolved', 'heuristically_inferred', 'unresolved')",
            name="valid_resolution_provenance",
        ),
        CheckConstraint("start_line IS NULL OR start_line >= 1", name="positive_start_line"),
        CheckConstraint(
            "start_line IS NULL OR end_line IS NULL OR end_line >= start_line",
            name="valid_line_range",
        ),
        CheckConstraint("start_byte IS NULL OR start_byte >= 0", name="non_negative_start_byte"),
        CheckConstraint(
            "start_byte IS NULL OR end_byte IS NULL OR end_byte >= start_byte",
            name="valid_byte_range",
        ),
        Index(
            "ix_code_relationships_run_source_type",
            "analysis_run_id",
            "source_entity_id",
            "relationship_type",
        ),
        Index(
            "ix_code_relationships_run_target_type",
            "analysis_run_id",
            "target_entity_id",
            "relationship_type",
        ),
        Index(
            "ix_code_relationships_snapshot_type",
            "snapshot_id",
            "relationship_type",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    analysis_run_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)

    source_entity_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    target_entity_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )

    relationship_type: Mapped[str] = mapped_column(String(32), nullable=False)
    relationship_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    target_name: Mapped[str] = mapped_column(String(1024), nullable=False)
    source_path: Mapped[str] = mapped_column(String(1024), nullable=False)

    start_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_byte: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_byte: Mapped[int | None] = mapped_column(Integer, nullable=True)

    resolution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    resolution_provenance: Mapped[str] = mapped_column(String(32), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
