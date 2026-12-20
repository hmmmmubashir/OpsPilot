"""Business workflows for GitHub repository discovery and project repository linking."""

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TypeVar

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.integrations.github import (
    GitHubAppClient,
    GitHubInstallationRevokedError,
    GitHubInstallationSuspendedError,
    GitHubInvalidAppJWTError,
    GitHubRepositoryMetadata,
    GitHubTokenExpiredError,
)
from app.models.integration import Integration, IntegrationStatus
from app.models.organization import Organization
from app.models.repository import Repository, RepositoryIndexStatus
from app.repositories.integration_repository import IntegrationRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.repository_repository import RepositoryRepository
from app.schemas.repository import (
    GitHubDiscoveredRepositoryListResponse,
    GitHubDiscoveredRepositoryResponse,
    RepositoryConnectRequest,
    RepositoryListResponse,
    RepositoryResponse,
)
from app.services.github_token_service import GitHubTokenService

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
_SEARCH_MAX_PAGES = 10


class RepositoryServiceError(Exception):
    """Base domain exception for repository workflows."""


class RepositoryIntegrationNotFoundError(RepositoryServiceError):
    """Raised when the referenced integration does not exist in the organization."""


class RepositoryProjectNotFoundError(RepositoryServiceError):
    """Raised when the referenced project does not exist in the organization."""


class RepositoryNotFoundError(RepositoryServiceError):
    """Raised when a linked repository does not exist in the scoped project."""


class RepositoryConflictError(RepositoryServiceError):
    """Raised when linking a repository that is already attached to the project."""


