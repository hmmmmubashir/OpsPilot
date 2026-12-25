"""Controlled execution orchestration service for APPROVED ActionProposal records."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from celery import Celery
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.approval import (
    ActionProposal,
    ProposalAuditEvent,
    ProposalAuditEventType,
    ProposalStatus,
)
from app.models.execution import (
    ActionExecution,
    ActionExecutionAuditEvent,
    ExecutionAuditEventType,
    ExecutionStage,
    ExecutionStatus,
)
from app.models.ingestion_job import IngestionJobStatus
from app.models.integration import IntegrationStatus
from app.models.membership import MembershipRole
from app.models.organization import Organization
from app.models.user import User
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.integration_repository import IntegrationRepository
from app.repositories.membership_repository import MembershipRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.repository_repository import RepositoryRepository
from app.schemas.approval import (
    ActionExecutionCancelRequest,
    ActionExecutionRetryRequest,
    ActionProposalExecuteRequest,
)
from app.services.approval_service import (
    ApprovalConflictError,
    ApprovalService,
)
from app.services.proposal_integrity import verify_proposal_payload_integrity
from app.workers.dispatcher import dispatch_committed_job_best_effort

logger = logging.getLogger(__name__)


class ExecutionNotFoundError(Exception):
    """Raised when the requested proposal or execution does not exist in tenant scope."""


class ExecutionForbiddenError(Exception):
    """Raised when RBAC or separation-of-duties denies controlled execution."""


class ExecutionConflictError(Exception):
    """Raised when execution state, approval integrity, or freshness blocks execution."""


class ExecutionValidationError(Exception):
    """Raised when execution request arguments fail domain validation."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _normalize_idempotency_key(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if len(cleaned) > 128:
        raise ExecutionValidationError("Idempotency-Key must be at most 128 characters.")
    return cleaned


