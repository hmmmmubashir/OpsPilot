"""Tenant-scoped SQLAlchemy 2 repository for Document and DocumentVersion records."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.ingestion.parsers import DEFAULT_PREVIEW_MAX_CHARS, truncate_preview
from app.models.document import (
    Document,
    DocumentSourceType,
    DocumentStatus,
    DocumentVersion,
)


@dataclass(frozen=True, slots=True)
class DocumentPreviewData:
    """Sanitized document preview payload excluding internal storage paths."""

    document_id: uuid.UUID
    version_id: uuid.UUID
    version_number: int
    title: str
    file_path: str
    mime_type: str
    language: str | None
    status: str
    content_hash: str
    commit_sha: str | None
    preview: str
    truncated: bool


class DocumentRepository:
    """Data-access layer for tenant-scoped documents and immutable content versions."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_id(
        self,
        organization_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        project_id: uuid.UUID | None = None,
    ) -> Document | None:
        """Retrieve a document strictly scoped by organization_id (and optional project_id)."""
        stmt = select(Document).where(
            Document.organization_id == organization_id,
            Document.id == document_id,
        )
        if project_id is not None:
            stmt = stmt.where(Document.project_id == project_id)
        return self._db.scalar(stmt)

    def get_repo_file(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        file_path: str,
    ) -> Document | None:
        """Look up a repository source file document by tenant, repository, and path."""
        stmt = select(Document).where(
            Document.organization_id == organization_id,
            Document.project_id == project_id,
            Document.repository_id == repository_id,
            Document.source_type == DocumentSourceType.REPO_FILE.value,
            Document.file_path == file_path,
        )
        return self._db.scalar(stmt)

    def find_uploaded_by_raw_sha256(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        raw_file_sha256: str,
    ) -> Document | None:
        """Check whether an uploaded binary with this SHA-256 already exists in the project."""
        stmt = select(Document).where(
            Document.organization_id == organization_id,
            Document.project_id == project_id,
            Document.source_type == DocumentSourceType.UPLOADED_DOC.value,
            Document.raw_file_sha256 == raw_file_sha256,
        )
        return self._db.scalar(stmt)

    def list_project_documents(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        source_type: DocumentSourceType | None = None,
        status: DocumentStatus | None = None,
        repository_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Document]:
        """List documents within an organization project."""
        stmt = select(Document).where(
            Document.organization_id == organization_id,
            Document.project_id == project_id,
        )
        if source_type is not None:
            stmt = stmt.where(Document.source_type == source_type.value)
        if status is not None:
            stmt = stmt.where(Document.status == status.value)
        if repository_id is not None:
            stmt = stmt.where(Document.repository_id == repository_id)
        stmt = stmt.order_by(Document.updated_at.desc(), Document.id.asc()).limit(limit).offset(
            offset
        )
        return list(self._db.scalars(stmt).all())

    def list_active_upload_storage_keys(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
    ) -> set[str]:
        """Return all non-null raw_storage_key values currently referenced in a project."""
        stmt = select(Document.raw_storage_key).where(
            Document.organization_id == organization_id,
            Document.project_id == project_id,
            Document.source_type == DocumentSourceType.UPLOADED_DOC.value,
            Document.raw_storage_key.is_not(None),
        )
        return {key for key in self._db.scalars(stmt).all() if key is not None}

    def create_uploaded_document(
        self,
        *,
        document_id: uuid.UUID | None = None,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        title: str,
        file_path: str,
        mime_type: str,
        language: str | None,
        raw_file_sha256: str,
        raw_storage_key: str,
        raw_file_size_bytes: int | None = None,
        created_by_user_id: uuid.UUID | None = None,
        status: DocumentStatus = DocumentStatus.PENDING,
    ) -> Document:
        """Persist a new uploaded Document record (caller commits or catches IntegrityError)."""
        doc = Document(
            id=document_id or uuid.uuid4(),
            organization_id=organization_id,
            project_id=project_id,
            repository_id=None,
            source_type=DocumentSourceType.UPLOADED_DOC.value,
            title=title,
            file_path=file_path,
            mime_type=mime_type,
            language=language,
            raw_file_sha256=raw_file_sha256,
            raw_file_size_bytes=raw_file_size_bytes,
            raw_storage_key=raw_storage_key,
            status=status.value,
            created_by_user_id=created_by_user_id,
        )
        self._db.add(doc)
        self._db.flush()
        return doc

    def upsert_repo_file(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        file_path: str,
        title: str,
        mime_type: str,
        language: str | None,
        commit_sha: str,
        status: DocumentStatus = DocumentStatus.EXTRACTED,
        created_by_user_id: uuid.UUID | None = None,
    ) -> Document:
        """Create or update a repository source Document without discarding version history."""
        existing = self.get_repo_file(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            file_path=file_path,
        )
        if existing is not None:
            existing.title = title
            existing.mime_type = mime_type
            existing.language = language
            existing.last_commit_sha = commit_sha
            existing.status = status.value
            existing.error_code = None
            existing.error_message = None
            self._db.flush()
            return existing

        doc = Document(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            source_type=DocumentSourceType.REPO_FILE.value,
            title=title,
            file_path=file_path,
            mime_type=mime_type,
            language=language,
            raw_file_sha256=None,
            raw_storage_key=None,
            status=status.value,
            last_commit_sha=commit_sha,
            created_by_user_id=created_by_user_id,
        )
        self._db.add(doc)
        self._db.flush()
        return doc

    def get_current_version(
        self,
        organization_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> DocumentVersion | None:
        """Fetch the active current DocumentVersion for a tenant-scoped document."""
        stmt = select(DocumentVersion).where(
            DocumentVersion.organization_id == organization_id,
            DocumentVersion.document_id == document_id,
            DocumentVersion.is_current.is_(True),
        )
        return self._db.scalar(stmt)

    def get_version_by_commit(
        self,
        organization_id: uuid.UUID,
        document_id: uuid.UUID,
        commit_sha: str,
    ) -> DocumentVersion | None:
        """Retrieve a historical or current DocumentVersion observed at a given commit SHA."""
        stmt = (
            select(DocumentVersion)
            .where(
                DocumentVersion.organization_id == organization_id,
                DocumentVersion.document_id == document_id,
                or_(
                    DocumentVersion.commit_sha == commit_sha,
                    DocumentVersion.last_seen_commit_sha == commit_sha,
                ),
            )
            .order_by(DocumentVersion.version_number.desc())
            .limit(1)
        )
        return self._db.scalar(stmt)

    def list_versions(
        self,
        organization_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> list[DocumentVersion]:
        """List all retained versions for a tenant-scoped document newest first."""
        stmt = (
            select(DocumentVersion)
            .where(
                DocumentVersion.organization_id == organization_id,
                DocumentVersion.document_id == document_id,
            )
            .order_by(DocumentVersion.version_number.desc())
        )
        return list(self._db.scalars(stmt).all())

    def mark_version_seen_at_commit(
        self,
        organization_id: uuid.UUID,
        version_id: uuid.UUID,
        commit_sha: str,
    ) -> DocumentVersion | None:
        """Record that an unchanged current version was verified at a newer commit SHA."""
        version = self._db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.organization_id == organization_id,
                DocumentVersion.id == version_id,
            )
        )
        if version is None:
            return None
        version.last_seen_commit_sha = commit_sha
        self._db.flush()
        return version

    def add_new_version(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        content_hash: str,
        content_text: str,
        size_bytes: int,
        line_count: int | None = None,
        page_count: int | None = None,
        git_blob_sha: str | None = None,
        commit_sha: str | None = None,
        last_seen_commit_sha: str | None = None,
        is_pinned: bool = False,
    ) -> DocumentVersion:
        """Atomically promote a new immutable DocumentVersion as current."""
        # Lock parent Document row so concurrent version allocations serialize cleanly.
        doc = self._db.scalar(
            select(Document)
            .where(
                Document.organization_id == organization_id,
                Document.project_id == project_id,
                Document.id == document_id,
            )
            .with_for_update()
        )
        if doc is None:
            raise ValueError("Target document not found in tenant/project scope.")

        max_version = self._db.scalar(
            select(func.coalesce(func.max(DocumentVersion.version_number), 0)).where(
                DocumentVersion.organization_id == organization_id,
                DocumentVersion.document_id == document_id,
            )
        )
        next_version_number = int(max_version or 0) + 1

        # Clear existing is_current BEFORE inserting the new row to satisfy partial unique index.
        self._db.execute(
            update(DocumentVersion)
            .where(
                DocumentVersion.organization_id == organization_id,
                DocumentVersion.document_id == document_id,
                DocumentVersion.is_current.is_(True),
            )
            .values(is_current=False)
        )
        self._db.flush()

        version = DocumentVersion(
            organization_id=organization_id,
            project_id=project_id,
            document_id=document_id,
            version_number=next_version_number,
            content_hash=content_hash,
            git_blob_sha=git_blob_sha,
            commit_sha=commit_sha,
            last_seen_commit_sha=last_seen_commit_sha or commit_sha,
            size_bytes=size_bytes,
            line_count=line_count,
            page_count=page_count,
            content_text=content_text,
            is_current=True,
            is_pinned=is_pinned,
        )
        self._db.add(version)
        self._db.flush()
        return version

    def prune_unpinned_versions(
        self,
        organization_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        retention_limit: int,
    ) -> int:
        """Delete oldest non-current, unpinned DocumentVersions exceeding retention_limit."""
        if retention_limit < 1:
            raise ValueError("retention_limit must be at least 1.")

        from sqlalchemy import exists

        from app.models.oske import RepositorySnapshotFile

        unpinned_non_current_ids = list(
            self._db.scalars(
                select(DocumentVersion.id)
                .where(
                    DocumentVersion.organization_id == organization_id,
                    DocumentVersion.document_id == document_id,
                    DocumentVersion.is_current.is_(False),
                    DocumentVersion.is_pinned.is_(False),
                    ~exists(
                        select(RepositorySnapshotFile.id).where(
                            RepositorySnapshotFile.organization_id == organization_id,
                            RepositorySnapshotFile.document_version_id == DocumentVersion.id,
                        )
                    ),
                )
                .order_by(DocumentVersion.version_number.desc())
            ).all()
        )

        # Keep up to (retention_limit - 1) historical unpinned versions alongside current.
        keep_historical = max(retention_limit - 1, 0)
        ids_to_delete = unpinned_non_current_ids[keep_historical:]
        if not ids_to_delete:
            return 0

        result = self._db.execute(
            delete(DocumentVersion).where(
                DocumentVersion.organization_id == organization_id,
                DocumentVersion.id.in_(ids_to_delete),
            )
        )
        self._db.flush()
        return int(result.rowcount or 0)

    def get_document_preview(
        self,
        organization_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        project_id: uuid.UUID | None = None,
        max_chars: int = DEFAULT_PREVIEW_MAX_CHARS,
    ) -> DocumentPreviewData | None:
        """Return bounded content preview for the current version without exposing storage keys."""
        doc = self.get_by_id(organization_id, document_id, project_id=project_id)
        if doc is None:
            return None

        current_version = self.get_current_version(organization_id, document_id)
        if current_version is None:
            return None

        snippet, truncated = truncate_preview(current_version.content_text, max_chars=max_chars)
        return DocumentPreviewData(
            document_id=doc.id,
            version_id=current_version.id,
            version_number=current_version.version_number,
            title=doc.title,
            file_path=doc.file_path,
            mime_type=doc.mime_type,
            language=doc.language,
            status=doc.status,
            content_hash=current_version.content_hash,
            commit_sha=current_version.commit_sha,
            preview=snippet,
            truncated=truncated,
        )

    def get_repo_file_map_with_current_versions(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
    ) -> dict[str, tuple[Document, DocumentVersion | None]]:
        """Bulk-load all repository Documents paired with their current DocumentVersion."""
        stmt = (
            select(Document, DocumentVersion)
            .outerjoin(
                DocumentVersion,
                and_(
                    DocumentVersion.organization_id == Document.organization_id,
                    DocumentVersion.document_id == Document.id,
                    DocumentVersion.is_current.is_(True),
                ),
            )
            .where(
                Document.organization_id == organization_id,
                Document.project_id == project_id,
                Document.repository_id == repository_id,
                Document.source_type == DocumentSourceType.REPO_FILE.value,
            )
        )
        rows = self._db.execute(stmt).all()
        return {doc.file_path: (doc, version) for doc, version in rows}

    def list_repo_files_with_current_version(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        status: DocumentStatus | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[tuple[Document, DocumentVersion | None]], int]:
        """List synced repository file metadata joined with current version (zero N+1)."""
        conditions = [
            Document.organization_id == organization_id,
            Document.project_id == project_id,
            Document.repository_id == repository_id,
            Document.source_type == DocumentSourceType.REPO_FILE.value,
        ]
        if status is not None:
            conditions.append(Document.status == status.value)
        if search is not None and search.strip():
            escaped = (
                search.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            conditions.append(
                or_(
                    Document.file_path.ilike(pattern, escape="\\"),
                    Document.language.ilike(pattern, escape="\\"),
                )
            )

        total = int(self._db.scalar(select(func.count(Document.id)).where(*conditions)) or 0)
        stmt = (
            select(Document, DocumentVersion)
            .outerjoin(
                DocumentVersion,
                and_(
                    DocumentVersion.organization_id == Document.organization_id,
                    DocumentVersion.document_id == Document.id,
                    DocumentVersion.is_current.is_(True),
                ),
            )
            .where(*conditions)
            .order_by(Document.file_path.asc(), Document.id.asc())
            .limit(limit)
            .offset(offset)
        )
        rows = [(doc, version) for doc, version in self._db.execute(stmt).all()]
        return rows, total

    def mark_repo_files_deleted(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        missing_paths: set[str],
    ) -> int:
        """Mark removed repository files deleted while preserving historical versions."""
        if not missing_paths:
            return 0
        result = self._db.execute(
            update(Document)
            .where(
                Document.organization_id == organization_id,
                Document.project_id == project_id,
                Document.repository_id == repository_id,
                Document.source_type == DocumentSourceType.REPO_FILE.value,
                Document.status != DocumentStatus.DELETED.value,
                Document.file_path.in_(missing_paths),
            )
            .values(status=DocumentStatus.DELETED.value)
        )
        self._db.flush()
        return int(result.rowcount or 0)

    def list_project_documents_with_current_version(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        source_type: DocumentSourceType | None = None,
        status: DocumentStatus | None = None,
        mime_type: str | None = None,
        search: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[tuple[Document, DocumentVersion | None]], int]:
        """List project documents joined with current DocumentVersion (zero N+1)."""
        conditions = [
            Document.organization_id == organization_id,
            Document.project_id == project_id,
        ]
        if source_type is not None:
            conditions.append(Document.source_type == source_type.value)
        if status is not None:
            conditions.append(Document.status == status.value)
        if mime_type is not None and mime_type.strip():
            conditions.append(Document.mime_type == mime_type.strip())
        if search is not None and search.strip():
            escaped = (
                search.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            conditions.append(
                or_(
                    Document.title.ilike(pattern, escape="\\"),
                    Document.file_path.ilike(pattern, escape="\\"),
                )
            )

        total = int(self._db.scalar(select(func.count(Document.id)).where(*conditions)) or 0)
        stmt = (
            select(Document, DocumentVersion)
            .outerjoin(
                DocumentVersion,
                and_(
                    DocumentVersion.organization_id == Document.organization_id,
                    DocumentVersion.document_id == Document.id,
                    DocumentVersion.is_current.is_(True),
                ),
            )
            .where(*conditions)
            .order_by(Document.created_at.desc(), Document.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = [(doc, version) for doc, version in self._db.execute(stmt).all()]
        return rows, total

    def get_document_with_current_version(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> tuple[Document, DocumentVersion | None] | None:
        """Fetch a document scoped by org and project alongside its current version."""
        doc_stmt = select(Document).where(
            Document.organization_id == organization_id,
            Document.project_id == project_id,
            Document.id == document_id,
        )
        if for_update:
            doc_stmt = doc_stmt.with_for_update()
        doc = self._db.scalar(doc_stmt)
        if doc is None:
            return None
        current_version = self.get_current_version(organization_id, doc.id)
        return doc, current_version

    def has_pinned_versions(
        self,
        organization_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> bool:
        """Return True if any historical version of this document is pinned by evidence."""
        stmt = (
            select(DocumentVersion.id)
            .where(
                DocumentVersion.organization_id == organization_id,
                DocumentVersion.document_id == document_id,
                DocumentVersion.is_pinned.is_(True),
            )
            .limit(1)
        )
        return self._db.scalar(stmt) is not None

    def delete_document(self, document: Document) -> None:
        """Delete a Document inside the active transaction."""
        self._db.delete(document)
        self._db.flush()
