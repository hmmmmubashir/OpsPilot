"""Celery task definitions for asynchronous repository synchronization."""

from __future__ import annotations

import logging
import uuid

from celery import Task
from celery.exceptions import Retry, SoftTimeLimitExceeded
from redis import Redis

from app.core.config import get_settings
from app.db.session import get_session_factory
from app.integrations.github import GitHubAppClient
from app.models.ingestion_job import IngestionJobStatus
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.services.github_token_service import GitHubTokenService
from app.services.repository_sync_service import (
    RepositorySyncExecutor,
    RetryableSyncTaskError,
)
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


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
        with session_factory() as db:
            jobs = IngestionJobRepository(db)
            job = jobs.get_by_id(org_uuid, job_uuid)
            if job is not None and job.status == IngestionJobStatus.RUNNING.value:
                if job.attempt_count < job.max_attempts:
                    jobs.schedule_retry(
                        org_uuid,
                        job_uuid,
                        delay_seconds=15,
                        error_code="task_time_limit_exceeded",
                        error_message="Sync task exceeded worker time limit; requeued.",
                        queued_via_celery=False,
                    )
                else:
                    jobs.mark_terminal(
                        org_uuid,
                        job_uuid,
                        status=IngestionJobStatus.FAILED,
                        error_code="task_time_limit_exceeded",
                        error_message="Sync task exceeded worker time limit.",
                    )
                db.commit()
        raise
    except Retry:
        raise
    except Exception:
        logger.exception("Unexpected error in sync_repository_task job_id=%s", job_uuid)
        with session_factory() as db:
            jobs = IngestionJobRepository(db)
            job = jobs.get_by_id(org_uuid, job_uuid)
            if job is not None and job.status == IngestionJobStatus.RUNNING.value:
                if job.attempt_count < job.max_attempts:
                    jobs.schedule_retry(
                        org_uuid,
                        job_uuid,
                        delay_seconds=15,
                        error_code="unexpected_worker_error",
                        error_message="Unexpected worker failure; job requeued.",
                        queued_via_celery=False,
                    )
                else:
                    jobs.mark_terminal(
                        org_uuid,
                        job_uuid,
                        status=IngestionJobStatus.FAILED,
                        error_code="unexpected_worker_error",
                        error_message="Repository synchronization encountered an unexpected error.",
                    )
                db.commit()
        raise
    finally:
        redis_client.close()
