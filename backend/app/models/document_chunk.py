"""DocumentChunk ORM model for source-bound chunks, TSVector, and pgvector embeddings."""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Computed,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.document import Document, DocumentVersion


class DocumentChunkKind(StrEnum):
    """Canonical structural classification of indexed source and doc chunks."""

    CODE_SYMBOL = "code_symbol"
    CODE_IMPORTS = "code_imports"
    CODE_BLOCK = "code_block"
    DOC_SECTION = "doc_section"
    TEXT_WINDOW = "text_window"


class DocumentChunk(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Versioned text/code chunk with reproducible embedding metadata and pgvector storage."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_document_chunks_organization_id_organizations",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_document_chunks_org_project_projects",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "document_id"],
            ["documents.organization_id", "documents.id"],
            name="fk_document_chunks_org_document_documents",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "document_version_id"],
            ["document_versions.organization_id", "document_versions.id"],
            name="fk_document_chunks_org_version_document_versions",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "document_version_id",
            "chunk_index",
            "embedding_model",
            "embedding_model_revision",
            "chunker_version",
            name="uq_document_chunks_version_model_rev_chunker_idx",
        ),
        CheckConstraint("chunk_index >= 0", name="non_negative_chunk_index"),
        CheckConstraint(
            "chunk_kind IN ('code_symbol', 'code_imports', 'code_block', "
            "'doc_section', 'text_window')",
            name="valid_chunk_kind",
        ),
        CheckConstraint("start_line >= 1", name="positive_start_line"),
        CheckConstraint("end_line >= start_line", name="valid_line_range"),
        CheckConstraint("token_count >= 0", name="non_negative_token_count"),
        CheckConstraint("embedding_dim = 768", name="expected_embedding_dim"),
        Index(
            "ix_document_chunks_tenant_model_chunker",
            "organization_id",
            "project_id",
            "embedding_model",
            "embedding_model_revision",
            "chunker_version",
        ),
        Index(
            "ix_document_chunks_document_version_id",
            "document_version_id",
        ),
        Index(
            "ix_document_chunks_embedding_input_hash",
            "organization_id",
            "project_id",
            "embedding_input_hash",
        ),
        Index(
            "ix_document_chunks_search_tsv",
            "search_tsv",
            postgresql_using="gin",
        ),
        Index(
            "ix_document_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_version_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)

    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    section_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)

    content: Mapped[str] = mapped_column(Text, nullable=False)
    context_prefix: Mapped[str | None] = mapped_column(String(512), nullable=True)
    chunk_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_input_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    embedding_model: Mapped[str] = mapped_column(String(128), nullable=False)
    embedding_model_revision: Mapped[str] = mapped_column(String(128), nullable=False)
    embedding_dim: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=768,
        server_default=text("768"),
    )
    chunker_version: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="v1",
        server_default=text("'v1'"),
    )
    embedding: Mapped[list[float]] = mapped_column(Vector(768), nullable=False)
    search_tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('simple', coalesce(section_path, '') || ' ' || "
            "coalesce(context_prefix, '') || ' ' || content)",
            persisted=True,
        ),
        nullable=False,
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    document: Mapped[Document] = relationship(
        foreign_keys=[organization_id, document_id],
        overlaps="version,chunks",
    )
    version: Mapped[DocumentVersion] = relationship(
        back_populates="chunks",
        foreign_keys=[organization_id, document_version_id],
        overlaps="document",
    )

    def __repr__(self) -> str:
        return (
            f"DocumentChunk(id={self.id!r}, document_version_id={self.document_version_id!r}, "
            f"idx={self.chunk_index!r}, model={self.embedding_model!r})"
        )
