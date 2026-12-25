"""GitHub Trees/Blobs repository synchronization service and Celery execution workflow."""

from __future__ import annotations

import logging
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath

from celery import Celery
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.ingestion.filters import (
    RepositoryFileFilter,
    RepoTreeEntry,
    is_security_excluded_path,
)
from app.ingestion.languages import detect_language
from app.ingestion.parsers import DocumentParseError, parse_repository_text_bytes
from app.ingestion.secrets import scan_content_for_secrets
from app.integrations.github import (
    GitHubAPIError,
    GitHubAppClient,
    GitHubBlobTooLargeError,
    GitHubConfigurationError,
    GitHubInstallationRevokedError,
    GitHubInstallationSuspendedError,
    GitHubInsufficientPermissionsError,
    GitHubInvalidAppJWTError,
    GitHubNetworkError,
    GitHubRateLimitError,
    GitHubRepositoryNotAccessibleError,
    GitHubTokenExpiredError,
    GitHubUpstreamServerError,
)
from app.models.document import DocumentStatus
from app.models.ingestion_job import IngestionJob, IngestionJobStatus
from app.models.integration import IntegrationStatus
from app.models.organization import Organization
from app.models.oske import RepositorySnapshotStatus
from app.models.repository import Repository, RepositoryIndexStatus
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.integration_repository import IntegrationRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.repositories.project_repository import ProjectRepository
from app.repositories.repository_repository import RepositoryRepository
from app.services.approval_service import invalidate_superseded_proposals_best_effort
from app.services.github_token_service import GitHubTokenService
from app.workers.dispatcher import dispatch_committed_job_best_effort

logger = logging.getLogger(__name__)


class RepositorySyncServiceError(Exception):
    """Base domain error for repository synchronization endpoints."""


class SyncProjectNotFoundError(RepositorySyncServiceError):
    """Raised when the target project does not exist in the organization."""


class SyncRepositoryNotFoundError(RepositorySyncServiceError):
    """Raised when the target repository does not exist in the organization project."""


class SyncJobNotFoundError(RepositorySyncServiceError):
    """Raised when the referenced ingestion job does not exist in repository scope."""


class SyncConflictError(RepositorySyncServiceError):
    """Raised when another active synchronization job is already queued or running."""


class SyncIntegrationUnavailableError(RepositorySyncServiceError):
    """Raised when the repository's GitHub App integration is missing, revoked, or suspended."""


