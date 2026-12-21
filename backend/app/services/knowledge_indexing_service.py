"""Knowledge indexing orchestration service and idempotent pgvector worker executor."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from celery import Celery
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai.rag.chunking import (
    ChunkDraft,
    ChunkerRegistry,
    ChunkingConfig,
    ChunkInput,
    build_default_chunker_registry,
)
from app.ai.rag.embeddings import (
    CanonicalEmbeddingInput,
    EmbeddingDimensionMismatchError,
    EmbeddingProvider,
    EmbeddingProviderUnavailableError,
    EmbeddingTimeoutError,
    EmbeddingValidationError,
    build_document_embedding_input,
    build_embedding_provider,
)
from app.core.config import Settings
from app.models.document import Document, DocumentStatus, DocumentVersion
from app.models.document_chunk import DocumentChunk
from app.models.ingestion_job import IngestionJob, IngestionJobStatus, IngestionJobType
from app.models.organization import Organization
from app.models.project import Project
from app.models.repository import Repository
from app.repositories.document_chunk_repository import (
    DocumentChunkRepository,
    ProjectIndexingSummary,
)
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.repository_repository import RepositoryRepository
from app.workers.dispatcher import dispatch_committed_job_best_effort

logger = logging.getLogger(__name__)


class KnowledgeIndexingError(Exception):
    """Base error raised by knowledge indexing API workflows."""


class KnowledgeProjectNotFoundError(KnowledgeIndexingError):
    """Raised when the project does not exist inside the authorized organization."""


class KnowledgeRepositoryNotFoundError(KnowledgeIndexingError):
    """Raised when the repository does not exist inside the authorized project."""


class KnowledgeDocumentNotFoundError(KnowledgeIndexingError):
    """Raised when the document does not exist inside the authorized project."""


class KnowledgeJobNotFoundError(KnowledgeIndexingError):
    """Raised when the indexing job does not exist inside the authorized project."""


class KnowledgeConflictError(KnowledgeIndexingError):
    """Raised on conflicting active jobs or ineligible target document/job states."""


class RetryableIndexingTaskError(RuntimeError):
    """Raised to signal Celery retry after transient failure state was committed in PostgreSQL."""

    def __init__(self, message: str, *, delay_seconds: int) -> None:
        super().__init__(message)
        self.delay_seconds = delay_seconds


@dataclass(frozen=True, slots=True)
class KnowledgeIndexingResult:
    """Execution outcome returned by KnowledgeIndexingExecutor."""

    outcome: str
    job_id: uuid.UUID
    status: str | None = None
    total_items: int = 0
    processed_items: int = 0
    skipped_items: int = 0
    failed_items: int = 0
    chunks_written: int = 0
    error_code: str | None = None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _retry_delay_seconds(attempt_count: int) -> int:
    return min(300, max(5, 15 * (2 ** max(0, attempt_count - 1))))


def _sanitize_error_message(raw_message: str, *, limit: int = 400) -> str:
    cleaned = " ".join(raw_message.split())
    if len(cleaned) <= limit:
        return cleaned
    return f"{cleaned[: limit - 3].rstrip()}..."


class KnowledgeIndexingService:
    """API-layer orchestration service for tenant-scoped knowledge indexing triggers & status."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings,
        celery_client: Celery | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._celery = celery_client
        self._projects = ProjectRepository(db)
        self._repositories = RepositoryRepository(db)
        self._documents = DocumentRepository(db)
        self._jobs = IngestionJobRepository(db)
        self._chunks = DocumentChunkRepository(db)

    def _require_project(self, organization_id: uuid.UUID, project_id: uuid.UUID) -> Project:
        project = self._projects.get_by_id(
            organization_id=organization_id,
            project_id=project_id,
        )
        if project is None:
            raise KnowledgeProjectNotFoundError("Project not found.")
        return project

    def _create_and_dispatch_job(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID | None,
        document_id: uuid.UUID | None,
        actor_user_id: uuid.UUID | None,
        force: bool,
    ) -> IngestionJob:
        # Serialize all project/repo/doc knowledge_index triggers under Project FOR UPDATE
        # so concurrent overlapping requests cannot bypass exclusion checks.
        locked_project = self._db.scalar(
            select(Project)
            .where(
                Project.organization_id == organization_id,
                Project.id == project_id,
            )
            .with_for_update()
        )
        if locked_project is None:
            self._db.rollback()
            raise KnowledgeProjectNotFoundError("Project not found.")

        doc_repo_id: uuid.UUID | None = None
        if document_id is not None:
            locked_doc = self._db.scalar(
                select(Document).where(
                    Document.organization_id == organization_id,
                    Document.project_id == project_id,
                    Document.id == document_id,
                )
            )
            if locked_doc is None or locked_doc.status == DocumentStatus.DELETED.value:
                self._db.rollback()
                raise KnowledgeDocumentNotFoundError("Document not found.")
            if locked_doc.status not in {
                DocumentStatus.EXTRACTED.value,
                DocumentStatus.INDEXED.value,
            }:
                self._db.rollback()
                raise KnowledgeConflictError(
                    f"Document in status '{locked_doc.status}' is not eligible for indexing yet."
                )
            current_ver = self._documents.get_current_version(organization_id, locked_doc.id)
            if current_ver is None or current_ver.content_text is None:
                self._db.rollback()
                raise KnowledgeConflictError(
                    "Document has no extracted version available for indexing."
                )
            doc_repo_id = locked_doc.repository_id
        elif repository_id is not None:
            locked_repo = self._db.scalar(
                select(Repository).where(
                    Repository.organization_id == organization_id,
                    Repository.project_id == project_id,
                    Repository.id == repository_id,
                )
            )
            if locked_repo is None:
                self._db.rollback()
                raise KnowledgeRepositoryNotFoundError("Repository not found.")

        overlapping = self._jobs.find_overlapping_knowledge_index_jobs(
            organization_id,
            project_id,
            repository_id=repository_id,
            document_id=document_id,
            document_repository_id=doc_repo_id,
        )
        if overlapping:
            self._db.rollback()
            raise KnowledgeConflictError(
                "An overlapping knowledge indexing job is already queued or running for this scope."
            )

        target_label = (
            f"doc:{document_id}"
            if document_id is not None
            else (f"repo:{repository_id}" if repository_id is not None else f"proj:{project_id}")
        )
        job = self._jobs.create_knowledge_index_job(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            document_id=document_id,
            triggered_by_user_id=actor_user_id,
            force_reindex=force,
            idempotency_key=f"index:{target_label}:{uuid.uuid4().hex[:12]}",
            max_attempts=3,
        )
        self._db.commit()
        self._db.refresh(job)

        dispatch_committed_job_best_effort(
            self._db,
            organization_id=organization_id,
            job_id=job.id,
            settings=self._settings,
            celery_client=self._celery,
        )
        return self._jobs.get_by_id(organization_id, job.id) or job

    def trigger_project_indexing(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
        force: bool = False,
    ) -> IngestionJob:
        """Queue a project-wide knowledge indexing job across all eligible current versions."""
        self._require_project(organization.id, project_id)
        return self._create_and_dispatch_job(
            organization_id=organization.id,
            project_id=project_id,
            repository_id=None,
            document_id=None,
            actor_user_id=actor_user_id,
            force=force,
        )

    def trigger_repository_indexing(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
        force: bool = False,
    ) -> IngestionJob:
        """Queue a knowledge indexing job scoped to one linked repository."""
        self._require_project(organization.id, project_id)
        repo = self._repositories.get_by_project_and_id(
            organization.id,
            project_id,
            repository_id,
        )
        if repo is None:
            raise KnowledgeRepositoryNotFoundError("Repository not found.")
        return self._create_and_dispatch_job(
            organization_id=organization.id,
            project_id=project_id,
            repository_id=repo.id,
            document_id=None,
            actor_user_id=actor_user_id,
            force=force,
        )

    def trigger_document_indexing(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
        force: bool = False,
    ) -> IngestionJob:
        """Queue a knowledge indexing job for one eligible extracted document."""
        self._require_project(organization.id, project_id)
        doc = self._documents.get_by_id(organization.id, document_id, project_id=project_id)
        if doc is None or doc.status == DocumentStatus.DELETED.value:
            raise KnowledgeDocumentNotFoundError("Document not found.")
        return self._create_and_dispatch_job(
            organization_id=organization.id,
            project_id=project_id,
            repository_id=None,
            document_id=doc.id,
            actor_user_id=actor_user_id,
            force=force,
        )

    def get_indexing_summary(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        repository_id: uuid.UUID | None = None,
    ) -> ProjectIndexingSummary:
        """Return project-wide or repository-scoped indexing coverage metrics."""
        self._require_project(organization.id, project_id)
        if repository_id is not None:
            repo = self._repositories.get_by_project_and_id(
                organization.id,
                project_id,
                repository_id,
            )
            if repo is None:
                raise KnowledgeRepositoryNotFoundError("Repository not found.")
        return self._chunks.get_project_indexing_summary(
            organization.id,
            project_id,
            embedding_model=self._settings.ai_embedding_model,
            embedding_model_revision=self._settings.ai_embedding_model_revision,
            chunker_version=self._settings.ai_chunker_version,
            repository_id=repository_id,
        )

    def list_knowledge_jobs(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        status: IngestionJobStatus | None = None,
        repository_id: uuid.UUID | None = None,
        document_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[IngestionJob], int]:
        """List knowledge indexing jobs strictly scoped by tenant and project."""
        self._require_project(organization.id, project_id)
        return self._jobs.list_project_jobs_paginated(
            organization.id,
            project_id,
            job_type=IngestionJobType.KNOWLEDGE_INDEX,
            status=status,
            repository_id=repository_id,
            document_id=document_id,
            limit=limit,
            offset=offset,
        )

    def get_knowledge_job(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> IngestionJob:
        """Retrieve a single knowledge_index job strictly scoped to org and project."""
        self._require_project(organization.id, project_id)
        job = self._jobs.get_by_id(organization.id, job_id, project_id=project_id)
        if job is None or job.job_type != IngestionJobType.KNOWLEDGE_INDEX.value:
            raise KnowledgeJobNotFoundError("Knowledge indexing job not found.")
        return job

    def retry_knowledge_job(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
    ) -> IngestionJob:
        """Reset a failed/partial knowledge indexing job to queued and dispatch best-effort."""
        self._require_project(organization.id, project_id)
        locked_project = self._db.scalar(
            select(Project)
            .where(
                Project.organization_id == organization.id,
                Project.id == project_id,
            )
            .with_for_update()
        )
        if locked_project is None:
            self._db.rollback()
            raise KnowledgeProjectNotFoundError("Project not found.")

        existing_job = self._jobs.get_by_id(
            organization.id,
            job_id,
            project_id=project_id,
        )
        if (
            existing_job is None
            or existing_job.job_type != IngestionJobType.KNOWLEDGE_INDEX.value
        ):
            self._db.rollback()
            raise KnowledgeJobNotFoundError("Knowledge indexing job not found.")

        outcome, job = self._jobs.reset_job_for_manual_retry(
            organization.id,
            project_id,
            job_id,
        )
        if outcome == "not_found" or job is None:
            self._db.rollback()
            raise KnowledgeJobNotFoundError("Knowledge indexing job not found.")
        if outcome == "invalid_state":
            self._db.rollback()
            raise KnowledgeConflictError(
                f"Knowledge indexing job in status '{job.status}' cannot be retried; "
                "only failed or partial jobs can be retried."
            )

        doc_repo_id: uuid.UUID | None = None
        if job.document_id is not None:
            doc = self._documents.get_by_id(organization.id, job.document_id, project_id=project_id)
            if doc is None or doc.status == DocumentStatus.DELETED.value:
                self._db.rollback()
                raise KnowledgeDocumentNotFoundError("Target document no longer exists.")
            doc_repo_id = doc.repository_id
        if job.repository_id is not None:
            repo = self._repositories.get_by_project_and_id(
                organization.id,
                project_id,
                job.repository_id,
            )
            if repo is None:
                self._db.rollback()
                raise KnowledgeRepositoryNotFoundError("Target repository no longer exists.")

        overlapping = self._jobs.find_overlapping_knowledge_index_jobs(
            organization.id,
            project_id,
            repository_id=job.repository_id,
            document_id=job.document_id,
            document_repository_id=doc_repo_id,
            exclude_job_id=job.id,
        )
        if overlapping:
            self._db.rollback()
            raise KnowledgeConflictError(
                "An overlapping knowledge indexing job is already active for this scope."
            )

        self._db.commit()
        self._db.refresh(job)

        dispatch_committed_job_best_effort(
            self._db,
            organization_id=organization.id,
            job_id=job.id,
            settings=self._settings,
            celery_client=self._celery,
        )
        logger.info(
            "Requeued knowledge_index job_id=%s project_id=%s org_id=%s by user_id=%s",
            job.id,
            project_id,
            organization.id,
            actor_user_id,
        )
        return self._jobs.get_by_id(organization.id, job.id) or job


def _job_covers_target(
    active_job: IngestionJob,
    *,
    repository_id: uuid.UUID | None,
    document_id: uuid.UUID | None,
    doc_repo_id: uuid.UUID | None,
) -> bool:
    """Return True when active_job's indexing scope is equal to or broader than the target."""
    if active_job.repository_id is None and active_job.document_id is None:
        return True
    if active_job.repository_id is not None:
        return active_job.repository_id == repository_id or (
            doc_repo_id is not None and active_job.repository_id == doc_repo_id
        )
    if document_id is not None:
        return active_job.document_id == document_id
    return False


def _pick_canonical_overlapping_job(
    overlapping: list[IngestionJob],
    *,
    repository_id: uuid.UUID | None,
) -> IngestionJob:
    """Prefer broadest active overlapping job (project -> repo -> doc) deterministically."""
    project_job = next(
        (j for j in overlapping if j.repository_id is None and j.document_id is None),
        None,
    )
    if project_job is not None:
        return project_job
    if repository_id is not None:
        repo_job = next((j for j in overlapping if j.repository_id == repository_id), None)
        if repo_job is not None:
            return repo_job
    any_repo_job = next((j for j in overlapping if j.repository_id is not None), None)
    return any_repo_job or overlapping[0]


def enqueue_auto_knowledge_index_best_effort(
    session_factory: sessionmaker[Session],
    *,
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
    repository_id: uuid.UUID | None,
    document_id: uuid.UUID | None,
    settings: Settings,
    celery_client: Celery | None = None,
) -> uuid.UUID | None:
    """Safely queue or durably coalesce a follow-up knowledge_index job after ingestion."""
    if not settings.ai_auto_index_on_ingestion:
        return None
    if repository_id is not None and document_id is not None:
        return None

    try:
        with session_factory() as db:
            locked_project = db.scalar(
                select(Project)
                .where(
                    Project.organization_id == organization_id,
                    Project.id == project_id,
                )
                .with_for_update()
            )
            if locked_project is None:
                db.rollback()
                return None

            doc_repo_id: uuid.UUID | None = None
            if document_id is not None:
                doc = DocumentRepository(db).get_by_id(
                    organization_id,
                    document_id,
                    project_id=project_id,
                )
                if doc is None or doc.status not in {
                    DocumentStatus.EXTRACTED.value,
                    DocumentStatus.INDEXED.value,
                }:
                    db.rollback()
                    return None
                doc_repo_id = doc.repository_id
            elif repository_id is not None:
                repo = RepositoryRepository(db).get_by_project_and_id(
                    organization_id,
                    project_id,
                    repository_id,
                )
                if repo is None:
                    db.rollback()
                    return None

            job_repo = IngestionJobRepository(db)
            overlapping = job_repo.find_overlapping_knowledge_index_jobs(
                organization_id,
                project_id,
                repository_id=repository_id,
                document_id=document_id,
                document_repository_id=doc_repo_id,
                for_update=True,
            )
            if overlapping:
                canonical = _pick_canonical_overlapping_job(
                    overlapping,
                    repository_id=repository_id,
                )
                covers = _job_covers_target(
                    canonical,
                    repository_id=repository_id,
                    document_id=document_id,
                    doc_repo_id=doc_repo_id,
                )
                updated = False
                if not covers and repository_id is not None:
                    # Active job is narrower (e.g. single doc inside repo): widen follow-up scope.
                    if (
                        not canonical.rescan_requested
                        or canonical.rescan_repository_id != repository_id
                    ):
                        canonical.rescan_requested = True
                        canonical.rescan_repository_id = repository_id
                        updated = True
                elif canonical.status == IngestionJobStatus.RUNNING.value:
                    # Running job already snapshotted versions under Project FOR UPDATE:
                    # record a single durable follow-up flag rather than stacking duplicate jobs.
                    if not canonical.rescan_requested:
                        canonical.rescan_requested = True
                        updated = True
                # If `canonical` is still `queued` AND covers the target, it has not run its
                # Project-locked snapshot yet and will pick up our committed version cleanly.
                if updated:
                    db.commit()
                else:
                    db.rollback()
                return canonical.id

            target_label = (
                f"doc:{document_id}" if document_id is not None else f"repo:{repository_id}"
            )
            job = job_repo.create_knowledge_index_job(
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repository_id,
                document_id=document_id,
                triggered_by_user_id=None,
                force_reindex=False,
                idempotency_key=f"auto:{target_label}:{uuid.uuid4().hex[:12]}",
                max_attempts=3,
            )
            db.commit()
            job_id = job.id

            if celery_client is not None:
                dispatch_committed_job_best_effort(
                    db,
                    organization_id=organization_id,
                    job_id=job_id,
                    settings=settings,
                    celery_client=celery_client,
                )
            return job_id
    except Exception as exc:  # pragma: no cover - defensive non-blocking hook
        logger.warning(
            "Non-blocking auto-index enqueue skipped org_id=%s project_id=%s reason=%s",
            organization_id,
            project_id,
            exc,
        )
        return None


class KnowledgeIndexingExecutor:
    """Idempotent Celery worker executor for chunking, embedding, and pgvector storage."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
        embedding_provider_factory: Callable[[Settings], EmbeddingProvider] | None = None,
        chunker_registry: ChunkerRegistry | None = None,
        celery_client: Celery | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._provider_factory = embedding_provider_factory or (
            lambda cfg: build_embedding_provider(cfg, probe_ollama=False)
        )
        self._chunker_registry = chunker_registry or build_default_chunker_registry()
        self._chunking_config = ChunkingConfig.from_settings(settings)
        self._celery_client = celery_client

    def execute_indexing_job(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        celery_task_id: str | None = None,
        queued_via_celery: bool = True,
    ) -> KnowledgeIndexingResult:
        """Execute one durable PostgreSQL `knowledge_index` job idempotently."""
        started_monotonic = time.monotonic()
        with self._session_factory() as db:
            job_repo = IngestionJobRepository(db)
            pre_check = job_repo.get_by_id(organization_id, job_id)
            if pre_check is None:
                return KnowledgeIndexingResult(outcome="missing", job_id=job_id)
            if pre_check.job_type != IngestionJobType.KNOWLEDGE_INDEX.value:
                raise ValueError(
                    f"KnowledgeIndexingExecutor received unexpected job_type={pre_check.job_type}"
                )
            project_id = pre_check.project_id
            # Serialize claim + eligible-version snapshot against concurrent auto-triggers
            # under Project FOR UPDATE so any change committed before this point is seen here,
            # and any change arriving after sets `rescan_requested=True`.
            db.scalar(
                select(Project)
                .where(
                    Project.organization_id == organization_id,
                    Project.id == project_id,
                )
                .with_for_update()
            )
            claim, job = job_repo.claim_for_running(
                organization_id,
                job_id,
                celery_task_id=celery_task_id,
            )
            if claim != "claimed" or job is None:
                db.rollback()
                return KnowledgeIndexingResult(outcome=claim, job_id=job_id)
            repository_id = job.repository_id
            document_id = job.document_id
            force_reindex = job.force_sync

            targets = DocumentChunkRepository(db).list_eligible_current_versions(
                organization_id,
                project_id,
                repository_id=repository_id,
                document_id=document_id,
            )
            target_pairs = [(doc.id, ver.id) for doc, ver in targets]
            # This fresh snapshot covers any earlier same-scope rescan request.
            if job.rescan_requested and (
                job.rescan_repository_id is None or job.rescan_repository_id == repository_id
            ):
                job.rescan_requested = False
                job.rescan_repository_id = None
            IngestionJobRepository(db).update_progress_heartbeat(
                organization_id,
                job_id,
                total_items=len(target_pairs),
                processed_items=0,
                skipped_items=0,
                failed_items=0,
            )
            db.commit()

        if not target_pairs:
            return self._finish_empty_or_check_missing(
                organization_id=organization_id,
                project_id=project_id,
                job_id=job_id,
                document_id=document_id,
            )

        try:
            provider = self._provider_factory(self._settings)
            metadata = provider.metadata
        except (EmbeddingProviderUnavailableError, EmbeddingTimeoutError) as exc:
            return self._handle_transient_job_error(
                organization_id=organization_id,
                job_id=job_id,
                error_code="embedding_provider_unavailable",
                error_message=_sanitize_error_message(str(exc)),
                queued_via_celery=queued_via_celery,
            )
        except (EmbeddingValidationError, EmbeddingDimensionMismatchError, ValueError) as exc:
            return self._mark_job_failed(
                organization_id=organization_id,
                job_id=job_id,
                error_code="embedding_configuration_error",
                error_message=_sanitize_error_message(str(exc)),
            )

        if metadata.dimensions != self._settings.ai_embedding_dim:
            return self._mark_job_failed(
                organization_id=organization_id,
                job_id=job_id,
                error_code="embedding_dimension_mismatch",
                error_message=(
                    f"Provider returned dimensions={metadata.dimensions}, expected "
                    f"{self._settings.ai_embedding_dim}."
                ),
            )

        processed = 0
        skipped = 0
        failed = 0
        chunks_written = 0
        last_error_code: str | None = None
        last_error_message: str | None = None

        for idx, (target_doc_id, target_version_id) in enumerate(target_pairs, start=1):
            try:
                outcome, written = self._process_single_version(
                    organization_id=organization_id,
                    project_id=project_id,
                    job_id=job_id,
                    document_id=target_doc_id,
                    version_id=target_version_id,
                    provider=provider,
                    model_name=metadata.model_name,
                    model_revision=metadata.model_revision,
                    force_reindex=force_reindex,
                )
            except (EmbeddingTimeoutError, EmbeddingProviderUnavailableError) as exc:
                return self._handle_transient_job_error(
                    organization_id=organization_id,
                    job_id=job_id,
                    error_code="embedding_provider_unavailable",
                    error_message=_sanitize_error_message(str(exc)),
                    queued_via_celery=queued_via_celery,
                )
            except SQLAlchemyError:
                return self._handle_transient_job_error(
                    organization_id=organization_id,
                    job_id=job_id,
                    error_code="database_temporarily_unavailable",
                    error_message="Temporary database error while persisting chunks; retrying.",
                    queued_via_celery=queued_via_celery,
                )
            except (
                EmbeddingValidationError,
                EmbeddingDimensionMismatchError,
                ValueError,
            ) as exc:
                failed += 1
                last_error_code = (
                    "embedding_dimension_mismatch"
                    if isinstance(exc, EmbeddingDimensionMismatchError)
                    else "chunk_embedding_validation_error"
                )
                last_error_message = _sanitize_error_message(str(exc))
                logger.warning(
                    "Indexing skipped failed document_id=%s version_id=%s reason=%s",
                    target_doc_id,
                    target_version_id,
                    last_error_message,
                )
            else:
                if outcome == "cancelled":
                    return KnowledgeIndexingResult(
                        outcome="cancelled",
                        job_id=job_id,
                        total_items=len(target_pairs),
                        processed_items=processed,
                        skipped_items=skipped,
                        failed_items=failed,
                        chunks_written=chunks_written,
                    )
                if outcome == "indexed":
                    processed += 1
                    chunks_written += written
                else:
                    skipped += 1

            # Persist periodic progress heartbeats so stalled-job watchdog tracks long jobs.
            if idx % 5 == 0 or idx == len(target_pairs):
                with self._session_factory() as db:
                    IngestionJobRepository(db).update_progress_heartbeat(
                        organization_id,
                        job_id,
                        total_items=len(target_pairs),
                        processed_items=processed,
                        skipped_items=skipped,
                        failed_items=failed,
                    )
                    db.commit()

        if failed > 0 and processed == 0 and skipped == 0:
            terminal_status = IngestionJobStatus.FAILED
        elif failed > 0:
            terminal_status = IngestionJobStatus.PARTIAL
        else:
            terminal_status = IngestionJobStatus.COMPLETED

        job_status_str = self._finalize_job_and_maybe_enqueue_followup(
            organization_id=organization_id,
            job_id=job_id,
            terminal_status=terminal_status,
            total_items=len(target_pairs),
            processed_items=processed,
            skipped_items=skipped,
            failed_items=failed,
            error_code=last_error_code,
            error_message=last_error_message,
        )

        elapsed_ms = int((time.monotonic() - started_monotonic) * 1000)
        logger.info(
            "Finished knowledge_index job_id=%s status=%s total=%d processed=%d "
            "skipped=%d failed=%d chunks=%d elapsed_ms=%d",
            job_id,
            terminal_status.value,
            len(target_pairs),
            processed,
            skipped,
            failed,
            chunks_written,
            elapsed_ms,
        )
        return KnowledgeIndexingResult(
            outcome=terminal_status.value,
            job_id=job_id,
            status=job_status_str,
            total_items=len(target_pairs),
            processed_items=processed,
            skipped_items=skipped,
            failed_items=failed,
            chunks_written=chunks_written,
            error_code=last_error_code,
        )

    def _finish_empty_or_check_missing(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
        document_id: uuid.UUID | None,
    ) -> KnowledgeIndexingResult:
        terminal_status = IngestionJobStatus.COMPLETED
        if document_id is not None:
            with self._session_factory() as db:
                doc = DocumentRepository(db).get_by_id(
                    organization_id,
                    document_id,
                    project_id=project_id,
                )
                if doc is None or doc.status == DocumentStatus.DELETED.value:
                    terminal_status = IngestionJobStatus.CANCELLED

        status_str = self._finalize_job_and_maybe_enqueue_followup(
            organization_id=organization_id,
            job_id=job_id,
            terminal_status=terminal_status,
            total_items=0,
            processed_items=0,
            skipped_items=0,
            failed_items=0,
            error_code=None,
            error_message=None,
        )
        outcome = "cancelled" if terminal_status == IngestionJobStatus.CANCELLED else "completed"
        return KnowledgeIndexingResult(
            outcome=outcome,
            job_id=job_id,
            status=status_str,
        )

    def _process_single_version(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
        document_id: uuid.UUID,
        version_id: uuid.UUID,
        provider: EmbeddingProvider,
        model_name: str,
        model_revision: str,
        force_reindex: bool,
    ) -> tuple[str, int]:
        # Step 1: Read source & existing hash signature outside remote embedding calls.
        with self._session_factory() as db:
            job = IngestionJobRepository(db).get_by_id(organization_id, job_id)
            if job is None or job.status != IngestionJobStatus.RUNNING.value:
                return "cancelled", 0

            doc = DocumentRepository(db).get_by_id(
                organization_id,
                document_id,
                project_id=project_id,
            )
            ver = db.scalar(
                select(DocumentVersion).where(
                    DocumentVersion.organization_id == organization_id,
                    DocumentVersion.project_id == project_id,
                    DocumentVersion.document_id == document_id,
                    DocumentVersion.id == version_id,
                )
            )
            if doc is None or ver is None or doc.status == DocumentStatus.DELETED.value:
                return "skipped", 0
            if not ver.content_text or not ver.content_text.strip():
                return "skipped", 0

            chunk_input = ChunkInput(
                content_text=ver.content_text,
                source_type=doc.source_type,
                file_path=doc.file_path,
                title=doc.title,
                language=doc.language,
                mime_type=doc.mime_type,
                page_count=ver.page_count,
                commit_sha=ver.commit_sha or doc.last_commit_sha,
                git_blob_sha=ver.git_blob_sha,
                document_version_id=ver.id,
            )
            ver_is_current = ver.is_current
            doc_status = doc.status

            drafts: list[ChunkDraft] = self._chunker_registry.chunk_document(
                chunk_input,
                self._chunking_config,
            )
            if not drafts:
                return "skipped", 0

            canonical_inputs: list[CanonicalEmbeddingInput] = [
                build_document_embedding_input(
                    draft.content,
                    context_prefix=draft.context_prefix,
                    max_input_chars=self._settings.ai_embedding_max_input_chars,
                    max_input_tokens=self._settings.ai_embedding_max_input_tokens,
                )
                for draft in drafts
            ]
            expected_hashes = [
                (draft.chunk_index, canonical.embedding_input_hash)
                for draft, canonical in zip(drafts, canonical_inputs, strict=True)
            ]
            existing_hashes = DocumentChunkRepository(db).list_version_chunk_hashes(
                organization_id,
                project_id,
                version_id,
                embedding_model=model_name,
                embedding_model_revision=model_revision,
                chunker_version=self._chunking_config.chunker_version,
            )
            if not force_reindex and existing_hashes == expected_hashes:
                if ver_is_current and doc_status != DocumentStatus.INDEXED.value:
                    doc.status = DocumentStatus.INDEXED.value
                    db.commit()
                return "skipped", 0

        # Step 2: Embed in bounded batches BEFORE mutating any existing DocumentChunk rows.
        # Pass `(content, context_prefix)` pairs so BaseEmbeddingProvider applies
        # `search_document:` once without double-prefixing.
        batch_size = max(1, self._settings.ai_embedding_batch_size)
        vectors: list[list[float]] = []
        payload_items = [(draft.content, draft.context_prefix) for draft in drafts]
        for start in range(0, len(payload_items), batch_size):
            batch = payload_items[start : start + batch_size]
            batch_vectors = provider.embed_documents(batch)
            if len(batch_vectors) != len(batch):
                raise EmbeddingDimensionMismatchError(
                    f"Embedding batch size mismatch: expected {len(batch)}, "
                    f"got {len(batch_vectors)}."
                )
            for vec in batch_vectors:
                if len(vec) != self._settings.ai_embedding_dim:
                    raise EmbeddingDimensionMismatchError(
                        f"Expected {self._settings.ai_embedding_dim}-dim vector, got {len(vec)}."
                    )
                vectors.append(vec)

        # Step 3: Atomically lock version and swap chunks within a single DB transaction.
        with self._session_factory() as db:
            job = db.scalar(
                select(IngestionJob)
                .where(
                    IngestionJob.organization_id == organization_id,
                    IngestionJob.id == job_id,
                )
                .with_for_update()
            )
            if job is None or job.status != IngestionJobStatus.RUNNING.value:
                db.rollback()
                return "cancelled", 0

            doc = db.scalar(
                select(Document)
                .where(
                    Document.organization_id == organization_id,
                    Document.project_id == project_id,
                    Document.id == document_id,
                )
                .with_for_update()
            )
            ver = db.scalar(
                select(DocumentVersion)
                .where(
                    DocumentVersion.organization_id == organization_id,
                    DocumentVersion.project_id == project_id,
                    DocumentVersion.document_id == document_id,
                    DocumentVersion.id == version_id,
                )
                .with_for_update()
            )
            if doc is None or ver is None or doc.status == DocumentStatus.DELETED.value:
                db.rollback()
                return "skipped", 0

            chunk_models = [
                DocumentChunk(
                    organization_id=organization_id,
                    project_id=project_id,
                    document_id=document_id,
                    document_version_id=version_id,
                    chunk_index=draft.chunk_index,
                    chunk_kind=draft.chunk_kind,
                    section_path=draft.section_path,
                    language=draft.language,
                    start_line=draft.start_line,
                    end_line=draft.end_line,
                    token_count=draft.token_count,
                    content=draft.content,
                    context_prefix=draft.context_prefix,
                    chunk_hash=canonical.chunk_hash,
                    embedding_input_hash=canonical.embedding_input_hash,
                    embedding_model=model_name,
                    embedding_model_revision=model_revision,
                    embedding_dim=self._settings.ai_embedding_dim,
                    chunker_version=self._chunking_config.chunker_version,
                    embedding=vector,
                    metadata_json=draft.metadata_json,
                )
                for draft, canonical, vector in zip(
                    drafts, canonical_inputs, vectors, strict=True
                )
            ]

            try:
                written = DocumentChunkRepository(db).replace_version_chunks(
                    organization_id,
                    project_id,
                    version_id,
                    embedding_model=model_name,
                    embedding_model_revision=model_revision,
                    chunker_version=self._chunking_config.chunker_version,
                    chunks=chunk_models,
                )
                if ver.is_current:
                    doc.status = DocumentStatus.INDEXED.value
                    doc.error_code = None
                    doc.error_message = None
                db.commit()
            except IntegrityError:
                # Document/version was deleted concurrently.
                db.rollback()
                return "skipped", 0

        return "indexed", written

    def _handle_transient_job_error(
        self,
        *,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        error_code: str,
        error_message: str,
        queued_via_celery: bool,
    ) -> KnowledgeIndexingResult:
        with self._session_factory() as db:
            job = IngestionJobRepository(db).get_by_id(organization_id, job_id)
            if job is None:
                return KnowledgeIndexingResult(outcome="not_found", job_id=job_id)
            if job.attempt_count < job.max_attempts:
                delay = _retry_delay_seconds(job.attempt_count)
                IngestionJobRepository(db).schedule_retry(
                    organization_id,
                    job_id,
                    delay_seconds=delay,
                    error_code=error_code,
                    error_message=error_message,
                    queued_via_celery=queued_via_celery,
                )
                db.commit()
                if queued_via_celery:
                    raise RetryableIndexingTaskError(error_message, delay_seconds=delay)
                return KnowledgeIndexingResult(
                    outcome="retry_scheduled",
                    job_id=job_id,
                    status=IngestionJobStatus.QUEUED.value,
                    error_code=error_code,
                )

            status_str = self._finalize_job_and_maybe_enqueue_followup(
                organization_id=organization_id,
                job_id=job_id,
                terminal_status=IngestionJobStatus.FAILED,
                total_items=None,
                processed_items=None,
                skipped_items=None,
                failed_items=None,
                error_code=error_code,
                error_message=error_message,
            )
        return KnowledgeIndexingResult(
            outcome="failed",
            job_id=job_id,
            status=status_str,
            error_code=error_code,
        )

    def _mark_job_failed(
        self,
        *,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        error_code: str,
        error_message: str,
    ) -> KnowledgeIndexingResult:
        status_str = self._finalize_job_and_maybe_enqueue_followup(
            organization_id=organization_id,
            job_id=job_id,
            terminal_status=IngestionJobStatus.FAILED,
            total_items=None,
            processed_items=None,
            skipped_items=None,
            failed_items=None,
            error_code=error_code,
            error_message=error_message,
        )
        return KnowledgeIndexingResult(
            outcome="failed",
            job_id=job_id,
            status=status_str,
            error_code=error_code,
        )

    def _finalize_job_and_maybe_enqueue_followup(
        self,
        *,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        terminal_status: IngestionJobStatus,
        total_items: int | None,
        processed_items: int | None,
        skipped_items: int | None,
        failed_items: int | None,
        error_code: str | None,
        error_message: str | None,
    ) -> str:
        """Finalize job atomically under Project FOR UPDATE and spawn one coalesced follow-up."""
        followup_job_id: uuid.UUID | None = None
        with self._session_factory() as db:
            job_repo = IngestionJobRepository(db)
            pre = job_repo.get_by_id(organization_id, job_id)
            if pre is None:
                return terminal_status.value
            project_id = pre.project_id
            db.scalar(
                select(Project)
                .where(
                    Project.organization_id == organization_id,
                    Project.id == project_id,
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
            if job is None:
                db.rollback()
                return terminal_status.value

            was_rescan = bool(job.rescan_requested)
            followup_repo_id = job.rescan_repository_id
            orig_repo_id = job.repository_id
            orig_doc_id = job.document_id
            job.rescan_requested = False
            job.rescan_repository_id = None

            job_repo.mark_terminal(
                organization_id,
                job_id,
                status=terminal_status,
                total_items=total_items,
                processed_items=processed_items,
                skipped_items=skipped_items,
                failed_items=failed_items,
                error_code=error_code,
                error_message=error_message,
                completed_at=_utcnow(),
            )

            should_followup = was_rescan and (
                terminal_status in {IngestionJobStatus.COMPLETED, IngestionJobStatus.PARTIAL}
                or (
                    terminal_status == IngestionJobStatus.FAILED
                    and followup_repo_id is not None
                    and followup_repo_id != orig_repo_id
                )
            )
            if should_followup and self._settings.ai_auto_index_on_ingestion:
                next_repo_id = followup_repo_id if followup_repo_id is not None else orig_repo_id
                next_doc_id = None if followup_repo_id is not None else orig_doc_id

                target_valid = True
                doc_repo_id: uuid.UUID | None = None
                if next_doc_id is not None:
                    doc = DocumentRepository(db).get_by_id(
                        organization_id,
                        next_doc_id,
                        project_id=project_id,
                    )
                    if doc is None or doc.status == DocumentStatus.DELETED.value:
                        target_valid = False
                    else:
                        doc_repo_id = doc.repository_id
                elif next_repo_id is not None:
                    repo = RepositoryRepository(db).get_by_project_and_id(
                        organization_id,
                        project_id,
                        next_repo_id,
                    )
                    if repo is None:
                        target_valid = False

                if target_valid:
                    overlapping = job_repo.find_overlapping_knowledge_index_jobs(
                        organization_id,
                        project_id,
                        repository_id=next_repo_id,
                        document_id=next_doc_id,
                        document_repository_id=doc_repo_id,
                        exclude_job_id=job_id,
                        for_update=True,
                    )
                    if overlapping:
                        peer = _pick_canonical_overlapping_job(
                            overlapping,
                            repository_id=next_repo_id,
                        )
                        peer.rescan_requested = True
                        if (
                            next_repo_id is not None
                            and peer.repository_id is None
                            and peer.document_id is not None
                        ):
                            peer.rescan_repository_id = next_repo_id
                    else:
                        followup_job = job_repo.create_knowledge_index_job(
                            organization_id=organization_id,
                            project_id=project_id,
                            repository_id=next_repo_id,
                            document_id=next_doc_id,
                            triggered_by_user_id=None,
                            force_reindex=False,
                            idempotency_key=f"rescan:{job_id}:{uuid.uuid4().hex[:8]}",
                            max_attempts=3,
                        )
                        followup_job_id = followup_job.id

            result_status = job.status
            db.commit()

        if followup_job_id is not None and self._celery_client is not None:
            with self._session_factory() as db:
                dispatch_committed_job_best_effort(
                    db,
                    organization_id=organization_id,
                    job_id=followup_job_id,
                    settings=self._settings,
                    celery_client=self._celery_client,
                )
        return result_status
