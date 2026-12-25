"""Uploaded document lifecycle, durable extraction worker, and project job workflows."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from celery import Celery
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.ingestion.parsers import (
    DocumentParseError,
    parse_uploaded_document,
    truncate_preview,
    validate_upload_preflight,
)
from app.models.document import (
    Document,
    DocumentSourceType,
    DocumentStatus,
    DocumentVersion,
)
from app.models.ingestion_job import (
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
)
from app.models.integration import IntegrationStatus
from app.models.organization import Organization
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.integration_repository import IntegrationRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.repository_repository import RepositoryRepository
from app.storage import (
    BlobStorageBackend,
    StorageError,
    StorageNotFoundError,
    build_upload_storage_key,
    cleanup_orphaned_project_uploads,
)
from app.workers.dispatcher import dispatch_committed_job_best_effort

logger = logging.getLogger(__name__)


class DocumentServiceError(Exception):
    """Base domain error for document and project job operations."""


class DocumentProjectNotFoundError(DocumentServiceError):
    """Raised when the target project does not exist within the organization."""


class DocumentNotFoundError(DocumentServiceError):
    """Raised when the requested document does not exist within the project."""


class DocumentJobNotFoundError(DocumentServiceError):
    """Raised when the requested ingestion job does not exist within the project."""


class DuplicateDocumentUploadError(DocumentServiceError):
    """Raised when an identical raw binary SHA-256 already exists in the project."""


class DocumentValidationError(DocumentServiceError):
    """Raised when upload validation fails (file too large, unsupported, or malformed)."""

    def __init__(self, code: str, message: str, *, http_status: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


class DocumentConflictError(DocumentServiceError):
    """Raised when deletion or retry conflicts with pinned evidence or lifecycle state."""


class RetryableExtractionTaskError(Exception):
    """Signals Celery to retry document extraction with bounded exponential backoff."""

    def __init__(self, *, code: str, message: str, countdown_seconds: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.countdown_seconds = max(1, countdown_seconds)


@dataclass(frozen=True, slots=True)
class DocumentDetailResult:
    """Loaded document alongside current version and optional truncated preview."""

    document: Document
    current_version: DocumentVersion | None
    preview: str | None = None
    preview_truncated: bool = False


@dataclass(frozen=True, slots=True)
class DocumentExtractionResult:
    """Worker execution summary returned by DocumentExtractionExecutor."""

    outcome: str
    job_id: uuid.UUID
    document_id: uuid.UUID | None = None
    status: str | None = None


def _http_status_for_parse_error(code: str) -> int:
    if code == "file_too_large":
        return 413
    if code == "unsupported_media_type":
        return 415
    return 422


def _compute_retry_backoff(attempt_count: int) -> int:
    return min(5 * (2 ** max(attempt_count - 1, 0)), 300)


class DocumentService:
    """Coordinates uploaded document intake, querying, safe deletion, and job retries."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        storage: BlobStorageBackend,
        celery_client: Celery | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._storage = storage
        self._celery = celery_client
        self._projects = ProjectRepository(db)
        self._documents = DocumentRepository(db)
        self._jobs = IngestionJobRepository(db)
        self._repositories = RepositoryRepository(db)
        self._integrations = IntegrationRepository(db)

    def _require_project(self, organization: Organization, project_id: uuid.UUID) -> uuid.UUID:
        project = self._projects.get_by_id(
            organization_id=organization.id,
            project_id=project_id,
        )
        if project is None:
            raise DocumentProjectNotFoundError("Project not found.")
        return project.id

    def upload_document(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        filename: str,
        raw_bytes: bytes,
        raw_sha256: str | None = None,
        title: str | None = None,
        actor_user_id: uuid.UUID | None = None,
    ) -> tuple[Document, IngestionJob]:
        """Validate, store raw binary safely, commit Document + IngestionJob, and dispatch."""
        verified_project_id = self._require_project(organization, project_id)

        try:
            preflight = validate_upload_preflight(
                filename,
                raw_bytes,
                max_upload_bytes=self._settings.ingestion_max_upload_bytes,
                max_pdf_pages=self._settings.ingestion_max_pdf_pages,
                max_docx_uncompressed_bytes=self._settings.ingestion_max_docx_uncompressed_bytes,
                precomputed_sha256=raw_sha256,
            )
        except DocumentParseError as exc:
            raise DocumentValidationError(
                exc.code,
                exc.message,
                http_status=_http_status_for_parse_error(exc.code),
            ) from exc

        existing = self._documents.find_uploaded_by_raw_sha256(
            organization.id,
            verified_project_id,
            preflight.raw_file_sha256,
        )
        if existing is not None:
            raise DuplicateDocumentUploadError(
                "An identical document file has already been uploaded to this project."
            )

        resolved_title = (
            title.strip() if title and title.strip() else preflight.sanitized_filename
        )[:512]
        doc_id = uuid.uuid4()
        storage_key = build_upload_storage_key(organization.id, verified_project_id, doc_id)

        try:
            self._storage.put_bytes(storage_key, raw_bytes)
        except (StorageError, OSError) as exc:
            logger.error(
                "Failed writing uploaded document blob org_id=%s project_id=%s doc_id=%s",
                organization.id,
                verified_project_id,
                doc_id,
                exc_info=True,
            )
            raise DocumentServiceError("Unable to persist uploaded document securely.") from exc

        try:
            doc = self._documents.create_uploaded_document(
                document_id=doc_id,
                organization_id=organization.id,
                project_id=verified_project_id,
                title=resolved_title,
                file_path=preflight.sanitized_filename,
                mime_type=preflight.mime_type,
                language=preflight.language,
                raw_file_sha256=preflight.raw_file_sha256,
                raw_file_size_bytes=preflight.raw_file_size_bytes,
                raw_storage_key=storage_key,
                created_by_user_id=actor_user_id,
                status=DocumentStatus.PENDING,
            )
            job = self._jobs.create_doc_extract_job(
                organization_id=organization.id,
                project_id=verified_project_id,
                document_id=doc.id,
                triggered_by_user_id=actor_user_id,
                idempotency_key=f"doc-extract:{doc.id}:{uuid.uuid4().hex}",
            )
            self._db.commit()
            self._db.refresh(doc)
            self._db.refresh(job)
        except IntegrityError as exc:
            self._db.rollback()
            self._compensate_delete_blob(storage_key, organization.id, verified_project_id, doc_id)
            orig_text = str(exc.orig) if exc.orig is not None else str(exc)
            if (
                "uq_documents_project_raw_upload_sha256" in orig_text
                or "UniqueViolation" in type(exc.orig).__name__
            ):
                raise DuplicateDocumentUploadError(
                    "An identical document file has already been uploaded to this project."
                ) from exc
            raise
        except Exception:
            self._db.rollback()
            self._compensate_delete_blob(storage_key, organization.id, verified_project_id, doc_id)
            raise

        # Best-effort dispatch after DB commit; broker outage never deletes the uploaded blob.
        dispatch_committed_job_best_effort(
            self._db,
            organization_id=organization.id,
            job_id=job.id,
            settings=self._settings,
            celery_client=self._celery,
        )
        refreshed_job = self._jobs.get_by_id(organization.id, job.id) or job
        refreshed_doc = self._documents.get_by_id(organization.id, doc.id) or doc
        return refreshed_doc, refreshed_job

    def _compensate_delete_blob(
        self,
        storage_key: str,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> None:
        try:
            self._storage.delete(storage_key)
        except (StorageError, OSError):
            logger.warning(
                "Compensating blob cleanup failed; orphan recovery required "
                "org_id=%s project_id=%s doc_id=%s",
                organization_id,
                project_id,
                document_id,
                exc_info=True,
            )

    def list_project_documents(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        source_type: DocumentSourceType | None = None,
        status: DocumentStatus | None = None,
        mime_type: str | None = None,
        search: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[tuple[Document, DocumentVersion | None]], int]:
        """List project documents scoped strictly by organization and project."""
        verified_project_id = self._require_project(organization, project_id)
        return self._documents.list_project_documents_with_current_version(
            organization.id,
            verified_project_id,
            source_type=source_type,
            status=status,
            mime_type=mime_type,
            search=search,
            limit=limit,
            offset=offset,
        )

    def get_document_detail(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        include_preview: bool = False,
    ) -> DocumentDetailResult:
        """Fetch document metadata and optional 4,000-char truncated preview."""
        verified_project_id = self._require_project(organization, project_id)
        pair = self._documents.get_document_with_current_version(
            organization.id,
            verified_project_id,
            document_id,
        )
        if pair is None:
            raise DocumentNotFoundError("Document not found.")

        doc, current_ver = pair
        preview: str | None = None
        preview_truncated = False
        if include_preview and current_ver is not None:
            preview, preview_truncated = truncate_preview(
                current_ver.content_text,
                max_chars=self._settings.ingestion_preview_max_chars,
            )

        return DocumentDetailResult(
            document=doc,
            current_version=current_ver,
            preview=preview,
            preview_truncated=preview_truncated,
        )

    def delete_document(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
    ) -> None:
        """Safely delete an uploaded document while protecting repo files and pinned evidence."""
        verified_project_id = self._require_project(organization, project_id)
        pair = self._documents.get_document_with_current_version(
            organization.id,
            verified_project_id,
            document_id,
            for_update=True,
        )
        if pair is None:
            raise DocumentNotFoundError("Document not found.")

        doc, _ = pair
        if doc.source_type != DocumentSourceType.UPLOADED_DOC.value:
            raise DocumentConflictError(
                "GitHub repository files cannot be deleted individually; unlink or re-sync "
                "the parent repository instead."
            )

        if self._documents.has_pinned_versions(organization.id, doc.id):
            raise DocumentConflictError(
                "Document has pinned historical versions referenced by investigation evidence "
                "and cannot be deleted."
            )

        storage_key = doc.raw_storage_key
        self._documents.delete_document(doc)
        self._db.commit()

        if storage_key:
            try:
                self._storage.delete(storage_key)
            except (StorageError, OSError):
                logger.warning(
                    "Post-commit uploaded blob deletion failed; recoverable via orphan cleanup "
                    "org_id=%s project_id=%s doc_id=%s",
                    organization.id,
                    verified_project_id,
                    document_id,
                    exc_info=True,
                )

        logger.info(
            "Deleted uploaded document id=%s project_id=%s org_id=%s by user_id=%s",
            document_id,
            verified_project_id,
            organization.id,
            actor_user_id,
        )

    def reconcile_project_orphaned_uploads(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        min_age_seconds: float = 0.0,
    ) -> int:
        """Idempotently prune uploaded blobs in a project no longer tracked in PostgreSQL."""
        active_keys = self._documents.list_active_upload_storage_keys(organization_id, project_id)
        return cleanup_orphaned_project_uploads(
            self._storage,
            organization_id=organization_id,
            project_id=project_id,
            active_storage_keys=active_keys,
            min_age_seconds=min_age_seconds,
        )

    def list_project_ingestion_jobs(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        job_type: IngestionJobType | None = None,
        status: IngestionJobStatus | None = None,
        repository_id: uuid.UUID | None = None,
        document_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[IngestionJob], int]:
        """List ingestion jobs scoped strictly to organization and project."""
        verified_project_id = self._require_project(organization, project_id)
        return self._jobs.list_project_jobs_paginated(
            organization.id,
            verified_project_id,
            job_type=job_type,
            status=status,
            repository_id=repository_id,
            document_id=document_id,
            limit=limit,
            offset=offset,
        )

    def get_project_ingestion_job(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> IngestionJob:
        """Retrieve a single ingestion job strictly scoped by organization and project."""
        verified_project_id = self._require_project(organization, project_id)
        job = self._jobs.get_by_id(
            organization.id,
            job_id,
            project_id=verified_project_id,
        )
        if job is None:
            raise DocumentJobNotFoundError("Ingestion job not found.")
        return job

    def retry_project_ingestion_job(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
    ) -> IngestionJob:
        """Reset an eligible failed or partial ingestion job cleanly for re-dispatch."""
        verified_project_id = self._require_project(organization, project_id)
        peek = self._jobs.get_by_id(
            organization.id,
            job_id,
            project_id=verified_project_id,
        )
        if peek is None:
            raise DocumentJobNotFoundError("Ingestion job not found.")

        if peek.job_type == IngestionJobType.REPO_SYNC.value:
            # Canonical lock order: Repository -> ActionProposal -> IngestionJob -> Snapshot.
            if peek.repository_id is None:
                raise DocumentConflictError("Repository sync job target is missing.")
            repo = self._repositories.get_by_project_and_id(
                organization.id,
                verified_project_id,
                peek.repository_id,
                for_update=True,
            )
            if repo is None:
                self._db.rollback()
                raise DocumentConflictError("Target repository no longer exists.")
            integ = (
                self._integrations.get_by_org_and_id(organization.id, repo.integration_id)
                if repo.integration_id is not None
                else None
            )
            if integ is None or integ.status in {
                IntegrationStatus.REVOKED.value,
                IntegrationStatus.SUSPENDED.value,
            }:
                self._db.rollback()
                raise DocumentConflictError(
                    "Repository GitHub integration is unavailable for retry."
                )
            existing_active = self._jobs.get_active_repo_sync_job(
                organization.id,
                repo.id,
                project_id=verified_project_id,
            )
            if existing_active is not None:
                self._db.rollback()
                if existing_active.id == job_id:
                    raise DocumentConflictError(
                        f"Ingestion job in status '{existing_active.status}' cannot be retried; "
                        "only failed or partial jobs can be retried."
                    )
                raise DocumentConflictError(
                    "A repository synchronization job is already queued or running."
                )
        else:
            # Lock parent Project row before mutating/checking knowledge_index overlaps.
            from app.models.project import Project

            self._db.scalar(
                select(Project)
                .where(
                    Project.organization_id == organization.id,
                    Project.id == verified_project_id,
                )
                .with_for_update()
            )

        outcome, job = self._jobs.reset_job_for_manual_retry(
            organization.id,
            verified_project_id,
            job_id,
        )
        if outcome == "not_found" or job is None:
            self._db.rollback()
            raise DocumentJobNotFoundError("Ingestion job not found.")
        if outcome == "invalid_state":
            self._db.rollback()
            raise DocumentConflictError(
                f"Ingestion job in status '{job.status}' cannot be retried; only failed or "
                "partial jobs can be retried."
            )

        if job.job_type == IngestionJobType.DOC_EXTRACT.value:
            if job.document_id is None:
                self._db.rollback()
                raise DocumentConflictError("Document extraction job target is missing.")
            doc = self._documents.get_by_id(
                organization.id,
                job.document_id,
                project_id=verified_project_id,
            )
            if doc is None:
                self._db.rollback()
                raise DocumentNotFoundError("Target document no longer exists.")
            doc.status = DocumentStatus.PENDING.value
            doc.error_code = None
            doc.error_message = None
        elif job.job_type == IngestionJobType.REPO_SYNC.value:
            if job.repository_id is None:
                self._db.rollback()
                raise DocumentConflictError("Repository sync job target is missing.")
            repo = self._repositories.get_by_project_and_id(
                organization.id,
                verified_project_id,
                job.repository_id,
            )
            if repo is None:
                self._db.rollback()
                raise DocumentConflictError("Target repository no longer exists.")
            integ = (
                self._integrations.get_by_org_and_id(organization.id, repo.integration_id)
                if repo.integration_id is not None
                else None
            )
            if integ is None or integ.status in {
                IntegrationStatus.REVOKED.value,
                IntegrationStatus.SUSPENDED.value,
            }:
                self._db.rollback()
                raise DocumentConflictError(
                    "Repository GitHub integration is unavailable for retry."
                )
        elif job.job_type == IngestionJobType.KNOWLEDGE_INDEX.value:
            doc_repo_id: uuid.UUID | None = None
            if job.document_id is not None:
                doc = self._documents.get_by_id(
                    organization.id,
                    job.document_id,
                    project_id=verified_project_id,
                )
                if doc is None or doc.status == DocumentStatus.DELETED.value:
                    self._db.rollback()
                    raise DocumentNotFoundError("Target document no longer exists.")
                doc_repo_id = doc.repository_id
            if job.repository_id is not None:
                repo = self._repositories.get_by_project_and_id(
                    organization.id,
                    verified_project_id,
                    job.repository_id,
                )
                if repo is None:
                    self._db.rollback()
                    raise DocumentConflictError("Target repository no longer exists.")
            overlapping = self._jobs.find_overlapping_knowledge_index_jobs(
                organization.id,
                verified_project_id,
                repository_id=job.repository_id,
                document_id=job.document_id,
                document_repository_id=doc_repo_id,
                exclude_job_id=job.id,
            )
            if overlapping:
                self._db.rollback()
                raise DocumentConflictError(
                    "An overlapping knowledge indexing job is already active for this target."
                )

        try:
            self._db.commit()
            self._db.refresh(job)
        except IntegrityError as exc:
            self._db.rollback()
            raise DocumentConflictError(
                "Another active ingestion job already exists for this resource."
            ) from exc

        dispatch_committed_job_best_effort(
            self._db,
            organization_id=organization.id,
            job_id=job.id,
            settings=self._settings,
            celery_client=self._celery,
        )
        logger.info(
            "Requeued ingestion job id=%s project_id=%s org_id=%s by user_id=%s",
            job.id,
            verified_project_id,
            organization.id,
            actor_user_id,
        )
        return self._jobs.get_by_id(organization.id, job.id) or job


class DocumentExtractionExecutor:
    """Idempotent Celery worker pipeline executing PostgreSQL doc_extract jobs."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
        storage: BlobStorageBackend,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._storage = storage

    def _fail_permanent(
        self,
        *,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        document_id: uuid.UUID | None,
        error_code: str,
        error_message: str,
    ) -> DocumentExtractionResult:
        now = datetime.now(UTC)
        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            job = jobs.mark_terminal(
                organization_id,
                job_id,
                status=IngestionJobStatus.FAILED,
                total_items=1,
                processed_items=0,
                skipped_items=0,
                failed_items=1,
                error_code=error_code,
                error_message=error_message,
                completed_at=now,
            )
            if document_id is not None:
                doc = DocumentRepository(db).get_by_id(organization_id, document_id)
                if doc is not None:
                    doc.status = DocumentStatus.FAILED.value
                    doc.error_code = error_code
                    doc.error_message = error_message
            db.commit()
            return DocumentExtractionResult(
                outcome="failed",
                job_id=job_id,
                document_id=document_id,
                status=job.status if job else IngestionJobStatus.FAILED.value,
            )

    def _handle_transient_error(
        self,
        *,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        document_id: uuid.UUID,
        error_code: str,
        error_message: str,
        exc: Exception,
        queued_via_celery: bool,
    ) -> DocumentExtractionResult:
        now = datetime.now(UTC)
        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            job = jobs.get_by_id(organization_id, job_id)
            if job is None:
                return DocumentExtractionResult(outcome="missing", job_id=job_id)

            if job.attempt_count < job.max_attempts:
                delay_seconds = _compute_retry_backoff(job.attempt_count)
                jobs.schedule_retry(
                    organization_id,
                    job_id,
                    delay_seconds=delay_seconds,
                    error_code=error_code,
                    error_message=error_message,
                    now=now,
                    queued_via_celery=queued_via_celery,
                )
                db.commit()
                raise RetryableExtractionTaskError(
                    code=error_code,
                    message=error_message,
                    countdown_seconds=delay_seconds,
                ) from exc

            jobs.mark_terminal(
                organization_id,
                job_id,
                status=IngestionJobStatus.FAILED,
                total_items=1,
                processed_items=0,
                skipped_items=0,
                failed_items=1,
                error_code="retry_exhausted",
                error_message=error_message,
                completed_at=now,
            )
            doc = DocumentRepository(db).get_by_id(organization_id, document_id)
            if doc is not None:
                doc.status = DocumentStatus.FAILED.value
                doc.error_code = "retry_exhausted"
                doc.error_message = error_message
            db.commit()
            return DocumentExtractionResult(
                outcome="failed",
                job_id=job_id,
                document_id=document_id,
                status=IngestionJobStatus.FAILED.value,
            )

    def execute_extraction_job(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        celery_task_id: str | None = None,
        queued_via_celery: bool = True,
    ) -> DocumentExtractionResult:
        """Execute an authoritative PostgreSQL doc_extract job idempotently."""
        now = datetime.now(UTC)

        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            claim_state, job = jobs.claim_for_running(
                organization_id,
                job_id,
                celery_task_id=celery_task_id,
                now=now,
                stale_timeout_seconds=self._settings.ingestion_stale_job_timeout_seconds,
            )
            if claim_state == "missing" or job is None:
                db.commit()
                return DocumentExtractionResult(outcome="missing", job_id=job_id)

            if claim_state in {"already_terminal", "already_running"}:
                db.commit()
                return DocumentExtractionResult(
                    outcome=claim_state,
                    job_id=job_id,
                    document_id=job.document_id,
                    status=job.status,
                )

            if claim_state == "retry_exhausted":
                if job.document_id is not None:
                    doc = DocumentRepository(db).get_by_id(organization_id, job.document_id)
                    if doc is not None:
                        doc.status = DocumentStatus.FAILED.value
                        doc.error_code = "retry_exhausted"
                        doc.error_message = job.error_message
                db.commit()
                return DocumentExtractionResult(
                    outcome="retry_exhausted",
                    job_id=job_id,
                    document_id=job.document_id,
                    status=job.status,
                )

            document_id = job.document_id
            project_id = job.project_id
            if document_id is None:
                db.commit()
                return self._fail_permanent(
                    organization_id=organization_id,
                    job_id=job_id,
                    document_id=None,
                    error_code="invalid_job_target",
                    error_message="Document target is missing from extraction job.",
                )

            doc = DocumentRepository(db).get_by_id(
                organization_id,
                document_id,
                project_id=project_id,
            )
            if doc is None:
                jobs.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.CANCELLED,
                    error_code="document_deleted",
                    error_message="Document was deleted before extraction started.",
                    completed_at=now,
                )
                db.commit()
                return DocumentExtractionResult(
                    outcome="cancelled",
                    job_id=job_id,
                    document_id=document_id,
                    status=IngestionJobStatus.CANCELLED.value,
                )

            if doc.source_type != DocumentSourceType.UPLOADED_DOC.value or not doc.raw_storage_key:
                db.commit()
                return self._fail_permanent(
                    organization_id=organization_id,
                    job_id=job_id,
                    document_id=document_id,
                    error_code="invalid_document_source",
                    error_message="Document does not reference a stored uploaded file.",
                )

            doc.status = DocumentStatus.PROCESSING.value
            doc.error_code = None
            doc.error_message = None
            jobs.update_progress_heartbeat(
                organization_id,
                job_id,
                total_items=1,
                processed_items=0,
                skipped_items=0,
                failed_items=0,
                now=now,
            )
            storage_key = doc.raw_storage_key
            filename = doc.file_path
            db.commit()

        # Step 2: Load uploaded binary from blob storage (never log raw paths or contents).
        try:
            raw_bytes = self._storage.get_bytes(storage_key)
        except StorageNotFoundError:
            # Check if document was deleted while worker was starting; cancel cleanly if so.
            with self._session_factory() as db:
                if DocumentRepository(db).get_by_id(organization_id, document_id) is None:
                    db.commit()
                    return DocumentExtractionResult(
                        outcome="cancelled",
                        job_id=job_id,
                        document_id=document_id,
                    )
            return self._fail_permanent(
                organization_id=organization_id,
                job_id=job_id,
                document_id=document_id,
                error_code="stored_blob_missing",
                error_message="Uploaded document payload could not be located in storage.",
            )
        except (StorageError, OSError) as exc:
            return self._handle_transient_error(
                organization_id=organization_id,
                job_id=job_id,
                document_id=document_id,
                error_code="storage_temporarily_unavailable",
                error_message="Document storage is temporarily unavailable; retrying.",
                exc=exc,
                queued_via_celery=queued_via_celery,
            )

        # Step 3: Revalidate and extract normalized UTF-8 text via Milestone 1 parsers.
        try:
            parsed = parse_uploaded_document(
                filename,
                raw_bytes,
                max_upload_bytes=self._settings.ingestion_max_upload_bytes,
                max_pdf_pages=self._settings.ingestion_max_pdf_pages,
                max_docx_uncompressed_bytes=self._settings.ingestion_max_docx_uncompressed_bytes,
            )
        except DocumentParseError as exc:
            return self._fail_permanent(
                organization_id=organization_id,
                job_id=job_id,
                document_id=document_id,
                error_code=exc.code,
                error_message=exc.message,
            )

        # Step 4: Verify document & job still exist, persist immutable DocumentVersion cleanly.
        completed_at = datetime.now(UTC)
        try:
            with self._session_factory() as db:
                doc = db.scalar(
                    select(Document)
                    .where(
                        Document.organization_id == organization_id,
                        Document.project_id == project_id,
                        Document.id == document_id,
                    )
                    .with_for_update()
                )
                job = db.scalar(
                    select(IngestionJob)
                    .where(
                        IngestionJob.organization_id == organization_id,
                        IngestionJob.id == job_id,
                    )
                    .with_for_update()
                )
                if doc is None or job is None or job.status != IngestionJobStatus.RUNNING.value:
                    db.rollback()
                    return DocumentExtractionResult(
                        outcome="cancelled",
                        job_id=job_id,
                        document_id=document_id,
                    )

                doc_repo = DocumentRepository(db)
                current_ver = doc_repo.get_current_version(organization_id, doc.id)
                if current_ver is None or current_ver.content_hash != parsed.content_hash:
                    doc_repo.add_new_version(
                        organization_id=organization_id,
                        project_id=project_id,
                        document_id=doc.id,
                        content_hash=parsed.content_hash,
                        content_text=parsed.content_text,
                        size_bytes=parsed.size_bytes,
                        line_count=parsed.line_count,
                        page_count=parsed.page_count,
                    )

                doc.status = DocumentStatus.EXTRACTED.value
                doc.language = parsed.language
                doc.mime_type = parsed.mime_type
                doc.error_code = None
                doc.error_message = None

                IngestionJobRepository(db).mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.COMPLETED,
                    total_items=1,
                    processed_items=1,
                    skipped_items=0,
                    failed_items=0,
                    completed_at=completed_at,
                )
                db.commit()
        except IntegrityError:
            # Document was deleted concurrently; abort without recreating.
            return DocumentExtractionResult(
                outcome="cancelled",
                job_id=job_id,
                document_id=document_id,
            )
        except SQLAlchemyError as exc:
            return self._handle_transient_error(
                organization_id=organization_id,
                job_id=job_id,
                document_id=document_id,
                error_code="database_temporarily_unavailable",
                error_message="Database error while saving extracted content; retrying.",
                exc=exc,
                queued_via_celery=queued_via_celery,
            )

        logger.info(
            "Completed document extraction job_id=%s doc_id=%s lines=%d",
            job_id,
            document_id,
            parsed.line_count,
        )
        return DocumentExtractionResult(
            outcome="completed",
            job_id=job_id,
            document_id=document_id,
            status=IngestionJobStatus.COMPLETED.value,
        )
