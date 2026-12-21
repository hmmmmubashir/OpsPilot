"""OSKE orchestration service, repository analysis worker, and auto-analysis trigger."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from celery import Celery
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai.oske.parsing import (
    ParseDiagnostic,
    ParseFileResult,
    ParsingLimits,
    TreeSitterParserRegistry,
    build_default_parser_registry,
)
from app.ai.oske.resolution import SnapshotFileParseInput, build_oske_graph
from app.core.config import Settings
from app.models.ingestion_job import IngestionJob, IngestionJobStatus, IngestionJobType
from app.models.organization import Organization
from app.models.oske import (
    CodeAnalysisRun,
    CodeAnalysisStatus,
    CodeEntity,
    CodeRelationship,
    RepositorySnapshot,
    RepositorySnapshotStatus,
)
from app.models.repository import Repository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.oske_repository import OSKERepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.repository_repository import RepositoryRepository
from app.workers.dispatcher import dispatch_committed_job_best_effort

logger = logging.getLogger(__name__)


class OSKEError(Exception):
    """Base error for OSKE code analysis and query workflows."""


class OSKEProjectNotFoundError(OSKEError):
    """Raised when project does not exist in authorized organization."""


class OSKERepositoryNotFoundError(OSKEError):
    """Raised when repository does not exist in authorized project."""


class OSKESnapshotNotFoundError(OSKEError):
    """Raised when snapshot does not exist in authorized repository."""


class OSKERunNotFoundError(OSKEError):
    """Raised when analysis run does not exist in authorized repository."""


class OSKEEntityNotFoundError(OSKEError):
    """Raised when code entity does not exist in authorized repository."""


class OSKEJobNotFoundError(OSKEError):
    """Raised when code_analysis ingestion job does not exist in authorized repository."""


class OSKEConflictError(OSKEError):
    """Raised on incomplete snapshots or duplicate active analysis jobs."""


class RetryableAnalysisTaskError(RuntimeError):
    """Signals Celery retry after transient failure state was persisted in PostgreSQL."""

    def __init__(self, message: str, *, delay_seconds: int) -> None:
        super().__init__(message)
        self.delay_seconds = delay_seconds


@dataclass(frozen=True, slots=True)
class CodeAnalysisExecutionResult:
    """Structured execution outcome returned by CodeAnalysisExecutor."""

    outcome: str
    job_id: uuid.UUID
    analysis_run_id: uuid.UUID | None = None
    snapshot_id: uuid.UUID | None = None
    status: str | None = None
    files_total: int = 0
    files_parsed: int = 0
    files_failed: int = 0
    entities_count: int = 0
    relationships_count: int = 0
    error_code: str | None = None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _retry_delay_seconds(attempt_count: int) -> int:
    return min(300, max(5, 15 * (2 ** max(0, attempt_count - 1))))


def _sanitize_error(msg: str, *, limit: int = 400) -> str:
    cleaned = " ".join(msg.split())
    return cleaned if len(cleaned) <= limit else f"{cleaned[: limit - 3].rstrip()}..."


class CodeAnalysisService:
    """API-layer service for triggering and querying tenant-scoped OSKE structure."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings,
        celery_client: Celery | None = None,
        parser_registry: TreeSitterParserRegistry | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._celery = celery_client
        self._registry = parser_registry or build_default_parser_registry()
        self._projects = ProjectRepository(db)
        self._repositories = RepositoryRepository(db)
        self._jobs = IngestionJobRepository(db)
        self._oske = OSKERepository(db)

    def _require_repo(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
    ) -> Repository:
        project = self._projects.get_by_id(
            organization_id=organization_id,
            project_id=project_id,
        )
        if project is None:
            raise OSKEProjectNotFoundError("Project not found.")
        repo = self._repositories.get_by_project_and_id(
            organization_id,
            project_id,
            repository_id,
        )
        if repo is None:
            raise OSKERepositoryNotFoundError("Repository not found.")
        return repo

    def trigger_repository_analysis(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
        snapshot_id: uuid.UUID | None = None,
        force: bool = False,
    ) -> IngestionJob:
        """Queue asynchronous Tree-sitter structural analysis for a verified snapshot."""
        self._require_repo(organization.id, project_id, repository_id)

        locked_repo = self._db.scalar(
            select(Repository)
            .where(
                Repository.organization_id == organization.id,
                Repository.project_id == project_id,
                Repository.id == repository_id,
            )
            .with_for_update()
        )
        if locked_repo is None:
            self._db.rollback()
            raise OSKERepositoryNotFoundError("Repository not found.")

        if snapshot_id is not None:
            snapshot = self._oske.get_snapshot_by_id(
                organization.id,
                project_id,
                repository_id,
                snapshot_id,
            )
            if snapshot is None:
                self._db.rollback()
                raise OSKESnapshotNotFoundError("Repository snapshot not found.")
        else:
            snapshot = self._oske.get_latest_snapshot(
                organization.id,
                project_id,
                repository_id,
            )
            if snapshot is None:
                self._db.rollback()
                raise OSKEConflictError(
                    "Repository has no synchronized snapshot available for code analysis yet."
                )

        if snapshot.status != RepositorySnapshotStatus.COMPLETE.value:
            self._db.rollback()
            raise OSKEConflictError(
                "Target repository snapshot is incomplete; re-synchronize repository before "
                "running structural analysis."
            )

        existing = self._jobs.get_active_code_analysis_job(
            organization.id,
            repository_id,
            snapshot.id,
        )
        if existing is not None:
            self._db.rollback()
            raise OSKEConflictError(
                "A code analysis job is already queued or running for this repository snapshot."
            )

        job = self._jobs.create_code_analysis_job(
            organization_id=organization.id,
            project_id=project_id,
            repository_id=repository_id,
            snapshot_id=snapshot.id,
            target_commit_sha=snapshot.commit_sha,
            triggered_by_user_id=actor_user_id,
            force_rebuild=force,
            idempotency_key=f"oske:{snapshot.id}:{uuid.uuid4().hex[:12]}",
            max_attempts=3,
        )
        try:
            self._db.commit()
            self._db.refresh(job)
        except IntegrityError as exc:
            self._db.rollback()
            raise OSKEConflictError(
                "A code analysis job is already queued or running for this repository snapshot."
            ) from exc

        dispatch_committed_job_best_effort(
            self._db,
            organization_id=organization.id,
            job_id=job.id,
            settings=self._settings,
            celery_client=self._celery,
        )
        return self._jobs.get_by_id(organization.id, job.id) or job

    def retry_analysis_job(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None,
    ) -> IngestionJob:
        """Reset an eligible failed/partial code_analysis job to queued."""
        self._require_repo(organization.id, project_id, repository_id)
        locked_repo = self._db.scalar(
            select(Repository)
            .where(
                Repository.organization_id == organization.id,
                Repository.project_id == project_id,
                Repository.id == repository_id,
            )
            .with_for_update()
        )
        if locked_repo is None:
            self._db.rollback()
            raise OSKERepositoryNotFoundError("Repository not found.")

        existing = self._jobs.get_repo_job_by_id(
            organization.id,
            project_id,
            repository_id,
            job_id,
        )
        if existing is None or existing.job_type != IngestionJobType.CODE_ANALYSIS.value:
            self._db.rollback()
            raise OSKEJobNotFoundError("Code analysis job not found.")

        outcome, job = self._jobs.reset_job_for_manual_retry(
            organization.id,
            project_id,
            job_id,
        )
        if outcome == "not_found" or job is None:
            self._db.rollback()
            raise OSKEJobNotFoundError("Code analysis job not found.")
        if outcome == "invalid_state":
            self._db.rollback()
            raise OSKEConflictError(
                f"Code analysis job in status '{job.status}' cannot be retried."
            )
        if job.snapshot_id is None:
            self._db.rollback()
            raise OSKEConflictError("Code analysis job snapshot reference is missing.")

        snapshot = self._oske.get_snapshot_by_id(
            organization.id,
            project_id,
            repository_id,
            job.snapshot_id,
        )
        if snapshot is None:
            self._db.rollback()
            raise OSKESnapshotNotFoundError("Target repository snapshot no longer exists.")
        if snapshot.status != RepositorySnapshotStatus.COMPLETE.value:
            self._db.rollback()
            raise OSKEConflictError("Target repository snapshot is incomplete.")

        job.analysis_run_id = None
        try:
            self._db.commit()
            self._db.refresh(job)
        except IntegrityError as exc:
            self._db.rollback()
            raise OSKEConflictError(
                "Another active code analysis job already exists for this snapshot."
            ) from exc

        dispatch_committed_job_best_effort(
            self._db,
            organization_id=organization.id,
            job_id=job.id,
            settings=self._settings,
            celery_client=self._celery,
        )
        logger.info(
            "Requeued code_analysis job_id=%s repo_id=%s by user_id=%s",
            job.id,
            repository_id,
            actor_user_id,
        )
        return self._jobs.get_by_id(organization.id, job.id) or job

    def get_status(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
    ) -> dict[str, Any]:
        """Return latest snapshot, latest analysis run, active job, and parser metadata."""
        self._require_repo(organization.id, project_id, repository_id)
        latest_snapshot = self._oske.get_latest_snapshot(
            organization.id,
            project_id,
            repository_id,
        )
        latest_complete_snapshot = self._oske.get_latest_snapshot(
            organization.id,
            project_id,
            repository_id,
            status=RepositorySnapshotStatus.COMPLETE,
        )
        latest_run = self._oske.get_latest_completed_run(
            organization.id,
            project_id,
            repository_id,
        )
        jobs, _ = self._jobs.list_repo_jobs(
            organization.id,
            project_id,
            repository_id,
            job_type=IngestionJobType.CODE_ANALYSIS,
            limit=5,
            offset=0,
        )
        active_job = next(
            (
                j
                for j in jobs
                if j.status in {IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value}
            ),
            None,
        )
        return {
            "organization_id": organization.id,
            "project_id": project_id,
            "repository_id": repository_id,
            "parser_version": self._settings.oske_parser_version,
            "grammar_fingerprint": self._registry.grammar_fingerprint,
            "supported_languages": list(self._registry.supported_languages),
            "latest_snapshot": latest_snapshot,
            "latest_complete_snapshot": latest_complete_snapshot,
            "latest_completed_run": latest_run,
            "active_job": active_job,
            "recent_jobs": jobs,
        }

    def list_snapshots(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[RepositorySnapshot], int]:
        self._require_repo(organization.id, project_id, repository_id)
        return self._oske.list_snapshots(
            organization.id,
            project_id,
            repository_id,
            limit=limit,
            offset=offset,
        )

    def list_runs(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        snapshot_id: uuid.UUID | None = None,
        status: CodeAnalysisStatus | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[CodeAnalysisRun], int]:
        self._require_repo(organization.id, project_id, repository_id)
        if snapshot_id is not None:
            snap = self._oske.get_snapshot_by_id(
                organization.id,
                project_id,
                repository_id,
                snapshot_id,
            )
            if snap is None:
                raise OSKESnapshotNotFoundError("Repository snapshot not found.")
        return self._oske.list_runs(
            organization.id,
            project_id,
            repository_id,
            snapshot_id=snapshot_id,
            status=status,
            limit=limit,
            offset=offset,
        )

    def resolve_target_run(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        analysis_run_id: uuid.UUID | None = None,
        snapshot_id: uuid.UUID | None = None,
    ) -> CodeAnalysisRun:
        """Resolve an explicit or latest completed analysis run strictly inside repo scope."""
        self._require_repo(organization.id, project_id, repository_id)
        if analysis_run_id is not None:
            run = self._oske.get_run_by_id(
                organization.id,
                project_id,
                repository_id,
                analysis_run_id,
            )
            if run is None:
                raise OSKERunNotFoundError("Code analysis run not found.")
            return run
        if snapshot_id is not None:
            snap = self._oske.get_snapshot_by_id(
                organization.id,
                project_id,
                repository_id,
                snapshot_id,
            )
            if snap is None:
                raise OSKESnapshotNotFoundError("Repository snapshot not found.")
        run = self._oske.get_latest_completed_run(
            organization.id,
            project_id,
            repository_id,
            snapshot_id=snapshot_id,
        )
        if run is None:
            raise OSKERunNotFoundError("No completed code analysis run found for this scope.")
        return run

    def get_structure_summary(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        analysis_run_id: uuid.UUID | None = None,
        snapshot_id: uuid.UUID | None = None,
    ) -> tuple[CodeAnalysisRun, dict[str, Any]]:
        run = self.resolve_target_run(
            organization,
            project_id,
            repository_id,
            analysis_run_id=analysis_run_id,
            snapshot_id=snapshot_id,
        )
        counts = self._oske.get_run_summary_counts(organization.id, run.id)
        return run, counts

    def list_entities(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        analysis_run_id: uuid.UUID | None = None,
        snapshot_id: uuid.UUID | None = None,
        entity_type: str | None = None,
        language: str | None = None,
        path_prefix: str | None = None,
        parent_entity_id: uuid.UUID | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[CodeAnalysisRun, list[CodeEntity], int]:
        run = self.resolve_target_run(
            organization,
            project_id,
            repository_id,
            analysis_run_id=analysis_run_id,
            snapshot_id=snapshot_id,
        )
        items, total = self._oske.list_entities(
            organization.id,
            project_id,
            repository_id,
            run.id,
            entity_type=entity_type,
            language=language,
            path_prefix=path_prefix,
            parent_entity_id=parent_entity_id,
            search=search,
            limit=limit,
            offset=offset,
        )
        return run, items, total

    def get_entity_detail(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        entity_id: uuid.UUID,
    ) -> tuple[CodeEntity, list[CodeEntity], list[CodeEntity]]:
        self._require_repo(organization.id, project_id, repository_id)
        entity = self._oske.get_entity(organization.id, project_id, repository_id, entity_id)
        if entity is None:
            raise OSKEEntityNotFoundError("Code entity not found.")
        ancestors = self._oske.get_entity_ancestors(
            organization.id,
            entity.analysis_run_id,
            entity.id,
        )
        children = self._oske.list_entity_children(
            organization.id,
            entity.analysis_run_id,
            entity.id,
        )
        return entity, ancestors, children

    def list_entity_relationships(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        entity_id: uuid.UUID,
        *,
        direction: str = "both",
        relationship_type: str | None = None,
        resolution_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[CodeEntity, list[tuple[CodeRelationship, CodeEntity, CodeEntity | None]], int]:
        self._require_repo(organization.id, project_id, repository_id)
        entity = self._oske.get_entity(organization.id, project_id, repository_id, entity_id)
        if entity is None:
            raise OSKEEntityNotFoundError("Code entity not found.")
        rows, total = self._oske.list_entity_relationships(
            organization.id,
            project_id,
            repository_id,
            entity.analysis_run_id,
            entity.id,
            direction=direction,
            relationship_type=relationship_type,
            resolution_status=resolution_status,
            limit=limit,
            offset=offset,
        )
        return entity, rows, total


def enqueue_auto_code_analysis_best_effort(
    session_factory: sessionmaker[Session],
    *,
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    settings: Settings,
    celery_client: Celery | None = None,
) -> uuid.UUID | None:
    """Safely queue a code_analysis job after a complete repo sync without blocking sync."""
    if not settings.oske_auto_analyze_on_sync:
        return None
    try:
        with session_factory() as db:
            repo = db.scalar(
                select(Repository)
                .where(
                    Repository.organization_id == organization_id,
                    Repository.project_id == project_id,
                    Repository.id == repository_id,
                )
                .with_for_update()
            )
            if repo is None:
                db.rollback()
                return None

            snapshot = OSKERepository(db).get_snapshot_by_id(
                organization_id,
                project_id,
                repository_id,
                snapshot_id,
            )
            if snapshot is None or snapshot.status != RepositorySnapshotStatus.COMPLETE.value:
                db.rollback()
                return None

            jobs = IngestionJobRepository(db)
            active = jobs.get_active_code_analysis_job(
                organization_id,
                repository_id,
                snapshot_id,
            )
            if active is not None:
                db.rollback()
                return active.id

            job = jobs.create_code_analysis_job(
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repository_id,
                snapshot_id=snapshot_id,
                target_commit_sha=snapshot.commit_sha,
                triggered_by_user_id=None,
                force_rebuild=False,
                idempotency_key=f"auto-oske:{snapshot_id}:{uuid.uuid4().hex[:10]}",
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
    except Exception as exc:  # pragma: no cover - non-blocking post-sync hook
        logger.warning(
            "Non-blocking auto code analysis enqueue skipped repo_id=%s snapshot_id=%s reason=%s",
            repository_id,
            snapshot_id,
            exc,
        )
        return None


class CodeAnalysisExecutor:
    """Idempotent Celery worker pipeline executing Tree-sitter AST parsing & OSKE storage."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
        parser_registry: TreeSitterParserRegistry | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._registry = parser_registry or build_default_parser_registry()
        self._limits = ParsingLimits.from_settings(settings)

    def execute_analysis_job(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        celery_task_id: str | None = None,
        queued_via_celery: bool = True,
    ) -> CodeAnalysisExecutionResult:
        """Execute one durable PostgreSQL `code_analysis` job against its pinned snapshot."""
        started_monotonic = time.monotonic()
        with self._session_factory() as db:
            job_repo = IngestionJobRepository(db)
            pre = job_repo.get_by_id(organization_id, job_id)
            if pre is None:
                return CodeAnalysisExecutionResult(outcome="missing", job_id=job_id)
            if pre.job_type != IngestionJobType.CODE_ANALYSIS.value:
                raise ValueError(
                    f"CodeAnalysisExecutor received unexpected job_type={pre.job_type}"
                )

            claim, job = job_repo.claim_for_running(
                organization_id,
                job_id,
                celery_task_id=celery_task_id,
            )
            if claim != "claimed" or job is None:
                db.rollback()
                return CodeAnalysisExecutionResult(outcome=claim, job_id=job_id)

            project_id = job.project_id
            repository_id = job.repository_id
            snapshot_id = job.snapshot_id
            force_rebuild = job.force_sync

            if repository_id is None or snapshot_id is None:
                job_repo.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code="invalid_analysis_target",
                    error_message="Analysis job is missing repository or snapshot identity.",
                    completed_at=_utcnow(),
                )
                db.commit()
                return CodeAnalysisExecutionResult(
                    outcome="failed",
                    job_id=job_id,
                    status=IngestionJobStatus.FAILED.value,
                    error_code="invalid_analysis_target",
                )

            repo = RepositoryRepository(db).get_by_project_and_id(
                organization_id,
                project_id,
                repository_id,
            )
            oske_repo = OSKERepository(db)
            snapshot = oske_repo.get_snapshot_by_id(
                organization_id,
                project_id,
                repository_id,
                snapshot_id,
            )
            if repo is None or snapshot is None:
                job_repo.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.CANCELLED,
                    error_code="snapshot_or_repo_deleted",
                    error_message="Target repository or snapshot was deleted.",
                    completed_at=_utcnow(),
                )
                db.commit()
                return CodeAnalysisExecutionResult(
                    outcome="cancelled",
                    job_id=job_id,
                    snapshot_id=snapshot_id,
                    status=IngestionJobStatus.CANCELLED.value,
                )

            if snapshot.status != RepositorySnapshotStatus.COMPLETE.value:
                job_repo.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code="incomplete_snapshot",
                    error_message="Cannot complete OSKE analysis on an incomplete snapshot.",
                    completed_at=_utcnow(),
                )
                db.commit()
                return CodeAnalysisExecutionResult(
                    outcome="failed",
                    job_id=job_id,
                    snapshot_id=snapshot_id,
                    status=IngestionJobStatus.FAILED.value,
                    error_code="incomplete_snapshot",
                )

            parser_version = self._settings.oske_parser_version
            grammar_fingerprint = self._registry.grammar_fingerprint
            if not force_rebuild:
                existing_run = oske_repo.get_matching_completed_run(
                    organization_id,
                    snapshot.id,
                    parser_version=parser_version,
                    grammar_fingerprint=grammar_fingerprint,
                )
                if existing_run is not None:
                    job.analysis_run_id = existing_run.id
                    job_repo.mark_terminal(
                        organization_id,
                        job_id,
                        status=IngestionJobStatus.COMPLETED,
                        total_items=existing_run.files_total,
                        processed_items=0,
                        skipped_items=existing_run.files_total,
                        failed_items=0,
                        completed_at=_utcnow(),
                    )
                    db.commit()
                    return CodeAnalysisExecutionResult(
                        outcome="completed",
                        job_id=job_id,
                        analysis_run_id=existing_run.id,
                        snapshot_id=snapshot.id,
                        status=IngestionJobStatus.COMPLETED.value,
                        files_total=existing_run.files_total,
                        files_parsed=existing_run.files_parsed,
                        files_failed=existing_run.files_failed,
                        entities_count=existing_run.entities_count,
                        relationships_count=existing_run.relationships_count,
                    )

            try:
                run = oske_repo.create_analysis_run(
                    organization_id=organization_id,
                    project_id=project_id,
                    repository_id=repository_id,
                    snapshot_id=snapshot.id,
                    parser_version=parser_version,
                    grammar_fingerprint=grammar_fingerprint,
                    started_at=_utcnow(),
                )
            except IntegrityError:
                db.rollback()
                return CodeAnalysisExecutionResult(
                    outcome="already_running",
                    job_id=job_id,
                    snapshot_id=snapshot.id,
                )

            job.analysis_run_id = run.id
            repo_full_name = repo.full_name
            run_id = run.id
            manifest_pairs = oske_repo.list_snapshot_manifest_with_versions(
                organization_id,
                snapshot.id,
            )
            job_repo.update_progress_heartbeat(
                organization_id,
                job_id,
                total_items=len(manifest_pairs),
                processed_items=0,
                skipped_items=0,
                failed_items=0,
                target_commit_sha=snapshot.commit_sha,
            )
            db.commit()

        # Step 2: CPU-bounded Tree-sitter parsing & OSKE relationship resolution outside DB locks
        file_inputs: list[SnapshotFileParseInput] = []
        all_diagnostics: list[dict[str, Any]] = []
        files_parsed = 0
        files_skipped = 0
        files_failed = 0

        for manifest_file, ver in manifest_pairs:
            parse_result: ParseFileResult | None = None
            if self._registry.supports(manifest_file.file_path, manifest_file.language):
                parse_result = self._registry.parse_source(
                    path=manifest_file.file_path,
                    content_text=ver.content_text,
                    declared_language=manifest_file.language,
                    limits=self._limits,
                )
                if parse_result.skipped_reason in {"file_too_large", "binary_nul_detected"}:
                    files_failed += 1
                elif parse_result.parsed_ok:
                    files_parsed += 1
                else:
                    files_failed += 1
                for diag in parse_result.diagnostics:
                    assert isinstance(diag, ParseDiagnostic)
                    if len(all_diagnostics) < 200:
                        all_diagnostics.append(
                            {
                                "severity": diag.severity,
                                "code": diag.code,
                                "message": diag.message,
                                "path": diag.path,
                                "start_line": diag.start_line,
                                "end_line": diag.end_line,
                            }
                        )
            else:
                files_skipped += 1
            file_inputs.append(
                SnapshotFileParseInput(
                    manifest_file=manifest_file,
                    version=ver,
                    parse_result=parse_result,
                )
            )

        graph = build_oske_graph(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            repository_full_name=repo_full_name,
            snapshot_id=snapshot_id,
            analysis_run_id=run_id,
            file_inputs=file_inputs,
        )

        # Step 3: Persist graph atomically in PostgreSQL and finalize run & job
        run_status = (
            CodeAnalysisStatus.PARTIAL if files_failed > 0 else CodeAnalysisStatus.COMPLETED
        )
        job_status = (
            IngestionJobStatus.PARTIAL if files_failed > 0 else IngestionJobStatus.COMPLETED
        )
        completed_at = _utcnow()

        try:
            with self._session_factory() as db:
                locked_job = db.scalar(
                    select(IngestionJob)
                    .where(
                        IngestionJob.organization_id == organization_id,
                        IngestionJob.id == job_id,
                    )
                    .with_for_update()
                )
                locked_run = db.scalar(
                    select(CodeAnalysisRun)
                    .where(
                        CodeAnalysisRun.organization_id == organization_id,
                        CodeAnalysisRun.id == run_id,
                    )
                    .with_for_update()
                )
                if (
                    locked_job is None
                    or locked_run is None
                    or locked_job.status != IngestionJobStatus.RUNNING.value
                ):
                    db.rollback()
                    return CodeAnalysisExecutionResult(
                        outcome="cancelled",
                        job_id=job_id,
                        analysis_run_id=run_id,
                        snapshot_id=snapshot_id,
                    )

                OSKERepository(db).persist_entities_and_relationships(
                    entities=graph.entities,
                    relationships=graph.relationships,
                )
                locked_run.status = run_status.value
                locked_run.files_total = len(manifest_pairs)
                locked_run.files_parsed = files_parsed
                locked_run.files_failed = files_failed
                locked_run.entities_count = len(graph.entities)
                locked_run.relationships_count = len(graph.relationships)
                locked_run.diagnostics_json = all_diagnostics
                locked_run.completed_at = completed_at

                IngestionJobRepository(db).mark_terminal(
                    organization_id,
                    job_id,
                    status=job_status,
                    total_items=len(manifest_pairs),
                    processed_items=files_parsed,
                    skipped_items=files_skipped,
                    failed_items=files_failed,
                    completed_at=completed_at,
                )
                db.commit()
        except IntegrityError as exc:
            return self._fail_or_retry_db(
                organization_id=organization_id,
                job_id=job_id,
                run_id=run_id,
                snapshot_id=snapshot_id,
                error_code="analysis_persistence_integrity_error",
                error_message=_sanitize_error(f"Analysis integrity conflict: {exc}"),
                retryable=False,
                queued_via_celery=queued_via_celery,
            )
        except SQLAlchemyError:
            return self._fail_or_retry_db(
                organization_id=organization_id,
                job_id=job_id,
                run_id=run_id,
                snapshot_id=snapshot_id,
                error_code="database_temporarily_unavailable",
                error_message="Temporary database error while persisting OSKE graph; retrying.",
                retryable=True,
                queued_via_celery=queued_via_celery,
            )

        elapsed_ms = int((time.monotonic() - started_monotonic) * 1000)
        logger.info(
            "Completed code_analysis job_id=%s run_id=%s status=%s files=%d parsed=%d "
            "entities=%d relationships=%d elapsed_ms=%d",
            job_id,
            run_id,
            run_status.value,
            len(manifest_pairs),
            files_parsed,
            len(graph.entities),
            len(graph.relationships),
            elapsed_ms,
        )
        return CodeAnalysisExecutionResult(
            outcome=job_status.value,
            job_id=job_id,
            analysis_run_id=run_id,
            snapshot_id=snapshot_id,
            status=job_status.value,
            files_total=len(manifest_pairs),
            files_parsed=files_parsed,
            files_failed=files_failed,
            entities_count=len(graph.entities),
            relationships_count=len(graph.relationships),
        )

    def _fail_or_retry_db(
        self,
        *,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        run_id: uuid.UUID,
        snapshot_id: uuid.UUID,
        error_code: str,
        error_message: str,
        retryable: bool,
        queued_via_celery: bool,
    ) -> CodeAnalysisExecutionResult:
        with self._session_factory() as db:
            job_repo = IngestionJobRepository(db)
            job = job_repo.get_by_id(organization_id, job_id)
            run = db.scalar(
                select(CodeAnalysisRun).where(
                    CodeAnalysisRun.organization_id == organization_id,
                    CodeAnalysisRun.id == run_id,
                )
            )
            if run is not None and run.status == CodeAnalysisStatus.RUNNING.value:
                run.status = CodeAnalysisStatus.FAILED.value
                run.error_code = error_code
                run.error_message = error_message
                run.completed_at = _utcnow()

            if job is None:
                db.commit()
                return CodeAnalysisExecutionResult(outcome="not_found", job_id=job_id)

            if retryable and job.attempt_count < job.max_attempts:
                delay = _retry_delay_seconds(job.attempt_count)
                job.analysis_run_id = None
                job_repo.schedule_retry(
                    organization_id,
                    job_id,
                    delay_seconds=delay,
                    error_code=error_code,
                    error_message=error_message,
                    queued_via_celery=queued_via_celery,
                )
                db.commit()
                if queued_via_celery:
                    raise RetryableAnalysisTaskError(error_message, delay_seconds=delay)
                return CodeAnalysisExecutionResult(
                    outcome="retry_scheduled",
                    job_id=job_id,
                    snapshot_id=snapshot_id,
                    status=IngestionJobStatus.QUEUED.value,
                    error_code=error_code,
                )

            job_repo.mark_terminal(
                organization_id,
                job_id,
                status=IngestionJobStatus.FAILED,
                error_code=error_code,
                error_message=error_message,
                completed_at=_utcnow(),
            )
            db.commit()
        return CodeAnalysisExecutionResult(
            outcome="failed",
            job_id=job_id,
            analysis_run_id=run_id,
            snapshot_id=snapshot_id,
            status=IngestionJobStatus.FAILED.value,
            error_code=error_code,
        )
