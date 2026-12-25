"""PostgreSQL-backed durable job dispatcher and stale-job reconciler."""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from celery import Celery
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import get_session_factory
from app.models.ingestion_job import IngestionJob, IngestionJobType
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.workers.celery_app import celery_app as default_celery_app

logger = logging.getLogger(__name__)

REPO_SYNC_TASK_NAME = "app.workers.ingestion_tasks.sync_repository_task"
DOC_EXTRACT_TASK_NAME = "app.workers.ingestion_tasks.extract_document_task"
KNOWLEDGE_INDEX_TASK_NAME = "app.workers.ingestion_tasks.index_knowledge_task"
CODE_ANALYSIS_TASK_NAME = "app.workers.ingestion_tasks.analyze_code_structure_task"
INVESTIGATION_TASK_NAME = "app.workers.ingestion_tasks.run_investigation_task"
ACTION_EXECUTE_TASK_NAME = "app.workers.ingestion_tasks.execute_action_task"


def _task_name_for_job(job: IngestionJob) -> str:
    """Map an authoritative PostgreSQL job_type to its Celery task name."""
    if job.job_type == IngestionJobType.REPO_SYNC.value:
        return REPO_SYNC_TASK_NAME
    if job.job_type == IngestionJobType.DOC_EXTRACT.value:
        return DOC_EXTRACT_TASK_NAME
    if job.job_type == IngestionJobType.KNOWLEDGE_INDEX.value:
        return KNOWLEDGE_INDEX_TASK_NAME
    if job.job_type == IngestionJobType.CODE_ANALYSIS.value:
        return CODE_ANALYSIS_TASK_NAME
    if job.job_type == IngestionJobType.INVESTIGATION.value:
        return INVESTIGATION_TASK_NAME
    if job.job_type == IngestionJobType.ACTION_EXECUTE.value:
        return ACTION_EXECUTE_TASK_NAME
    raise ValueError(f"Unsupported ingestion job_type: {job.job_type}")


@dataclass(frozen=True, slots=True)
class DispatchCycleStats:
    """Observable counters returned by a single dispatcher reconciliation pass."""

    requeued_stale: int
    failed_exhausted: int
    claimed: int
    dispatched: int
    dispatch_failed: int


def dispatch_committed_job_best_effort(
    db: Session,
    *,
    organization_id: uuid.UUID,
    job_id: uuid.UUID,
    settings: Settings | None = None,
    celery_client: Celery | None = None,
) -> bool:
    """Immediately attempt to enqueue an already-committed IngestionJob to Celery.

    Any failure leaves the job safely queued in PostgreSQL so the durable
    dispatcher reconciles and delivers it reliably.
    """
    resolved_settings = settings or get_settings()
    resolved_celery = celery_client or default_celery_app
    api_dispatcher_id = f"api:{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
    now = datetime.now(UTC)
    repo = IngestionJobRepository(db)

    job = repo.get_by_id(organization_id, job_id)
    if job is None or job.status != "queued":
        return False

    # Claim briefly to prevent duplicate concurrent enqueue with the background dispatcher.
    from datetime import timedelta

    job.dispatch_claimed_by = api_dispatcher_id
    job.dispatch_claim_expires_at = now + timedelta(
        seconds=resolved_settings.ingestion_dispatcher_claim_ttl_seconds
    )
    db.commit()

    task_id = f"ingestion:{job.id}:{uuid.uuid4().hex[:8]}"
    try:
        resolved_celery.send_task(
            _task_name_for_job(job),
            kwargs={
                "organization_id": str(job.organization_id),
                "job_id": str(job.id),
            },
            task_id=task_id,
            queue="ingestion",
        )
    except Exception:
        logger.warning(
            "Immediate Celery enqueue failed for job_id=%s; leaving queued for durable dispatcher",
            job.id,
            exc_info=True,
        )
        repo.release_dispatch_claim(
            job.organization_id,
            job.id,
            dispatcher_id=api_dispatcher_id,
            backoff_seconds=2,
            error_code="pending_dispatcher_recovery",
            error_message="Immediate broker dispatch failed; awaiting durable dispatcher.",
        )
        db.commit()
        return False

    repo.complete_dispatch_claim(
        job.organization_id,
        job.id,
        dispatcher_id=api_dispatcher_id,
        celery_task_id=task_id,
    )
    db.commit()
    return True