def _normalize_reason(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    return cleaned if cleaned else None


def build_deterministic_proposal_branch_name(
    settings: Settings,
    proposal_id: uuid.UUID,
    approved_payload_sha256: str,
) -> str:
    """Build deterministic non-default delivery branch name bound to proposal & hash."""
    prefix = settings.execution_branch_prefix.strip().strip("/")
    digest_prefix = approved_payload_sha256.strip().lower()[:12]
    branch_name = f"{prefix}-{proposal_id}-{digest_prefix}"
    if len(branch_name) > 255:
        branch_name = branch_name[:255]
    return branch_name


class ActionExecutionService:
    """Service enforcing approval integrity, locking, queuing, cancel, and retry semantics."""

    def __init__(
        self,
        *,
        db: Session,
        settings: Settings,
        celery_client: Celery | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._celery_client = celery_client
        self._approvals = ApprovalRepository(db)
        self._executions = ExecutionRepository(db)
        self._jobs = IngestionJobRepository(db)
        self._integrations = IntegrationRepository(db)
        self._memberships = MembershipRepository(db)
        self._projects = ProjectRepository(db)
        self._repositories = RepositoryRepository(db)

    def _require_admin_actor(self, organization_id: uuid.UUID, actor: User) -> None:
        membership = self._memberships.get_membership(organization_id, actor.id)
        if membership is None or membership.role not in {
            MembershipRole.OWNER.value,
            MembershipRole.ADMIN.value,
        }:
            raise ExecutionForbiddenError(
                "Only organization owners and admins may execute or govern action executions."
            )

    def _verify_approved_proposal_ready(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        proposal: ActionProposal,
        repo_default_branch: str,
        repo_integration_id: uuid.UUID | None,
        expected_payload_sha256: str | None,
    ) -> str:
        """Verify proposal approval, integrity, audit trail, freshness, and active integration."""
        if proposal.status != ProposalStatus.APPROVED.value:
            raise ExecutionConflictError(
                f"Only APPROVED proposals may be executed (current status: {proposal.status})."
            )

        if not proposal.approved_payload_sha256:
            raise ExecutionConflictError("Proposal lacks a recorded approved_payload_sha256.")

        integrity = verify_proposal_payload_integrity(proposal)
        if not integrity.valid:
            raise ExecutionConflictError(
                f"Approved payload integrity verification failed: {integrity.reason}"
            )
        if proposal.approved_payload_sha256.lower() != proposal.payload_sha256.lower():
            raise ExecutionConflictError(
                "Proposal payload digest diverges from approved_payload_sha256."
            )

        if expected_payload_sha256 is not None:
            norm_expected = expected_payload_sha256.strip().lower()
            if norm_expected != proposal.approved_payload_sha256.lower():
                raise ExecutionConflictError(
                    "expected_payload_sha256 does not match the approved proposal payload digest."
                )

        # Verify authoritative audit log shows APPROVED with no subsequent invalidation.
        audit_rows = list(
            self._db.scalars(
                select(ProposalAuditEvent)
                .where(
                    ProposalAuditEvent.organization_id == organization_id,
                    ProposalAuditEvent.project_id == project_id,
                    ProposalAuditEvent.proposal_id == proposal.id,
                )
                .order_by(ProposalAuditEvent.sequence_no.asc())
            ).all()
        )
        approved_seen = False
        invalidated_after_approval = False
        for ev in audit_rows:
            if ev.event_type == ProposalAuditEventType.APPROVED.value:
                approved_seen = True
                invalidated_after_approval = False
            elif approved_seen and ev.event_type in {
                ProposalAuditEventType.MARKED_STALE.value,
                ProposalAuditEventType.EXPIRED.value,
                ProposalAuditEventType.CANCELLED.value,
                ProposalAuditEventType.REJECTED.value,
            }:
                invalidated_after_approval = True

        if not approved_seen or invalidated_after_approval:
            raise ExecutionConflictError(
                "Proposal approval audit trail is missing or invalidated after approval."
            )

        if proposal.target_branch != repo_default_branch:
            raise ExecutionConflictError(
                f"Proposal target branch '{proposal.target_branch}' no longer matches repository "
                f"default branch '{repo_default_branch}'."
            )

        try:
            staleness_reason = ApprovalService(
                db=self._db, settings=self._settings
            )._detect_staleness_reason(proposal)
        except ApprovalConflictError as exc:
            raise ExecutionConflictError(str(exc)) from exc

        if staleness_reason is not None:
            raise ExecutionConflictError(
                f"Proposal baseline is no longer current: {staleness_reason}"
            )

        if repo_integration_id is None:
            raise ExecutionConflictError(
                "Repository is not linked to an active GitHub App installation."
            )
        integration = self._integrations.get_by_org_and_id(organization_id, repo_integration_id)
        if integration is None or integration.status != IntegrationStatus.ACTIVE.value:
            raise ExecutionConflictError(
                "Connected GitHub App installation is inactive, suspended, or revoked."
            )

        return proposal.approved_payload_sha256.lower()

    def request_execution(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionProposalExecuteRequest,
        idempotency_key: str | None = None,
    ) -> tuple[ActionExecution, bool]:
        """Validate an APPROVED proposal and enqueue a durable ActionExecution job."""
        norm_idem = _normalize_idempotency_key(idempotency_key)
        dispatched_job_id: uuid.UUID | None = None
        execution: ActionExecution | None = None
        replayed = False

        try:
            repo_id = self._approvals.get_repository_id_for_proposal(
                organization.id,
                project_id,
                proposal_id,
            )
            if repo_id is None:
                raise ExecutionNotFoundError("Action proposal not found.")

            project = self._projects.get_by_id(
                organization_id=organization.id, project_id=project_id
            )
            if project is None:
                raise ExecutionNotFoundError("Project not found.")

            # Canonical lock order: Repository -> ActionProposal -> ActionExecution -> IngestionJob.
            repo = self._repositories.get_by_project_and_id(
                organization.id,
                project_id,
                repo_id,
                for_update=True,
            )
            if repo is None:
                raise ExecutionNotFoundError("Repository not found in this project.")

            proposal = self._approvals.get_by_id(
                organization.id,
                project_id,
                proposal_id,
                for_update=True,
            )
            if proposal is None:
                raise ExecutionNotFoundError("Action proposal not found.")

            self._require_admin_actor(organization.id, actor)
            if proposal.requested_by_user_id == actor.id:
                raise ExecutionForbiddenError(
                    "Separation of duties: proposal author cannot request execution of their own "
                    "proposal."
                )

            existing = self._executions.get_by_proposal_id(
                organization.id,
                project_id,
                proposal.id,
                for_update=True,
            )
            if existing is not None:
                if payload.expected_payload_sha256 is not None:
                    norm_exp = payload.expected_payload_sha256.strip().lower()
                    if norm_exp != existing.approved_payload_sha256.lower():
                        raise ExecutionConflictError(
                            "expected_payload_sha256 does not match existing execution digest."
                        )
                if existing.status in {
                    ExecutionStatus.QUEUED.value,
                    ExecutionStatus.RUNNING.value,
                    ExecutionStatus.SUCCEEDED.value,
                }:
                    active_job = self._jobs.get_active_action_execute_job(
                        organization.id, existing.id
                    )
                    dispatched_job_id = (
                        active_job.id
                        if active_job is not None
                        and active_job.status == IngestionJobStatus.QUEUED.value
                        else None
                    )
                    execution = existing
                    replayed = True
                    self._db.rollback()
                elif existing.status == ExecutionStatus.CANCELLED.value:
                    raise ExecutionConflictError(
                        "Execution was cancelled; create and approve a new proposal to execute "
                        "again."
                    )
                else:
                    raise ExecutionConflictError(
                        f"Execution already exists in '{existing.status}' state; use the retry "
                        "endpoint to resume or reconcile."
                    )
            else:
                approved_sha = self._verify_approved_proposal_ready(
                    organization_id=organization.id,
                    project_id=project_id,
                    proposal=proposal,
                    repo_default_branch=repo.default_branch,
                    repo_integration_id=repo.integration_id,
                    expected_payload_sha256=payload.expected_payload_sha256,
                )

                branch_name = build_deterministic_proposal_branch_name(
                    self._settings, proposal.id, approved_sha
                )
                if branch_name == repo.default_branch or branch_name == proposal.target_branch:
                    raise ExecutionConflictError(
                        "Generated execution branch collided with protected target branch."
                    )

                effective_idem = norm_idem or f"exec:{proposal.id}:{approved_sha[:16]}"
                execution = ActionExecution(
                    organization_id=organization.id,
                    project_id=project_id,
                    proposal_id=proposal.id,
                    repository_id=repo.id,
                    requested_by_user_id=actor.id,
                    approved_payload_sha256=approved_sha,
                    idempotency_key=effective_idem,
                    status=ExecutionStatus.QUEUED.value,
                    current_stage=ExecutionStage.QUEUED.value,
                    attempt_count=0,
                    github_repository_id=repo.github_repo_id,
                    github_branch_name=branch_name,
                    target_branch=proposal.target_branch,
                    base_commit_sha=proposal.base_commit_sha,
                )
                self._executions.create_execution(execution)
                self._executions.append_audit_event(
                    execution=execution,
                    event_type=ExecutionAuditEventType.EXECUTION_REQUESTED,
                    actor_user_id=actor.id,
                    previous_status=None,
                    new_status=ExecutionStatus.QUEUED,
                    previous_stage=None,
                    new_stage=ExecutionStage.QUEUED,
                    metadata={
                        "target_branch": proposal.target_branch,
                        "github_branch_name": branch_name,
                        "base_commit_sha": proposal.base_commit_sha,
                    },
                )
                job = self._jobs.create_action_execute_job(
                    organization_id=organization.id,
                    project_id=project_id,
                    repository_id=repo.id,
                    action_execution_id=execution.id,
                    triggered_by_user_id=actor.id,
                    target_commit_sha=proposal.base_commit_sha,
                    idempotency_key=f"exec-job:{execution.id}:attempt:1",
                    max_attempts=self._settings.execution_max_attempts,
                )
                self._db.commit()
                self._db.refresh(execution)
                dispatched_job_id = job.id
        except IntegrityError as exc:
            self._db.rollback()
            raise ExecutionConflictError(
                "Concurrent execution request or duplicate idempotency key."
            ) from exc
        except Exception:
            self._db.rollback()
            raise

        if dispatched_job_id is not None:
            dispatch_committed_job_best_effort(
                self._db,
                organization_id=organization.id,
                job_id=dispatched_job_id,
                settings=self._settings,
                celery_client=self._celery_client,
            )

        assert execution is not None
        return execution, replayed

    def cancel_execution(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionExecutionCancelRequest,
    ) -> ActionExecution:
        """Cancel a QUEUED execution strictly before worker execution begins."""
        reason = _normalize_reason(payload.reason)
        try:
            repo_id = self._approvals.get_repository_id_for_proposal(
                organization.id,
                project_id,
                proposal_id,
            )
            if repo_id is None:
                raise ExecutionNotFoundError("Action proposal not found.")

            # Canonical lock order: Repository -> ActionProposal -> ActionExecution -> IngestionJob.
            repo = self._repositories.get_by_project_and_id(
                organization.id, project_id, repo_id, for_update=True
            )
            if repo is None:
                raise ExecutionNotFoundError("Repository not found.")
            proposal = self._approvals.get_by_id(
                organization.id, project_id, proposal_id, for_update=True
            )
            if proposal is None:
                raise ExecutionNotFoundError("Action proposal not found.")

            self._require_admin_actor(organization.id, actor)

            execution = self._executions.get_by_proposal_id(
                organization.id,
                project_id,
                proposal.id,
                for_update=True,
            )
            if execution is None:
                raise ExecutionNotFoundError("No execution exists for this proposal.")

            if execution.status == ExecutionStatus.CANCELLED.value:
                self._db.rollback()
                return execution

            if (
                execution.status != ExecutionStatus.QUEUED.value
                or execution.current_stage != ExecutionStage.QUEUED.value
            ):
                raise ExecutionConflictError(
                    f"Execution in status '{execution.status}' at stage "
                    f"'{execution.current_stage}' cannot be cancelled."
                )

            active_job = self._jobs.get_active_action_execute_job(organization.id, execution.id)
            if active_job is not None:
                locked_job = self._jobs.get_by_id_for_update(organization.id, active_job.id)
                if locked_job is not None:
                    if locked_job.status == IngestionJobStatus.RUNNING.value:
                        raise ExecutionConflictError(
                            "Execution worker has already started; cancellation is no longer safe."
                        )
                    if locked_job.status == IngestionJobStatus.QUEUED.value:
                        locked_job.status = IngestionJobStatus.CANCELLED.value
                        locked_job.completed_at = _utcnow()
                        locked_job.dispatch_claimed_by = None
                        locked_job.dispatch_claim_expires_at = None
                        locked_job.error_code = "execution_cancelled"
                        locked_job.error_message = (
                            reason or "Execution cancelled prior to worker start."
                        )

            now = _utcnow()
            execution.status = ExecutionStatus.CANCELLED.value
            execution.cancelled_by_user_id = actor.id
            execution.cancelled_at = now
            execution.cancellation_reason = reason
            execution.completed_at = now
            self._executions.append_audit_event(
                execution=execution,
                event_type=ExecutionAuditEventType.EXECUTION_CANCELLED,
                actor_user_id=actor.id,
                previous_status=ExecutionStatus.QUEUED,
                new_status=ExecutionStatus.CANCELLED,
                previous_stage=ExecutionStage.QUEUED,
                new_stage=ExecutionStage.QUEUED,
                metadata={"reason": reason} if reason else {},
            )
            self._db.commit()
            self._db.refresh(execution)
            return execution
        except Exception:
            self._db.rollback()
            raise

    def retry_execution(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionExecutionRetryRequest,
    ) -> ActionExecution:
        """Queue a safe staged retry for a FAILED or NEEDS_RECONCILIATION execution."""
        dispatched_job_id: uuid.UUID | None = None
        execution: ActionExecution | None = None

        try:
            repo_id = self._approvals.get_repository_id_for_proposal(
                organization.id,
                project_id,
                proposal_id,
            )
            if repo_id is None:
                raise ExecutionNotFoundError("Action proposal not found.")

            # Canonical lock order: Repository -> ActionProposal -> ActionExecution -> IngestionJob.
            repo = self._repositories.get_by_project_and_id(
                organization.id, project_id, repo_id, for_update=True
            )
            if repo is None:
                raise ExecutionNotFoundError("Repository not found.")
            proposal = self._approvals.get_by_id(
                organization.id, project_id, proposal_id, for_update=True
            )
            if proposal is None:
                raise ExecutionNotFoundError("Action proposal not found.")

            self._require_admin_actor(organization.id, actor)
            if proposal.requested_by_user_id == actor.id:
                raise ExecutionForbiddenError(
                    "Separation of duties: proposal author cannot retry execution of their own "
                    "proposal."
                )

            execution = self._executions.get_by_proposal_id(
                organization.id,
                project_id,
                proposal.id,
                for_update=True,
            )
            if execution is None:
                raise ExecutionNotFoundError("No execution exists for this proposal.")

            if payload.expected_payload_sha256 is not None:
                if (
                    payload.expected_payload_sha256.strip().lower()
                    != execution.approved_payload_sha256.lower()
                ):
                    raise ExecutionConflictError(
                        "expected_payload_sha256 does not match execution approved_payload_sha256."
                    )

            if execution.status == ExecutionStatus.QUEUED.value:
                active_job = self._jobs.get_active_action_execute_job(organization.id, execution.id)
                dispatched_job_id = (
                    active_job.id
                    if active_job is not None
                    and active_job.status == IngestionJobStatus.QUEUED.value
                    else None
                )
                self._db.rollback()
            elif execution.status not in {
                ExecutionStatus.FAILED.value,
                ExecutionStatus.NEEDS_RECONCILIATION.value,
            }:
                raise ExecutionConflictError(
                    f"Only FAILED or NEEDS_RECONCILIATION executions may be retried "
                    f"(current status: {execution.status})."
                )
            else:
                self._verify_approved_proposal_ready(
                    organization_id=organization.id,
                    project_id=project_id,
                    proposal=proposal,
                    repo_default_branch=repo.default_branch,
                    repo_integration_id=repo.integration_id,
                    expected_payload_sha256=payload.expected_payload_sha256,
                )

                active_job = self._jobs.get_active_action_execute_job(organization.id, execution.id)
                if active_job is not None:
                    raise ExecutionConflictError(
                        f"An execution job is already {active_job.status} for this proposal."
                    )

                prev_status = ExecutionStatus(execution.status)
                stage = ExecutionStage(execution.current_stage)
                execution.status = ExecutionStatus.QUEUED.value
                execution.failure_code = None
                execution.failure_message = None
                execution.completed_at = None
                self._executions.append_audit_event(
                    execution=execution,
                    event_type=ExecutionAuditEventType.EXECUTION_RETRY_QUEUED,
                    actor_user_id=actor.id,
                    previous_status=prev_status,
                    new_status=ExecutionStatus.QUEUED,
                    previous_stage=stage,
                    new_stage=stage,
                    metadata={"resumed_from_stage": stage.value},
                )
                job = self._jobs.create_action_execute_job(
                    organization_id=organization.id,
                    project_id=project_id,
                    repository_id=repo.id,
                    action_execution_id=execution.id,
                    triggered_by_user_id=actor.id,
                    target_commit_sha=proposal.base_commit_sha,
                    max_attempts=self._settings.execution_max_attempts,
                )
                self._db.commit()
                self._db.refresh(execution)
                dispatched_job_id = job.id
        except IntegrityError as exc:
            self._db.rollback()
            raise ExecutionConflictError("Concurrent retry request conflict.") from exc
        except Exception:
            self._db.rollback()
            raise

        if dispatched_job_id is not None:
            dispatch_committed_job_best_effort(
                self._db,
                organization_id=organization.id,
                job_id=dispatched_job_id,
                settings=self._settings,
                celery_client=self._celery_client,
            )

        assert execution is not None
        return execution

    def get_execution(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
    ) -> tuple[ActionExecution, dict[uuid.UUID, str]]:
        """Retrieve tenant-scoped ActionExecution record and resolved user emails."""
        proposal = self._approvals.get_by_id(organization.id, project_id, proposal_id)
        if proposal is None:
            raise ExecutionNotFoundError("Action proposal not found.")
        execution = self._executions.get_by_proposal_id(organization.id, project_id, proposal.id)
        if execution is None:
            raise ExecutionNotFoundError("No execution exists for this proposal.")
        user_ids: set[uuid.UUID] = set()
        if execution.requested_by_user_id is not None:
            user_ids.add(execution.requested_by_user_id)
        if execution.cancelled_by_user_id is not None:
            user_ids.add(execution.cancelled_by_user_id)
        user_map = self._executions.get_user_email_map(user_ids)
        return execution, user_map

    def list_audit_events(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[ActionExecutionAuditEvent], int, dict[uuid.UUID, str]]:
        """List append-only execution audit events for a tenant-scoped proposal."""
        proposal = self._approvals.get_by_id(organization.id, project_id, proposal_id)
        if proposal is None:
            raise ExecutionNotFoundError("Action proposal not found.")
        execution = self._executions.get_by_proposal_id(organization.id, project_id, proposal.id)
        if execution is None:
            raise ExecutionNotFoundError("No execution exists for this proposal.")
        events, total = self._executions.list_audit_events(
            organization_id=organization.id,
            project_id=project_id,
            execution_id=execution.id,
            limit=limit,
            offset=offset,
        )
        user_ids = {ev.actor_user_id for ev in events if ev.actor_user_id is not None}
        user_map = self._executions.get_user_email_map(user_ids)
        return events, total, user_map
