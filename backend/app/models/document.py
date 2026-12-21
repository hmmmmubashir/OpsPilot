"""Document and immutable DocumentVersion ORM models for ingested files and uploads."""

import uuid
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.document_chunk import DocumentChunk
    from app.models.ingestion_job import IngestionJob
    from app.models.organization import Organization
    from app.models.project import Project
    from app.models.repository import Repository


class DocumentSourceType(StrEnum):
    """Supported origins for project documents."""

    REPO_FILE = "repo_file"
    UPLOADED_DOC = "uploaded_doc"


class DocumentStatus(StrEnum):
    """Lifecycle states for ingested repository files and uploaded documents."""

    PENDING = "pending"
    PROCESSING = "processing"
    EXTRACTED = "extracted"
    INDEXED = "indexed"
    DELETED = "deleted"
    FAILED = "failed"


class Document(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Logical tenant-scoped document asset (repository source file or user upload)."""

    __tablename__ = "documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_documents_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_documents_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "repository_id"],
            ["repositories.organization_id", "repositories.id"],
            name="fk_documents_org_repository_repositories",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_documents_organization_id_id",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "repository_id",
            "id",
            name="uq_documents_org_project_repo_id",
        ),
        CheckConstraint(
            "source_type IN ('repo_file', 'uploaded_doc')",
            name="valid_source_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'extracted', 'indexed', 'deleted', 'failed')",
            name="valid_status",
        ),
        CheckConstraint(
            "(source_type = 'repo_file' AND repository_id IS NOT NULL) OR "
            "(source_type = 'uploaded_doc' AND repository_id IS NULL)",
            name="valid_source_repository_binding",
        ),
        CheckConstraint(
            "(source_type = 'uploaded_doc') OR "
            "(raw_file_sha256 IS NULL AND raw_storage_key IS NULL)",
            name="raw_upload_fields_only_for_uploaded_docs",
        ),
        CheckConstraint(
            "raw_file_size_bytes IS NULL OR raw_file_size_bytes >= 0",
            name="non_negative_raw_file_size",
        ),
        Index(
            "uq_documents_repo_file_path",
            "repository_id",
            "file_path",
            unique=True,
            postgresql_where=text("source_type = 'repo_file'"),
        ),
        Index(
            "uq_documents_project_raw_upload_sha256",
            "organization_id",
            "project_id",
            "raw_file_sha256",
            unique=True,
            postgresql_where=text(
                "source_type = 'uploaded_doc' AND raw_file_sha256 IS NOT NULL"
            ),
        ),
        Index(
            "ix_documents_org_project_source_status",
            "organization_id",
            "project_id",
            "source_type",
            "status",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    repository_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(255), nullable=False)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_file_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_file_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    raw_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DocumentStatus.PENDING.value,
        server_default=text("'pending'"),
    )
    last_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    organization: Mapped["Organization"] = relationship(
        back_populates="documents",
        overlaps="project,repository,documents",
    )
    project: Mapped["Project"] = relationship(
        back_populates="documents",
        foreign_keys=[organization_id, project_id],
        overlaps="organization,repository,documents",
    )
    repository: Mapped["Repository | None"] = relationship(
        back_populates="documents",
        foreign_keys=[organization_id, repository_id],
        overlaps="organization,project,documents",
    )
    versions: Mapped[list["DocumentVersion"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="DocumentVersion.version_number.desc()",
        overlaps="organization,project",
    )
    ingestion_jobs: Mapped[list["IngestionJob"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="organization,project,repository,ingestion_jobs",
    )

    def __repr__(self) -> str:
        return (
            f"Document(id={self.id!r}, project_id={self.project_id!r}, "
            f"source_type={self.source_type!r}, file_path={self.file_path!r}, "
            f"status={self.status!r})"
        )


class DocumentVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Immutable content-hashed version of a Document supporting historical revision replay."""

    __tablename__ = "document_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_document_versions_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_document_versions_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "document_id"],
            ["documents.organization_id", "documents.id"],
            name="fk_document_versions_org_document_documents",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_document_versions_organization_id_id",
        ),
        UniqueConstraint(
            "organization_id",
            "document_id",
            "id",
            name="uq_document_versions_org_doc_id",
        ),
        UniqueConstraint(
            "document_id",
            "version_number",
            name="uq_document_versions_document_id_version_number",
        ),
        CheckConstraint("version_number >= 1", name="positive_version_number"),
        CheckConstraint("size_bytes >= 0", name="non_negative_size_bytes"),
        CheckConstraint(
            "line_count IS NULL OR line_count >= 0",
            name="non_negative_line_count",
        ),
        CheckConstraint(
            "page_count IS NULL OR page_count >= 0",
            name="non_negative_page_count",
        ),
        Index(
            "uq_document_versions_single_current",
            "document_id",
            unique=True,
            postgresql_where=text("is_current IS TRUE"),
        ),
        Index("ix_document_versions_doc_commit", "document_id", "commit_sha"),
        Index("ix_document_versions_doc_blob", "document_id", "git_blob_sha"),
        Index("ix_document_versions_org_project", "organization_id", "project_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    git_blob_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_seen_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    line_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_text: Mapped[str] = mapped_column(Text, nullable=False)
    is_current: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    is_pinned: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )

    document: Mapped["Document"] = relationship(
        back_populates="versions",
        foreign_keys=[organization_id, document_id],
        overlaps="organization,project",
    )
    chunks: Mapped[list["DocumentChunk"]] = relationship(
        back_populates="version",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="DocumentChunk.chunk_index.asc()",
        overlaps="document",
    )

    def __repr__(self) -> str:
        return (
            f"DocumentVersion(id={self.id!r}, document_id={self.document_id!r}, "
            f"version={self.version_number!r}, is_current={self.is_current!r})"
        )
