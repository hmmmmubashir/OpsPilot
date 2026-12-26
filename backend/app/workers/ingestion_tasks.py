"""Celery task definitions for repository synchronization and document extraction."""

from __future__ import annotations

import logging
import uuid

from celery import Task
from celery.exceptions import Retry, SoftTimeLimitExceeded
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.session import get_session_factory
from app.integrations.github import GitHubAppClient
from app.models.approval import ActionProposal
from app.models.document import DocumentStatus
from app.models.execution import ActionExecution, ExecutionStatus
from app.models.ingestion_job import IngestionJob, IngestionJobStatus, IngestionJobType
from app.models.investigation import (
    Investigation,
    InvestigationEventType,
    InvestigationStatus,
)
from app.models.oske import CodeAnalysisRun, CodeAnalysisStatus, RepositorySnapshotStatus
from app.models.repository import Repository, RepositoryIndexStatus
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.investigation_repository import InvestigationRepository
from app.services.action_executor import (
    ActionExecutor,
    RetryableExecutionTaskError,
)
from app.services.code_analysis_service import (
    CodeAnalysisExecutor,
    RetryableAnalysisTaskError,
    enqueue_auto_code_analysis_best_effort,
)
from app.services.document_service import (
    DocumentExtractionExecutor,
    RetryableExtractionTaskError,
)
from app.services.github_token_service import GitHubTokenService
from app.services.investigation_service import (
    InvestigationExecutor,
    RetryableInvestigationTaskError,
)
from app.services.knowledge_indexing_service import (
    KnowledgeIndexingExecutor,
    RetryableIndexingTaskError,
    enqueue_auto_knowledge_index_best_effort,
)
from app.services.repository_sync_service import (
    RepositorySyncExecutor,
    RetryableSyncTaskError,
)
from app.storage import LocalBlobStorage
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _record_task_failure(
    session_factory: sessionmaker[Session],
    *,
    organization_id: uuid.UUID,
    job_id: uuid.UUID,
    error_code: str,
    retry_message: str,
    final_message: str,
) -> None:
    """Record a soft time limit or unexpected crash cleanly in PostgreSQL."""
    with session_factory() as db:
        jobs = IngestionJobRepository(db)
        job_ref = jobs.get_by_id(organization_id, job_id)
        if job_ref is None:
            return
        exec_proposal_id: uuid.UUID | None = None
        if (
            job_ref.job_type == IngestionJobType.ACTION_EXECUTE.value
            and job_ref.action_execution_id is not None
        ):
            exec_proposal_id = db.scalar(
                select(ActionExecution.proposal_id).where(
                    ActionExecution.organization_id == organization_id,
                    ActionExecution.project_id == job_ref.project_id,
                    ActionExecution.id == job_ref.action_execution_id,
                )
            )
        locked_repo: Repository | None = None
        if (
            job_ref.job_type
            in {
                IngestionJobType.REPO_SYNC.value,
                IngestionJobType.ACTION_EXECUTE.value,
            }
            and job_ref.repository_id is not None
        ):
            # Canonical lock order: Repository -> ActionProposal -> ActionExecution -> IngestionJob.
            locked_repo = db.scalar(
                select(Repository)
                .where(
                    Repository.organization_id == organization_id,
                    Repository.id == job_ref.repository_id,
                )
                .with_for_update()
            )
        if (
            job_ref.job_type == IngestionJobType.ACTION_EXECUTE.value
            and exec_proposal_id is not None
        ):
            _ = db.scalar(
                select(ActionProposal)
                .where(
                    ActionProposal.organization_id == organization_id,
                    ActionProposal.project_id == job_ref.project_id,
                    ActionProposal.id == exec_proposal_id,
                )
                .with_for_update()
            )
        locked_exec: ActionExecution | None = None
        if (
            job_ref.job_type == IngestionJobType.ACTION_EXECUTE.value
            and job_ref.action_execution_id is not None
        ):
            locked_exec = db.scalar(
                select(ActionExecution)
                .where(
                    ActionExecution.organization_id == organization_id,
                    ActionExecution.project_id == job_ref.project_id,
                    ActionExecution.id == job_ref.action_execution_id,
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
        if (
            job is not None
            and job.job_type == IngestionJobType.ACTION_EXECUTE.value
            and locked_exec is not None
            and locked_exec.status
            in {
                ExecutionStatus.CANCELLED.value,
                ExecutionStatus.SUCCEEDED.value,
                ExecutionStatus.FAILED.value,
                ExecutionStatus.NEEDS_RECONCILIATION.value,
            }
        ):
            if job.status in {
                IngestionJobStatus.QUEUED.value,
                IngestionJobStatus.RUNNING.value,
            }:
                if locked_exec.status == ExecutionStatus.CANCELLED.value:
                    jobs.mark_terminal(
                        organization_id,
                        job_id,
                        status=IngestionJobStatus.CANCELLED,
                        error_code=error_code,
                        error_message="Execution cancelled before task failure recording.",
                    )
                elif locked_exec.status == ExecutionStatus.SUCCEEDED.value:
                    jobs.mark_terminal(
                        organization_id,
                        job_id,
                        status=IngestionJobStatus.COMPLETED,
                    )
                else:
                    jobs.mark_terminal(
                        organization_id,
                        job_id,
                        status=IngestionJobStatus.FAILED,
                        error_code=locked_exec.failure_code or error_code,
                        error_message=locked_exec.failure_message or final_message,
                    )
                db.commit()
            else:
                db.rollback()
            return
        if (
            job is not None
            and job.job_type == IngestionJobType.ACTION_EXECUTE.value
            and job.status == IngestionJobStatus.FAILED.value
            and locked_exec is not None
            and locked_exec.status in {ExecutionStatus.QUEUED.value, ExecutionStatus.RUNNING.value}
        ):
            jobs.transition_action_execution_on_failure_or_exhaustion(
                organization_id=organization_id,
                project_id=job.project_id,
                execution_id=locked_exec.id,
                error_code=job.error_code or error_code,
                error_message=job.error_message or final_message,
                locked_execution=locked_exec,
            )
            db.commit()
            return
        if job is not None and job.status == IngestionJobStatus.RUNNING.value:
            if job.attempt_count < job.max_attempts:
                jobs.schedule_retry(
                    organization_id,
                    job_id,
                    delay_seconds=15,
                    error_code=error_code,
                    error_message=retry_message,
                    queued_via_celery=False,
                )
                if (
                    job.job_type == IngestionJobType.ACTION_EXECUTE.value
                    and job.action_execution_id is not None
                ):
                    jobs.transition_action_execution_for_retry(
                        organization_id=organization_id,
                        project_id=job.project_id,
                        execution_id=job.action_execution_id,
                        error_code=error_code,
                        error_message=retry_message,
                        locked_execution=locked_exec,
                    )
                if (
                    job.job_type == IngestionJobType.INVESTIGATION.value
                    and job.investigation_id is not None
                ):
                    inv_repo = InvestigationRepository(db)
                    inv_repo.mark_queued_for_retry(
                        organization_id,
                        job.project_id,
                        job.investigation_id,
                        error_code=error_code,
                        error_message=retry_message,
                        clear_previous_output=False,
                    )
                    inv_repo.append_event(
                        organization_id,
                        job.project_id,
                        job.investigation_id,
                        event_type=InvestigationEventType.INVESTIGATION_QUEUED,
                        status=InvestigationStatus.QUEUED.value,
                        message=retry_message,
                        metadata_json={"error_code": error_code},
                    )
            else:
                jobs.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code=error_code,
                    error_message=final_message,
                )
                if job.job_type == IngestionJobType.REPO_SYNC.value and locked_repo is not None:
                    locked_repo.index_status = RepositoryIndexStatus.FAILED.value
                    locked_repo.last_error_message = final_message
                if (
                    job.job_type
                    not in {
                        IngestionJobType.KNOWLEDGE_INDEX.value,
                        IngestionJobType.CODE_ANALYSIS.value,
                        IngestionJobType.INVESTIGATION.value,
                        IngestionJobType.ACTION_EXECUTE.value,
                    }
                    and job.document_id is not None
                ):
                    doc = DocumentRepository(db).get_by_id(organization_id, job.document_id)
                    if doc is not None:
                        doc.status = DocumentStatus.FAILED.value
                        doc.error_code = error_code
                        doc.error_message = final_message
                if (
                    job.job_type == IngestionJobType.CODE_ANALYSIS.value
                    and job.analysis_run_id is not None
                ):
                    run = db.get(CodeAnalysisRun, job.analysis_run_id)
                    if run is not None and run.status == CodeAnalysisStatus.RUNNING.value:
                        run.status = CodeAnalysisStatus.FAILED.value
                        run.error_code = error_code
                        run.error_message = final_message
                if (
                    job.job_type == IngestionJobType.INVESTIGATION.value
                    and job.investigation_id is not None
                ):
                    inv = db.get(Investigation, job.investigation_id)
                    if inv is not None and inv.status in {
                        InvestigationStatus.QUEUED.value,
                        InvestigationStatus.RUNNING.value,
                    }:
                        inv_repo = InvestigationRepository(db)
                        inv_repo.mark_failed(
                            organization_id,
                            job.project_id,
                            job.investigation_id,
                            error_code=error_code,
                            error_message=final_message,
                        )
                        inv_repo.append_event(
                            organization_id,
                            job.project_id,
                            job.investigation_id,
                            event_type=InvestigationEventType.INVESTIGATION_FAILED,
                            status=InvestigationStatus.FAILED.value,
                            message=final_message,
                            metadata_json={"error_code": error_code},
                        )
                if (
                    job.job_type == IngestionJobType.ACTION_EXECUTE.value
                    and job.action_execution_id is not None
                ):
                    jobs.transition_action_execution_on_failure_or_exhaustion(
                        organization_id=organization_id,
                        project_id=job.project_id,
                        execution_id=job.action_execution_id,
                        error_code=error_code,
                        error_message=final_message,
                        locked_execution=locked_exec,
                    )
            db.commit()


@celery_app.task(
    bind=True,
    name="app.workers.ingestion_tasks.sync_repository_task",
    max_retries=5,
    acks_late=True,
    reject_on_worker_lost=True,
)
def sync_repository_task(
    self: Task,
    *,
    organization_id: str,
    job_id: str,
) -> dict[str, object]:
    """Execute a PostgreSQL-backed GitHub repository synchronization job."""
    org_uuid = uuid.UUID(organization_id)
    job_uuid = uuid.UUID(job_id)
    settings = get_settings()
    session_factory = get_session_factory()

    redis_client = Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    github_client = GitHubAppClient(settings=settings)
    token_service = GitHubTokenService(
        settings=settings,
        github_client=github_client,
        redis_client=redis_client,
    )
    executor = RepositorySyncExecutor(
        session_factory=session_factory,
        settings=settings,
        github_client=github_client,
        token_service=token_service,
    )

    try:
        result = executor.execute_sync_job(
            org_uuid,
            job_uuid,
            celery_task_id=self.request.id,
            queued_via_celery=not bool(self.request.is_eager),
        )
        if result.outcome in {"completed", "partial"} and result.processed_items > 0:
            with session_factory() as lookup_db:
                completed_job = IngestionJobRepository(lookup_db).get_by_id(org_uuid, job_uuid)
                project_id = completed_job.project_id if completed_job is not None else None
                repo_id = completed_job.repository_id if completed_job is not None else None
            if project_id is not None and repo_id is not None:
                enqueue_auto_knowledge_index_best_effort(
                    session_factory,
                    organization_id=org_uuid,
                    project_id=project_id,
                    repository_id=repo_id,
                    document_id=None,
                    settings=settings,
                    celery_client=celery_app,
                )
        if (
            result.outcome == "completed"
            and result.snapshot_id is not None
            and result.snapshot_status == RepositorySnapshotStatus.COMPLETE.value
        ):
            with session_factory() as lookup_db:
                completed_job = IngestionJobRepository(lookup_db).get_by_id(org_uuid, job_uuid)
                project_id = completed_job.project_id if completed_job is not None else None
                repo_id = completed_job.repository_id if completed_job is not None else None
            if project_id is not None and repo_id is not None:
                enqueue_auto_code_analysis_best_effort(
                    session_factory,
                    organization_id=org_uuid,
                    project_id=project_id,
                    repository_id=repo_id,
                    snapshot_id=result.snapshot_id,
                    settings=settings,
                    celery_client=celery_app,
                )
        return {
            "outcome": result.outcome,
            "job_id": str(result.job_id),
            "status": result.status,
            "processed_items": result.processed_items,
            "skipped_items": result.skipped_items,
            "failed_items": result.failed_items,
        }
    except RetryableSyncTaskError as exc:
        logger.warning(
            "Retrying sync_repository_task job_id=%s countdown=%ds code=%s",
            job_uuid,
            exc.countdown_seconds,
            exc.code,
        )
        raise self.retry(exc=exc, countdown=exc.countdown_seconds) from exc
    except SoftTimeLimitExceeded:
        logger.error("Repository sync task hit soft time limit job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="task_time_limit_exceeded",
            retry_message="Sync task exceeded worker time limit; requeued.",
            final_message="Sync task exceeded worker time limit.",
        )
        raise
    except Retry:
        raise
    except Exception:
        logger.exception("Unexpected error in sync_repository_task job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="unexpected_worker_error",
            retry_message="Unexpected worker failure; job requeued.",
            final_message="Repository synchronization encountered an unexpected error.",
        )
        raise
    finally:
        redis_client.close()


@celery_app.task(
    bind=True,
    name="app.workers.ingestion_tasks.extract_document_task",
    max_retries=5,
    acks_late=True,
    reject_on_worker_lost=True,
)
def extract_document_task(
    self: Task,
    *,
    organization_id: str,
    job_id: str,
) -> dict[str, object]:
    """Execute a PostgreSQL-backed uploaded document text extraction job."""
    org_uuid = uuid.UUID(organization_id)
    job_uuid = uuid.UUID(job_id)
    settings = get_settings()
    session_factory = get_session_factory()
    storage = LocalBlobStorage(settings.resolved_storage_root)

    executor = DocumentExtractionExecutor(
        session_factory=session_factory,
        settings=settings,
        storage=storage,
    )

    try:
        result = executor.execute_extraction_job(
            org_uuid,
            job_uuid,
            celery_task_id=self.request.id,
            queued_via_celery=not bool(self.request.is_eager),
        )
        if result.outcome == "completed" and result.document_id is not None:
            with session_factory() as lookup_db:
                completed_job = IngestionJobRepository(lookup_db).get_by_id(org_uuid, job_uuid)
                project_id = completed_job.project_id if completed_job is not None else None
            if project_id is not None:
                enqueue_auto_knowledge_index_best_effort(
                    session_factory,
                    organization_id=org_uuid,
                    project_id=project_id,
                    repository_id=None,
                    document_id=result.document_id,
                    settings=settings,
                    celery_client=celery_app,
                )
        return {
            "outcome": result.outcome,
            "job_id": str(result.job_id),
            "document_id": str(result.document_id) if result.document_id else None,
            "status": result.status,
        }
    except RetryableExtractionTaskError as exc:
        logger.warning(
            "Retrying extract_document_task job_id=%s countdown=%ds code=%s",
            job_uuid,
            exc.countdown_seconds,
            exc.code,
        )
        raise self.retry(exc=exc, countdown=exc.countdown_seconds) from exc
    except SoftTimeLimitExceeded:
        logger.error("Document extraction task hit soft time limit job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="task_time_limit_exceeded",
            retry_message="Extraction task exceeded worker time limit; requeued.",
            final_message="Document extraction exceeded worker time limit.",
        )
        raise
    except Retry:
        raise
    except Exception:
        logger.exception("Unexpected error in extract_document_task job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="unexpected_worker_error",
            retry_message="Unexpected worker failure; job requeued.",
            final_message="Document extraction encountered an unexpected error.",
        )
        raise


@celery_app.task(
    bind=True,
    name="app.workers.ingestion_tasks.index_knowledge_task",
    max_retries=5,
    acks_late=True,
    reject_on_worker_lost=True,
)
def index_knowledge_task(
    self: Task,
    *,
    organization_id: str,
    job_id: str,
) -> dict[str, object]:
    """Execute a PostgreSQL-backed knowledge chunking and embedding indexing job."""
    org_uuid = uuid.UUID(organization_id)
    job_uuid = uuid.UUID(job_id)
    settings = get_settings()
    session_factory = get_session_factory()

    executor = KnowledgeIndexingExecutor(
        session_factory=session_factory,
        settings=settings,
        celery_client=celery_app,
    )

    try:
        result = executor.execute_indexing_job(
            org_uuid,
            job_uuid,
            celery_task_id=self.request.id,
            queued_via_celery=not bool(self.request.is_eager),
        )
        return {
            "outcome": result.outcome,
            "job_id": str(result.job_id),
            "status": result.status,
            "total_items": result.total_items,
            "processed_items": result.processed_items,
            "skipped_items": result.skipped_items,
            "failed_items": result.failed_items,
            "chunks_written": result.chunks_written,
        }
    except RetryableIndexingTaskError as exc:
        logger.warning(
            "Retrying index_knowledge_task job_id=%s countdown=%ds",
            job_uuid,
            exc.delay_seconds,
        )
        raise self.retry(exc=exc, countdown=exc.delay_seconds) from exc
    except SoftTimeLimitExceeded:
        logger.error("Knowledge indexing task hit soft time limit job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="task_time_limit_exceeded",
            retry_message="Knowledge indexing task exceeded worker time limit; requeued.",
            final_message="Knowledge indexing exceeded worker time limit.",
        )
        raise
    except Retry:
        raise
    except Exception:
        logger.exception("Unexpected error in index_knowledge_task job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="unexpected_worker_error",
            retry_message="Unexpected worker failure; job requeued.",
            final_message="Knowledge indexing encountered an unexpected error.",
        )
        raise


@celery_app.task(
    bind=True,
    name="app.workers.ingestion_tasks.analyze_code_structure_task",
    max_retries=5,
    acks_late=True,
    reject_on_worker_lost=True,
)
def analyze_code_structure_task(
    self: Task,
    *,
    organization_id: str,
    job_id: str,
) -> dict[str, object]:
    """Execute a PostgreSQL-backed Tree-sitter AST & OSKE structural analysis job."""
    org_uuid = uuid.UUID(organization_id)
    job_uuid = uuid.UUID(job_id)
    settings = get_settings()
    session_factory = get_session_factory()

    executor = CodeAnalysisExecutor(
        session_factory=session_factory,
        settings=settings,
    )

    try:
        result = executor.execute_analysis_job(
            org_uuid,
            job_uuid,
            celery_task_id=self.request.id,
            queued_via_celery=not bool(self.request.is_eager),
        )
        return {
            "outcome": result.outcome,
            "job_id": str(result.job_id),
            "analysis_run_id": str(result.analysis_run_id) if result.analysis_run_id else None,
            "snapshot_id": str(result.snapshot_id) if result.snapshot_id else None,
            "status": result.status,
            "files_total": result.files_total,
            "files_parsed": result.files_parsed,
            "files_failed": result.files_failed,
            "entities_count": result.entities_count,
            "relationships_count": result.relationships_count,
        }
    except RetryableAnalysisTaskError as exc:
        logger.warning(
            "Retrying analyze_code_structure_task job_id=%s countdown=%ds",
            job_uuid,
            exc.delay_seconds,
        )
        raise self.retry(exc=exc, countdown=exc.delay_seconds) from exc
    except SoftTimeLimitExceeded:
        logger.error("Code analysis task hit soft time limit job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="task_time_limit_exceeded",
            retry_message="Code analysis task exceeded worker time limit; requeued.",
            final_message="Code analysis exceeded worker time limit.",
        )
        raise
    except Retry:
        raise
    except Exception:
        logger.exception("Unexpected error in analyze_code_structure_task job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="unexpected_worker_error",
            retry_message="Unexpected worker failure; job requeued.",
            final_message="Code analysis encountered an unexpected error.",
        )
        raise


@celery_app.task(
    bind=True,
    name="app.workers.ingestion_tasks.run_investigation_task",
    max_retries=5,
    acks_late=True,
    reject_on_worker_lost=True,
)
def run_investigation_task(
    self: Task,
    *,
    organization_id: str,
    job_id: str,
) -> dict[str, object]:
    """Execute a PostgreSQL-backed LangGraph AI investigation job."""
    org_uuid = uuid.UUID(organization_id)
    job_uuid = uuid.UUID(job_id)
    settings = get_settings()
    session_factory = get_session_factory()

    executor = InvestigationExecutor(
        session_factory=session_factory,
        settings=settings,
    )

    try:
        result = executor.execute_investigation_job(
            org_uuid,
            job_uuid,
            celery_task_id=self.request.id,
            queued_via_celery=not bool(self.request.is_eager),
        )
        return {
            "outcome": result.outcome,
            "job_id": str(result.job_id),
            "investigation_id": str(result.investigation_id) if result.investigation_id else None,
            "status": result.status,
            "error_code": result.error_code,
        }
    except RetryableInvestigationTaskError as exc:
        logger.warning(
            "Retrying run_investigation_task job_id=%s countdown=%ds",
            job_uuid,
            exc.delay_seconds,
        )
        raise self.retry(exc=exc, countdown=exc.delay_seconds) from exc
    except SoftTimeLimitExceeded:
        logger.error("Investigation task hit soft time limit job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="task_time_limit_exceeded",
            retry_message="Investigation task exceeded worker time limit; requeued.",
            final_message="Investigation exceeded worker time limit.",
        )
        raise
    except Retry:
        raise
    except Exception:
        logger.exception("Unexpected error in run_investigation_task job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="unexpected_worker_error",
            retry_message="Unexpected worker failure; job requeued.",
            final_message="Investigation encountered an unexpected error.",
        )
        raise


@celery_app.task(
    bind=True,
    name="app.workers.ingestion_tasks.execute_action_task",
    max_retries=5,
    acks_late=True,
    reject_on_worker_lost=True,
)
def execute_action_task(
    self: Task,
    *,
    organization_id: str,
    job_id: str,
) -> dict[str, object]:
    """Execute a PostgreSQL-backed controlled GitHub ActionExecution job."""
    org_uuid = uuid.UUID(organization_id)
    job_uuid = uuid.UUID(job_id)
    settings = get_settings()
    session_factory = get_session_factory()

    redis_client: Redis | None = None
    github_client = GitHubAppClient(settings=settings)

    try:
        redis_client = Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            db=settings.redis_db,
            decode_responses=False,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        token_service = GitHubTokenService(
            settings=settings,
            redis_client=redis_client,
            github_client=github_client,
        )
        executor = ActionExecutor(
            session_factory=session_factory,
            settings=settings,
            github_client=github_client,
            token_service=token_service,
        )
        result = executor.execute_action_job(
            org_uuid,
            job_uuid,
            celery_task_id=self.request.id,
            queued_via_celery=not bool(self.request.is_eager),
        )
        return {
            "outcome": result.outcome,
            "job_id": str(result.job_id),
            "execution_id": str(result.execution_id) if result.execution_id else None,
            "status": result.status,
            "error_code": result.error_code,
        }
    except RetryableExecutionTaskError as exc:
        logger.warning(
            "Retrying execute_action_task job_id=%s countdown=%ds",
            job_uuid,
            exc.delay_seconds,
        )
        raise self.retry(exc=exc, countdown=exc.delay_seconds) from exc
    except SoftTimeLimitExceeded:
        logger.error("Action execution task hit soft time limit job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="task_time_limit_exceeded",
            retry_message="Action execution exceeded worker time limit; requeued.",
            final_message="Action execution exceeded worker time limit.",
        )
        raise
    except Retry:
        raise
    except Exception:
        logger.exception("Unexpected error in execute_action_task job_id=%s", job_uuid)
        _record_task_failure(
            session_factory,
            organization_id=org_uuid,
            job_id=job_uuid,
            error_code="unexpected_worker_error",
            retry_message="Unexpected worker failure; execution job requeued.",
            final_message="Action execution encountered an unexpected error.",
        )
        raise
    finally:
        if redis_client is not None:
            redis_client.close()
