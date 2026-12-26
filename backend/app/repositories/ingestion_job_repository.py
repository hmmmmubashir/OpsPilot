"""Tenant-scoped SQLAlchemy 2 repository for durable IngestionJob persistence."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.models.approval import ActionProposal
from app.models.document import Document, DocumentStatus
from app.models.execution import (
    ActionExecution,
    ExecutionAuditEventType,
    ExecutionStage,
    ExecutionStatus,
)
from app.models.ingestion_job import (
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
)
from app.models.investigation import (
    Investigation,
    InvestigationEventType,
    InvestigationStatus,
)
from app.models.repository import Repository, RepositoryIndexStatus


def _utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def execution_has_ambiguous_remote_state(
    stage: ExecutionStage,
    execution: ActionExecution | None = None,
) -> bool:
    """Return True if remote GitHub side effects may exist at or beyond this checkpoint."""
    if stage in {
        ExecutionStage.BRANCH_OBJECTS_CREATED,
        ExecutionStage.BRANCH_CREATED,
        ExecutionStage.PULL_REQUEST_CREATED,
        ExecutionStage.REMOTE_VERIFIED,
    }:
        return True
    if execution is not None and (
        execution.resulting_commit_sha is not None
        or execution.created_pull_request_number is not None
    ):
        return True
    return False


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
        for_update: bool = False,
    ) -> IngestionJob | None:
        """Fetch an IngestionJob strictly within organization_id (and optional project_id)."""
        stmt = select(IngestionJob).where(
            IngestionJob.organization_id == organization_id,
            IngestionJob.id == job_id,
        )
        if project_id is not None:
            stmt = stmt.where(IngestionJob.project_id == project_id)
        if for_update:
            stmt = stmt.with_for_update()
        return self._db.scalar(stmt)

    def get_by_id_for_update(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        project_id: uuid.UUID | None = None,
    ) -> IngestionJob | None:
        """Lock and fetch an IngestionJob strictly within tenant scope."""
        return self.get_by_id(
            organization_id,
            job_id,
            project_id=project_id,
            for_update=True,
        )

    def get_active_repo_sync_job(
        self,
        organization_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        project_id: uuid.UUID | None = None,
        for_update: bool = False,
    ) -> IngestionJob | None:
        """Return newest queued or running repo_sync job for a repository, if any."""
        stmt = select(IngestionJob).where(
            IngestionJob.organization_id == organization_id,
            IngestionJob.repository_id == repository_id,
            IngestionJob.job_type == IngestionJobType.REPO_SYNC.value,
            IngestionJob.status.in_(
                [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
            ),
        )
        if project_id is not None:
            stmt = stmt.where(IngestionJob.project_id == project_id)
        stmt = stmt.order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc()).limit(1)
        if for_update:
            stmt = stmt.with_for_update()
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

    def list_project_jobs_paginated(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        job_type: IngestionJobType | None = None,
        status: IngestionJobStatus | None = None,
        repository_id: uuid.UUID | None = None,
        document_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[IngestionJob], int]:
        """List project-scoped ingestion jobs newest-first alongside total count."""
        conditions = [
            IngestionJob.organization_id == organization_id,
            IngestionJob.project_id == project_id,
        ]
        if job_type is not None:
            conditions.append(IngestionJob.job_type == job_type.value)
        if status is not None:
            conditions.append(IngestionJob.status == status.value)
        if repository_id is not None:
            conditions.append(IngestionJob.repository_id == repository_id)
        if document_id is not None:
            conditions.append(IngestionJob.document_id == document_id)

        total = int(self._db.scalar(select(func.count(IngestionJob.id)).where(*conditions)) or 0)
        items = list(
            self._db.scalars(
                select(IngestionJob)
                .where(*conditions)
                .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return items, total

    def reset_job_for_manual_retry(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> tuple[str, IngestionJob | None]:
        """Atomically reset an eligible failed/partial job back to queued for retry."""
        job = self._db.scalar(
            select(IngestionJob)
            .where(
                IngestionJob.organization_id == organization_id,
                IngestionJob.project_id == project_id,
                IngestionJob.id == job_id,
            )
            .with_for_update()
        )
        if job is None:
            return "not_found", None

        if job.status not in {
            IngestionJobStatus.FAILED.value,
            IngestionJobStatus.PARTIAL.value,
        }:
            return "invalid_state", job

        job.status = IngestionJobStatus.QUEUED.value
        job.attempt_count = 0
        job.total_items = 0
        job.processed_items = 0
        job.skipped_items = 0
        job.failed_items = 0
        job.dispatched_at = None
        job.dispatch_claimed_by = None
        job.dispatch_claim_expires_at = None
        job.started_at = None
        job.completed_at = None
        job.last_heartbeat_at = None
        job.rescan_requested = False
        job.rescan_repository_id = None
        job.error_code = None
        job.error_message = None
        job.idempotency_key = f"retry:{job.id}:{uuid.uuid4().hex[:12]}"
        self._db.flush()
        return "requeued", job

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

    def get_repo_job_by_id(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> IngestionJob | None:
        """Fetch an IngestionJob strictly scoped by org, project, repository, and job ID."""
        stmt = select(IngestionJob).where(
            IngestionJob.organization_id == organization_id,
            IngestionJob.project_id == project_id,
            IngestionJob.repository_id == repository_id,
            IngestionJob.id == job_id,
        )
        return self._db.scalar(stmt)

    def list_repo_jobs(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        status: IngestionJobStatus | None = None,
        job_type: IngestionJobType | None = IngestionJobType.REPO_SYNC,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[IngestionJob], int]:
        """List repository synchronization jobs newest-first with total count."""
        conditions = [
            IngestionJob.organization_id == organization_id,
            IngestionJob.project_id == project_id,
            IngestionJob.repository_id == repository_id,
        ]
        if job_type is not None:
            conditions.append(IngestionJob.job_type == job_type.value)
        if status is not None:
            conditions.append(IngestionJob.status == status.value)

        total = int(self._db.scalar(select(func.count(IngestionJob.id)).where(*conditions)) or 0)
        items = list(
            self._db.scalars(
                select(IngestionJob)
                .where(*conditions)
                .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return items, total

    def create_repo_sync_job(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        triggered_by_user_id: uuid.UUID | None = None,
        target_commit_sha: str | None = None,
        force_sync: bool = False,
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
            force_sync=force_sync,
            idempotency_key=idempotency_key,
            max_attempts=max_attempts,
        )
        self._db.add(job)
        self._db.flush()
        return job

    def get_active_action_execute_job(
        self,
        organization_id: uuid.UUID,
        action_execution_id: uuid.UUID,
    ) -> IngestionJob | None:
        """Return currently queued or running action_execute job for an execution, if any."""
        stmt = (
            select(IngestionJob)
            .where(
                IngestionJob.organization_id == organization_id,
                IngestionJob.action_execution_id == action_execution_id,
                IngestionJob.job_type == IngestionJobType.ACTION_EXECUTE.value,
                IngestionJob.status.in_(
                    [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
                ),
            )
            .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
            .limit(1)
        )
        return self._db.scalar(stmt)

    def create_action_execute_job(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        action_execution_id: uuid.UUID,
        triggered_by_user_id: uuid.UUID | None = None,
        target_commit_sha: str | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
    ) -> IngestionJob:
        """Insert a queued controlled GitHub execution job in PostgreSQL."""
        job = IngestionJob(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            document_id=None,
            action_execution_id=action_execution_id,
            triggered_by_user_id=triggered_by_user_id,
            job_type=IngestionJobType.ACTION_EXECUTE.value,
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

    def find_overlapping_knowledge_index_jobs(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        repository_id: uuid.UUID | None = None,
        document_id: uuid.UUID | None = None,
        document_repository_id: uuid.UUID | None = None,
        exclude_job_id: uuid.UUID | None = None,
        for_update: bool = False,
    ) -> list[IngestionJob]:
        """Find all active (queued/running) knowledge_index jobs overlapping the target scope.

        Hierarchy overlap rules within `(organization_id, project_id)`:
        - Project-wide request (`repository_id=None, document_id=None`) overlaps ALL active jobs.
        - Repository request (`repository_id=R`) overlaps project-wide jobs, jobs for `R`,
          and document-level jobs whose target document belongs to `R`.
        - Document request (`document_id=D`) overlaps project-wide jobs, active jobs for `D`,
          and repository-level jobs for `D.repository_id` (if `D` belongs to a repository).
        """
        if repository_id is not None and document_id is not None:
            raise ValueError("Target cannot bind both repository_id and document_id.")

        conditions = [
            IngestionJob.organization_id == organization_id,
            IngestionJob.project_id == project_id,
            IngestionJob.job_type == IngestionJobType.KNOWLEDGE_INDEX.value,
            IngestionJob.status.in_(
                [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
            ),
        ]
        if exclude_job_id is not None:
            conditions.append(IngestionJob.id != exclude_job_id)

        project_wide_cond = and_(
            IngestionJob.repository_id.is_(None),
            IngestionJob.document_id.is_(None),
        )
        if repository_id is not None:
            repo_doc_ids = select(Document.id).where(
                Document.organization_id == organization_id,
                Document.project_id == project_id,
                Document.repository_id == repository_id,
            )
            conditions.append(
                or_(
                    project_wide_cond,
                    IngestionJob.repository_id == repository_id,
                    IngestionJob.document_id.in_(repo_doc_ids),
                )
            )
        elif document_id is not None:
            resolved_repo_id = document_repository_id
            if resolved_repo_id is None:
                resolved_repo_id = self._db.scalar(
                    select(Document.repository_id).where(
                        Document.organization_id == organization_id,
                        Document.project_id == project_id,
                        Document.id == document_id,
                    )
                )
            doc_overlap_clauses = [
                project_wide_cond,
                IngestionJob.document_id == document_id,
            ]
            if resolved_repo_id is not None:
                doc_overlap_clauses.append(IngestionJob.repository_id == resolved_repo_id)
            conditions.append(or_(*doc_overlap_clauses))

        stmt = (
            select(IngestionJob)
            .where(*conditions)
            .order_by(IngestionJob.created_at.asc(), IngestionJob.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update()
        return list(self._db.scalars(stmt).all())

    def get_active_knowledge_index_job(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        repository_id: uuid.UUID | None = None,
        document_id: uuid.UUID | None = None,
    ) -> IngestionJob | None:
        """Return any active (queued/running) knowledge indexing job for the exact target."""
        stmt = (
            select(IngestionJob)
            .where(
                IngestionJob.organization_id == organization_id,
                IngestionJob.project_id == project_id,
                IngestionJob.job_type == IngestionJobType.KNOWLEDGE_INDEX.value,
                IngestionJob.status.in_(
                    [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
                ),
                (
                    IngestionJob.repository_id == repository_id
                    if repository_id is not None
                    else IngestionJob.repository_id.is_(None)
                ),
                (
                    IngestionJob.document_id == document_id
                    if document_id is not None
                    else IngestionJob.document_id.is_(None)
                ),
            )
            .order_by(IngestionJob.created_at.desc())
        )
        return self._db.scalar(stmt)

    def create_knowledge_index_job(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID | None = None,
        document_id: uuid.UUID | None = None,
        triggered_by_user_id: uuid.UUID | None = None,
        force_reindex: bool = False,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
    ) -> IngestionJob:
        """Insert a queued knowledge chunking/embedding indexing job in PostgreSQL."""
        if repository_id is not None and document_id is not None:
            raise ValueError("knowledge_index job cannot bind both repository_id and document_id.")
        job = IngestionJob(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            document_id=document_id,
            triggered_by_user_id=triggered_by_user_id,
            job_type=IngestionJobType.KNOWLEDGE_INDEX.value,
            status=IngestionJobStatus.QUEUED.value,
            force_sync=force_reindex,
            idempotency_key=idempotency_key,
            max_attempts=max_attempts,
        )
        self._db.add(job)
        self._db.flush()
        return job

    def get_active_code_analysis_job(
        self,
        organization_id: uuid.UUID,
        repository_id: uuid.UUID,
        snapshot_id: uuid.UUID,
    ) -> IngestionJob | None:
        """Return currently queued or running code_analysis job for one repo snapshot."""
        stmt = select(IngestionJob).where(
            IngestionJob.organization_id == organization_id,
            IngestionJob.repository_id == repository_id,
            IngestionJob.snapshot_id == snapshot_id,
            IngestionJob.job_type == IngestionJobType.CODE_ANALYSIS.value,
            IngestionJob.status.in_(
                [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
            ),
        )
        return self._db.scalar(stmt)

    def create_code_analysis_job(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        snapshot_id: uuid.UUID,
        target_commit_sha: str | None = None,
        triggered_by_user_id: uuid.UUID | None = None,
        force_rebuild: bool = False,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
    ) -> IngestionJob:
        """Insert a queued repository AST code_analysis job in PostgreSQL."""
        job = IngestionJob(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            document_id=None,
            snapshot_id=snapshot_id,
            analysis_run_id=None,
            triggered_by_user_id=triggered_by_user_id,
            job_type=IngestionJobType.CODE_ANALYSIS.value,
            status=IngestionJobStatus.QUEUED.value,
            target_commit_sha=target_commit_sha,
            force_sync=force_rebuild,
            idempotency_key=idempotency_key,
            max_attempts=max_attempts,
        )
        self._db.add(job)
        self._db.flush()
        return job

    def get_active_investigation_job(
        self,
        organization_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> IngestionJob | None:
        """Return currently queued or running investigation job for an investigation, if any."""
        stmt = select(IngestionJob).where(
            IngestionJob.organization_id == organization_id,
            IngestionJob.investigation_id == investigation_id,
            IngestionJob.job_type == IngestionJobType.INVESTIGATION.value,
            IngestionJob.status.in_(
                [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
            ),
        )
        return self._db.scalar(stmt)

    def create_investigation_job(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        repository_id: uuid.UUID | None = None,
        triggered_by_user_id: uuid.UUID | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
    ) -> IngestionJob:
        """Insert a queued durable investigation execution job in PostgreSQL."""
        job = IngestionJob(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            document_id=None,
            investigation_id=investigation_id,
            triggered_by_user_id=triggered_by_user_id,
            job_type=IngestionJobType.INVESTIGATION.value,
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

    def claim_jobs_for_dispatch(
        self,
        *,
        dispatcher_id: str,
        now: datetime | None = None,
        claim_ttl_seconds: int = 30,
        reconcile_timeout_seconds: int = 60,
        limit: int = 20,
    ) -> list[IngestionJob]:
        """Safely claim eligible queued jobs using SELECT ... FOR UPDATE SKIP LOCKED."""
        current_time = now or _utcnow()
        reconcile_cutoff = current_time - timedelta(seconds=reconcile_timeout_seconds)
        claim_expires_at = current_time + timedelta(seconds=claim_ttl_seconds)

        stmt = (
            select(IngestionJob)
            .where(
                IngestionJob.status == IngestionJobStatus.QUEUED.value,
                IngestionJob.attempt_count < IngestionJob.max_attempts,
                or_(
                    IngestionJob.dispatched_at.is_(None),
                    IngestionJob.dispatched_at <= reconcile_cutoff,
                ),
                or_(
                    IngestionJob.dispatch_claim_expires_at.is_(None),
                    IngestionJob.dispatch_claim_expires_at <= current_time,
                ),
            )
            .order_by(IngestionJob.created_at.asc(), IngestionJob.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        claimed = list(self._db.scalars(stmt).all())
        for job in claimed:
            job.dispatch_claimed_by = dispatcher_id
            job.dispatch_claim_expires_at = claim_expires_at
        if claimed:
            self._db.flush()
        return claimed

    def complete_dispatch_claim(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        dispatcher_id: str,
        celery_task_id: str,
        dispatched_at: datetime | None = None,
    ) -> bool:
        """Record Celery dispatch completion while verifying the caller still holds the lease."""
        now = dispatched_at or _utcnow()
        result = self._db.execute(
            update(IngestionJob)
            .where(
                IngestionJob.organization_id == organization_id,
                IngestionJob.id == job_id,
                IngestionJob.status == IngestionJobStatus.QUEUED.value,
                IngestionJob.dispatch_claimed_by == dispatcher_id,
            )
            .values(
                dispatched_at=now,
                celery_task_id=celery_task_id,
                dispatch_claimed_by=None,
                dispatch_claim_expires_at=None,
            )
        )
        self._db.flush()
        return bool(result.rowcount)

    def release_dispatch_claim(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        dispatcher_id: str,
        now: datetime | None = None,
        backoff_seconds: int = 5,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> bool:
        """Release a dispatch lease cleanly with backoff when broker dispatch fails."""
        current_time = now or _utcnow()
        next_eligible = current_time + timedelta(seconds=backoff_seconds)
        values: dict[str, object] = {
            "dispatch_claimed_by": None,
            "dispatch_claim_expires_at": next_eligible,
        }
        if error_code is not None:
            values["error_code"] = error_code
        if error_message is not None:
            values["error_message"] = error_message

        result = self._db.execute(
            update(IngestionJob)
            .where(
                IngestionJob.organization_id == organization_id,
                IngestionJob.id == job_id,
                IngestionJob.status == IngestionJobStatus.QUEUED.value,
                IngestionJob.dispatch_claimed_by == dispatcher_id,
            )
            .values(**values)
        )
        self._db.flush()
        return bool(result.rowcount)

    def claim_for_running(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        celery_task_id: str | None = None,
        now: datetime | None = None,
        stale_timeout_seconds: int = 300,
    ) -> tuple[str, IngestionJob | None]:
        """Atomically claim a queued (or stale running) job for worker execution.

        Returns one of:
        - ("claimed", job)
        - ("already_terminal", job)
        - ("already_running", job)
        - ("retry_exhausted", job)
        - ("missing", None)
        """
        current_time = now or _utcnow()
        job = self._db.scalar(
            select(IngestionJob)
            .where(
                IngestionJob.organization_id == organization_id,
                IngestionJob.id == job_id,
            )
            .with_for_update()
        )
        if job is None:
            return "missing", None

        if job.status in {
            IngestionJobStatus.COMPLETED.value,
            IngestionJobStatus.PARTIAL.value,
            IngestionJobStatus.FAILED.value,
            IngestionJobStatus.CANCELLED.value,
        }:
            return "already_terminal", job

        stale_cutoff = current_time - timedelta(seconds=stale_timeout_seconds)
        if job.status == IngestionJobStatus.RUNNING.value:
            heartbeat = job.last_heartbeat_at or job.started_at or job.updated_at
            if heartbeat is not None and heartbeat > stale_cutoff:
                return "already_running", job

        if job.attempt_count >= job.max_attempts:
            job.status = IngestionJobStatus.FAILED.value
            job.error_code = job.error_code or "retry_exhausted"
            job.error_message = (
                job.error_message or "Ingestion job exceeded maximum retry attempts."
            )
            job.completed_at = current_time
            job.last_heartbeat_at = current_time
            job.dispatch_claimed_by = None
            job.dispatch_claim_expires_at = None
            self._db.flush()
            return "retry_exhausted", job

        job.status = IngestionJobStatus.RUNNING.value
        job.attempt_count += 1
        job.started_at = job.started_at or current_time
        job.last_heartbeat_at = current_time
        job.dispatch_claimed_by = None
        job.dispatch_claim_expires_at = None
        if celery_task_id is not None:
            job.celery_task_id = celery_task_id
        self._db.flush()
        return "claimed", job

    def update_progress_heartbeat(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        total_items: int | None = None,
        processed_items: int | None = None,
        skipped_items: int | None = None,
        failed_items: int | None = None,
        target_commit_sha: str | None = None,
        now: datetime | None = None,
    ) -> IngestionJob | None:
        """Persist incremental batch progress and worker heartbeat timestamp."""
        job = self.get_by_id(organization_id, job_id)
        if job is None or job.status != IngestionJobStatus.RUNNING.value:
            return None

        if total_items is not None:
            job.total_items = total_items
        if processed_items is not None:
            job.processed_items = processed_items
        if skipped_items is not None:
            job.skipped_items = skipped_items
        if failed_items is not None:
            job.failed_items = failed_items
        if target_commit_sha is not None:
            job.target_commit_sha = target_commit_sha
        job.last_heartbeat_at = now or _utcnow()
        self._db.flush()
        return job

    def schedule_retry(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        delay_seconds: int,
        error_code: str,
        error_message: str,
        now: datetime | None = None,
        queued_via_celery: bool = True,
    ) -> IngestionJob | None:
        """Requeue a failed attempt cleanly while tracking retry delay and diagnostics."""
        current_time = now or _utcnow()
        job = self.get_by_id(organization_id, job_id)
        if job is None:
            return None

        job.status = IngestionJobStatus.QUEUED.value
        job.error_code = error_code
        job.error_message = error_message
        job.dispatch_claimed_by = None
        if queued_via_celery:
            # Allow Celery countdown to execute; dispatcher recovers after countdown + grace.
            job.dispatched_at = current_time
            job.dispatch_claim_expires_at = current_time + timedelta(seconds=delay_seconds + 30)
        else:
            job.dispatched_at = None
            job.dispatch_claim_expires_at = current_time + timedelta(seconds=delay_seconds)
        job.last_heartbeat_at = current_time
        self._db.flush()
        return job

    def recover_stale_running_jobs(
        self,
        *,
        now: datetime | None = None,
        stale_timeout_seconds: int = 300,
        limit: int = 20,
    ) -> tuple[int, int]:
        """Requeue stale running jobs or fail them once retry limits are exhausted."""
        current_time = now or _utcnow()
        cutoff = current_time - timedelta(seconds=stale_timeout_seconds)

        stale_candidates = self._db.execute(
            select(
                IngestionJob.id,
                IngestionJob.job_type,
                IngestionJob.organization_id,
                IngestionJob.project_id,
                IngestionJob.repository_id,
                IngestionJob.action_execution_id,
            )
            .where(
                IngestionJob.status == IngestionJobStatus.RUNNING.value,
                func.coalesce(
                    IngestionJob.last_heartbeat_at,
                    IngestionJob.started_at,
                    IngestionJob.updated_at,
                )
                <= cutoff,
            )
            .order_by(IngestionJob.created_at.asc())
            .limit(limit)
        ).all()

        requeued = 0
        failed = 0
        mutated = False
        for jid, jtype, org_id, proj_id, repo_id, exec_id in stale_candidates:
            locked_exec: ActionExecution | None = None
            if jtype == IngestionJobType.REPO_SYNC.value and repo_id is not None:
                # Canonical lock order: Repository -> ActionProposal -> IngestionJob -> Snapshot.
                locked_repo = self._db.scalar(
                    select(Repository)
                    .where(
                        Repository.organization_id == org_id,
                        Repository.project_id == proj_id,
                        Repository.id == repo_id,
                    )
                    .with_for_update(skip_locked=True)
                )
                if locked_repo is None:
                    continue
            elif jtype == IngestionJobType.ACTION_EXECUTE.value:
                acquired, locked_exec = self._lock_action_execution_aggregate_skip_locked(
                    organization_id=org_id,
                    project_id=proj_id,
                    repository_id=repo_id,
                    execution_id=exec_id,
                )
                if not acquired:
                    continue

            job = self._db.scalar(
                select(IngestionJob)
                .where(
                    IngestionJob.id == jid,
                    IngestionJob.status == IngestionJobStatus.RUNNING.value,
                    func.coalesce(
                        IngestionJob.last_heartbeat_at,
                        IngestionJob.started_at,
                        IngestionJob.updated_at,
                    )
                    <= cutoff,
                )
                .with_for_update(skip_locked=True)
            )
            if job is None:
                continue

            mutated = True
            if (
                job.job_type == IngestionJobType.ACTION_EXECUTE.value
                and locked_exec is not None
                and locked_exec.status
                in {
                    ExecutionStatus.CANCELLED.value,
                    ExecutionStatus.SUCCEEDED.value,
                    ExecutionStatus.FAILED.value,
                    ExecutionStatus.NEEDS_RECONCILIATION.value,
                }
            ):
                if locked_exec.status == ExecutionStatus.CANCELLED.value:
                    job.status = IngestionJobStatus.CANCELLED.value
                elif locked_exec.status == ExecutionStatus.SUCCEEDED.value:
                    job.status = IngestionJobStatus.COMPLETED.value
                else:
                    job.status = IngestionJobStatus.FAILED.value
                    job.error_code = locked_exec.failure_code or "stale_job_recovered"
                    job.error_message = (
                        locked_exec.failure_message
                        or "Execution reached terminal state before stale-job recovery."
                    )
                    failed += 1
                job.completed_at = current_time
                job.last_heartbeat_at = current_time
                job.dispatch_claimed_by = None
                job.dispatch_claim_expires_at = None
                continue

            if job.attempt_count < job.max_attempts:
                job.status = IngestionJobStatus.QUEUED.value
                job.dispatched_at = None
                job.dispatch_claimed_by = None
                job.dispatch_claim_expires_at = None
                job.error_code = "stale_job_recovered"
                job.error_message = "Worker heartbeat timed out; job requeued for recovery."
                if (
                    job.job_type == IngestionJobType.INVESTIGATION.value
                    and job.investigation_id is not None
                ):
                    self._db.execute(
                        update(Investigation)
                        .where(
                            Investigation.organization_id == job.organization_id,
                            Investigation.id == job.investigation_id,
                            Investigation.status == InvestigationStatus.RUNNING.value,
                        )
                        .values(
                            status=InvestigationStatus.QUEUED.value,
                            error_code=job.error_code,
                            error_message=job.error_message,
                        )
                    )
                    from app.repositories.investigation_repository import InvestigationRepository

                    InvestigationRepository(self._db).append_event(
                        job.organization_id,
                        job.project_id,
                        job.investigation_id,
                        event_type=InvestigationEventType.INVESTIGATION_QUEUED,
                        status=InvestigationStatus.QUEUED.value,
                        message="Worker interruption detected; investigation requeued.",
                        metadata_json={"error_code": "stale_job_recovered"},
                    )
                elif (
                    job.job_type == IngestionJobType.ACTION_EXECUTE.value
                    and job.action_execution_id is not None
                ):
                    self.transition_action_execution_for_retry(
                        organization_id=job.organization_id,
                        project_id=job.project_id,
                        execution_id=job.action_execution_id,
                        error_code=job.error_code,
                        error_message=(
                            "Worker heartbeat timed out; execution requeued for recovery."
                        ),
                        locked_execution=locked_exec,
                    )
                requeued += 1
            else:
                self._mark_exhausted_job_and_target_failed(
                    job,
                    now=current_time,
                    error_code="retry_exhausted",
                    error_message=(
                        "Ingestion job exceeded maximum retry attempts after worker timeout."
                    ),
                    locked_execution=locked_exec,
                )
                failed += 1

        # Also fail any queued jobs that somehow hit attempt_count >= max_attempts cleanly.
        exhausted_candidates = self._db.execute(
            select(
                IngestionJob.id,
                IngestionJob.job_type,
                IngestionJob.organization_id,
                IngestionJob.project_id,
                IngestionJob.repository_id,
                IngestionJob.action_execution_id,
            )
            .where(
                and_(
                    IngestionJob.status == IngestionJobStatus.QUEUED.value,
                    IngestionJob.attempt_count >= IngestionJob.max_attempts,
                )
            )
            .limit(limit)
        ).all()
        for jid, jtype, org_id, proj_id, repo_id, exec_id in exhausted_candidates:
            locked_exec = None
            if jtype == IngestionJobType.REPO_SYNC.value and repo_id is not None:
                locked_repo = self._db.scalar(
                    select(Repository)
                    .where(
                        Repository.organization_id == org_id,
                        Repository.project_id == proj_id,
                        Repository.id == repo_id,
                    )
                    .with_for_update(skip_locked=True)
                )
                if locked_repo is None:
                    continue
            elif jtype == IngestionJobType.ACTION_EXECUTE.value:
                acquired, locked_exec = self._lock_action_execution_aggregate_skip_locked(
                    organization_id=org_id,
                    project_id=proj_id,
                    repository_id=repo_id,
                    execution_id=exec_id,
                )
                if not acquired:
                    continue

            job = self._db.scalar(
                select(IngestionJob)
                .where(
                    IngestionJob.id == jid,
                    IngestionJob.status == IngestionJobStatus.QUEUED.value,
                    IngestionJob.attempt_count >= IngestionJob.max_attempts,
                )
                .with_for_update(skip_locked=True)
            )
            if job is None:
                continue

            mutated = True
            self._mark_exhausted_job_and_target_failed(
                job,
                now=current_time,
                error_code=job.error_code or "retry_exhausted",
                error_message=job.error_message or "Ingestion job exhausted retry budget.",
                locked_execution=locked_exec,
            )
            failed += 1

        if mutated:
            self._db.flush()
        return requeued, failed

    def _lock_action_execution_aggregate_skip_locked(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID | None,
        repository_id: uuid.UUID | None,
        execution_id: uuid.UUID | None,
    ) -> tuple[bool, ActionExecution | None]:
        """Acquire Repository -> ActionProposal -> ActionExecution locks with SKIP LOCKED."""
        proposal_id: uuid.UUID | None = None
        if execution_id is not None:
            proposal_id = self._db.scalar(
                select(ActionExecution.proposal_id).where(
                    ActionExecution.organization_id == organization_id,
                    ActionExecution.id == execution_id,
                )
            )

        if repository_id is not None and project_id is not None:
            locked_repo = self._db.scalar(
                select(Repository)
                .where(
                    Repository.organization_id == organization_id,
                    Repository.project_id == project_id,
                    Repository.id == repository_id,
                )
                .with_for_update(skip_locked=True)
            )
            if locked_repo is None:
                return False, None

        if proposal_id is not None and project_id is not None:
            locked_proposal = self._db.scalar(
                select(ActionProposal)
                .where(
                    ActionProposal.organization_id == organization_id,
                    ActionProposal.project_id == project_id,
                    ActionProposal.id == proposal_id,
                )
                .with_for_update(skip_locked=True)
            )
            if locked_proposal is None:
                return False, None

        locked_exec: ActionExecution | None = None
        if execution_id is not None:
            stmt = select(ActionExecution).where(
                ActionExecution.organization_id == organization_id,
                ActionExecution.id == execution_id,
            )
            if project_id is not None:
                stmt = stmt.where(ActionExecution.project_id == project_id)
            locked_exec = self._db.scalar(stmt.with_for_update(skip_locked=True))
            if locked_exec is None:
                return False, None
        return True, locked_exec

    def transition_action_execution_for_retry(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        execution_id: uuid.UUID,
        error_code: str,
        error_message: str,
        actor_user_id: uuid.UUID | None = None,
        metadata_json: dict[str, object] | None = None,
        locked_execution: ActionExecution | None = None,
    ) -> ActionExecution | None:
        """Record an automatic retry on a RUNNING ActionExecution preserving current_stage."""
        from app.repositories.execution_repository import ExecutionRepository

        exec_repo = ExecutionRepository(self._db)
        execution = (
            locked_execution
            if locked_execution is not None
            else exec_repo.get_by_id(
                organization_id,
                project_id,
                execution_id,
                for_update=True,
            )
        )
        if execution is None or execution.status != ExecutionStatus.RUNNING.value:
            return execution

        stage = ExecutionStage(execution.current_stage)
        execution.failure_code = error_code
        execution.failure_message = error_message
        execution.completed_at = None
        exec_repo.append_audit_event(
            execution=execution,
            event_type=ExecutionAuditEventType.EXECUTION_RETRY_QUEUED,
            actor_user_id=actor_user_id,
            previous_status=ExecutionStatus.RUNNING,
            new_status=ExecutionStatus.RUNNING,
            previous_stage=stage,
            new_stage=stage,
            metadata=metadata_json or {"error_code": error_code},
        )
        self._db.flush()
        return execution

    def transition_action_execution_on_failure_or_exhaustion(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        execution_id: uuid.UUID,
        error_code: str,
        error_message: str,
        now: datetime | None = None,
        actor_user_id: uuid.UUID | None = None,
        metadata_json: dict[str, object] | None = None,
        locked_execution: ActionExecution | None = None,
        remote_absent_confirmed: bool = False,
    ) -> ActionExecution | None:
        """Mark an ActionExecution FAILED or NEEDS_RECONCILIATION based on remote side effects."""
        from app.repositories.execution_repository import ExecutionRepository

        current_time = now or _utcnow()
        exec_repo = ExecutionRepository(self._db)
        execution = (
            locked_execution
            if locked_execution is not None
            else exec_repo.get_by_id(
                organization_id,
                project_id,
                execution_id,
                for_update=True,
            )
        )
        if execution is None or execution.status not in {
            ExecutionStatus.QUEUED.value,
            ExecutionStatus.RUNNING.value,
        }:
            return execution

        prev_status = ExecutionStatus(execution.status)
        stage = ExecutionStage(execution.current_stage)
        remote_mutated = (
            False
            if remote_absent_confirmed
            else execution_has_ambiguous_remote_state(stage, execution)
        )
        target_status = (
            ExecutionStatus.NEEDS_RECONCILIATION if remote_mutated else ExecutionStatus.FAILED
        )
        event_type = (
            ExecutionAuditEventType.NEEDS_RECONCILIATION
            if remote_mutated
            else ExecutionAuditEventType.EXECUTION_FAILED
        )
        execution.status = target_status.value
        execution.failure_code = error_code
        execution.failure_message = error_message
        execution.completed_at = current_time
        exec_repo.append_audit_event(
            execution=execution,
            event_type=event_type,
            actor_user_id=actor_user_id,
            previous_status=prev_status,
            new_status=target_status,
            previous_stage=stage,
            new_stage=stage,
            metadata=metadata_json or {"error_code": error_code},
        )
        self._db.flush()
        return execution

    def _mark_exhausted_job_and_target_failed(
        self,
        job: IngestionJob,
        *,
        now: datetime,
        error_code: str,
        error_message: str,
        locked_execution: ActionExecution | None = None,
    ) -> None:
        """Transition an exhausted job and its parent indexing/processing target to failed."""
        job.status = IngestionJobStatus.FAILED.value
        job.completed_at = now
        job.last_heartbeat_at = now
        job.dispatch_claimed_by = None
        job.dispatch_claim_expires_at = None
        job.error_code = error_code
        job.error_message = error_message

        if job.job_type == IngestionJobType.REPO_SYNC.value and job.repository_id is not None:
            self._db.execute(
                update(Repository)
                .where(
                    Repository.organization_id == job.organization_id,
                    Repository.id == job.repository_id,
                    Repository.index_status == RepositoryIndexStatus.INDEXING.value,
                )
                .values(
                    index_status=RepositoryIndexStatus.FAILED.value,
                    last_error_message=error_message,
                )
            )
        if job.job_type == IngestionJobType.DOC_EXTRACT.value and job.document_id is not None:
            self._db.execute(
                update(Document)
                .where(
                    Document.organization_id == job.organization_id,
                    Document.id == job.document_id,
                    Document.status.in_(
                        [DocumentStatus.PENDING.value, DocumentStatus.PROCESSING.value]
                    ),
                )
                .values(
                    status=DocumentStatus.FAILED.value,
                    error_code=error_code,
                    error_message=error_message,
                )
            )
        if (
            job.job_type == IngestionJobType.INVESTIGATION.value
            and job.investigation_id is not None
        ):
            self._db.execute(
                update(Investigation)
                .where(
                    Investigation.organization_id == job.organization_id,
                    Investigation.id == job.investigation_id,
                    Investigation.status.in_(
                        [InvestigationStatus.QUEUED.value, InvestigationStatus.RUNNING.value]
                    ),
                )
                .values(
                    status=InvestigationStatus.FAILED.value,
                    error_code=error_code,
                    error_message=error_message,
                    completed_at=now,
                )
            )
            from app.repositories.investigation_repository import InvestigationRepository

            InvestigationRepository(self._db).append_event(
                job.organization_id,
                job.project_id,
                job.investigation_id,
                event_type=InvestigationEventType.INVESTIGATION_FAILED,
                status=InvestigationStatus.FAILED.value,
                message=error_message,
                metadata_json={"error_code": error_code},
            )
        if (
            job.job_type == IngestionJobType.ACTION_EXECUTE.value
            and job.action_execution_id is not None
        ):
            self.transition_action_execution_on_failure_or_exhaustion(
                organization_id=job.organization_id,
                project_id=job.project_id,
                execution_id=job.action_execution_id,
                error_code=error_code,
                error_message=error_message,
                now=now,
                locked_execution=locked_execution,
            )