class RetryableSyncTaskError(Exception):
    """Internal signal instructing Celery to schedule bounded exponential-backoff retry."""

    def __init__(self, *, code: str, message: str, countdown_seconds: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.countdown_seconds = max(1, countdown_seconds)


@dataclass(frozen=True, slots=True)
class _IntegrationRef:
    """Lightweight detached snapshot of an active GitHub App installation."""

    id: uuid.UUID
    organization_id: uuid.UUID
    installation_id: int


@dataclass(frozen=True, slots=True)
class SyncExecutionResult:
    """Outcome reported by worker execution for tests and task logging."""

    outcome: str
    job_id: uuid.UUID
    status: str | None = None
    processed_items: int = 0
    skipped_items: int = 0
    failed_items: int = 0
    snapshot_id: uuid.UUID | None = None
    snapshot_status: str | None = None


def _guess_source_mime_type(file_path: str) -> str:
    """Return a clean, deterministic text MIME type from a repository file extension."""
    suffix = PurePosixPath(file_path).suffix.lower()
    if suffix in {".md", ".markdown", ".mdx"}:
        return "text/markdown"
    if suffix == ".rst":
        return "text/x-rst"
    if suffix == ".json":
        return "application/json"
    if suffix in {".yaml", ".yml"}:
        return "application/yaml"
    if suffix in {".html", ".htm"}:
        return "text/html"
    if suffix == ".css":
        return "text/css"
    if suffix == ".xml":
        return "application/xml"
    return "text/plain"


def _compute_backoff_seconds(attempt_count: int, exc: Exception) -> int:
    """Compute bounded exponential backoff honoring GitHub Retry-After when present."""
    if isinstance(exc, GitHubRateLimitError):
        return min(max(exc.retry_after_seconds, 5), 300)
    return min(5 * (2 ** max(attempt_count - 1, 0)), 300)


class RepositorySyncService:
    """Handles HTTP sync triggers, status/file queries, and durable background execution."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        github_client: GitHubAppClient,
        token_service: GitHubTokenService,
        celery_client: Celery | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._github = github_client
        self._tokens = token_service
        self._celery = celery_client
        self._projects = ProjectRepository(db)
        self._repositories = RepositoryRepository(db)
        self._integrations = IntegrationRepository(db)
        self._jobs = IngestionJobRepository(db)
        self._documents = DocumentRepository(db)

    def _require_project_and_repository(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repo_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> Repository:
        project = self._projects.get_by_id(
            organization_id=organization.id,
            project_id=project_id,
        )
        if project is None:
            raise SyncProjectNotFoundError("Project not found.")
        repository = self._repositories.get_by_project_and_id(
            organization.id,
            project.id,
            repo_id,
            for_update=for_update,
        )
        if repository is None:
            raise SyncRepositoryNotFoundError("Repository not found.")
        return repository

    def trigger_repository_sync(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repo_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        force: bool = False,
    ) -> IngestionJob:
        """Lock repository, create and commit a durable sync job, then enqueue best-effort."""
        try:
            # Canonical lock order: Repository -> ActionProposal -> IngestionJob -> Snapshot.
            repository = self._require_project_and_repository(
                organization,
                project_id,
                repo_id,
                for_update=True,
            )

            if repository.integration_id is None:
                raise SyncIntegrationUnavailableError(
                    "Repository is not linked to an active GitHub App installation."
                )
            integration = self._integrations.get_by_org_and_id(
                organization.id,
                repository.integration_id,
            )
            if integration is None:
                raise SyncIntegrationUnavailableError(
                    "Repository GitHub integration is no longer connected."
                )
            if integration.status == IntegrationStatus.REVOKED.value:
                raise SyncIntegrationUnavailableError(
                    "GitHub App installation has been revoked; reconnect GitHub before syncing."
                )
            if integration.status == IntegrationStatus.SUSPENDED.value:
                raise SyncIntegrationUnavailableError(
                    "GitHub App installation is suspended; unsuspend it on GitHub before syncing."
                )

            existing_active = self._jobs.get_active_repo_sync_job(
                organization.id,
                repository.id,
                project_id=repository.project_id,
            )
            if existing_active is not None:
                raise SyncConflictError(
                    "A repository synchronization job is already queued or running."
                )

            idempotency_key = f"repo-sync:{repository.id}:{uuid.uuid4().hex}"
            job = self._jobs.create_repo_sync_job(
                organization_id=organization.id,
                project_id=repository.project_id,
                repository_id=repository.id,
                triggered_by_user_id=actor_user_id,
                force_sync=force,
                idempotency_key=idempotency_key,
            )
            self._db.commit()
            self._db.refresh(job)
        except IntegrityError as exc:
            self._db.rollback()
            raise SyncConflictError(
                "A repository synchronization job is already queued or running."
            ) from exc
        except Exception:
            self._db.rollback()
            raise

        dispatch_committed_job_best_effort(
            self._db,
            organization_id=organization.id,
            job_id=job.id,
            settings=self._settings,
            celery_client=self._celery,
        )
        refreshed = self._jobs.get_by_id(organization.id, job.id)
        return refreshed or job

    def list_repository_sync_jobs(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repo_id: uuid.UUID,
        *,
        status: IngestionJobStatus | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[IngestionJob], int]:
        """List synchronization jobs for a tenant-scoped repository."""
        repository = self._require_project_and_repository(organization, project_id, repo_id)
        return self._jobs.list_repo_jobs(
            organization.id,
            repository.project_id,
            repository.id,
            status=status,
            limit=limit,
            offset=offset,
        )

    def get_repository_sync_job(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repo_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> IngestionJob:
        """Retrieve a single ingestion job scoped strictly to org, project, and repository."""
        repository = self._require_project_and_repository(organization, project_id, repo_id)
        job = self._jobs.get_repo_job_by_id(
            organization.id,
            repository.project_id,
            repository.id,
            job_id,
        )
        if job is None:
            raise SyncJobNotFoundError("Ingestion job not found.")
        return job

    def list_synced_repository_files(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repo_id: uuid.UUID,
        *,
        status: DocumentStatus | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[tuple[object, object | None]], int]:
        """List metadata and current version summary for synced repository source files."""
        repository = self._require_project_and_repository(organization, project_id, repo_id)
        rows, total = self._documents.list_repo_files_with_current_version(
            organization.id,
            repository.project_id,
            repository.id,
            status=status,
            search=search,
            limit=limit,
            offset=offset,
        )
        return rows, total  # type: ignore[return-value]


class RepositorySyncExecutor:
    """Idempotent worker pipeline executing a PostgreSQL repo_sync IngestionJob."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
        github_client: GitHubAppClient,
        token_service: GitHubTokenService,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._github = github_client
        self._tokens = token_service

    def _mint_repo_token(self, integration: _IntegrationRef, github_repo_id: int) -> str:
        """Mint a short-lived token restricted strictly to this single repository."""
        token = self._tokens.get_installation_token(
            organization_id=integration.organization_id,
            integration_id=integration.id,
            installation_id=integration.installation_id,
            repository_ids=[github_repo_id],
        )
        return token.token

    def _discover_tree_entries(
        self,
        *,
        owner: str,
        repo: str,
        root_tree_sha: str,
        installation_token: str,
        integration: _IntegrationRef,
        github_repo_id: int,
    ) -> tuple[list[RepoTreeEntry], str]:
        """Discover repository blobs via recursive Trees API or bounded BFS fallback."""
        active_token = installation_token

        def _fetch_tree(tree_sha: str, *, recursive: bool):
            nonlocal active_token
            try:
                return self._github.get_git_tree(
                    active_token,
                    owner=owner,
                    repo=repo,
                    tree_sha=tree_sha,
                    recursive=recursive,
                )
            except GitHubTokenExpiredError:
                active_token = self._mint_repo_token(integration, github_repo_id)
                return self._github.get_git_tree(
                    active_token,
                    owner=owner,
                    repo=repo,
                    tree_sha=tree_sha,
                    recursive=recursive,
                )

        recursive_tree = _fetch_tree(root_tree_sha, recursive=True)
        if not recursive_tree.truncated:
            blobs = [
                RepoTreeEntry(path=node.path, blob_sha=node.sha, size_bytes=node.size)
                for node in recursive_tree.entries
                if node.entry_type == "blob"
            ]
            return blobs, active_token

        logger.info(
            "GitHub recursive tree was truncated for %s/%s; switching to bounded BFS traversal",
            owner,
            repo,
        )
        queue: deque[tuple[str, str]] = deque([("", root_tree_sha)])
        visited_dirs = 0
        max_dirs = self._settings.ingestion_tree_max_dirs
        max_entries = self._settings.ingestion_tree_max_entries
        blobs: list[RepoTreeEntry] = []

        while queue and visited_dirs < max_dirs and len(blobs) < max_entries:
            prefix, tree_sha = queue.popleft()
            visited_dirs += 1
            level = _fetch_tree(tree_sha, recursive=False)
            for node in level.entries:
                if len(blobs) >= max_entries:
                    break
                full_path = f"{prefix}/{node.path}" if prefix else node.path
                if node.entry_type == "tree":
                    # Prune excluded directories (node_modules, .venv, .git, dist, ...) before BFS
                    if is_security_excluded_path(f"{full_path}/placeholder") is not None:
                        continue
                    if visited_dirs + len(queue) < max_dirs:
                        queue.append((full_path, node.sha))
                elif node.entry_type == "blob":
                    blobs.append(
                        RepoTreeEntry(path=full_path, blob_sha=node.sha, size_bytes=node.size)
                    )

        return blobs, active_token

    def _load_root_gitignore_lines(
        self,
        *,
        raw_entries: list[RepoTreeEntry],
        owner: str,
        repo: str,
        installation_token: str,
        integration: _IntegrationRef,
        github_repo_id: int,
    ) -> tuple[list[str] | None, str]:
        """Fetch and decode root .gitignore lines if present and safely sized."""
        gitignore_entry = next((e for e in raw_entries if e.path == ".gitignore"), None)
        if (
            gitignore_entry is None
            or gitignore_entry.size_bytes <= 0
            or gitignore_entry.size_bytes > self._settings.ingestion_max_repo_file_bytes
        ):
            return None, installation_token

        active_token = installation_token
        try:
            raw_bytes = self._github.get_blob_bytes(
                active_token,
                owner=owner,
                repo=repo,
                blob_sha=gitignore_entry.blob_sha,
                max_bytes=self._settings.ingestion_max_repo_file_bytes,
                expected_size=gitignore_entry.size_bytes,
            )
        except GitHubTokenExpiredError:
            active_token = self._mint_repo_token(integration, github_repo_id)
            raw_bytes = self._github.get_blob_bytes(
                active_token,
                owner=owner,
                repo=repo,
                blob_sha=gitignore_entry.blob_sha,
                max_bytes=self._settings.ingestion_max_repo_file_bytes,
                expected_size=gitignore_entry.size_bytes,
            )
        except GitHubBlobTooLargeError:
            return None, active_token

        try:
            parsed = parse_repository_text_bytes(".gitignore", raw_bytes)
        except DocumentParseError:
            return None, active_token
        return parsed.content_text.splitlines(), active_token

    def _fail_non_retryable(
        self,
        *,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        repository_id: uuid.UUID | None,
        error_code: str,
        error_message: str,
        mark_integration_status: tuple[uuid.UUID, IntegrationStatus] | None = None,
    ) -> SyncExecutionResult:
        now = datetime.now(UTC)
        with self._session_factory() as db:
            # Canonical lock order: Repository -> ActionProposal -> IngestionJob -> Snapshot.
            repo: Repository | None = None
            if repository_id is not None:
                repo = db.scalar(
                    select(Repository)
                    .where(
                        Repository.organization_id == organization_id,
                        Repository.id == repository_id,
                    )
                    .with_for_update()
                )
            jobs = IngestionJobRepository(db)
            if mark_integration_status is not None:
                integ_id, new_status = mark_integration_status
                integ = IntegrationRepository(db).get_by_org_and_id(organization_id, integ_id)
                if integ is not None:
                    IntegrationRepository(db).update_status(
                        integ,
                        status=new_status,
                        validated_at=now,
                    )
                    self._tokens.invalidate_cached_token(organization_id, integ_id)

            job = jobs.mark_terminal(
                organization_id,
                job_id,
                status=IngestionJobStatus.FAILED,
                error_code=error_code,
                error_message=error_message,
                completed_at=now,
            )
            if repo is not None:
                repo.index_status = RepositoryIndexStatus.FAILED.value
                repo.last_error_message = error_message
            db.commit()
            return SyncExecutionResult(
                outcome="failed",
                job_id=job_id,
                status=job.status if job else IngestionJobStatus.FAILED.value,
            )

    def _handle_retryable_error(
        self,
        *,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        repository_id: uuid.UUID,
        error_code: str,
        error_message: str,
        exc: Exception,
        queued_via_celery: bool,
    ) -> SyncExecutionResult:
        now = datetime.now(UTC)
        with self._session_factory() as db:
            # Canonical lock order: Repository -> ActionProposal -> IngestionJob -> Snapshot.
            repo = db.scalar(
                select(Repository)
                .where(
                    Repository.organization_id == organization_id,
                    Repository.id == repository_id,
                )
                .with_for_update()
            )
            jobs = IngestionJobRepository(db)
            job = db.scalar(
                select(IngestionJob)
                .where(
                    IngestionJob.organization_id == organization_id,
                    IngestionJob.id == job_id,
                )
                .with_for_update()
            )
            if job is None:
                db.rollback()
                return SyncExecutionResult(outcome="missing", job_id=job_id)

            if job.attempt_count < job.max_attempts:
                delay_seconds = _compute_backoff_seconds(job.attempt_count, exc)
                jobs.schedule_retry(
                    organization_id,
                    job_id,
                    delay_seconds=delay_seconds,
                    error_code=error_code,
                    error_message=error_message,
                    now=now,
                    queued_via_celery=queued_via_celery,
                )
                db.commit()
                raise RetryableSyncTaskError(
                    code=error_code,
                    message=error_message,
                    countdown_seconds=delay_seconds,
                ) from exc

            jobs.mark_terminal(
                organization_id,
                job_id,
                status=IngestionJobStatus.FAILED,
                error_code="retry_exhausted",
                error_message=error_message,
                completed_at=now,
            )
            if repo is not None:
                repo.index_status = RepositoryIndexStatus.FAILED.value
                repo.last_error_message = error_message
            db.commit()
            return SyncExecutionResult(
                outcome="failed",
                job_id=job_id,
                status=IngestionJobStatus.FAILED.value,
            )

    def execute_sync_job(
        self,
        organization_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        celery_task_id: str | None = None,
        queued_via_celery: bool = True,
    ) -> SyncExecutionResult:
        """Execute an authoritative PostgreSQL repo_sync job idempotently."""
        now = datetime.now(UTC)

        # Step 1: Lock Repository -> IngestionJob in canonical order and claim job row safely.
        with self._session_factory() as db:
            jobs = IngestionJobRepository(db)
            job_ref = jobs.get_by_id(organization_id, job_id)
            if job_ref is None:
                return SyncExecutionResult(outcome="missing", job_id=job_id)

            locked_repo: Repository | None = None
            if job_ref.repository_id is not None:
                locked_repo = RepositoryRepository(db).get_by_project_and_id(
                    organization_id,
                    job_ref.project_id,
                    job_ref.repository_id,
                    for_update=True,
                )

            claim_state, job = jobs.claim_for_running(
                organization_id,
                job_id,
                celery_task_id=celery_task_id,
                now=now,
                stale_timeout_seconds=self._settings.ingestion_stale_job_timeout_seconds,
            )
            if claim_state == "missing" or job is None:
                db.commit()
                return SyncExecutionResult(outcome="missing", job_id=job_id)

            if claim_state in {"already_terminal", "already_running"}:
                db.commit()
                return SyncExecutionResult(
                    outcome=claim_state,
                    job_id=job_id,
                    status=job.status,
                    processed_items=job.processed_items,
                    skipped_items=job.skipped_items,
                    failed_items=job.failed_items,
                )

            if claim_state == "retry_exhausted":
                if locked_repo is not None:
                    locked_repo.index_status = RepositoryIndexStatus.FAILED.value
                    locked_repo.last_error_message = job.error_message
                db.commit()
                return SyncExecutionResult(
                    outcome="retry_exhausted",
                    job_id=job_id,
                    status=job.status,
                )

            project_id = job.project_id
            repository_id = job.repository_id
            force_sync = job.force_sync
            if repository_id is None:
                jobs.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.FAILED,
                    error_code="invalid_job_target",
                    error_message="Repository target is missing from job.",
                    completed_at=now,
                )
                db.commit()
                return SyncExecutionResult(
                    outcome="failed",
                    job_id=job_id,
                    status=IngestionJobStatus.FAILED.value,
                )

            repository = locked_repo or RepositoryRepository(db).get_by_project_and_id(
                organization_id,
                project_id,
                repository_id,
                for_update=True,
            )
            if repository is None:
                jobs.mark_terminal(
                    organization_id,
                    job_id,
                    status=IngestionJobStatus.CANCELLED,
                    error_code="repository_deleted",
                    error_message="Repository was unlinked before sync execution.",
                    completed_at=now,
                )
                db.commit()
                return SyncExecutionResult(
                    outcome="cancelled",
                    job_id=job_id,
                    status=IngestionJobStatus.CANCELLED.value,
                )

            integration_id = repository.integration_id
            integration = (
                IntegrationRepository(db).get_by_org_and_id(organization_id, integration_id)
                if integration_id is not None
                else None
            )
            if integration is None:
                db.commit()
                return self._fail_non_retryable(
                    organization_id=organization_id,
                    job_id=job_id,
                    repository_id=repository_id,
                    error_code="integration_disconnected",
                    error_message="GitHub App installation is no longer connected.",
                )

            if integration.status == IntegrationStatus.REVOKED.value:
                db.commit()
                return self._fail_non_retryable(
                    organization_id=organization_id,
                    job_id=job_id,
                    repository_id=repository_id,
                    error_code="github_installation_revoked",
                    error_message="GitHub App installation has been revoked.",
                )

            if integration.status == IntegrationStatus.SUSPENDED.value:
                db.commit()
                return self._fail_non_retryable(
                    organization_id=organization_id,
                    job_id=job_id,
                    repository_id=repository_id,
                    error_code="github_installation_suspended",
                    error_message="GitHub App installation is suspended.",
                )

            repository.index_status = RepositoryIndexStatus.INDEXING.value
            repository.last_error_message = None
            owner = repository.owner_name
            repo_name = repository.repo_name
            default_branch = repository.default_branch
            github_repo_id = repository.github_repo_id
            last_indexed_commit_sha = repository.last_indexed_commit_sha
            integ_snapshot = _IntegrationRef(
                id=integration.id,
                organization_id=integration.organization_id,
                installation_id=integration.installation_id,
            )
            db.commit()

        # Step 2: Obtain repository-scoped token, resolve branch HEAD, and inspect Git tree.
        try:
            active_token = self._mint_repo_token(integ_snapshot, github_repo_id)
            try:
                branch_head = self._github.get_branch_head(
                    active_token,
                    owner=owner,
                    repo=repo_name,
                    branch=default_branch,
                )
            except GitHubTokenExpiredError:
                active_token = self._mint_repo_token(integ_snapshot, github_repo_id)
                branch_head = self._github.get_branch_head(
                    active_token,
                    owner=owner,
                    repo=repo_name,
                    branch=default_branch,
                )

            fetched_branch = branch_head.branch.strip()
            if not force_sync and last_indexed_commit_sha == branch_head.commit_sha:
                existing_snap_id: uuid.UUID | None = None
                existing_snap_status: str | None = None
                with self._session_factory() as db:
                    existing_snap = OSKERepository(db).get_snapshot_by_commit(
                        organization_id,
                        repository_id,
                        branch_head.commit_sha,
                        tree_sha=branch_head.tree_sha,
                        branch_name=fetched_branch,
                        status=RepositorySnapshotStatus.COMPLETE,
                    )
                    if existing_snap is not None:
                        repo = RepositoryRepository(db).get_by_project_and_id(
                            organization_id,
                            project_id,
                            repository_id,
                        )
                        job = IngestionJobRepository(db).get_by_id(organization_id, job_id)
                        if repo is None or job is None:
                            db.commit()
                            return SyncExecutionResult(outcome="cancelled", job_id=job_id)

                        done_at = datetime.now(UTC)
                        IngestionJobRepository(db).mark_terminal(
                            organization_id,
                            job_id,
                            status=IngestionJobStatus.COMPLETED,
                            total_items=0,
                            processed_items=0,
                            skipped_items=0,
                            failed_items=0,
                            completed_at=done_at,
                        )
                        repo.index_status = RepositoryIndexStatus.READY.value
                        repo.last_synced_at = done_at
                        repo.last_error_message = None
                        job.target_commit_sha = branch_head.commit_sha
                        existing_snap_id = existing_snap.id
                        existing_snap_status = existing_snap.status
                        db.commit()
                if existing_snap_id is not None:
                    return SyncExecutionResult(
                        outcome="noop_unchanged",
                        job_id=job_id,
                        status=IngestionJobStatus.COMPLETED.value,
                        snapshot_id=existing_snap_id,
                        snapshot_status=existing_snap_status,
                    )

            raw_entries, active_token = self._discover_tree_entries(
                owner=owner,
                repo=repo_name,
                root_tree_sha=branch_head.tree_sha,
                installation_token=active_token,
                integration=integ_snapshot,
                github_repo_id=github_repo_id,
            )
            gitignore_lines, active_token = self._load_root_gitignore_lines(
                raw_entries=raw_entries,
                owner=owner,
                repo=repo_name,
                installation_token=active_token,
                integration=integ_snapshot,
                github_repo_id=github_repo_id,
            )
        except GitHubInstallationRevokedError:
            return self._fail_non_retryable(
                organization_id=organization_id,
                job_id=job_id,
                repository_id=repository_id,
                error_code="github_installation_revoked",
                error_message="GitHub App installation has been revoked.",
                mark_integration_status=(integ_snapshot.id, IntegrationStatus.REVOKED),
            )
        except GitHubInstallationSuspendedError:
            return self._fail_non_retryable(
                organization_id=organization_id,
                job_id=job_id,
                repository_id=repository_id,
                error_code="github_installation_suspended",
                error_message="GitHub App installation is suspended.",
                mark_integration_status=(integ_snapshot.id, IntegrationStatus.SUSPENDED),
            )
        except (GitHubInvalidAppJWTError, GitHubConfigurationError) as exc:
            return self._fail_non_retryable(
                organization_id=organization_id,
                job_id=job_id,
                repository_id=repository_id,
                error_code=exc.code,
                error_message="GitHub App configuration error prevented synchronization.",
            )
        except (GitHubInsufficientPermissionsError, GitHubRepositoryNotAccessibleError) as exc:
            return self._fail_non_retryable(
                organization_id=organization_id,
                job_id=job_id,
                repository_id=repository_id,
                error_code=exc.code,
                error_message=str(exc),
            )
        except (GitHubRateLimitError, GitHubNetworkError, GitHubUpstreamServerError) as exc:
            return self._handle_retryable_error(
                organization_id=organization_id,
                job_id=job_id,
                repository_id=repository_id,
                error_code=exc.code,
                error_message=str(exc),
                exc=exc,
                queued_via_celery=queued_via_celery,
            )

        # Step 3: Apply security, .gitignore, and resource filters + detect deleted paths.
        file_filter = RepositoryFileFilter(
            max_file_bytes=self._settings.ingestion_max_repo_file_bytes,
            max_files=self._settings.ingestion_max_repo_files,
            max_total_bytes=self._settings.ingestion_max_repo_total_bytes,
            gitignore_lines=gitignore_lines,
        )
        filter_result = file_filter.filter_entries(raw_entries)

        total_items = len(raw_entries)
        processed_items = 0
        skipped_items = len(filter_result.skipped)
        failed_items = 0

        raw_paths = {entry.path for entry in raw_entries}
        to_download: list[RepoTreeEntry] = []
        verified_manifest: dict[str, SnapshotManifestEntryInput] = {}

        with self._session_factory() as db:
            repo = RepositoryRepository(db).get_by_project_and_id(
                organization_id,
                project_id,
                repository_id,
            )
            job = IngestionJobRepository(db).get_by_id(organization_id, job_id)
            if repo is None or job is None or job.status != IngestionJobStatus.RUNNING.value:
                db.commit()
                return SyncExecutionResult(outcome="cancelled", job_id=job_id)

            doc_repo = DocumentRepository(db)
            existing_map = doc_repo.get_repo_file_map_with_current_versions(
                organization_id,
                project_id,
                repository_id,
            )

            missing_paths = {
                path
                for path, (doc, _ver) in existing_map.items()
                if path not in raw_paths and doc.status != DocumentStatus.DELETED.value
            }
            if missing_paths:
                doc_repo.mark_repo_files_deleted(
                    organization_id,
                    project_id,
                    repository_id,
                    missing_paths,
                )

            for entry in filter_result.accepted:
                existing_pair = existing_map.get(entry.path)
                if existing_pair is not None and not force_sync:
                    existing_doc, existing_ver = existing_pair
                    if (
                        existing_doc.status
                        in {DocumentStatus.EXTRACTED.value, DocumentStatus.INDEXED.value}
                        and existing_ver is not None
                        and existing_ver.git_blob_sha == entry.blob_sha
                    ):
                        existing_doc.last_commit_sha = branch_head.commit_sha
                        doc_repo.mark_version_seen_at_commit(
                            organization_id,
                            existing_ver.id,
                            branch_head.commit_sha,
                        )
                        verified_manifest[entry.path] = SnapshotManifestEntryInput(
                            document_id=existing_doc.id,
                            document_version_id=existing_ver.id,
                            file_path=entry.path,
                            git_blob_sha=entry.blob_sha,
                            language=existing_doc.language,
                        )
                        processed_items += 1
                        continue
                to_download.append(entry)

            IngestionJobRepository(db).update_progress_heartbeat(
                organization_id,
                job_id,
                total_items=total_items,
                processed_items=processed_items,
                skipped_items=skipped_items,
                failed_items=failed_items,
                target_commit_sha=branch_head.commit_sha,
            )
            db.commit()

        # Step 4: Download changed/new blobs concurrently in bounded batches & commit atomically.
        batch_size = self._settings.ingestion_db_batch_size
        concurrency = self._settings.ingestion_blob_concurrency

        for start in range(0, len(to_download), batch_size):
            batch = to_download[start : start + batch_size]

            # Check repository & job existence before spending API calls on this batch.
            with self._session_factory() as db:
                repo = RepositoryRepository(db).get_by_project_and_id(
                    organization_id,
                    project_id,
                    repository_id,
                )
                job = IngestionJobRepository(db).get_by_id(organization_id, job_id)
                if repo is None or job is None or job.status != IngestionJobStatus.RUNNING.value:
                    db.commit()
                    return SyncExecutionResult(outcome="cancelled", job_id=job_id)

            def _fetch_one(
                item: RepoTreeEntry,
                token_snapshot: str = active_token,
            ) -> tuple[RepoTreeEntry, bytes | None, Exception | None]:
                try:
                    blob_bytes = self._github.get_blob_bytes(
                        token_snapshot,
                        owner=owner,
                        repo=repo_name,
                        blob_sha=item.blob_sha,
                        max_bytes=self._settings.ingestion_max_repo_file_bytes,
                        expected_size=item.size_bytes,
                    )
                    return item, blob_bytes, None
                except Exception as exc:  # noqa: BLE001 - classified immediately below
                    return item, None, exc

            batch_downloads: list[tuple[RepoTreeEntry, bytes | None, Exception | None]] = []
            max_workers = max(1, min(concurrency, len(batch)))
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                batch_downloads = list(pool.map(_fetch_one, batch))

            # Handle expired installation token cleanly once per batch if encountered.
            if any(isinstance(err, GitHubTokenExpiredError) for _, _, err in batch_downloads):
                try:
                    active_token = self._mint_repo_token(integ_snapshot, github_repo_id)
                except GitHubInstallationRevokedError:
                    return self._fail_non_retryable(
                        organization_id=organization_id,
                        job_id=job_id,
                        repository_id=repository_id,
                        error_code="github_installation_revoked",
                        error_message="GitHub App installation has been revoked.",
                        mark_integration_status=(integ_snapshot.id, IntegrationStatus.REVOKED),
                    )
                except GitHubInstallationSuspendedError:
                    return self._fail_non_retryable(
                        organization_id=organization_id,
                        job_id=job_id,
                        repository_id=repository_id,
                        error_code="github_installation_suspended",
                        error_message="GitHub App installation is suspended.",
                        mark_integration_status=(integ_snapshot.id, IntegrationStatus.SUSPENDED),
                    )
                except (GitHubInvalidAppJWTError, GitHubConfigurationError) as exc:
                    return self._fail_non_retryable(
                        organization_id=organization_id,
                        job_id=job_id,
                        repository_id=repository_id,
                        error_code=exc.code,
                        error_message="GitHub App configuration error prevented synchronization.",
                    )
                except (GitHubRateLimitError, GitHubNetworkError, GitHubUpstreamServerError) as exc:
                    return self._handle_retryable_error(
                        organization_id=organization_id,
                        job_id=job_id,
                        repository_id=repository_id,
                        error_code=exc.code,
                        error_message=str(exc),
                        exc=exc,
                        queued_via_celery=queued_via_celery,
                    )

                retried_items = [
                    item
                    for item, _, err in batch_downloads
                    if isinstance(err, GitHubTokenExpiredError)
                ]
                retried_map: dict[str, tuple[RepoTreeEntry, bytes | None, Exception | None]] = {}
                with ThreadPoolExecutor(
                    max_workers=max(1, min(concurrency, len(retried_items)))
                ) as pool:
                    for res in pool.map(
                        lambda it, tok=active_token: _fetch_one(it, tok),
                        retried_items,
                    ):
                        retried_map[res[0].path] = res
                batch_downloads = [
                    retried_map.get(entry.path, (entry, data, err))
                    for entry, data, err in batch_downloads
                ]

            # Propagate installation/rate/network/server-wide failures cleanly before batch commit.
            for _entry, _data, err in batch_downloads:
                if err is None:
                    continue
                if isinstance(err, GitHubInstallationRevokedError):
                    return self._fail_non_retryable(
                        organization_id=organization_id,
                        job_id=job_id,
                        repository_id=repository_id,
                        error_code="github_installation_revoked",
                        error_message="GitHub App installation has been revoked.",
                        mark_integration_status=(integ_snapshot.id, IntegrationStatus.REVOKED),
                    )
                if isinstance(err, GitHubInstallationSuspendedError):
                    return self._fail_non_retryable(
                        organization_id=organization_id,
                        job_id=job_id,
                        repository_id=repository_id,
                        error_code="github_installation_suspended",
                        error_message="GitHub App installation is suspended.",
                        mark_integration_status=(integ_snapshot.id, IntegrationStatus.SUSPENDED),
                    )
                if isinstance(err, (GitHubInvalidAppJWTError, GitHubConfigurationError)):
                    return self._fail_non_retryable(
                        organization_id=organization_id,
                        job_id=job_id,
                        repository_id=repository_id,
                        error_code=err.code,
                        error_message="GitHub App configuration error prevented synchronization.",
                    )
                if isinstance(
                    err, (GitHubRateLimitError, GitHubNetworkError, GitHubUpstreamServerError)
                ):
                    return self._handle_retryable_error(
                        organization_id=organization_id,
                        job_id=job_id,
                        repository_id=repository_id,
                        error_code=err.code,
                        error_message=str(err),
                        exc=err,
                        queued_via_celery=queued_via_celery,
                    )

            # Persist batch results inside a checked transaction.
            with self._session_factory() as db:
                repo = db.scalar(
                    select(Repository)
                    .where(
                        Repository.organization_id == organization_id,
                        Repository.project_id == project_id,
                        Repository.id == repository_id,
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
                if repo is None or job is None or job.status != IngestionJobStatus.RUNNING.value:
                    db.rollback()
                    return SyncExecutionResult(outcome="cancelled", job_id=job_id)

                doc_repo = DocumentRepository(db)
                for entry, blob_bytes, err in batch_downloads:
                    if err is not None:
                        if isinstance(err, GitHubBlobTooLargeError):
                            skipped_items += 1
                        elif isinstance(err, GitHubAPIError):
                            failed_items += 1
                        else:
                            failed_items += 1
                        continue

                    if blob_bytes is None:
                        failed_items += 1
                        continue

                    try:
                        parsed = parse_repository_text_bytes(entry.path, blob_bytes)
                    except DocumentParseError:
                        skipped_items += 1
                        continue

                    secret_scan = scan_content_for_secrets(parsed.content_text)
                    if secret_scan.detected:
                        skipped_items += 1
                        logger.warning(
                            "Skipped repository file due to secret policy path=%s reason=%s",
                            entry.path,
                            secret_scan.reason,
                        )
                        existing_doc = doc_repo.get_repo_file(
                            organization_id,
                            project_id,
                            repository_id,
                            entry.path,
                        )
                        if existing_doc is not None:
                            existing_doc.status = DocumentStatus.DELETED.value
                            existing_doc.error_code = "secret_content_detected"
                            existing_doc.error_message = (
                                "Excluded from indexing by secret detection policy."
                            )
                        continue

                    doc = doc_repo.upsert_repo_file(
                        organization_id=organization_id,
                        project_id=project_id,
                        repository_id=repository_id,
                        file_path=entry.path,
                        title=PurePosixPath(entry.path).name,
                        mime_type=_guess_source_mime_type(entry.path),
                        language=detect_language(entry.path),
                        commit_sha=branch_head.commit_sha,
                        status=DocumentStatus.EXTRACTED,
                    )
                    current_ver = doc_repo.get_current_version(organization_id, doc.id)
                    if current_ver is not None and current_ver.content_hash == parsed.content_hash:
                        resolved_ver = (
                            doc_repo.mark_version_seen_at_commit(
                                organization_id,
                                current_ver.id,
                                branch_head.commit_sha,
                            )
                            or current_ver
                        )
                    else:
                        resolved_ver = doc_repo.add_new_version(
                            organization_id=organization_id,
                            project_id=project_id,
                            document_id=doc.id,
                            content_hash=parsed.content_hash,
                            content_text=parsed.content_text,
                            size_bytes=parsed.size_bytes,
                            line_count=parsed.line_count,
                            git_blob_sha=entry.blob_sha,
                            commit_sha=branch_head.commit_sha,
                            last_seen_commit_sha=branch_head.commit_sha,
                        )
                        doc_repo.prune_unpinned_versions(
                            organization_id,
                            doc.id,
                            retention_limit=self._settings.ingestion_version_retention_limit,
                        )
                    verified_manifest[entry.path] = SnapshotManifestEntryInput(
                        document_id=doc.id,
                        document_version_id=resolved_ver.id,
                        file_path=entry.path,
                        git_blob_sha=entry.blob_sha,
                        language=doc.language,
                    )
                    processed_items += 1

                IngestionJobRepository(db).update_progress_heartbeat(
                    organization_id,
                    job_id,
                    total_items=total_items,
                    processed_items=processed_items,
                    skipped_items=skipped_items,
                    failed_items=failed_items,
                    target_commit_sha=branch_head.commit_sha,
                )
                try:
                    db.commit()
                except IntegrityError:
                    # Repository was unlinked concurrently mid-commit; abort without recreating.
                    db.rollback()
                    return SyncExecutionResult(outcome="cancelled", job_id=job_id)

        # Step 5: Finalize job & repository status cleanly.
        completed_at = datetime.now(UTC)
        if failed_items > 0 and processed_items == 0:
            final_job_status = IngestionJobStatus.FAILED
            final_repo_status = RepositoryIndexStatus.FAILED
            final_error_code = "sync_files_failed"
            final_error_message = "Repository synchronization failed to process eligible files."
        elif failed_items > 0:
            final_job_status = IngestionJobStatus.PARTIAL
            final_repo_status = RepositoryIndexStatus.READY
            final_error_code = "partial_sync_failures"
            final_error_message = f"{failed_items} repository file(s) could not be synchronized."
        else:
            final_job_status = IngestionJobStatus.COMPLETED
            final_repo_status = RepositoryIndexStatus.READY
            final_error_code = None
            final_error_message = None

        with self._session_factory() as db:
            repo = db.scalar(
                select(Repository)
                .where(
                    Repository.organization_id == organization_id,
                    Repository.project_id == project_id,
                    Repository.id == repository_id,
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
            if repo is None or job is None:
                db.rollback()
                return SyncExecutionResult(outcome="cancelled", job_id=job_id)

            IngestionJobRepository(db).mark_terminal(
                organization_id,
                job_id,
                status=final_job_status,
                total_items=total_items,
                processed_items=processed_items,
                skipped_items=skipped_items,
                failed_items=failed_items,
                error_code=final_error_code,
                error_message=final_error_message,
                completed_at=completed_at,
            )
            snapshot_status_enum = (
                RepositorySnapshotStatus.COMPLETE
                if failed_items == 0
                else RepositorySnapshotStatus.INCOMPLETE
            )
            snapshot = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repository_id,
                branch_name=branch_head.branch,
                commit_sha=branch_head.commit_sha,
                tree_sha=branch_head.tree_sha,
                status=snapshot_status_enum,
                expected_file_count=len(verified_manifest) + failed_items,
                manifest_entries=list(verified_manifest.values()),
                metadata_json={"sync_job_id": str(job_id), "branch_name": branch_head.branch},
            )
            recorded_snapshot_id = snapshot.id
            recorded_snapshot_status = snapshot.status
            repo.index_status = final_repo_status.value
            if final_job_status in {IngestionJobStatus.COMPLETED, IngestionJobStatus.PARTIAL}:
                repo.last_indexed_commit_sha = branch_head.commit_sha
                repo.last_synced_at = completed_at
                repo.last_error_message = final_error_message
            else:
                repo.last_error_message = final_error_message
            db.commit()

        if snapshot_status_enum in {
            RepositorySnapshotStatus.COMPLETE,
            RepositorySnapshotStatus.INCOMPLETE,
        }:
            invalidate_superseded_proposals_best_effort(
                self._session_factory,
                settings=self._settings,
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repository_id,
                default_branch=branch_head.branch,
                commit_sha=branch_head.commit_sha,
            )

        logger.info(
            "Completed repository sync job_id=%s repo_id=%s status=%s snapshot_id=%s "
            "processed=%d skipped=%d failed=%d commit=%s",
            job_id,
            repository_id,
            final_job_status.value,
            recorded_snapshot_id,
            processed_items,
            skipped_items,
            failed_items,
            branch_head.commit_sha,
        )
        return SyncExecutionResult(
            outcome=final_job_status.value,
            job_id=job_id,
            status=final_job_status.value,
            processed_items=processed_items,
            skipped_items=skipped_items,
            failed_items=failed_items,
            snapshot_id=recorded_snapshot_id,
            snapshot_status=recorded_snapshot_status,
        )
