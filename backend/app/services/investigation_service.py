"""Tenant-scoped service and durable worker executor for multi-agent AI investigations."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from celery import Celery
from sqlalchemy.orm import Session, sessionmaker

from app.ai.agents.contracts import InvestigationBounds, InvestigationScope
from app.ai.agents.nodes import InvestigationExecutionError
from app.ai.graphs.investigation_graph import run_investigation_graph
from app.ai.llm import StructuredLLMProvider, build_llm_provider
from app.ai.llm.base import LLMProviderUnavailableError
from app.ai.rag.embeddings import EmbeddingProvider
from app.core.config import Settings
from app.models.ingestion_job import IngestionJob, IngestionJobStatus
from app.models.investigation import (
    Investigation,
    InvestigationEvent,
    InvestigationEventType,
    InvestigationStatus,
)
from app.models.organization import Organization
from app.models.oske import RepositorySnapshotStatus
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.investigation_repository import InvestigationRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.oske_repository import OSKERepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.repository_repository import RepositoryRepository
from app.services.retrieval_service import RetrievalService
from app.workers.dispatcher import dispatch_committed_job_best_effort

logger = logging.getLogger(__name__)


class InvestigationServiceError(Exception):
    """Base error for OpsPilot investigation management workflows."""


class InvestigationProjectNotFoundError(InvestigationServiceError):
    """Raised when target project does not exist in authorized organization."""


class InvestigationRepositoryNotFoundError(InvestigationServiceError):
    """Raised when target repository does not exist in authorized project."""


class InvestigationSnapshotNotFoundError(InvestigationServiceError):
    """Raised when target snapshot does not exist in authorized repository."""


class InvestigationNotFoundError(InvestigationServiceError):
    """Raised when requested investigation does not exist in authorized project."""


class InvestigationConflictError(InvestigationServiceError):
    """Raised when scope snapshot is incomplete, report is not ready, or retry is invalid."""


class RetryableInvestigationTaskError(RuntimeError):
    """Signals Celery retry after transient failure state was persisted in PostgreSQL."""

    def __init__(self, message: str, *, delay_seconds: int) -> None:
        super().__init__(message)
        self.delay_seconds = delay_seconds


@dataclass(frozen=True, slots=True)
class InvestigationExecutionResult:
    """Structured execution outcome returned by InvestigationExecutor."""

    outcome: str
    job_id: uuid.UUID
    investigation_id: uuid.UUID | None = None
    status: str | None = None
    error_code: str | None = None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _retry_delay_seconds(attempt_count: int) -> int:
    return min(300, max(5, 15 * (2 ** max(0, attempt_count - 1))))


def _sanitize_error(msg: str, *, limit: int = 500) -> str:
    cleaned = " ".join(msg.split())
    return cleaned if len(cleaned) <= limit else f"{cleaned[: limit - 3].rstrip()}..."


class InvestigationService:
    """Application workflow coordinating investigation creation, retrieval, and retries."""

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
        self._oske = OSKERepository(db)
        self._investigations = InvestigationRepository(db)
        self._jobs = IngestionJobRepository(db)

    def _ensure_project(self, organization: Organization, project_id: uuid.UUID) -> None:
        if self._projects.get_by_id(organization_id=organization.id, project_id=project_id) is None:
            raise InvestigationProjectNotFoundError("Project not found.")

    def start_investigation(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        question: str,
        repository_id: uuid.UUID | None = None,
        snapshot_id: uuid.UUID | None = None,
        source_scope: str = "all",
    ) -> tuple[Investigation, IngestionJob]:
        """Validate scope, commit Investigation + IngestionJob, and dispatch asynchronously."""
        self._ensure_project(organization, project_id)

        if repository_id is not None:
            repo = self._repositories.get_by_project_and_id(
                organization.id, project_id, repository_id
            )
            if repo is None:
                raise InvestigationRepositoryNotFoundError("Repository not found.")

        if snapshot_id is not None:
            assert repository_id is not None
            snap = self._oske.get_snapshot_by_id(
                organization.id, project_id, repository_id, snapshot_id
            )
            if snap is None:
                raise InvestigationSnapshotNotFoundError("Repository snapshot not found.")
            if snap.status != RepositorySnapshotStatus.COMPLETE.value:
                raise InvestigationConflictError(
                    "Requested repository snapshot is incomplete and cannot be investigated."
                )

        clean_question = " ".join(question.split())
        inv = self._investigations.create_investigation(
            organization_id=organization.id,
            project_id=project_id,
            created_by_user_id=actor_user_id,
            question=clean_question,
            source_scope=source_scope,
            repository_id=repository_id,
            snapshot_id=snapshot_id,
        )
        job = self._jobs.create_investigation_job(
            organization_id=organization.id,
            project_id=project_id,
            investigation_id=inv.id,
            repository_id=repository_id,
            triggered_by_user_id=actor_user_id,
            idempotency_key=f"inv:{inv.id}:initial",
            max_attempts=3,
        )
        self._investigations.append_event(
            organization.id,
            project_id,
            inv.id,
            event_type=InvestigationEventType.INVESTIGATION_QUEUED,
            status=InvestigationStatus.QUEUED.value,
            message="Investigation queued for multi-agent execution.",
        )
        self._db.commit()

        dispatch_committed_job_best_effort(
            self._db,
            organization_id=organization.id,
            job_id=job.id,
            settings=self._settings,
            celery_client=self._celery,
        )
        self._db.refresh(inv)
        self._db.refresh(job)
        return inv, job

    def list_investigations(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        status: InvestigationStatus | None = None,
        repository_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[tuple[Investigation, IngestionJob | None]], int]:
        """List project investigations with their latest linked job metadata."""
        self._ensure_project(organization, project_id)
        if repository_id is not None:
            if (
                self._repositories.get_by_project_and_id(organization.id, project_id, repository_id)
                is None
            ):
                raise InvestigationRepositoryNotFoundError("Repository not found.")

        items, total = self._investigations.list_project_investigations(
            organization.id,
            project_id,
            status=status,
            repository_id=repository_id,
            limit=limit,
            offset=offset,
        )
        pairs: list[tuple[Investigation, IngestionJob | None]] = []
        for inv in items:
            latest = max(
                inv.ingestion_jobs,
                key=lambda j: (j.created_at, j.id),
                default=None,
            )
            pairs.append((inv, latest))
        return pairs, total

    def get_investigation(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        *,
        load_details: bool = False,
    ) -> tuple[Investigation, IngestionJob | None]:
        """Retrieve an investigation scoped strictly to org and project."""
        self._ensure_project(organization, project_id)
        inv = self._investigations.get_by_id(
            organization.id,
            project_id,
            investigation_id,
            load_details=load_details,
        )
        if inv is None:
            raise InvestigationNotFoundError("Investigation not found.")
        latest = self._investigations.get_latest_job_for_investigation(
            organization.id,
            project_id,
            investigation_id,
        )
        return inv, latest

    def get_investigation_report(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
    ) -> tuple[Investigation, IngestionJob | None]:
        """Retrieve a completed or partial investigation report with evidence and findings."""
        inv, latest = self.get_investigation(
            organization,
            project_id,
            investigation_id,
            load_details=True,
        )
        if inv.status not in {
            InvestigationStatus.COMPLETED.value,
            InvestigationStatus.PARTIAL.value,
        }:
            raise InvestigationConflictError(
                f"Investigation report is unavailable while status is '{inv.status}'."
            )
        return inv, latest

    def retry_investigation(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
    ) -> tuple[Investigation, IngestionJob]:
        """Reset an eligible failed/partial investigation and dispatch it cleanly."""
        self._ensure_project(organization, project_id)
        inv = self._investigations.get_by_id(
            organization.id,
            project_id,
            investigation_id,
            for_update=True,
        )
        if inv is None:
            raise InvestigationNotFoundError("Investigation not found.")

        if inv.status in {
            InvestigationStatus.QUEUED.value,
            InvestigationStatus.RUNNING.value,
            InvestigationStatus.COMPLETED.value,
        }:
            raise InvestigationConflictError(
                f"Investigation in status '{inv.status}' cannot be retried."
            )

        active = self._jobs.get_active_investigation_job(organization.id, inv.id)
        if active is not None:
            raise InvestigationConflictError("An investigation execution job is already active.")

        latest_job = self._investigations.get_latest_job_for_investigation(
            organization.id,
            project_id,
            inv.id,
        )
        self._investigations.mark_queued_for_retry(
            organization.id,
            project_id,
            inv.id,
            clear_previous_output=True,
        )
        self._investigations.append_event(
            organization.id,
            project_id,
            inv.id,
            event_type=InvestigationEventType.INVESTIGATION_QUEUED,
            status=InvestigationStatus.QUEUED.value,
            message="Investigation re-queued for manual retry.",
        )
        if latest_job is not None and latest_job.status in {
            IngestionJobStatus.FAILED.value,
            IngestionJobStatus.PARTIAL.value,
        }:
            state, reset_job = self._jobs.reset_job_for_manual_retry(
                organization.id, project_id, latest_job.id
            )
            if state != "requeued" or reset_job is None:
                raise InvestigationConflictError("Linked execution job cannot be retried.")
            job = reset_job
        else:
            job = self._jobs.create_investigation_job(
                organization_id=organization.id,
                project_id=project_id,
                investigation_id=inv.id,
                repository_id=inv.repository_id,
                triggered_by_user_id=actor_user_id,
                idempotency_key=f"inv:{inv.id}:retry:{uuid.uuid4().hex[:8]}",
                max_attempts=3,
            )

        self._db.commit()

        dispatch_committed_job_best_effort(
            self._db,
            organization_id=organization.id,
            job_id=job.id,
            settings=self._settings,
            celery_client=self._celery,
        )
        self._db.refresh(inv)
        self._db.refresh(job)
        return inv, job

    def get_summary_counts(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, tuple[int, int, int, str | None]]:
        """Batch-fetch investigation evidence/finding counts and latest active stage."""
        return self._investigations.get_summary_counts(
            organization_id,
            project_id,
            investigation_ids,
        )

    def get_events_batch(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        *,
        after_sequence: int = 0,
        limit: int = 100,
    ) -> tuple[list[InvestigationEvent], str]:
        """Fetch replayable investigation progress events strictly after after_sequence."""
        inv, _ = self.get_investigation(organization, project_id, investigation_id)
        events = self._investigations.list_events_after(
            organization.id,
            project_id,
            investigation_id,
            after_sequence=after_sequence,
            limit=limit,
        )
        return events, inv.status


class InvestigationExecutor:
    """Durable PostgreSQL-backed worker executor for LangGraph investigations."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
        llm_provider: StructuredLLMProvider | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._llm_provider = llm_provider
        self._embedding_provider = embedding_provider

    def execute_investigation_job(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        celery_task_id: str | None = None,
        queued_via_celery: bool = True,
    ) -> InvestigationExecutionResult:
        """Claim a queued investigation job, run the LangGraph workflow, and persist results."""
        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            invs = InvestigationRepository(db)
            orgs = OrganizationRepository(db)

            claim_state, job = jobs.claim_for_running(
                organization_id,
                job_id,
                celery_task_id=celery_task_id,
                stale_timeout_seconds=self._settings.ingestion_stale_job_timeout_seconds,
            )
            if claim_state == "missing" or job is None:
                db.commit()
                return InvestigationExecutionResult(outcome="missing", job_id=job_id)
            if claim_state in {"already_terminal", "already_running", "retry_exhausted"}:
                if claim_state == "retry_exhausted" and job.investigation_id is not None:
                    invs.mark_failed(
                        organization_id,
                        job.project_id,
                        job.investigation_id,
                        error_code=job.error_code or "retry_exhausted",
                        error_message=job.error_message
                        or "Investigation exceeded maximum retry attempts.",
                    )
                db.commit()
                return InvestigationExecutionResult(
                    outcome=claim_state,
                    job_id=job_id,
                    investigation_id=job.investigation_id,
                )

            if job.investigation_id is None:
                jobs.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code="missing_target",
                    error_message="Investigation job omitted investigation_id.",
                )
                db.commit()
                return InvestigationExecutionResult(
                    outcome="failed",
                    job_id=job_id,
                    error_code="missing_target",
                )

            inv = invs.get_by_id(organization_id, job.project_id, job.investigation_id)
            org = orgs.get_by_id(organization_id)
            if inv is None or org is None:
                jobs.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code="target_not_found",
                    error_message="Target investigation or organization no longer exists.",
                )
                db.commit()
                return InvestigationExecutionResult(
                    outcome="failed",
                    job_id=job_id,
                    investigation_id=job.investigation_id,
                    error_code="target_not_found",
                )

            invs.mark_running(organization_id, job.project_id, inv.id)
            invs.append_event(
                organization_id,
                job.project_id,
                inv.id,
                event_type=InvestigationEventType.INVESTIGATION_STARTED,
                status=InvestigationStatus.RUNNING.value,
                message=f"Starting multi-agent investigation run (attempt {job.attempt_count}).",
                metadata_json={"attempt_count": job.attempt_count},
            )
            db.commit()

            scope = InvestigationScope(
                organization_id=org.id,
                project_id=inv.project_id,
                repository_id=inv.repository_id,
                snapshot_id=inv.snapshot_id,
                source_scope=inv.source_scope,  # type: ignore[arg-type]
            )
            bounds = InvestigationBounds(
                max_duration_seconds=self._settings.investigation_max_duration_seconds,
                max_research_iterations=self._settings.investigation_max_research_iterations,
                max_retrieval_calls=self._settings.investigation_max_retrieval_calls,
                max_planner_queries=self._settings.investigation_max_planner_queries,
                max_evidence_items=self._settings.investigation_max_evidence_items,
                max_context_chars=self._settings.investigation_max_context_chars,
                max_agent_retries=self._settings.investigation_max_agent_retries,
            )

            attempt_count = job.attempt_count
            max_attempts = job.max_attempts
            inv_id = inv.id
            proj_id = inv.project_id
            question = inv.question

        # Execute read-only graph outside the claim lock
        local_llm: StructuredLLMProvider | None = None
        try:
            llm_to_use = self._llm_provider
            if llm_to_use is None:
                local_llm = build_llm_provider(self._settings)
                llm_to_use = local_llm

            def _emit_live_event(
                ev_type: str,
                agent_name: str | None,
                iteration_num: int,
                ev_status: str,
                ev_message: str,
                ev_meta: dict[str, object],
            ) -> None:
                with self._session_factory() as ev_db:
                    InvestigationRepository(ev_db).append_event(
                        organization_id,
                        proj_id,
                        inv_id,
                        event_type=ev_type,
                        agent_name=agent_name,
                        iteration_number=iteration_num,
                        status=ev_status,
                        message=ev_message,
                        metadata_json=ev_meta,
                    )
                    ev_db.commit()

            with self._session_factory() as graph_db:
                retrieval_service = RetrievalService(
                    graph_db,
                    settings=self._settings,
                    embedding_provider=self._embedding_provider,
                )
                outcome = run_investigation_graph(
                    question=question,
                    organization=org,
                    retrieval_service=retrieval_service,
                    llm_provider=llm_to_use,
                    scope=scope,
                    bounds=bounds,
                    progress_callback=_emit_live_event,
                )
        except LLMProviderUnavailableError as exc:
            return self._handle_failure(
                organization_id=organization_id,
                project_id=proj_id,
                investigation_id=inv_id,
                job_id=job_id,
                attempt_count=attempt_count,
                max_attempts=max_attempts,
                error_code="llm_provider_unavailable",
                error_message=str(exc),
                retryable=True,
                queued_via_celery=queued_via_celery,
            )
        except InvestigationExecutionError as exc:
            return self._handle_failure(
                organization_id=organization_id,
                project_id=proj_id,
                investigation_id=inv_id,
                job_id=job_id,
                attempt_count=attempt_count,
                max_attempts=max_attempts,
                error_code=exc.error_code,
                error_message=str(exc),
                retryable=exc.retryable,
                queued_via_celery=queued_via_celery,
            )
        except Exception as exc:
            logger.exception("Unhandled error inside investigation job_id=%s", job_id)
            return self._handle_failure(
                organization_id=organization_id,
                project_id=proj_id,
                investigation_id=inv_id,
                job_id=job_id,
                attempt_count=attempt_count,
                max_attempts=max_attempts,
                error_code="unexpected_investigation_error",
                error_message=f"Unexpected investigation execution error ({type(exc).__name__}).",
                retryable=True,
                queued_via_celery=queued_via_celery,
            )
        finally:
            if local_llm is not None:
                local_llm.close()

        # Persist complete results atomically
        with self._session_factory() as save_db:
            invs = InvestigationRepository(save_db)
            jobs = IngestionJobRepository(save_db)
            saved = invs.replace_execution_results(
                organization_id,
                proj_id,
                inv_id,
                outcome,
            )
            term_status = (
                IngestionJobStatus.PARTIAL
                if outcome.status == "partial"
                else IngestionJobStatus.COMPLETED
            )
            term_job = jobs.mark_terminal(
                organization_id,
                job_id,
                status=term_status,
                total_items=len(outcome.evidence_catalog),
                processed_items=len(outcome.findings),
                skipped_items=0,
                failed_items=0,
            )
            if term_job is not None and outcome.resolved_commit_sha is not None:
                term_job.target_commit_sha = outcome.resolved_commit_sha
            term_ev_type = (
                InvestigationEventType.INVESTIGATION_PARTIAL
                if outcome.status == "partial"
                else InvestigationEventType.INVESTIGATION_COMPLETED
            )
            supported_cnt = sum(
                1 for f in outcome.findings if f.support_status.value == "supported"
            )
            invs.append_event(
                organization_id,
                proj_id,
                inv_id,
                event_type=term_ev_type,
                status=outcome.status,
                message=(
                    f"Investigation {outcome.status} with {len(outcome.findings)} finding(s) "
                    f"and {len(outcome.evidence_catalog)} evidence item(s)."
                ),
                metadata_json={
                    "evidence_count": len(outcome.evidence_catalog),
                    "finding_count": len(outcome.findings),
                    "supported_finding_count": supported_cnt,
                    "duration_ms": int(outcome.execution_metadata.get("total_duration_ms") or 0),
                    "resolved_commit_sha": outcome.resolved_commit_sha or "",
                },
            )
            save_db.commit()
            return InvestigationExecutionResult(
                outcome=term_status.value,
                job_id=job_id,
                investigation_id=inv_id,
                status=saved.status if saved is not None else outcome.status,
            )

    def _handle_failure(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        job_id: uuid.UUID,
        attempt_count: int,
        max_attempts: int,
        error_code: str,
        error_message: str,
        retryable: bool,
        queued_via_celery: bool,
    ) -> InvestigationExecutionResult:
        sanitized = _sanitize_error(error_message)
        if retryable and attempt_count < max_attempts:
            delay = _retry_delay_seconds(attempt_count)
            with self._session_factory() as db:
                jobs = IngestionJobRepository(db)
                invs = InvestigationRepository(db)
                jobs.schedule_retry(
                    organization_id,
                    job_id,
                    delay_seconds=delay,
                    error_code=error_code,
                    error_message=sanitized,
                    queued_via_celery=queued_via_celery,
                )
                invs.mark_queued_for_retry(
                    organization_id,
                    project_id,
                    investigation_id,
                    error_code=error_code,
                    error_message=sanitized,
                    clear_previous_output=False,
                )
                invs.append_event(
                    organization_id,
                    project_id,
                    investigation_id,
                    event_type=InvestigationEventType.INVESTIGATION_QUEUED,
                    status=InvestigationStatus.QUEUED.value,
                    message=(
                        f"Attempt {attempt_count} paused ({error_code}); automatic retry queued."
                    ),
                    metadata_json={"error_code": error_code, "attempt_count": attempt_count},
                )
                db.commit()
            raise RetryableInvestigationTaskError(sanitized, delay_seconds=delay)

        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            invs = InvestigationRepository(db)
            invs.mark_failed(
                organization_id,
                project_id,
                investigation_id,
                error_code=error_code,
                error_message=sanitized,
            )
            invs.append_event(
                organization_id,
                project_id,
                investigation_id,
                event_type=InvestigationEventType.INVESTIGATION_FAILED,
                status=InvestigationStatus.FAILED.value,
                message=sanitized,
                metadata_json={"error_code": error_code, "attempt_count": attempt_count},
            )
            jobs.mark_terminal(
                organization_id,
                job_id,
                status=IngestionJobStatus.FAILED,
                error_code=error_code,
                error_message=sanitized,
            )
            db.commit()
        return InvestigationExecutionResult(
            outcome="failed",
            job_id=job_id,
            investigation_id=investigation_id,
            status=InvestigationStatus.FAILED.value,
            error_code=error_code,
        )