class IngestionDispatcher:
    """Polls PostgreSQL with SKIP LOCKED to dispatch queued jobs and recover stale leases."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        celery_client: Celery,
        settings: Settings,
        dispatcher_id: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._celery = celery_client
        self._settings = settings
        self._dispatcher_id = (
            dispatcher_id
            or f"dispatcher:{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        )

    @property
    def dispatcher_id(self) -> str:
        return self._dispatcher_id

    def run_once(self, *, now: datetime | None = None, batch_size: int = 20) -> DispatchCycleStats:
        """Execute one atomic reconciliation and dispatch cycle."""
        current_time = now or datetime.now(UTC)
        requeued_stale = 0
        failed_exhausted = 0

        # Phase 1: Recover stale running jobs and fail exhausted retries.
        with self._session_factory() as session:
            repo = IngestionJobRepository(session)
            requeued_stale, failed_exhausted = repo.recover_stale_running_jobs(
                now=current_time,
                stale_timeout_seconds=self._settings.ingestion_stale_job_timeout_seconds,
                limit=batch_size,
            )
            session.commit()

        # Phase 2: Claim eligible queued jobs using SKIP LOCKED (short DB transaction).
        claimed_targets: list[tuple[uuid.UUID, uuid.UUID, str]] = []
        with self._session_factory() as session:
            repo = IngestionJobRepository(session)
            claimed_jobs = repo.claim_jobs_for_dispatch(
                dispatcher_id=self._dispatcher_id,
                now=current_time,
                claim_ttl_seconds=self._settings.ingestion_dispatcher_claim_ttl_seconds,
                reconcile_timeout_seconds=self._settings.ingestion_dispatch_reconcile_timeout_seconds,
                limit=batch_size,
            )
            for job in claimed_jobs:
                claimed_targets.append((job.organization_id, job.id, _task_name_for_job(job)))
            session.commit()

        # Phase 3: Enqueue to Redis broker outside DB locks and finalize lease state.
        dispatched = 0
        dispatch_failed = 0
        for org_id, job_id, task_name in claimed_targets:
            task_id = f"ingestion:{job_id}:{uuid.uuid4().hex[:8]}"
            try:
                self._celery.send_task(
                    task_name,
                    kwargs={
                        "organization_id": str(org_id),
                        "job_id": str(job_id),
                    },
                    task_id=task_id,
                    queue="ingestion",
                )
            except Exception:
                dispatch_failed += 1
                logger.warning(
                    "Dispatcher failed to enqueue job_id=%s to Celery; releasing lease",
                    job_id,
                    exc_info=True,
                )
                with self._session_factory() as session:
                    repo = IngestionJobRepository(session)
                    repo.release_dispatch_claim(
                        org_id,
                        job_id,
                        dispatcher_id=self._dispatcher_id,
                        now=datetime.now(UTC),
                        backoff_seconds=5,
                        error_code="broker_dispatch_failed",
                        error_message="Broker unavailable during dispatch; queued for retry.",
                    )
                    session.commit()
                continue

            with self._session_factory() as session:
                repo = IngestionJobRepository(session)
                recorded = repo.complete_dispatch_claim(
                    org_id,
                    job_id,
                    dispatcher_id=self._dispatcher_id,
                    celery_task_id=task_id,
                    dispatched_at=datetime.now(UTC),
                )
                session.commit()
                if recorded:
                    dispatched += 1

        if requeued_stale or failed_exhausted or dispatched or dispatch_failed:
            logger.info(
                "Dispatcher cycle id=%s requeued_stale=%d failed_exhausted=%d "
                "claimed=%d dispatched=%d dispatch_failed=%d",
                self._dispatcher_id,
                requeued_stale,
                failed_exhausted,
                len(claimed_targets),
                dispatched,
                dispatch_failed,
            )

        return DispatchCycleStats(
            requeued_stale=requeued_stale,
            failed_exhausted=failed_exhausted,
            claimed=len(claimed_targets),
            dispatched=dispatched,
            dispatch_failed=dispatch_failed,
        )

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        """Continuously reconcile and dispatch until stop_event is signaled."""
        shutdown = stop_event or threading.Event()
        poll_interval = self._settings.ingestion_dispatcher_poll_interval_seconds
        logger.info(
            "Starting OpsPilot PostgreSQL durable dispatcher id=%s poll_interval=%.2fs",
            self._dispatcher_id,
            poll_interval,
        )
        while not shutdown.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("Unhandled error inside durable dispatcher cycle")
            shutdown.wait(poll_interval)
        logger.info("Stopped OpsPilot durable dispatcher id=%s", self._dispatcher_id)


def main() -> None:
    """CLI entrypoint for running the dedicated PostgreSQL-backed dispatcher process."""
    settings = get_settings()
    configure_logging(settings.log_level)
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %s; shutting down durable dispatcher gracefully", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    dispatcher = IngestionDispatcher(
        session_factory=get_session_factory(),
        celery_client=default_celery_app,
        settings=settings,
    )
    dispatcher.run_forever(stop_event=stop_event)


if __name__ == "__main__":
    main()