def _to_repository_response(record: Repository) -> RepositoryResponse:
    return RepositoryResponse(
        id=record.id,
        organization_id=record.organization_id,
        project_id=record.project_id,
        integration_id=record.integration_id,
        connected_by_user_id=record.connected_by_user_id,
        github_repo_id=record.github_repo_id,
        owner_name=record.owner_name,
        repo_name=record.repo_name,
        full_name=record.full_name,
        default_branch=record.default_branch,
        is_private=record.is_private,
        html_url=record.html_url,
        description=record.description,
        index_status=RepositoryIndexStatus(record.index_status),
        last_indexed_commit_sha=record.last_indexed_commit_sha,
        last_error_message=record.last_error_message,
        last_synced_at=record.last_synced_at,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _to_discovered_response(
    meta: GitHubRepositoryMetadata,
) -> GitHubDiscoveredRepositoryResponse:
    return GitHubDiscoveredRepositoryResponse(
        github_repo_id=meta.github_repo_id,
        owner_name=meta.owner_name,
        repo_name=meta.repo_name,
        full_name=meta.full_name,
        default_branch=meta.default_branch,
        is_private=meta.is_private,
        description=meta.description,
        html_url=meta.html_url,
    )


class RepositoryService:
    """Orchestrates tenant-scoped GitHub repo discovery, linking, listing, and removal."""

    def __init__(
        self,
        db: Session,
        github_client: GitHubAppClient,
        token_service: GitHubTokenService,
    ) -> None:
        self._db = db
        self._github = github_client
        self._tokens = token_service
        self._integrations = IntegrationRepository(db)
        self._projects = ProjectRepository(db)
        self._repositories = RepositoryRepository(db)

    def _run_with_installation_token(
        self,
        organization: Organization,
        integration: Integration,
        operation: Callable[[str], _T],
    ) -> _T:
        """Execute a read-only GitHub operation with encrypted-cache token lifecycle."""
        if integration.status == IntegrationStatus.REVOKED.value:
            raise GitHubInstallationRevokedError(
                "GitHub App installation has been revoked; reconnect GitHub first."
            )
        if integration.status == IntegrationStatus.SUSPENDED.value:
            raise GitHubInstallationSuspendedError(
                "GitHub App installation is suspended."
            )

        now = datetime.now(UTC)
        try:
            token = self._tokens.get_installation_token(
                organization_id=organization.id,
                integration_id=integration.id,
                installation_id=integration.installation_id,
            )
            try:
                return operation(token.token)
            except GitHubTokenExpiredError:
                # Cached installation token may have been rotated/expired prematurely; retry once.
                refreshed = self._tokens.get_installation_token(
                    organization_id=organization.id,
                    integration_id=integration.id,
                    installation_id=integration.installation_id,
                    force_refresh=True,
                )
                return operation(refreshed.token)
        except GitHubInvalidAppJWTError:
            # App JWT error is a backend key/clock configuration issue; preserve DB status.
            raise
        except GitHubInstallationRevokedError:
            self._integrations.update_status(
                integration,
                status=IntegrationStatus.REVOKED,
                validated_at=now,
            )
            self._db.commit()
            self._tokens.invalidate_cached_token(organization.id, integration.id)
            raise
        except GitHubInstallationSuspendedError:
            self._integrations.update_status(
                integration,
                status=IntegrationStatus.SUSPENDED,
                validated_at=now,
            )
            self._db.commit()
            self._tokens.invalidate_cached_token(organization.id, integration.id)
            raise

    def list_github_accessible_repositories(
        self,
        organization: Organization,
        integration_id: uuid.UUID,
        *,
        search: str | None = None,
        page: int = 1,
        per_page: int = 30,
    ) -> GitHubDiscoveredRepositoryListResponse:
        """Browse and search repositories granted to a specific organization integration."""
        integration = self._integrations.get_by_org_and_id(organization.id, integration_id)
        if integration is None:
            raise RepositoryIntegrationNotFoundError("Integration not found.")

        trimmed_search = search.strip().lower() if search and search.strip() else None

        def _fetch(installation_token: str) -> GitHubDiscoveredRepositoryListResponse:
            if trimmed_search is None:
                repo_page = self._github.list_installation_repositories(
                    installation_token,
                    page=page,
                    per_page=per_page,
                )
                return GitHubDiscoveredRepositoryListResponse(
                    integration_id=integration.id,
                    items=[_to_discovered_response(item) for item in repo_page.items],
                    total=repo_page.total_count,
                    page=page,
                    per_page=per_page,
                )

            # GitHub /installation/repositories has no native search query param; collect
            # bounded pages, filter safely server-side, and slice for deterministic pagination.
            matched: list[GitHubRepositoryMetadata] = []
            seen = 0
            cur_page = 1
            while cur_page <= _SEARCH_MAX_PAGES:
                repo_page = self._github.list_installation_repositories(
                    installation_token,
                    page=cur_page,
                    per_page=100,
                )
                if not repo_page.items:
                    break
                for item in repo_page.items:
                    haystack = " ".join(
                        part for part in (item.full_name, item.description or "")
                    ).lower()
                    if trimmed_search in haystack:
                        matched.append(item)
                seen += len(repo_page.items)
                if seen >= repo_page.total_count or len(repo_page.items) < 100:
                    break
                cur_page += 1

            start = (page - 1) * per_page
            end = start + per_page
            return GitHubDiscoveredRepositoryListResponse(
                integration_id=integration.id,
                items=[_to_discovered_response(item) for item in matched[start:end]],
                total=len(matched),
                page=page,
                per_page=per_page,
            )

        return self._run_with_installation_token(organization, integration, _fetch)

    def list_org_repositories(
        self,
        organization: Organization,
        *,
        project_id: uuid.UUID | None = None,
        integration_id: uuid.UUID | None = None,
        index_status: RepositoryIndexStatus | None = None,
        search: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> RepositoryListResponse:
        """List connected repositories belonging to the verified organization."""
        items, total = self._repositories.list_filtered(
            organization_id=organization.id,
            project_id=project_id,
            integration_id=integration_id,
            index_status=index_status,
            search=search,
            limit=limit,
            offset=offset,
        )
        return RepositoryListResponse(
            items=[_to_repository_response(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    def list_project_repositories(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        index_status: RepositoryIndexStatus | None = None,
        search: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> RepositoryListResponse:
        """List repositories attached to a project verified under organization_id."""
        project = self._projects.get_by_id(
            organization_id=organization.id,
            project_id=project_id,
        )
        if project is None:
            raise RepositoryProjectNotFoundError("Project not found.")

        items, total = self._repositories.list_filtered(
            organization_id=organization.id,
            project_id=project.id,
            index_status=index_status,
            search=search,
            limit=limit,
            offset=offset,
        )
        return RepositoryListResponse(
            items=[_to_repository_response(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    def connect_repository_to_project(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        payload: RepositoryConnectRequest,
        *,
        actor_user_id: uuid.UUID,
    ) -> RepositoryResponse:
        """Verify installation access and attach a GitHub repository to a project."""
        project = self._projects.get_by_id(
            organization_id=organization.id,
            project_id=project_id,
        )
        if project is None:
            raise RepositoryProjectNotFoundError("Project not found.")

        integration = self._integrations.get_by_org_and_id(
            organization.id,
            payload.integration_id,
        )
        if integration is None:
            raise RepositoryIntegrationNotFoundError("Integration not found.")

        if self._repositories.exists_in_project(
            organization.id,
            project.id,
            payload.github_repo_id,
        ):
            raise RepositoryConflictError(
                "This GitHub repository is already linked to this project."
            )

        verified_meta = self._run_with_installation_token(
            organization,
            integration,
            lambda token: self._github.get_installation_repository(
                token,
                github_repo_id=payload.github_repo_id,
            ),
        )
        if verified_meta.github_repo_id != payload.github_repo_id:
            raise RepositoryServiceError("GitHub repository ID mismatch.")

        try:
            record = self._repositories.create(
                organization_id=organization.id,
                project_id=project.id,
                integration_id=integration.id,
                connected_by_user_id=actor_user_id,
                github_repo_id=verified_meta.github_repo_id,
                owner_name=verified_meta.owner_name,
                repo_name=verified_meta.repo_name,
                full_name=verified_meta.full_name,
                default_branch=verified_meta.default_branch,
                is_private=verified_meta.is_private,
                html_url=verified_meta.html_url,
                description=verified_meta.description,
            )
            self._db.commit()
            self._db.refresh(record)
        except IntegrityError as exc:
            self._db.rollback()
            raise RepositoryConflictError(
                "This GitHub repository is already linked to this project."
            ) from exc

        logger.info(
            "Connected repository id=%s (github_repo_id=%s) to project_id=%s org_id=%s",
            record.id,
            record.github_repo_id,
            project.id,
            organization.id,
        )
        return _to_repository_response(record)

    def remove_repository_from_project(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        repo_id: uuid.UUID,
    ) -> None:
        """Unlink a repository from a project, scoped strictly by org and project.

        Per ADR-0007, when Task 07 introduces repository-sourced documents and vector
        chunks, deleting a repository link must cascade-delete private source files,
        chunks, and embeddings while preserving project investigation history.
        """
        project = self._projects.get_by_id(
            organization_id=organization.id,
            project_id=project_id,
        )
        if project is None:
            raise RepositoryProjectNotFoundError("Project not found.")

        repository = self._repositories.get_by_project_and_id(
            organization.id,
            project.id,
            repo_id,
        )
        if repository is None:
            raise RepositoryNotFoundError("Repository not found.")

        self._repositories.delete(repository)
        self._db.commit()
        logger.info(
            "Removed repository id=%s from project_id=%s org_id=%s",
            repo_id,
            project.id,
            organization.id,
        )
