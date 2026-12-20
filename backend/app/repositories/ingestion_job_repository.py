"""Tenant-scoped SQLAlchemy 2 repository for durable IngestionJob persistence."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ingestion_job import (
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
)


def _utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class IngestionJobRepository:
    """Data-access layer for tenant-scoped IngestionJob records and dispatch tracking."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_id(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        project_id: uuid.UUID | None = None,
    ) -> IngestionJob | None:
        """Fetch an IngestionJob strictly within organization_id (and optional project_id)."""
        stmt = select(IngestionJob).where(
            IngestionJob.organization_id == organization_id,
            IngestionJob.id == job_id,
        )
        if project_id is not None:
            stmt = stmt.where(IngestionJob.project_id == project_id)
        return self._db.scalar(stmt)

    def get_active_repo_sync_job(
        self,
        organization_id: uuid.UUID,
        repository_id: uuid.UUID,
    ) -> IngestionJob | None:
        """Return currently queued or running repo_sync job for a repository, if any."""
        stmt = select(IngestionJob).where(
            IngestionJob.organization_id == organization_id,
            IngestionJob.repository_id == repository_id,
            IngestionJob.job_type == IngestionJobType.REPO_SYNC.value,
            IngestionJob.status.in_(
                [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
            ),
        )
        return self._db.scalar(stmt)

    def get_active_doc_extract_job(
        self,
        organization_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> IngestionJob | None:
        """Return currently queued or running doc_extract job for a document, if any."""
        stmt = select(IngestionJob).where(
            IngestionJob.organization_id == organization_id,
            IngestionJob.document_id == document_id,
            IngestionJob.job_type == IngestionJobType.DOC_EXTRACT.value,
            IngestionJob.status.in_(
                [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
            ),
        )
        return self._db.scalar(stmt)

    def list_project_jobs(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        job_type: IngestionJobType | None = None,
        status: IngestionJobStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[IngestionJob]:
        """List recent ingestion jobs for a project within an organization."""
        stmt = select(IngestionJob).where(
            IngestionJob.organization_id == organization_id,
            IngestionJob.project_id == project_id,
        )
        if job_type is not None:
            stmt = stmt.where(IngestionJob.job_type == job_type.value)
        if status is not None:
            stmt = stmt.where(IngestionJob.status == status.value)
        stmt = stmt.order_by(IngestionJob.created_at.desc()).limit(limit).offset(offset)
        return list(self._db.scalars(stmt).all())

    def create_repo_sync_job(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        triggered_by_user_id: uuid.UUID | None = None,
        target_commit_sha: str | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
    ) -> IngestionJob:
        """Insert a queued repository synchronization job in PostgreSQL."""
        job = IngestionJob(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            document_id=None,
            triggered_by_user_id=triggered_by_user_id,
            job_type=IngestionJobType.REPO_SYNC.value,
            status=IngestionJobStatus.QUEUED.value,
            target_commit_sha=target_commit_sha,
            idempotency_key=idempotency_key,
            max_attempts=max_attempts,
        )
        self._db.add(job)
        self._db.flush()
        return job

    def create_doc_extract_job(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        triggered_by_user_id: uuid.UUID | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
    ) -> IngestionJob:
        """Insert a queued document extraction job in PostgreSQL."""
        job = IngestionJob(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=None,
            document_id=document_id,
            triggered_by_user_id=triggered_by_user_id,
            job_type=IngestionJobType.DOC_EXTRACT.value,
            status=IngestionJobStatus.QUEUED.value,
            idempotency_key=idempotency_key,
            max_attempts=max_attempts,
        )
        self._db.add(job)
        self._db.flush()
        return job

    def mark_dispatched(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        celery_task_id: str,
        dispatched_at: datetime | None = None,
    ) -> IngestionJob | None:
        """Record successful Celery task enqueue metadata on the PostgreSQL job row."""
        job = self.get_by_id(organization_id, job_id)
        if job is None:
            return None
        job.celery_task_id = celery_task_id
        job.dispatched_at = dispatched_at or _utcnow()
        self._db.flush()
        return job

    def mark_running(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        celery_task_id: str | None = None,
        started_at: datetime | None = None,
    ) -> IngestionJob | None:
        """Transition a queued job to running and increment attempt_count."""
        job = self.get_by_id(organization_id, job_id)
        if job is None:
            return None
        now = started_at or _utcnow()
        job.status = IngestionJobStatus.RUNNING.value
        job.attempt_count += 1
        job.started_at = job.started_at or now
        job.last_heartbeat_at = now
        if celery_task_id is not None:
            job.celery_task_id = celery_task_id
        self._db.flush()
        return job

    def mark_terminal(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        status: IngestionJobStatus,
        total_items: int | None = None,
        processed_items: int | None = None,
        skipped_items: int | None = None,
        failed_items: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        completed_at: datetime | None = None,
    ) -> IngestionJob | None:
        """Transition an ingestion job to completed, partial, failed, or cancelled."""
        if status not in {
            IngestionJobStatus.COMPLETED,
            IngestionJobStatus.PARTIAL,
            IngestionJobStatus.FAILED,
            IngestionJobStatus.CANCELLED,
        }:
            raise ValueError(f"Unsupported terminal IngestionJobStatus: {status.value}")

        job = self.get_by_id(organization_id, job_id)
        if job is None:
            return None

        job.status = status.value
        if total_items is not None:
            job.total_items = total_items
        if processed_items is not None:
            job.processed_items = processed_items
        if skipped_items is not None:
            job.skipped_items = skipped_items
        if failed_items is not None:
            job.failed_items = failed_items
        job.error_code = error_code
        job.error_message = error_message
        job.completed_at = completed_at or _utcnow()
        job.last_heartbeat_at = job.completed_at
        self._db.flush()
        return job

    def list_undispatched_queued_jobs(
        self,
        *,
        older_than: datetime | None = None,
        limit: int = 50,
    ) -> list[IngestionJob]:
        """Find queued jobs lacking dispatched_at so the durable dispatcher can recover them."""
        stmt = select(IngestionJob).where(
            IngestionJob.status == IngestionJobStatus.QUEUED.value,
            IngestionJob.dispatched_at.is_(None),
        )
        if older_than is not None:
            stmt = stmt.where(IngestionJob.created_at <= older_than)
        stmt = stmt.order_by(IngestionJob.created_at.asc()).limit(limit)
        return list(self._db.scalars(stmt).all())
