"""Controlled GitHub ActionExecution worker executor with preflight & Git Data stages."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.integrations.github import (
    GITHUB_EXECUTION_WRITE_PERMISSIONS,
    GitHubAPIError,
    GitHubAppClient,
    GitHubGitCommit,
    GitHubInstallationRevokedError,
    GitHubInstallationSuspendedError,
    GitHubInsufficientPermissionsError,
    GitHubNetworkError,
    GitHubPullRequest,
    GitHubPullRequestAlreadyExistsError,
    GitHubRateLimitError,
    GitHubRefAlreadyExistsError,
    GitHubRepositoryMetadata,
    GitHubRepositoryNotAccessibleError,
    GitHubTokenExpiredError,
    GitHubTreeEntry,
    GitHubUpstreamServerError,
)
from app.models.approval import (
    ActionProposal,
    ProposalAuditEvent,
    ProposalAuditEventType,
    ProposalStatus,
)
from app.models.execution import (
    ActionExecution,
    ExecutionAuditEventType,
    ExecutionStage,
    ExecutionStatus,
)
from app.models.ingestion_job import IngestionJob, IngestionJobStatus, IngestionJobType
from app.models.integration import IntegrationStatus
from app.models.investigation import InvestigationFinding
from app.models.oske import RepositorySnapshotStatus
from app.models.repository import Repository
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.ingestion_job_repository import (
    IngestionJobRepository,
    execution_has_ambiguous_remote_state,
)
from app.repositories.integration_repository import IntegrationRepository
from app.repositories.oske_repository import OSKERepository
from app.repositories.repository_repository import RepositoryRepository
from app.schemas.approval import ProposedFileOperation
from app.services.approval_service import ApprovalConflictError, ApprovalService
from app.services.github_token_service import GitHubTokenService
from app.services.proposal_integrity import normalize_text_nfc, verify_proposal_payload_integrity

logger = logging.getLogger(__name__)

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_T = TypeVar("_T")

_STAGE_ORDER: dict[ExecutionStage, int] = {
    ExecutionStage.PREFLIGHT: 0,
    ExecutionStage.BRANCH_OBJECTS_CREATED: 1,
    ExecutionStage.BRANCH_CREATED: 2,
    ExecutionStage.PULL_REQUEST_CREATED: 3,
    ExecutionStage.REMOTE_VERIFIED: 4,
    ExecutionStage.COMPLETED: 5,
}

_TERMINAL_EXECUTION_STATUSES: frozenset[str] = frozenset(
    {
        ExecutionStatus.SUCCEEDED.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.CANCELLED.value,
        ExecutionStatus.NEEDS_RECONCILIATION.value,
    }
)


class RetryableExecutionTaskError(Exception):
    """Raised when transient upstream failure warrants a Celery countdown retry."""

    def __init__(self, message: str, *, delay_seconds: int = 15) -> None:
        super().__init__(message)
        self.delay_seconds = max(1, delay_seconds)


class ExecutionPreflightError(Exception):
    """Structured fail-closed failure encountered during live GitHub preflight or writes."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        mark_proposal_stale: bool = False,
        needs_reconciliation: bool = False,
        remote_absent_confirmed: bool = False,
        retryable: bool = False,
        retry_after_seconds: int = 15,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.mark_proposal_stale = mark_proposal_stale
        self.needs_reconciliation = needs_reconciliation
        self.remote_absent_confirmed = remote_absent_confirmed
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True, slots=True)
class ActionExecutionResult:
    """Structured result returned by ActionExecutor for Celery logging and tests."""

    outcome: str
    job_id: uuid.UUID
    execution_id: uuid.UUID | None
    status: str
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class _ExecutionPlan:
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    proposal_id: uuid.UUID
    execution_id: uuid.UUID
    job_id: uuid.UUID
    integration_id: uuid.UUID
    installation_id: int
    github_repository_id: int
    owner_name: str
    repo_name: str
    default_branch: str
    target_branch: str
    base_commit_sha: str
    snapshot_tree_sha: str | None
    github_branch_name: str
    approved_payload_sha256: str
    title: str
    description: str
    source_investigation_id: uuid.UUID | None
    file_operations: list[ProposedFileOperation]
    pull_request_spec: dict[str, Any] | None
    evidence_refs: list[dict[str, Any]]
    current_stage: ExecutionStage
    resulting_tree_sha: str | None
    resulting_commit_sha: str | None
    created_pull_request_number: int | None
    finding_summaries: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _VerifiedLiveState:
    base_tree_sha: str
    resolved_file_contents: dict[str, str]
    resolved_modes: dict[str, str]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def apply_unified_diff(original_text: str, diff_text: str) -> str:
    """Strictly apply a standard unified diff onto LF-normalized original text."""
    orig_norm = normalize_text_nfc(original_text)
    diff_norm = normalize_text_nfc(diff_text)
    had_trailing_nl = orig_norm.endswith("\n")
    orig_lines = (
        orig_norm[:-1].split("\n")
        if had_trailing_nl
        else (orig_norm.split("\n") if orig_norm else [])
    )

    diff_lines = diff_norm.split("\n")
    idx = 0
    while idx < len(diff_lines) and (
        diff_lines[idx].startswith("--- ") or diff_lines[idx].startswith("+++ ")
    ):
        idx += 1

    hunks_applied = 0
    result: list[str] = []
    orig_cursor = 0

    while idx < len(diff_lines):
        line = diff_lines[idx]
        if not line and idx == len(diff_lines) - 1:
            break
        match = _HUNK_HEADER_RE.match(line)
        if not match:
            raise ExecutionPreflightError(
                "unified_diff_invalid",
                f"Invalid unified diff header: {line[:80]}",
            )
        hunks_applied += 1
        old_start = int(match.group(1))
        target_index = max(0, old_start - 1) if old_start > 0 else 0
        if target_index < orig_cursor or target_index > len(orig_lines):
            raise ExecutionPreflightError(
                "unified_diff_context_mismatch",
                "Unified diff hunk offset is out of range for live repository file.",
                mark_proposal_stale=True,
            )
        result.extend(orig_lines[orig_cursor:target_index])
        orig_cursor = target_index
        idx += 1

        while idx < len(diff_lines) and not diff_lines[idx].startswith("@@ "):
            hline = diff_lines[idx]
            if hline.startswith("\\ No newline at end of file"):
                idx += 1
                continue
            if not hline and idx == len(diff_lines) - 1:
                idx += 1
                continue
            prefix = hline[:1]
            body = hline[1:]
            if prefix == " ":
                if orig_cursor >= len(orig_lines) or orig_lines[orig_cursor] != body:
                    raise ExecutionPreflightError(
                        "unified_diff_context_mismatch",
                        "Unified diff context line did not match live GitHub file.",
                        mark_proposal_stale=True,
                    )
                result.append(orig_lines[orig_cursor])
                orig_cursor += 1
            elif prefix == "-":
                if orig_cursor >= len(orig_lines) or orig_lines[orig_cursor] != body:
                    raise ExecutionPreflightError(
                        "unified_diff_context_mismatch",
                        "Unified diff removed line did not match live GitHub file.",
                        mark_proposal_stale=True,
                    )
                orig_cursor += 1
            elif prefix == "+":
                result.append(body)
            else:
                raise ExecutionPreflightError(
                    "unified_diff_invalid",
                    f"Unexpected diff line prefix '{prefix}'.",
                )
            idx += 1

    if hunks_applied == 0:
        raise ExecutionPreflightError(
            "unified_diff_invalid",
            "Unified diff contained no hunks.",
        )

    result.extend(orig_lines[orig_cursor:])
    joined = "\n".join(result)
    if had_trailing_nl or diff_norm.endswith("\n"):
        joined += "\n"
    return joined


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
        """Claim an ACTION_EXECUTE job and execute staged GitHub operations."""
        claim_outcome, early_result, plan = self._claim_and_prepare(
            organization_id=organization_id,
            job_id=job_id,
            celery_task_id=celery_task_id,
            queued_via_celery=queued_via_celery,
        )
        if early_result is not None or plan is None:
            assert early_result is not None
            return early_result

        if self._github_client is None or self._token_service is None:
            return self._handle_execution_failure(
                plan=plan,
                error=ExecutionPreflightError(
                    "execution_driver_not_configured",
                    "GitHub App client or token service is not configured for worker execution.",
                ),
            )

        try:
            self._verify_installation_and_repo(plan)

            if plan.current_stage == ExecutionStage.PREFLIGHT:
                live_state = self._verify_live_base_and_file_baselines(plan)
                self._verify_still_approved_before_writes(plan)
                tree_sha, commit_sha = self._ensure_branch_objects_created(
                    plan=plan,
                    live_state=live_state,
                )
                self._ensure_branch_created(
                    plan=plan,
                    commit_sha=commit_sha,
                    tree_sha=tree_sha,
                )
            elif plan.current_stage == ExecutionStage.BRANCH_OBJECTS_CREATED:
                tree_sha, commit_sha = self._resume_from_branch_objects_created(plan)
            else:
                if not plan.resulting_tree_sha or not plan.resulting_commit_sha:
                    raise ExecutionPreflightError(
                        "missing_remote_commit_metadata",
                        "Execution reached branch stage without persisted tree or commit SHA.",
                        needs_reconciliation=True,
                    )
                tree_sha = plan.resulting_tree_sha
                commit_sha = plan.resulting_commit_sha
                self._ensure_branch_created(
                    plan=plan,
                    commit_sha=commit_sha,
                    tree_sha=tree_sha,
                )

            pr = self._ensure_pull_request_created(plan=plan, commit_sha=commit_sha)
            verification_payload = self._verify_remote_delivery(
                plan=plan,
                tree_sha=tree_sha,
                commit_sha=commit_sha,
                pr=pr,
            )
            return self._mark_execution_completed_succeeded(
                plan=plan,
                pr=pr,
                verification_payload=verification_payload,
            )

        except ExecutionPreflightError as exc:
            if exc.retryable:
                return self._schedule_or_fail_retry(plan=plan, error=exc)
            return self._handle_execution_failure(plan=plan, error=exc)
        except GitHubRateLimitError as exc:
            delay = min(max(exc.retry_after_seconds, 15), 300)
            return self._schedule_or_fail_retry(
                plan=plan,
                error=ExecutionPreflightError(
                    exc.code,
                    str(exc),
                    retryable=True,
                    retry_after_seconds=delay,
                ),
            )
        except GitHubUpstreamServerError as exc:
            return self._schedule_or_fail_retry(
                plan=plan,
                error=ExecutionPreflightError(exc.code, str(exc), retryable=True),
            )
        except GitHubAPIError as exc:
            return self._handle_execution_failure(
                plan=plan,
                error=ExecutionPreflightError(exc.code, str(exc)),
            )

    def _claim_and_prepare(
        self,
        *,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        celery_task_id: str | None,
        queued_via_celery: bool,
    ) -> tuple[str, ActionExecutionResult | None, _ExecutionPlan | None]:
        now = _utcnow()
        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            exec_repo = ExecutionRepository(db)
            approvals = ApprovalRepository(db)
            repositories = RepositoryRepository(db)
            integrations = IntegrationRepository(db)
            oske = OSKERepository(db)

            job_ref = jobs.get_by_id(organization_id, job_id)
            if (
                job_ref is None
                or job_ref.job_type != IngestionJobType.ACTION_EXECUTE.value
                or job_ref.action_execution_id is None
            ):
                return (
                    "ignored",
                    ActionExecutionResult(
                        outcome="ignored",
                        job_id=job_id,
                        execution_id=None,
                        status="missing_job",
                    ),
                    None,
                )

            exec_ref = exec_repo.get_by_id(
                organization_id,
                job_ref.project_id,
                job_ref.action_execution_id,
            )
            if exec_ref is None:
                return (
                    "ignored",
                    ActionExecutionResult(
                        outcome="ignored",
                        job_id=job_id,
                        execution_id=None,
                        status="missing_execution",
                    ),
                    None,
                )

            # Canonical lock order: Repository -> ActionProposal -> ActionExecution -> IngestionJob.
            repo = repositories.get_by_project_and_id(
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
                return (
                    "ignored",
                    ActionExecutionResult(
                        outcome="ignored",
                        job_id=job_id,
                        execution_id=None,
                        status="missing_execution",
                    ),
                    None,
                )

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
                return (
                    "cancelled",
                    ActionExecutionResult(
                        outcome="cancelled",
                        job_id=job_id,
                        execution_id=execution.id,
                        status=execution.status,
                    ),
                    None,
                )

            if execution.status == ExecutionStatus.SUCCEEDED.value:
                locked_job = jobs.get_by_id_for_update(organization_id, job_id)
                if locked_job is not None and locked_job.status == IngestionJobStatus.QUEUED.value:
                    locked_job.status = IngestionJobStatus.COMPLETED.value
                    locked_job.completed_at = now
                    db.commit()
                return (
                    "already_succeeded",
                    ActionExecutionResult(
                        outcome="already_succeeded",
                        job_id=job_id,
                        execution_id=execution.id,
                        status=execution.status,
                    ),
                    None,
                )

            claim_state, claimed = jobs.claim_for_running(
                organization_id,
                job_id,
                celery_task_id=celery_task_id,
                now=now,
            )
            if claim_state == "retry_exhausted":
                updated_exec = jobs.transition_action_execution_on_failure_or_exhaustion(
                    organization_id=organization_id,
                    project_id=execution.project_id,
                    execution_id=execution.id,
                    error_code="retry_exhausted",
                    error_message="Execution job exhausted maximum retry budget.",
                    now=now,
                    locked_execution=execution,
                )
                db.commit()
                final_status = updated_exec.status if updated_exec else ExecutionStatus.FAILED.value
                return (
                    (
                        "needs_reconciliation"
                        if final_status == ExecutionStatus.NEEDS_RECONCILIATION.value
                        else "failed"
                    ),
                    ActionExecutionResult(
                        outcome=(
                            "needs_reconciliation"
                            if final_status == ExecutionStatus.NEEDS_RECONCILIATION.value
                            else "failed"
                        ),
                        job_id=job_id,
                        execution_id=execution.id,
                        status=final_status,
                        error_code="retry_exhausted",
                    ),
                    None,
                )
            if claim_state != "claimed" or claimed is None:
                db.rollback()
                return (
                    "skipped",
                    ActionExecutionResult(
                        outcome="skipped",
                        job_id=job_id,
                        execution_id=execution.id,
                        status=execution.status,
                    ),
                    None,
                )

            failure_reason = self._validate_local_preconditions(
                db=db,
                repo=repo,
                proposal=proposal,
                execution=execution,
                integrations=integrations,
                jobs=jobs,
            )
            if failure_reason is not None:
                code, msg = failure_reason
                jobs.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code=code,
                    error_message=msg,
                    completed_at=now,
                )
                updated_exec = jobs.transition_action_execution_on_failure_or_exhaustion(
                    organization_id=organization_id,
                    project_id=execution.project_id,
                    execution_id=execution.id,
                    error_code=code,
                    error_message=msg,
                    now=now,
                    locked_execution=execution,
                )
                db.commit()
                final_status = updated_exec.status if updated_exec else ExecutionStatus.FAILED.value
                return (
                    (
                        "needs_reconciliation"
                        if final_status == ExecutionStatus.NEEDS_RECONCILIATION.value
                        else "failed"
                    ),
                    ActionExecutionResult(
                        outcome=(
                            "needs_reconciliation"
                            if final_status == ExecutionStatus.NEEDS_RECONCILIATION.value
                            else "failed"
                        ),
                        job_id=job_id,
                        execution_id=execution.id,
                        status=final_status,
                        error_code=code,
                    ),
                    None,
                )

            assert repo is not None and proposal is not None
            integration = integrations.get_by_org_and_id(organization_id, repo.integration_id)  # type: ignore[arg-type]
            assert integration is not None

            snapshot_tree_sha: str | None = None
            if proposal.source_snapshot_id is not None:
                snap = oske.get_snapshot_by_id(
                    organization_id,
                    execution.project_id,
                    repo.id,
                    proposal.source_snapshot_id,
                )
                if snap is not None and snap.status == RepositorySnapshotStatus.COMPLETE.value:
                    snapshot_tree_sha = snap.tree_sha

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

            raw_payload = proposal.payload_json or {}
            ops = [
                ProposedFileOperation.model_validate(item)
                for item in raw_payload.get("file_operations", [])
            ]
            pr_raw = raw_payload.get("pull_request")
            pr_spec = dict(pr_raw) if isinstance(pr_raw, dict) else None
            ev_refs = [
                dict(item)
                for item in raw_payload.get("evidence_references", [])
                if isinstance(item, dict)
            ]
            finding_summaries: list[dict[str, str]] = []
            raw_finding_ids = [
                uuid.UUID(str(fid)) for fid in (raw_payload.get("finding_ids") or [])
            ]
            if proposal.source_investigation_id is not None and raw_finding_ids:
                finding_rows = db.scalars(
                    select(InvestigationFinding)
                    .where(
                        InvestigationFinding.organization_id == organization_id,
                        InvestigationFinding.project_id == execution.project_id,
                        InvestigationFinding.investigation_id == proposal.source_investigation_id,
                        InvestigationFinding.id.in_(raw_finding_ids),
                    )
                    .order_by(InvestigationFinding.finding_order.asc())
                ).all()
                finding_summaries = [
                    {
                        "id": str(f.id),
                        "title": f.title,
                        "support_status": f.support_status,
                        "finding_type": f.finding_type,
                    }
                    for f in finding_rows
                ]

            plan = _ExecutionPlan(
                organization_id=organization_id,
                project_id=execution.project_id,
                repository_id=repo.id,
                proposal_id=proposal.id,
                execution_id=execution.id,
                job_id=job_id,
                integration_id=integration.id,
                installation_id=integration.installation_id,
                github_repository_id=repo.github_repo_id,
                owner_name=repo.owner_name,
                repo_name=repo.repo_name,
                default_branch=repo.default_branch,
                target_branch=execution.target_branch,
                base_commit_sha=execution.base_commit_sha,
                snapshot_tree_sha=snapshot_tree_sha,
                github_branch_name=execution.github_branch_name,
                approved_payload_sha256=execution.approved_payload_sha256,
                title=proposal.title,
                description=proposal.description,
                source_investigation_id=proposal.source_investigation_id,
                file_operations=ops,
                pull_request_spec=pr_spec,
                evidence_refs=ev_refs,
                finding_summaries=finding_summaries,
                current_stage=new_stage,
                resulting_tree_sha=execution.resulting_tree_sha,
                resulting_commit_sha=execution.resulting_commit_sha,
                created_pull_request_number=execution.created_pull_request_number,
            )
            db.commit()
            return ("claimed", None, plan)

    def _validate_local_preconditions(
        self,
        *,
        db: Session,
        repo: Repository | None,
        proposal: ActionProposal | None,
        execution: ActionExecution,
        integrations: IntegrationRepository,
        jobs: IngestionJobRepository,
    ) -> tuple[str, str] | None:
        if repo is None:
            return ("repository_not_found", "Target repository is no longer connected.")
        if proposal is None or proposal.status != ProposalStatus.APPROVED.value:
            return ("proposal_not_approved", "Proposal is no longer in APPROVED state.")
        integrity = verify_proposal_payload_integrity(proposal)
        if not integrity.valid or (
            (proposal.approved_payload_sha256 or "").lower()
            != execution.approved_payload_sha256.lower()
        ):
            return (
                "approval_integrity_mismatch",
                "Proposal payload failed cryptographic SHA-256 verification.",
            )

        audit_rows = list(
            db.scalars(
                select(ProposalAuditEvent)
                .where(
                    ProposalAuditEvent.organization_id == execution.organization_id,
                    ProposalAuditEvent.project_id == execution.project_id,
                    ProposalAuditEvent.proposal_id == proposal.id,
                )
                .order_by(ProposalAuditEvent.sequence_no.asc())
            ).all()
        )
        approved_seen = False
        invalidated = False
        for ev in audit_rows:
            if ev.event_type == ProposalAuditEventType.APPROVED.value:
                approved_seen = True
                invalidated = False
            elif approved_seen and ev.event_type in {
                ProposalAuditEventType.MARKED_STALE.value,
                ProposalAuditEventType.EXPIRED.value,
                ProposalAuditEventType.CANCELLED.value,
                ProposalAuditEventType.REJECTED.value,
            }:
                invalidated = True
        if not approved_seen or invalidated:
            return (
                "approval_audit_invalidated",
                "Proposal approval audit log is missing or invalidated.",
            )

        if repo.integration_id is None:
            return (
                "integration_disconnected",
                "Repository is not linked to an active GitHub App installation.",
            )
        integration = integrations.get_by_org_and_id(execution.organization_id, repo.integration_id)
        if integration is None or integration.status != IntegrationStatus.ACTIVE.value:
            return (
                "integration_inactive",
                "Connected GitHub App installation is not active.",
            )

        if execution.github_branch_name in {repo.default_branch, execution.target_branch}:
            return (
                "protected_branch_violation",
                "Execution branch cannot equal the repository default or target branch.",
            )

        # Only enforce local snapshot drift before remote branch creation has succeeded.
        if execution.current_stage in {
            ExecutionStage.QUEUED.value,
            ExecutionStage.PREFLIGHT.value,
            ExecutionStage.BRANCH_OBJECTS_CREATED.value,
        }:
            try:
                staleness = ApprovalService(
                    db=db, settings=self._settings
                )._detect_staleness_reason(proposal)
            except ApprovalConflictError as exc:
                return ("repo_sync_in_progress", str(exc))
            if staleness is not None:
                return ("proposal_baseline_stale", staleness)

        if jobs.get_active_repo_sync_job(
            execution.organization_id,
            repo.id,
            project_id=execution.project_id,
        ):
            return (
                "repo_sync_in_progress",
                "Repository synchronization is actively running; aborting execution.",
            )
        return None

    def _mint_write_token(self, plan: _ExecutionPlan, *, force_refresh: bool = False) -> str:
        assert self._token_service is not None
        token = self._token_service.get_installation_token(
            organization_id=plan.organization_id,
            integration_id=plan.integration_id,
            installation_id=plan.installation_id,
            repository_ids=[plan.github_repository_id],
            permissions=dict(GITHUB_EXECUTION_WRITE_PERMISSIONS),
            force_refresh=force_refresh,
        )
        if token.permissions:
            if (
                token.permissions.get("contents") != "write"
                or token.permissions.get("pull_requests") != "write"
            ):
                raise ExecutionPreflightError(
                    "github_insufficient_permissions",
                    "Minted GitHub installation token lacks required 'contents: write' "
                    "and 'pull_requests: write' scopes.",
                )
        return token.token

    def _with_fresh_token(self, plan: _ExecutionPlan, fn: Callable[[str], _T]) -> _T:
        token_str = self._mint_write_token(plan, force_refresh=False)
        try:
            return fn(token_str)
        except GitHubTokenExpiredError:
            fresh_token = self._mint_write_token(plan, force_refresh=True)
            return fn(fresh_token)

    def _verify_installation_and_repo(self, plan: _ExecutionPlan) -> GitHubRepositoryMetadata:
        """Verify installation status, explicit write scopes, and repository identity."""
        assert self._github_client is not None
        client = self._github_client

        try:
            inst_meta = client.get_installation(plan.installation_id)
        except GitHubInstallationRevokedError as exc:
            raise ExecutionPreflightError(
                "github_installation_revoked",
                "GitHub App installation has been uninstalled or revoked.",
            ) from exc
        except GitHubInstallationSuspendedError as exc:
            raise ExecutionPreflightError(
                "github_installation_suspended",
                "GitHub App installation is suspended on GitHub.",
            ) from exc

        if inst_meta.suspended_at is not None:
            raise ExecutionPreflightError(
                "github_installation_suspended",
                "GitHub App installation is currently suspended.",
            )
        if (
            inst_meta.permissions.get("contents") != "write"
            or inst_meta.permissions.get("pull_requests") != "write"
        ):
            raise ExecutionPreflightError(
                "github_insufficient_permissions",
                "GitHub App installation does not grant 'contents: write' and "
                "'pull_requests: write'. Update App permissions on GitHub before executing.",
            )

        def _check_repo(token: str) -> GitHubRepositoryMetadata:
            try:
                repo_meta = client.get_repository(token, owner=plan.owner_name, repo=plan.repo_name)
            except (
                GitHubRepositoryNotAccessibleError,
                GitHubInsufficientPermissionsError,
            ) as exc:
                raise ExecutionPreflightError(
                    exc.code,
                    f"Repository '{plan.owner_name}/{plan.repo_name}' is inaccessible on GitHub.",
                ) from exc

            if repo_meta.github_repo_id != plan.github_repository_id:
                raise ExecutionPreflightError(
                    "github_repository_id_mismatch",
                    "Remote GitHub repository numeric ID does not match OpsPilot repository.",
                )
            if repo_meta.default_branch != plan.target_branch:
                raise ExecutionPreflightError(
                    "remote_default_branch_changed",
                    f"GitHub default branch changed from '{plan.target_branch}' to "
                    f"'{repo_meta.default_branch}'.",
                    mark_proposal_stale=True,
                )
            if plan.github_branch_name == repo_meta.default_branch:
                raise ExecutionPreflightError(
                    "protected_branch_violation",
                    "Execution branch matches remote default branch.",
                )
            return repo_meta

        try:
            return self._with_fresh_token(plan, _check_repo)
        except GitHubNetworkError as exc:
            raise ExecutionPreflightError(
                "github_network_error",
                "Network failure communicating with GitHub during preflight verification.",
                retryable=True,
            ) from exc

    def _verify_live_base_and_file_baselines(self, plan: _ExecutionPlan) -> _VerifiedLiveState:
        """Verify live branch HEAD, tree SHA, and every approved file baseline (read-only)."""
        assert self._github_client is not None
        client = self._github_client

        def _inspect_live_repo(token: str) -> _VerifiedLiveState:
            # B. Verify live branch HEAD equals base_commit_sha and root tree matches.
            branch_head = client.get_branch_head(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                branch=plan.target_branch,
            )
            if branch_head.commit_sha.lower() != plan.base_commit_sha.lower():
                raise ExecutionPreflightError(
                    "remote_branch_moved",
                    f"Remote branch '{plan.target_branch}' moved from {plan.base_commit_sha[:12]} "
                    f"to {branch_head.commit_sha[:12]}. Proposal is now stale.",
                    mark_proposal_stale=True,
                )

            base_commit = client.get_git_commit(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                commit_sha=plan.base_commit_sha,
            )
            if base_commit.tree_sha.lower() != branch_head.tree_sha.lower():
                raise ExecutionPreflightError(
                    "remote_tree_mismatch",
                    "GitHub base commit root tree SHA disagreed with live branch HEAD.",
                    mark_proposal_stale=True,
                )
            if (
                plan.snapshot_tree_sha is not None
                and base_commit.tree_sha.lower() != plan.snapshot_tree_sha.lower()
            ):
                raise ExecutionPreflightError(
                    "snapshot_tree_mismatch",
                    "Live GitHub root tree SHA differed from OpsPilot snapshot tree SHA.",
                    mark_proposal_stale=True,
                )

            # C. Verify every approved file operation against live tree + truncated fallback.
            tree = client.get_git_tree(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                tree_sha=branch_head.tree_sha,
                recursive=True,
            )
            tree_map: dict[str, GitHubTreeEntry] = {entry.path: entry for entry in tree.entries}
            resolved_contents: dict[str, str] = {}
            resolved_modes: dict[str, str] = {}

            for op in plan.file_operations:
                tree_entry = tree_map.get(op.path)
                live_type: str | None = tree_entry.entry_type if tree_entry else None
                live_sha: str | None = tree_entry.sha if tree_entry else None
                live_mode = tree_entry.mode if (tree_entry and tree_entry.mode) else "100644"

                if tree_entry is None and tree.truncated:
                    fallback = client.get_path_content_at_ref(
                        token,
                        owner=plan.owner_name,
                        repo=plan.repo_name,
                        path=op.path,
                        ref=plan.base_commit_sha,
                    )
                    if fallback is not None:
                        live_type = "blob" if fallback.entry_type == "file" else fallback.entry_type
                        live_sha = fallback.sha
                        live_mode = "100644"

                if op.operation_type == "CREATE_FILE":
                    if live_sha is not None or live_type is not None:
                        raise ExecutionPreflightError(
                            "remote_file_already_exists",
                            f"Target path '{op.path}' already exists on branch "
                            f"'{plan.target_branch}'.",
                            mark_proposal_stale=True,
                        )
                    assert op.proposed_content is not None
                    resolved_contents[op.path] = normalize_text_nfc(op.proposed_content)
                    resolved_modes[op.path] = "100644"
                elif op.operation_type in {"MODIFY_FILE", "DELETE_FILE"}:
                    if live_sha is None or live_type != "blob":
                        raise ExecutionPreflightError(
                            "remote_file_missing",
                            f"Target file '{op.path}' no longer exists as a blob at "
                            f"{plan.base_commit_sha[:12]}.",
                            mark_proposal_stale=True,
                        )
                    if not op.expected_blob_sha or live_sha.lower() != op.expected_blob_sha.lower():
                        raise ExecutionPreflightError(
                            "remote_blob_sha_mismatch",
                            f"Live Git blob SHA for '{op.path}' drifted from approved baseline.",
                            mark_proposal_stale=True,
                        )
                    resolved_modes[op.path] = live_mode
                    if op.operation_type == "MODIFY_FILE":
                        if op.proposed_content is not None:
                            resolved_contents[op.path] = normalize_text_nfc(op.proposed_content)
                        elif op.unified_diff is not None:
                            raw_bytes = client.get_blob_bytes(
                                token,
                                owner=plan.owner_name,
                                repo=plan.repo_name,
                                blob_sha=live_sha,
                                max_bytes=self._settings.ingestion_max_repo_file_bytes,
                            )
                            resolved_contents[op.path] = apply_unified_diff(
                                raw_bytes.decode("utf-8"),
                                op.unified_diff,
                            )
                        else:
                            raise ExecutionPreflightError(
                                "invalid_modify_operation",
                                f"Modify operation for '{op.path}' lacked content and diff.",
                            )

            return _VerifiedLiveState(
                base_tree_sha=branch_head.tree_sha,
                resolved_file_contents=resolved_contents,
                resolved_modes=resolved_modes,
            )

        try:
            return self._with_fresh_token(plan, _inspect_live_repo)
        except GitHubNetworkError as exc:
            raise ExecutionPreflightError(
                "github_network_error",
                "Network failure communicating with GitHub during preflight verification.",
                retryable=True,
            ) from exc

    def _verify_still_approved_before_writes(self, plan: _ExecutionPlan) -> None:
        with self._session_factory() as db:
            # Canonical lock order: Repository -> ActionProposal -> ActionExecution.
            _ = RepositoryRepository(db).get_by_project_and_id(
                plan.organization_id,
                plan.project_id,
                plan.repository_id,
                for_update=True,
            )
            proposal = ApprovalRepository(db).get_by_id(
                plan.organization_id,
                plan.project_id,
                plan.proposal_id,
                for_update=True,
            )
            execution = ExecutionRepository(db).get_by_id(
                plan.organization_id,
                plan.project_id,
                plan.execution_id,
                for_update=True,
            )
            if (
                proposal is None
                or execution is None
                or proposal.status != ProposalStatus.APPROVED.value
                or execution.status != ExecutionStatus.RUNNING.value
                or (proposal.approved_payload_sha256 or "").lower()
                != plan.approved_payload_sha256.lower()
            ):
                raise ExecutionPreflightError(
                    "approval_revoked_before_write",
                    "Proposal approval or execution state changed before Git write.",
                )
            db.rollback()

    def _build_commit_message(self, plan: _ExecutionPlan) -> str:
        lines = [
            f"opspilot: {plan.title}",
            "",
            f"Proposal-ID: {plan.proposal_id}",
            f"Approved-SHA256: {plan.approved_payload_sha256}",
            f"Target-Branch: {plan.target_branch}",
            f"Base-Commit: {plan.base_commit_sha}",
        ]
        if plan.source_investigation_id is not None:
            lines.append(f"Investigation-ID: {plan.source_investigation_id}")
        lines.append("Governance: AI-proposed, human-approved OpsPilot execution")
        return "\n".join(lines)

    def _resume_from_branch_objects_created(self, plan: _ExecutionPlan) -> tuple[str, str]:
        """Resume BRANCH_OBJECTS_CREATED by inspecting remote ref before checking base drift."""
        assert self._github_client is not None
        client = self._github_client
        if not plan.resulting_tree_sha or not plan.resulting_commit_sha:
            raise ExecutionPreflightError(
                "missing_remote_commit_metadata",
                "Execution reached BRANCH_OBJECTS_CREATED without persisted tree or commit SHA.",
                needs_reconciliation=True,
            )

        def _inspect_objects_and_ref(token: str) -> tuple[GitHubGitCommit, Any]:
            try:
                existing_commit = client.get_git_commit(
                    token,
                    owner=plan.owner_name,
                    repo=plan.repo_name,
                    commit_sha=plan.resulting_commit_sha,  # type: ignore[arg-type]
                )
            except GitHubAPIError as exc:
                raise ExecutionPreflightError(
                    "reconcile_commit_missing",
                    "Previously recorded execution commit could not be verified on GitHub.",
                    needs_reconciliation=True,
                ) from exc
            if (
                existing_commit.tree_sha.lower() != plan.resulting_tree_sha.lower()  # type: ignore[union-attr]
                or plan.base_commit_sha.lower() not in [p.lower() for p in existing_commit.parents]
            ):
                raise ExecutionPreflightError(
                    "reconcile_commit_missing",
                    "Previously recorded execution commit does not match approved base/tree.",
                    needs_reconciliation=True,
                )
            existing_ref = client.get_ref(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                ref_path=f"heads/{plan.github_branch_name}",
            )
            return existing_commit, existing_ref

        try:
            existing_commit, existing_ref = self._with_fresh_token(plan, _inspect_objects_and_ref)
        except GitHubNetworkError as exc:
            raise ExecutionPreflightError(
                "ambiguous_branch_creation",
                "Network failure verifying resumed execution branch; reconciliation required.",
                needs_reconciliation=True,
            ) from exc

        if existing_ref is not None:
            if existing_ref.sha.lower() == existing_commit.sha.lower():
                self._record_stage_advance(
                    plan=plan,
                    new_stage=ExecutionStage.BRANCH_CREATED,
                    resulting_tree_sha=existing_commit.tree_sha,
                    resulting_commit_sha=existing_commit.sha,
                    metadata={
                        "github_branch_name": plan.github_branch_name,
                        "commit_sha": existing_commit.sha,
                        "reused_existing_ref": True,
                    },
                )
                self._verify_still_approved_before_writes(plan)
                return existing_commit.tree_sha, existing_commit.sha
            raise ExecutionPreflightError(
                "branch_collision",
                f"Deterministic branch '{plan.github_branch_name}' already exists on GitHub "
                f"at {existing_ref.sha[:12]} instead of {existing_commit.sha[:12]}.",
                needs_reconciliation=True,
            )

        # Remote branch absent: verify live target branch & file baselines before creating the ref.
        try:
            _ = self._verify_live_base_and_file_baselines(plan)
            self._verify_still_approved_before_writes(plan)
        except ExecutionPreflightError as exc:
            if not exc.retryable and not exc.needs_reconciliation:
                exc.remote_absent_confirmed = True
            raise

        self._ensure_branch_created(
            plan=plan,
            commit_sha=existing_commit.sha,
            tree_sha=existing_commit.tree_sha,
        )
        return existing_commit.tree_sha, existing_commit.sha

    def _ensure_branch_objects_created(
        self,
        *,
        plan: _ExecutionPlan,
        live_state: _VerifiedLiveState,
    ) -> tuple[str, str]:
        assert self._github_client is not None
        client = self._github_client

        # Resume idempotently if Git commit/tree were already durably recorded.
        if (
            plan.resulting_commit_sha
            and plan.resulting_tree_sha
            and plan.current_stage
            in {
                ExecutionStage.BRANCH_OBJECTS_CREATED,
                ExecutionStage.BRANCH_CREATED,
                ExecutionStage.PULL_REQUEST_CREATED,
                ExecutionStage.REMOTE_VERIFIED,
                ExecutionStage.COMPLETED,
            }
        ):
            try:
                existing_commit: GitHubGitCommit = self._with_fresh_token(
                    plan,
                    lambda tok: client.get_git_commit(
                        tok,
                        owner=plan.owner_name,
                        repo=plan.repo_name,
                        commit_sha=plan.resulting_commit_sha,  # type: ignore[arg-type]
                    ),
                )
                if (
                    existing_commit.tree_sha.lower() == plan.resulting_tree_sha.lower()
                    and plan.base_commit_sha.lower() in [p.lower() for p in existing_commit.parents]
                ):
                    return existing_commit.tree_sha, existing_commit.sha
            except GitHubAPIError as exc:
                raise ExecutionPreflightError(
                    "reconcile_commit_missing",
                    "Previously recorded execution commit could not be verified on GitHub.",
                    needs_reconciliation=True,
                ) from exc

        def _create_git_objects(token: str) -> tuple[str, str]:
            tree_entries: list[dict[str, Any]] = []
            for op in plan.file_operations:
                mode = live_state.resolved_modes.get(op.path, "100644")
                if op.operation_type == "DELETE_FILE":
                    tree_entries.append(
                        {
                            "path": op.path,
                            "mode": mode,
                            "type": "blob",
                            "sha": None,
                        }
                    )
                else:
                    blob_sha = client.create_blob(
                        token,
                        owner=plan.owner_name,
                        repo=plan.repo_name,
                        content_utf8=live_state.resolved_file_contents[op.path],
                    )
                    tree_entries.append(
                        {
                            "path": op.path,
                            "mode": mode,
                            "type": "blob",
                            "sha": blob_sha,
                        }
                    )

            new_tree_sha = client.create_tree(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                base_tree_sha=live_state.base_tree_sha,
                entries=tree_entries,
            )
            created_commit = client.create_commit(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                message=self._build_commit_message(plan),
                tree_sha=new_tree_sha,
                parents=[plan.base_commit_sha],
            )
            return new_tree_sha, created_commit.sha

        try:
            tree_sha, commit_sha = self._with_fresh_token(plan, _create_git_objects)
        except GitHubNetworkError as exc:
            # Blob/tree/commit creation without branch ref updates causes zero branch drift.
            raise ExecutionPreflightError(
                "github_network_error",
                "Transient network failure while creating Git objects.",
                retryable=True,
            ) from exc

        self._record_stage_advance(
            plan=plan,
            new_stage=ExecutionStage.BRANCH_OBJECTS_CREATED,
            resulting_tree_sha=tree_sha,
            resulting_commit_sha=commit_sha,
            metadata={"tree_sha": tree_sha, "commit_sha": commit_sha},
        )
        return tree_sha, commit_sha

    def _ensure_branch_created(
        self,
        *,
        plan: _ExecutionPlan,
        commit_sha: str,
        tree_sha: str,
    ) -> None:
        assert self._github_client is not None
        client = self._github_client
        ref_path = f"heads/{plan.github_branch_name}"
        full_ref = f"refs/heads/{plan.github_branch_name}"

        def _create_or_verify_ref(token: str) -> bool:
            existing_ref = client.get_ref(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                ref_path=ref_path,
            )
            if existing_ref is not None:
                if existing_ref.sha.lower() == commit_sha.lower():
                    return True
                raise ExecutionPreflightError(
                    "branch_collision",
                    f"Deterministic branch '{plan.github_branch_name}' already exists on GitHub "
                    f"at {existing_ref.sha[:12]} instead of {commit_sha[:12]}.",
                    needs_reconciliation=True,
                )

            try:
                client.create_ref(
                    token,
                    owner=plan.owner_name,
                    repo=plan.repo_name,
                    full_ref=full_ref,
                    sha=commit_sha,
                )
                return False
            except GitHubRefAlreadyExistsError as exc:
                raced_ref = client.get_ref(
                    token,
                    owner=plan.owner_name,
                    repo=plan.repo_name,
                    ref_path=ref_path,
                )
                if raced_ref is not None and raced_ref.sha.lower() == commit_sha.lower():
                    return True
                raise ExecutionPreflightError(
                    "branch_collision",
                    f"Branch '{plan.github_branch_name}' appeared with an unexpected commit SHA.",
                    needs_reconciliation=True,
                ) from exc

        try:
            reused_existing = self._with_fresh_token(plan, _create_or_verify_ref)
        except GitHubNetworkError as exc:
            raise ExecutionPreflightError(
                "ambiguous_branch_creation",
                "Network interruption while creating execution branch; reconciliation required.",
                needs_reconciliation=True,
            ) from exc

        self._record_stage_advance(
            plan=plan,
            new_stage=ExecutionStage.BRANCH_CREATED,
            resulting_tree_sha=tree_sha,
            resulting_commit_sha=commit_sha,
            metadata={
                "github_branch_name": plan.github_branch_name,
                "commit_sha": commit_sha,
                "reused_existing_ref": reused_existing,
            },
        )

    def _lock_execution_aggregate(
        self,
        db: Session,
        *,
        plan: _ExecutionPlan,
    ) -> tuple[
        Repository | None,
        ActionProposal | None,
        ActionExecution | None,
        IngestionJob | None,
    ]:
        """Acquire locks: Repository -> ActionProposal -> ActionExecution -> IngestionJob."""
        repo = RepositoryRepository(db).get_by_project_and_id(
            plan.organization_id,
            plan.project_id,
            plan.repository_id,
            for_update=True,
        )
        proposal = ApprovalRepository(db).get_by_id(
            plan.organization_id,
            plan.project_id,
            plan.proposal_id,
            for_update=True,
        )
        execution = ExecutionRepository(db).get_by_id(
            plan.organization_id,
            plan.project_id,
            plan.execution_id,
            for_update=True,
        )
        job = IngestionJobRepository(db).get_by_id_for_update(plan.organization_id, plan.job_id)
        return repo, proposal, execution, job

    def _sync_job_to_terminal_execution(
        self,
        *,
        jobs: IngestionJobRepository,
        plan: _ExecutionPlan,
        execution: ActionExecution,
        job: IngestionJob | None,
        now: datetime,
        error_code: str,
        error_message: str,
    ) -> None:
        if job is None or job.status not in {
            IngestionJobStatus.QUEUED.value,
            IngestionJobStatus.RUNNING.value,
        }:
            return
        if execution.status == ExecutionStatus.CANCELLED.value:
            jobs.mark_terminal(
                plan.organization_id,
                plan.job_id,
                status=IngestionJobStatus.CANCELLED,
                error_code=error_code,
                error_message="Execution cancelled.",
                completed_at=now,
            )
        elif execution.status == ExecutionStatus.SUCCEEDED.value:
            jobs.mark_terminal(
                plan.organization_id,
                plan.job_id,
                status=IngestionJobStatus.COMPLETED,
                completed_at=now,
            )
        else:
            jobs.mark_terminal(
                plan.organization_id,
                plan.job_id,
                status=IngestionJobStatus.FAILED,
                error_code=execution.failure_code or error_code,
                error_message=execution.failure_message or error_message,
                completed_at=now,
            )

    def _record_stage_advance(
        self,
        *,
        plan: _ExecutionPlan,
        new_stage: ExecutionStage,
        resulting_tree_sha: str | None = None,
        resulting_commit_sha: str | None = None,
        created_pull_request_number: int | None = None,
        pull_request_url: str | None = None,
        remote_verification_json: dict[str, Any] | None = None,
        last_reconciled_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        now = _utcnow()
        with self._session_factory() as db:
            exec_repo = ExecutionRepository(db)
            _, _, execution, job = self._lock_execution_aggregate(db, plan=plan)
            if execution is None:
                db.rollback()
                raise ExecutionPreflightError(
                    "missing_execution",
                    "Execution record missing while recording stage transition.",
                    needs_reconciliation=execution_has_ambiguous_remote_state(new_stage),
                )
            if execution.status != ExecutionStatus.RUNNING.value:
                db.rollback()
                raise ExecutionPreflightError(
                    "execution_state_changed_concurrently",
                    f"Execution entered '{execution.status}' while worker reached "
                    f"'{new_stage.value}'.",
                    needs_reconciliation=(
                        execution.status != ExecutionStatus.CANCELLED.value
                        and execution_has_ambiguous_remote_state(new_stage, execution)
                    ),
                )

            prev_stage = ExecutionStage(execution.current_stage)
            if _STAGE_ORDER[new_stage] < _STAGE_ORDER[prev_stage]:
                db.rollback()
                raise ExecutionPreflightError(
                    "stage_regression_blocked",
                    f"Refused backward stage transition from '{prev_stage.value}' "
                    f"to '{new_stage.value}'.",
                    needs_reconciliation=True,
                )

            if resulting_tree_sha is not None and execution.resulting_tree_sha is None:
                execution.resulting_tree_sha = resulting_tree_sha
            if resulting_commit_sha is not None and execution.resulting_commit_sha is None:
                execution.resulting_commit_sha = resulting_commit_sha
            if (
                created_pull_request_number is not None
                and execution.created_pull_request_number is None
            ):
                execution.created_pull_request_number = created_pull_request_number
            if pull_request_url is not None and execution.pull_request_url is None:
                execution.pull_request_url = pull_request_url
            if remote_verification_json is not None:
                execution.remote_verification_json = remote_verification_json
            if last_reconciled_at is not None:
                execution.last_reconciled_at = last_reconciled_at

            if prev_stage != new_stage:
                execution.current_stage = new_stage.value
                exec_repo.append_audit_event(
                    execution=execution,
                    event_type=ExecutionAuditEventType.STAGE_ADVANCED,
                    actor_user_id=None,
                    previous_status=ExecutionStatus(execution.status),
                    new_status=ExecutionStatus(execution.status),
                    previous_stage=prev_stage,
                    new_stage=new_stage,
                    metadata=metadata or {},
                )

            if job is not None and job.status == IngestionJobStatus.RUNNING.value:
                job.last_heartbeat_at = now
            db.commit()

    def _build_pr_title(self, plan: _ExecutionPlan) -> str:
        if plan.pull_request_spec and isinstance(plan.pull_request_spec.get("title"), str):
            raw_title = plan.pull_request_spec["title"].strip()
            if raw_title:
                return raw_title[:200]
        return f"OpsPilot: {plan.title}"[:200]

    def _build_pr_body(self, plan: _ExecutionPlan) -> str:
        intro = plan.description.strip()
        if plan.pull_request_spec and isinstance(plan.pull_request_spec.get("body"), str):
            pr_body = plan.pull_request_spec["body"].strip()
            if pr_body:
                intro = pr_body

        op_lines = [
            f"- `{op.operation_type}` `{op.path}`"
            + (
                f" ({op.source_metadata.summary})"
                if op.source_metadata and op.source_metadata.summary
                else ""
            )
            for op in plan.file_operations
        ]
        ev_lines: list[str] = []
        for ev in plan.evidence_refs:
            ref = str(ev.get("evidence_ref") or ev.get("citation_label") or "EVIDENCE").strip()
            file_path = str(ev.get("file_path") or "doc").strip()
            start_line = ev.get("start_line")
            end_line = ev.get("end_line")
            location = (
                f"{file_path}:{start_line}-{end_line}"
                if start_line is not None and end_line is not None
                else file_path
            )
            commit_sha = ev.get("commit_sha")
            commit_note = f" @ `{str(commit_sha)[:8]}`" if commit_sha else ""
            ev_lines.append(f"- `[{ref}]` `{location}`{commit_note}")

        finding_lines = [
            f"- `{item['support_status']}` {item['title']} (`{item['finding_type']}`)"
            for item in plan.finding_summaries
        ]

        sections = [
            intro,
            "",
            "### Approved File Operations",
            *op_lines,
        ]
        if finding_lines:
            sections.extend(["", "### Linked Investigation Findings", *finding_lines])
        if ev_lines:
            sections.extend(["", "### Supporting Evidence", *ev_lines])
        sections.extend(
            [
                "",
                "---",
                "AI-proposed, human-approved change delivered through controlled OpsPilot "
                "execution.",
                f"OpsPilot-Proposal-ID: {plan.proposal_id}",
                f"OpsPilot-Approved-SHA256: {plan.approved_payload_sha256}",
                f"Target-Branch: {plan.target_branch}",
                f"Base-Commit: {plan.base_commit_sha}",
            ]
        )
        if plan.source_investigation_id is not None:
            sections.append(f"Investigation-ID: {plan.source_investigation_id}")
        return "\n".join(sections)

    def _matches_expected_pr(
        self,
        *,
        plan: _ExecutionPlan,
        pr: GitHubPullRequest,
        commit_sha: str,
    ) -> bool:
        return (
            pr.head_ref == plan.github_branch_name
            and pr.base_ref == plan.target_branch
            and pr.head_sha.lower() == commit_sha.lower()
            and f"OpsPilot-Proposal-ID: {plan.proposal_id}" in pr.body
            and f"OpsPilot-Approved-SHA256: {plan.approved_payload_sha256}" in pr.body
        )

    def _ensure_pull_request_created(
        self,
        *,
        plan: _ExecutionPlan,
        commit_sha: str,
    ) -> GitHubPullRequest:
        assert self._github_client is not None
        client = self._github_client
        pr_title = self._build_pr_title(plan)
        pr_body = self._build_pr_body(plan)
        is_draft = (
            bool(plan.pull_request_spec.get("draft", False)) if plan.pull_request_spec else False
        )

        def _create_or_reconcile_pr(token: str) -> tuple[GitHubPullRequest, bool]:
            if plan.created_pull_request_number is not None:
                existing_by_num = client.get_pull_request(
                    token,
                    owner=plan.owner_name,
                    repo=plan.repo_name,
                    pull_number=plan.created_pull_request_number,
                )
                if self._matches_expected_pr(plan=plan, pr=existing_by_num, commit_sha=commit_sha):
                    return existing_by_num, True
                raise ExecutionPreflightError(
                    "mismatched_existing_pull_request",
                    f"Recorded PR #{plan.created_pull_request_number} does not match "
                    "approved execution commit or proposal identity.",
                    needs_reconciliation=True,
                )

            existing_list = client.list_pull_requests(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                head=f"{plan.owner_name}:{plan.github_branch_name}",
                base=plan.target_branch,
                state="all",
            )
            for candidate in existing_list:
                if self._matches_expected_pr(plan=plan, pr=candidate, commit_sha=commit_sha):
                    return candidate, True
            if existing_list:
                raise ExecutionPreflightError(
                    "mismatched_existing_pull_request",
                    f"An existing PR #{existing_list[0].number} was found on branch "
                    f"'{plan.github_branch_name}' without matching OpsPilot approval identity.",
                    needs_reconciliation=True,
                )

            try:
                created = client.create_pull_request(
                    token,
                    owner=plan.owner_name,
                    repo=plan.repo_name,
                    title=pr_title,
                    body=pr_body,
                    head=plan.github_branch_name,
                    base=plan.target_branch,
                    draft=is_draft,
                )
                return created, False
            except GitHubPullRequestAlreadyExistsError as exc:
                raced = client.list_pull_requests(
                    token,
                    owner=plan.owner_name,
                    repo=plan.repo_name,
                    head=f"{plan.owner_name}:{plan.github_branch_name}",
                    base=plan.target_branch,
                    state="all",
                )
                for candidate in raced:
                    if self._matches_expected_pr(plan=plan, pr=candidate, commit_sha=commit_sha):
                        return candidate, True
                raise ExecutionPreflightError(
                    "mismatched_existing_pull_request",
                    "Pull request already existed remotely with mismatched metadata.",
                    needs_reconciliation=True,
                ) from exc

        try:
            pr, reused_pr = self._with_fresh_token(plan, _create_or_reconcile_pr)
        except GitHubNetworkError as exc:
            raise ExecutionPreflightError(
                "ambiguous_pr_creation",
                "Network interruption while creating pull request; reconciliation required.",
                needs_reconciliation=True,
            ) from exc

        self._record_stage_advance(
            plan=plan,
            new_stage=ExecutionStage.PULL_REQUEST_CREATED,
            created_pull_request_number=pr.number,
            pull_request_url=pr.html_url,
            metadata={
                "pull_request_number": pr.number,
                "pull_request_url": pr.html_url,
                "reused_existing_pr": reused_pr,
            },
        )
        return pr

    def _verify_remote_delivery(
        self,
        *,
        plan: _ExecutionPlan,
        tree_sha: str,
        commit_sha: str,
        pr: GitHubPullRequest,
    ) -> dict[str, Any]:
        """Independently verify live remote branch, commit ancestry, tree diff, and PR state."""
        assert self._github_client is not None
        client = self._github_client

        def _verify_on_github(token: str) -> dict[str, Any]:
            live_ref = client.get_ref(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                ref_path=f"heads/{plan.github_branch_name}",
            )
            if live_ref is None or live_ref.sha.lower() != commit_sha.lower():
                raise ExecutionPreflightError(
                    "remote_verification_branch_mismatch",
                    f"Remote branch '{plan.github_branch_name}' missing or does not point to "
                    f"expected commit {commit_sha[:12]}.",
                    needs_reconciliation=True,
                )

            remote_commit = client.get_git_commit(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                commit_sha=commit_sha,
            )
            if remote_commit.tree_sha.lower() != tree_sha.lower() or [
                p.lower() for p in remote_commit.parents
            ] != [plan.base_commit_sha.lower()]:
                raise ExecutionPreflightError(
                    "remote_verification_commit_mismatch",
                    "Created Git commit tree or parent SHA failed remote verification.",
                    needs_reconciliation=True,
                )

            pr_live = client.get_pull_request(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                pull_number=pr.number,
            )
            if not self._matches_expected_pr(plan=plan, pr=pr_live, commit_sha=commit_sha):
                raise ExecutionPreflightError(
                    "remote_verification_pr_mismatch",
                    f"Remote PR #{pr.number} head/base/markers failed post-execution verification.",
                    needs_reconciliation=True,
                )

            base_commit = client.get_git_commit(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                commit_sha=plan.base_commit_sha,
            )
            base_tree = client.get_git_tree(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                tree_sha=base_commit.tree_sha,
                recursive=True,
            )
            new_tree = client.get_git_tree(
                token,
                owner=plan.owner_name,
                repo=plan.repo_name,
                tree_sha=tree_sha,
                recursive=True,
            )
            expected_paths = {op.path for op in plan.file_operations}
            if not base_tree.truncated and not new_tree.truncated:
                base_map = {e.path: e.sha for e in base_tree.entries if e.entry_type == "blob"}
                new_map = {e.path: e.sha for e in new_tree.entries if e.entry_type == "blob"}
                changed_paths = {
                    p
                    for p in (base_map.keys() | new_map.keys())
                    if base_map.get(p) != new_map.get(p)
                }
                if changed_paths != expected_paths:
                    raise ExecutionPreflightError(
                        "remote_verification_tree_diff_mismatch",
                        "Remote resulting Git tree diff does not match approved file operations.",
                        needs_reconciliation=True,
                    )
                for op in plan.file_operations:
                    if op.operation_type == "CREATE_FILE" and (
                        op.path in base_map or op.path not in new_map
                    ):
                        raise ExecutionPreflightError(
                            "remote_verification_tree_diff_mismatch",
                            f"CREATE_FILE operation '{op.path}' failed tree diff check.",
                            needs_reconciliation=True,
                        )
                    if op.operation_type == "MODIFY_FILE" and (
                        op.path not in base_map
                        or op.path not in new_map
                        or new_map[op.path] == base_map[op.path]
                    ):
                        raise ExecutionPreflightError(
                            "remote_verification_tree_diff_mismatch",
                            f"MODIFY_FILE operation '{op.path}' failed tree diff check.",
                            needs_reconciliation=True,
                        )
                    if op.operation_type == "DELETE_FILE" and (
                        op.path not in base_map or op.path in new_map
                    ):
                        raise ExecutionPreflightError(
                            "remote_verification_tree_diff_mismatch",
                            f"DELETE_FILE operation '{op.path}' failed tree diff check.",
                            needs_reconciliation=True,
                        )
            else:
                for op in plan.file_operations:
                    content = client.get_path_content_at_ref(
                        token,
                        owner=plan.owner_name,
                        repo=plan.repo_name,
                        path=op.path,
                        ref=commit_sha,
                    )
                    if op.operation_type == "DELETE_FILE":
                        if content is not None:
                            raise ExecutionPreflightError(
                                "remote_verification_tree_diff_mismatch",
                                f"Deleted file '{op.path}' still present at {commit_sha[:12]}.",
                                needs_reconciliation=True,
                            )
                    elif content is None or (
                        op.operation_type == "MODIFY_FILE"
                        and op.expected_blob_sha
                        and content.sha.lower() == op.expected_blob_sha.lower()
                    ):
                        raise ExecutionPreflightError(
                            "remote_verification_tree_diff_mismatch",
                            f"Updated file '{op.path}' missing or unchanged at {commit_sha[:12]}.",
                            needs_reconciliation=True,
                        )

            return {
                "branch_ref": f"refs/heads/{plan.github_branch_name}",
                "branch_head_sha": live_ref.sha,
                "commit_sha": remote_commit.sha,
                "commit_parents": remote_commit.parents,
                "tree_sha": remote_commit.tree_sha,
                "verified_operations": [
                    {"path": op.path, "operation_type": op.operation_type}
                    for op in plan.file_operations
                ],
                "pull_request_number": pr_live.number,
                "pull_request_url": pr_live.html_url,
                "pull_request_state": pr_live.state,
                "pull_request_head_ref": pr_live.head_ref,
                "pull_request_base_ref": pr_live.base_ref,
                "verified_at": _utcnow().isoformat(),
            }

        try:
            verification = self._with_fresh_token(plan, _verify_on_github)
        except GitHubNetworkError as exc:
            raise ExecutionPreflightError(
                "ambiguous_remote_verification",
                "Network failure during post-execution verification; reconciliation required.",
                needs_reconciliation=True,
            ) from exc

        now = _utcnow()
        self._record_stage_advance(
            plan=plan,
            new_stage=ExecutionStage.REMOTE_VERIFIED,
            remote_verification_json=verification,
            last_reconciled_at=now,
            metadata={
                "pull_request_number": pr.number,
                "commit_sha": commit_sha,
            },
        )
        return verification

    def _mark_execution_completed_succeeded(
        self,
        *,
        plan: _ExecutionPlan,
        pr: GitHubPullRequest,
        verification_payload: dict[str, Any],
    ) -> ActionExecutionResult:
        now = _utcnow()
        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            exec_repo = ExecutionRepository(db)
            _, _, execution, job = self._lock_execution_aggregate(db, plan=plan)

            if execution is None:
                db.rollback()
                return ActionExecutionResult(
                    outcome="ignored",
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status="missing_execution",
                )

            if execution.status in _TERMINAL_EXECUTION_STATUSES:
                self._sync_job_to_terminal_execution(
                    jobs=jobs,
                    plan=plan,
                    execution=execution,
                    job=job,
                    now=now,
                    error_code="execution_already_terminal",
                    error_message="Execution entered terminal state before completion.",
                )
                db.commit()
                outcome = (
                    "succeeded"
                    if execution.status == ExecutionStatus.SUCCEEDED.value
                    else (
                        "cancelled"
                        if execution.status == ExecutionStatus.CANCELLED.value
                        else "already_terminal"
                    )
                )
                return ActionExecutionResult(
                    outcome=outcome,
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status=execution.status,
                )

            if job is not None and job.status in {
                IngestionJobStatus.QUEUED.value,
                IngestionJobStatus.RUNNING.value,
            }:
                jobs.mark_terminal(
                    plan.organization_id,
                    plan.job_id,
                    status=IngestionJobStatus.COMPLETED,
                    total_items=len(plan.file_operations),
                    processed_items=len(plan.file_operations),
                    completed_at=now,
                )

            prev_status = ExecutionStatus(execution.status)
            prev_stage = ExecutionStage(execution.current_stage)
            execution.status = ExecutionStatus.SUCCEEDED.value
            execution.current_stage = ExecutionStage.COMPLETED.value
            execution.failure_code = None
            execution.failure_message = None
            execution.completed_at = now
            execution.last_reconciled_at = now
            execution.created_pull_request_number = pr.number
            execution.pull_request_url = pr.html_url
            execution.remote_verification_json = verification_payload
            exec_repo.append_audit_event(
                execution=execution,
                event_type=ExecutionAuditEventType.EXECUTION_SUCCEEDED,
                actor_user_id=None,
                previous_status=prev_status,
                new_status=ExecutionStatus.SUCCEEDED,
                previous_stage=prev_stage,
                new_stage=ExecutionStage.COMPLETED,
                metadata={
                    "pull_request_number": pr.number,
                    "pull_request_url": pr.html_url,
                },
            )
            db.commit()
            return ActionExecutionResult(
                outcome="succeeded",
                job_id=plan.job_id,
                execution_id=plan.execution_id,
                status=ExecutionStatus.SUCCEEDED.value,
            )

    def _schedule_or_fail_retry(
        self,
        *,
        plan: _ExecutionPlan,
        error: ExecutionPreflightError,
    ) -> ActionExecutionResult:
        now = _utcnow()
        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            _, _, execution, job = self._lock_execution_aggregate(db, plan=plan)

            if execution is None:
                db.rollback()
                return ActionExecutionResult(
                    outcome="ignored",
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status="missing_execution",
                    error_code=error.code,
                )

            if execution.status in _TERMINAL_EXECUTION_STATUSES:
                self._sync_job_to_terminal_execution(
                    jobs=jobs,
                    plan=plan,
                    execution=execution,
                    job=job,
                    now=now,
                    error_code=error.code,
                    error_message=error.message,
                )
                db.commit()
                return ActionExecutionResult(
                    outcome=(
                        "cancelled"
                        if execution.status == ExecutionStatus.CANCELLED.value
                        else "already_terminal"
                    ),
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status=execution.status,
                    error_code=error.code,
                )

            if job is None:
                db.rollback()
                return ActionExecutionResult(
                    outcome="ignored",
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status=execution.status,
                    error_code=error.code,
                )

            if job.status == IngestionJobStatus.FAILED.value:
                updated = jobs.transition_action_execution_on_failure_or_exhaustion(
                    organization_id=plan.organization_id,
                    project_id=plan.project_id,
                    execution_id=plan.execution_id,
                    error_code=job.error_code or error.code,
                    error_message=job.error_message or error.message,
                    now=now,
                    locked_execution=execution,
                    remote_absent_confirmed=error.remote_absent_confirmed,
                )
                db.commit()
                final_status = updated.status if updated else execution.status
                return ActionExecutionResult(
                    outcome=(
                        "needs_reconciliation"
                        if final_status == ExecutionStatus.NEEDS_RECONCILIATION.value
                        else "failed"
                    ),
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status=final_status,
                    error_code=error.code,
                )

            if job.status == IngestionJobStatus.QUEUED.value:
                db.rollback()
                return ActionExecutionResult(
                    outcome="already_requeued",
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status=execution.status,
                    error_code=error.code,
                )

            if job.status == IngestionJobStatus.CANCELLED.value:
                db.rollback()
                return ActionExecutionResult(
                    outcome="cancelled",
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status=execution.status,
                    error_code=error.code,
                )

            if job.status == IngestionJobStatus.COMPLETED.value:
                db.rollback()
                return ActionExecutionResult(
                    outcome="already_terminal",
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status=execution.status,
                    error_code=error.code,
                )

            if job.attempt_count < job.max_attempts:
                jobs.schedule_retry(
                    plan.organization_id,
                    plan.job_id,
                    delay_seconds=error.retry_after_seconds,
                    error_code=error.code,
                    error_message=error.message,
                    now=now,
                    queued_via_celery=True,
                )
                jobs.transition_action_execution_for_retry(
                    organization_id=plan.organization_id,
                    project_id=plan.project_id,
                    execution_id=plan.execution_id,
                    error_code=error.code,
                    error_message=error.message,
                    locked_execution=execution,
                )
                db.commit()
                raise RetryableExecutionTaskError(
                    error.message,
                    delay_seconds=error.retry_after_seconds,
                )

            jobs.mark_terminal(
                plan.organization_id,
                plan.job_id,
                status=IngestionJobStatus.FAILED,
                error_code=error.code,
                error_message=error.message,
                completed_at=now,
            )
            updated = jobs.transition_action_execution_on_failure_or_exhaustion(
                organization_id=plan.organization_id,
                project_id=plan.project_id,
                execution_id=plan.execution_id,
                error_code=error.code,
                error_message=error.message,
                now=now,
                locked_execution=execution,
                remote_absent_confirmed=error.remote_absent_confirmed,
            )
            db.commit()
            final_status = updated.status if updated else ExecutionStatus.FAILED.value
            return ActionExecutionResult(
                outcome=(
                    "needs_reconciliation"
                    if final_status == ExecutionStatus.NEEDS_RECONCILIATION.value
                    else "failed"
                ),
                job_id=plan.job_id,
                execution_id=plan.execution_id,
                status=final_status,
                error_code=error.code,
            )

    def _handle_execution_failure(
        self,
        *,
        plan: _ExecutionPlan,
        error: ExecutionPreflightError,
    ) -> ActionExecutionResult:
        now = _utcnow()
        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            approvals = ApprovalRepository(db)
            exec_repo = ExecutionRepository(db)

            # Canonical lock order: Repository -> ActionProposal -> ActionExecution -> IngestionJob.
            _, proposal, execution, job = self._lock_execution_aggregate(db, plan=plan)

            if execution is not None and execution.status in _TERMINAL_EXECUTION_STATUSES:
                self._sync_job_to_terminal_execution(
                    jobs=jobs,
                    plan=plan,
                    execution=execution,
                    job=job,
                    now=now,
                    error_code=error.code,
                    error_message=error.message,
                )
                db.commit()
                return ActionExecutionResult(
                    outcome=(
                        "cancelled"
                        if execution.status == ExecutionStatus.CANCELLED.value
                        else (
                            "needs_reconciliation"
                            if execution.status == ExecutionStatus.NEEDS_RECONCILIATION.value
                            else "already_terminal"
                        )
                    ),
                    job_id=plan.job_id,
                    execution_id=plan.execution_id,
                    status=execution.status,
                    error_code=error.code,
                )

            if job is not None and job.status in {
                IngestionJobStatus.QUEUED.value,
                IngestionJobStatus.RUNNING.value,
            }:
                jobs.mark_terminal(
                    plan.organization_id,
                    plan.job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code=error.code,
                    error_message=error.message,
                    completed_at=now,
                )

            final_status = ExecutionStatus.FAILED.value
            if execution is not None and execution.status in {
                ExecutionStatus.QUEUED.value,
                ExecutionStatus.RUNNING.value,
            }:
                prev_status = ExecutionStatus(execution.status)
                prev_stage = ExecutionStage(execution.current_stage)
                use_reconcile = error.needs_reconciliation or (
                    not error.remote_absent_confirmed
                    and execution_has_ambiguous_remote_state(prev_stage, execution)
                )
                target_status = (
                    ExecutionStatus.NEEDS_RECONCILIATION
                    if use_reconcile
                    else ExecutionStatus.FAILED
                )
                event_type = (
                    ExecutionAuditEventType.NEEDS_RECONCILIATION
                    if use_reconcile
                    else ExecutionAuditEventType.EXECUTION_FAILED
                )
                execution.status = target_status.value
                execution.failure_code = error.code
                execution.failure_message = error.message
                execution.completed_at = now
                exec_repo.append_audit_event(
                    execution=execution,
                    event_type=event_type,
                    actor_user_id=None,
                    previous_status=prev_status,
                    new_status=target_status,
                    previous_stage=prev_stage,
                    new_stage=prev_stage,
                    metadata={"error_code": error.code},
                )
                final_status = target_status.value

            # Mark proposal STALE only if remote mutations did NOT happen and drift detected.
            if (
                error.mark_proposal_stale
                and proposal is not None
                and proposal.status == ProposalStatus.APPROVED.value
                and final_status == ExecutionStatus.FAILED.value
            ):
                proposal.status = ProposalStatus.STALE.value
                proposal.stale_at = now
                proposal.stale_reason = error.message
                approvals.append_audit_event(
                    proposal=proposal,
                    event_type=ProposalAuditEventType.MARKED_STALE,
                    actor_user_id=None,
                    previous_status=ProposalStatus.APPROVED,
                    new_status=ProposalStatus.STALE,
                    decision_metadata={"reason": error.message, "error_code": error.code},
                )

            db.commit()
            return ActionExecutionResult(
                outcome="needs_reconciliation"
                if final_status == ExecutionStatus.NEEDS_RECONCILIATION.value
                else "failed",
                job_id=plan.job_id,
                execution_id=plan.execution_id,
                status=final_status,
                error_code=error.code,
            )
