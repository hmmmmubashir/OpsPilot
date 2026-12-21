"""Tenant-scoped SQLAlchemy repository for pgvector DocumentChunk persistence and summaries."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models.document import Document, DocumentStatus, DocumentVersion
from app.models.document_chunk import DocumentChunk


@dataclass(frozen=True, slots=True)
class ProjectIndexingSummary:
    """Aggregated tenant-scoped indexing status without exposing vectors or raw text."""

    total_eligible_documents: int
    indexed_documents: int
    unindexed_documents: int
    failed_documents: int
    total_chunks: int
    active_model: str
    active_model_revision: str
    active_chunker_version: str


class DocumentChunkRepository:
    """Tenant-scoped persistence and aggregation queries for DocumentChunk."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_eligible_current_versions(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        repository_id: uuid.UUID | None = None,
        document_id: uuid.UUID | None = None,
    ) -> list[tuple[Document, DocumentVersion]]:
        """List extracted/indexed documents paired with their current non-empty version."""
        stmt = (
            select(Document, DocumentVersion)
            .join(
                DocumentVersion,
                (DocumentVersion.organization_id == Document.organization_id)
                & (DocumentVersion.project_id == Document.project_id)
                & (DocumentVersion.document_id == Document.id),
            )
            .where(
                Document.organization_id == organization_id,
                Document.project_id == project_id,
                Document.status.in_(
                    [DocumentStatus.EXTRACTED.value, DocumentStatus.INDEXED.value]
                ),
                DocumentVersion.is_current.is_(True),
                DocumentVersion.content_text.is_not(None),
            )
            .order_by(Document.created_at.asc(), Document.id.asc())
        )
        if repository_id is not None:
            stmt = stmt.where(Document.repository_id == repository_id)
        if document_id is not None:
            stmt = stmt.where(Document.id == document_id)
        return [(row[0], row[1]) for row in self._db.execute(stmt).all()]

    def list_version_chunk_hashes(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        document_version_id: uuid.UUID,
        *,
        embedding_model: str,
        embedding_model_revision: str,
        chunker_version: str,
    ) -> list[tuple[int, str]]:
        """Return ordered `(chunk_index, embedding_input_hash)` pairs for an index signature."""
        rows = self._db.execute(
            select(DocumentChunk.chunk_index, DocumentChunk.embedding_input_hash)
            .where(
                DocumentChunk.organization_id == organization_id,
                DocumentChunk.project_id == project_id,
                DocumentChunk.document_version_id == document_version_id,
                DocumentChunk.embedding_model == embedding_model,
                DocumentChunk.embedding_model_revision == embedding_model_revision,
                DocumentChunk.chunker_version == chunker_version,
            )
            .order_by(DocumentChunk.chunk_index.asc())
        ).all()
        return [(int(row[0]), str(row[1])) for row in rows]

    def replace_version_chunks(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        document_version_id: uuid.UUID,
        *,
        embedding_model: str,
        embedding_model_revision: str,
        chunker_version: str,
        chunks: list[DocumentChunk],
    ) -> int:
        """Atomically replace chunks only for the target version/model/revision/chunker key.

        Historical DocumentVersions and chunks created under other models or revisions
        remain intact.
        """
        self._db.execute(
            delete(DocumentChunk).where(
                DocumentChunk.organization_id == organization_id,
                DocumentChunk.project_id == project_id,
                DocumentChunk.document_version_id == document_version_id,
                DocumentChunk.embedding_model == embedding_model,
                DocumentChunk.embedding_model_revision == embedding_model_revision,
                DocumentChunk.chunker_version == chunker_version,
            )
        )
        # Flush the delete before inserting so the unique key never collides on re-index.
        self._db.flush()
        if chunks:
            self._db.add_all(chunks)
            self._db.flush()
        return len(chunks)

    def count_chunks_for_version(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        document_version_id: uuid.UUID,
        *,
        embedding_model: str | None = None,
        embedding_model_revision: str | None = None,
        chunker_version: str | None = None,
    ) -> int:
        """Count chunks scoped strictly to tenant and document version."""
        conditions = [
            DocumentChunk.organization_id == organization_id,
            DocumentChunk.project_id == project_id,
            DocumentChunk.document_version_id == document_version_id,
        ]
        if embedding_model is not None:
            conditions.append(DocumentChunk.embedding_model == embedding_model)
        if embedding_model_revision is not None:
            conditions.append(DocumentChunk.embedding_model_revision == embedding_model_revision)
        if chunker_version is not None:
            conditions.append(DocumentChunk.chunker_version == chunker_version)
        return int(self._db.scalar(select(func.count(DocumentChunk.id)).where(*conditions)) or 0)

    def get_project_indexing_summary(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        embedding_model: str,
        embedding_model_revision: str,
        chunker_version: str,
        repository_id: uuid.UUID | None = None,
    ) -> ProjectIndexingSummary:
        """Return aggregate document and chunk indexing counts without N+1 queries."""
        doc_conditions = [
            Document.organization_id == organization_id,
            Document.project_id == project_id,
            Document.status != DocumentStatus.DELETED.value,
        ]
        if repository_id is not None:
            doc_conditions.append(Document.repository_id == repository_id)

        eligible_count = int(
            self._db.scalar(
                select(func.count(Document.id)).where(
                    *doc_conditions,
                    Document.status.in_(
                        [DocumentStatus.EXTRACTED.value, DocumentStatus.INDEXED.value]
                    ),
                )
            )
            or 0
        )
        failed_count = int(
            self._db.scalar(
                select(func.count(Document.id)).where(
                    *doc_conditions,
                    Document.status == DocumentStatus.FAILED.value,
                )
            )
            or 0
        )

        # Count eligible current versions having >=1 chunk for the active model/chunker signature.
        indexed_versions_subq = (
            select(DocumentChunk.document_version_id)
            .where(
                DocumentChunk.organization_id == organization_id,
                DocumentChunk.project_id == project_id,
                DocumentChunk.embedding_model == embedding_model,
                DocumentChunk.embedding_model_revision == embedding_model_revision,
                DocumentChunk.chunker_version == chunker_version,
            )
            .distinct()
            .subquery()
        )
        indexed_count = int(
            self._db.scalar(
                select(func.count(Document.id))
                .join(
                    DocumentVersion,
                    (DocumentVersion.organization_id == Document.organization_id)
                    & (DocumentVersion.project_id == Document.project_id)
                    & (DocumentVersion.document_id == Document.id),
                )
                .join(
                    indexed_versions_subq,
                    indexed_versions_subq.c.document_version_id == DocumentVersion.id,
                )
                .where(
                    *doc_conditions,
                    Document.status.in_(
                        [DocumentStatus.EXTRACTED.value, DocumentStatus.INDEXED.value]
                    ),
                    DocumentVersion.is_current.is_(True),
                )
            )
            or 0
        )

        chunk_conditions = [
            DocumentChunk.organization_id == organization_id,
            DocumentChunk.project_id == project_id,
            DocumentChunk.embedding_model == embedding_model,
            DocumentChunk.embedding_model_revision == embedding_model_revision,
            DocumentChunk.chunker_version == chunker_version,
        ]
        if repository_id is not None:
            chunk_conditions.append(
                DocumentChunk.document_id.in_(
                    select(Document.id).where(
                        Document.organization_id == organization_id,
                        Document.project_id == project_id,
                        Document.repository_id == repository_id,
                        Document.status != DocumentStatus.DELETED.value,
                    )
                )
            )

        total_chunks = int(
            self._db.scalar(select(func.count(DocumentChunk.id)).where(*chunk_conditions)) or 0
        )

        return ProjectIndexingSummary(
            total_eligible_documents=eligible_count,
            indexed_documents=indexed_count,
            unindexed_documents=max(0, eligible_count - indexed_count),
            failed_documents=failed_count,
            total_chunks=total_chunks,
            active_model=embedding_model,
            active_model_revision=embedding_model_revision,
            active_chunker_version=chunker_version,
        )
