"""Controlled GitHub ActionExecution worker executor (Increment 1 durable lifecycle)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.integrations.github import GitHubAppClient
from app.models.execution import (
    ExecutionAuditEventType,
    ExecutionStage,
    ExecutionStatus,
)
from app.models.ingestion_job import IngestionJobStatus, IngestionJobType
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.repository_repository import RepositoryRepository
from app.services.github_token_service import GitHubTokenService

logger = logging.getLogger(__name__)


class RetryableExecutionTaskError(Exception):
    """Raised when transient upstream failure warrants a Celery countdown retry."""

    def __init__(self, message: str, *, delay_seconds: int = 15) -> None:
        super().__init__(message)
        self.delay_seconds = max(1, delay_seconds)


@dataclass(frozen=True, slots=True)
class ActionExecutionResult:
    """Structured result returned by ActionExecutor for Celery logging and tests."""

    outcome: str
    job_id: uuid.UUID
    execution_id: uuid.UUID | None
    status: str
    error_code: str | None = None


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ActionExecutor:
    """Executes an already-approved ActionProposal through durable PostgreSQL checkpoints."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
        github_client: GitHubAppClient | None = None,
        token_service: GitHubTokenService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._github_client = github_client
        self._token_service = token_service

    def execute_action_job(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        celery_task_id: str | None = None,
        queued_via_celery: bool = True,
    ) -> ActionExecutionResult:
        """Claim an ACTION_EXECUTE job, transition execution state, and run staged execution."""
        now = _utcnow()
        execution_id: uuid.UUID | None = None

        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            exec_repo = ExecutionRepository(db)
            approvals = ApprovalRepository(db)
            repositories = RepositoryRepository(db)

            job_ref = jobs.get_by_id(organization_id, job_id)
            if (
                job_ref is None
                or job_ref.job_type != IngestionJobType.ACTION_EXECUTE.value
                or job_ref.action_execution_id is None
            ):
                return ActionExecutionResult(
                    outcome="ignored",
                    job_id=job_id,
                    execution_id=None,
                    status="missing_job",
                )

            exec_ref = exec_repo.get_by_id(
                organization_id,
                job_ref.project_id,
                job_ref.action_execution_id,
            )
            if exec_ref is None:
                return ActionExecutionResult(
                    outcome="ignored",
                    job_id=job_id,
                    execution_id=None,
                    status="missing_execution",
                )

            # Canonical lock order: Repository -> ActionProposal -> ActionExecution -> IngestionJob.
            _ = repositories.get_by_project_and_id(
                organization_id,
                exec_ref.project_id,
                exec_ref.repository_id,
                for_update=True,
            )
            proposal = approvals.get_by_id(
                organization_id,
                exec_ref.project_id,
                exec_ref.proposal_id,
                for_update=True,
            )
            execution = exec_repo.get_by_id(
                organization_id,
                exec_ref.project_id,
                exec_ref.id,
                for_update=True,
            )
            if execution is None:
                return ActionExecutionResult(
                    outcome="ignored",
                    job_id=job_id,
                    execution_id=None,
                    status="missing_execution",
                )

            execution_id = execution.id
            if execution.status == ExecutionStatus.CANCELLED.value:
                locked_job = jobs.get_by_id_for_update(organization_id, job_id)
                if locked_job is not None and locked_job.status in {
                    IngestionJobStatus.QUEUED.value,
                    IngestionJobStatus.RUNNING.value,
                }:
                    locked_job.status = IngestionJobStatus.CANCELLED.value
                    locked_job.completed_at = now
                    locked_job.dispatch_claimed_by = None
                    locked_job.dispatch_claim_expires_at = None
                    db.commit()
                return ActionExecutionResult(
                    outcome="cancelled",
                    job_id=job_id,
                    execution_id=execution.id,
                    status=execution.status,
                )

            if execution.status == ExecutionStatus.SUCCEEDED.value:
                locked_job = jobs.get_by_id_for_update(organization_id, job_id)
                if locked_job is not None and locked_job.status == IngestionJobStatus.QUEUED.value:
                    locked_job.status = IngestionJobStatus.COMPLETED.value
                    locked_job.completed_at = now
                    db.commit()
                return ActionExecutionResult(
                    outcome="already_succeeded",
                    job_id=job_id,
                    execution_id=execution.id,
                    status=execution.status,
                )

            claimed = jobs.claim_for_execution(
                organization_id,
                job_id,
                celery_task_id=celery_task_id,
                now=now,
            )
            if claimed is None:
                db.rollback()
                return ActionExecutionResult(
                    outcome="skipped",
                    job_id=job_id,
                    execution_id=execution.id,
                    status=execution.status,
                )

            if proposal is None or proposal.status != "APPROVED":
                jobs.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code="proposal_not_approved",
                    error_message="Proposal is no longer in APPROVED state.",
                    now=now,
                )
                prev_status = ExecutionStatus(execution.status)
                prev_stage = ExecutionStage(execution.current_stage)
                target_status = (
                    ExecutionStatus.NEEDS_RECONCILIATION
                    if prev_stage
                    in {
                        ExecutionStage.BRANCH_CREATED,
                        ExecutionStage.PULL_REQUEST_CREATED,
                        ExecutionStage.REMOTE_VERIFIED,
                    }
                    else ExecutionStatus.FAILED
                )
                event_type = (
                    ExecutionAuditEventType.NEEDS_RECONCILIATION
                    if target_status == ExecutionStatus.NEEDS_RECONCILIATION
                    else ExecutionAuditEventType.EXECUTION_FAILED
                )
                execution.status = target_status.value
                execution.failure_code = "proposal_not_approved"
                execution.failure_message = "Proposal is no longer in APPROVED state."
                execution.completed_at = now
                exec_repo.append_audit_event(
                    execution=execution,
                    event_type=event_type,
                    actor_user_id=None,
                    previous_status=prev_status,
                    new_status=target_status,
                    previous_stage=prev_stage,
                    new_stage=prev_stage,
                    metadata={"proposal_status": proposal.status if proposal else None},
                )
                db.commit()
                return ActionExecutionResult(
                    outcome="failed",
                    job_id=job_id,
                    execution_id=execution.id,
                    status=execution.status,
                    error_code="proposal_not_approved",
                )

            prev_status = ExecutionStatus(execution.status)
            prev_stage = ExecutionStage(execution.current_stage)
            execution.status = ExecutionStatus.RUNNING.value
            if execution.started_at is None:
                execution.started_at = now
            execution.attempt_count += 1
            if prev_stage == ExecutionStage.QUEUED:
                execution.current_stage = ExecutionStage.PREFLIGHT.value
            new_stage = ExecutionStage(execution.current_stage)
            exec_repo.append_audit_event(
                execution=execution,
                event_type=ExecutionAuditEventType.EXECUTION_STARTED,
                actor_user_id=None,
                previous_status=prev_status,
                new_status=ExecutionStatus.RUNNING,
                previous_stage=prev_stage,
                new_stage=new_stage,
                metadata={
                    "attempt_count": execution.attempt_count,
                    "celery_task_id": celery_task_id,
                    "queued_via_celery": queued_via_celery,
                },
            )
            db.commit()

        # Increment 2 implements live GitHub preflight, Git Data commits, and branch creation,
        # and Increment 3 adds pull request delivery and remote verification.
        return self._fail_unconfigured_executor(organization_id, job_id, execution_id)

    def _fail_unconfigured_executor(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        execution_id: uuid.UUID,
    ) -> ActionExecutionResult:
        """Fail cleanly before performing external GitHub writes in Increment 1."""
        now = _utcnow()
        error_code = "execution_driver_not_configured"
        error_message = "GitHub write execution driver is not configured in this runtime increment."
        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            job = jobs.get_by_id_for_update(organization_id, job_id)
            if job is not None and job.status == IngestionJobStatus.RUNNING.value:
                jobs.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code=error_code,
                    error_message=error_message,
                    now=now,
                )
            target_project_id = (
                job.project_id
                if job is not None
                else self._lookup_project_id(db, organization_id, execution_id)
            )
            jobs.transition_action_execution_on_failure_or_exhaustion(
                organization_id=organization_id,
                project_id=target_project_id,
                execution_id=execution_id,
                error_code=error_code,
                error_message=error_message,
                now=now,
            )
            db.commit()
        return ActionExecutionResult(
            outcome="failed",
            job_id=job_id,
            execution_id=execution_id,
            status=ExecutionStatus.FAILED.value,
            error_code=error_code,
        )

    @staticmethod
    def _lookup_project_id(
        db: Session,
        organization_id: uuid.UUID,
        execution_id: uuid.UUID,
    ) -> uuid.UUID:
        execution = ExecutionRepository(db).get_by_id_in_org(organization_id, execution_id)
        if execution is None:
            raise ValueError(f"ActionExecution {execution_id} missing in org {organization_id}.")
        return execution.project_id
