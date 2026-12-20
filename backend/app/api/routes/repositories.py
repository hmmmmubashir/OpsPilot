"""HTTP routes for GitHub repository discovery and tenant-scoped project linking."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.api.deps import (
    OrgAccessContext,
    get_org_context,
    get_repository_service,
    raise_for_github_api_error,
    require_org_role,
    verify_csrf,
)
from app.integrations.github import GitHubAPIError
from app.models.membership import MembershipRole
from app.models.repository import RepositoryIndexStatus
from app.schemas.repository import (
    GitHubDiscoveredRepositoryListResponse,
    RepositoryConnectRequest,
    RepositoryListResponse,
    RepositoryResponse,
)
from app.services.repository_service import (
    RepositoryConflictError,
    RepositoryIntegrationNotFoundError,
    RepositoryNotFoundError,
    RepositoryProjectNotFoundError,
    RepositoryService,
)

github_discovery_router = APIRouter(
    prefix="/organizations/{org_id}/integrations/{integration_id}/repositories",
    tags=["integrations", "repositories"],
)
org_repositories_router = APIRouter(
    prefix="/organizations/{org_id}/repositories",
    tags=["repositories"],
)
project_repositories_router = APIRouter(
    prefix="/organizations/{org_id}/projects/{project_id}/repositories",
    tags=["repositories"],
)


@github_discovery_router.get(
    "",
    response_model=GitHubDiscoveredRepositoryListResponse,
    summary="Discover GitHub repositories accessible to an organization integration",
)
def discover_integration_repositories(
    integration_id: uuid.UUID,
    ctx: Annotated[
        OrgAccessContext,
        Depends(
            require_org_role(
                MembershipRole.OWNER,
                MembershipRole.ADMIN,
                MembershipRole.MEMBER,
            )
        ),
    ],
    repository_service: Annotated[RepositoryService, Depends(get_repository_service)],
    search: Annotated[str | None, Query(max_length=120)] = None,
    page: Annotated[int, Query(ge=1, le=500)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 30,
) -> GitHubDiscoveredRepositoryListResponse:
    """List repositories granted to a specific GitHub App installation inside the org."""
    try:
        return repository_service.list_github_accessible_repositories(
            ctx.organization,
            integration_id,
            search=search,
            page=page,
            per_page=per_page,
        )
    except RepositoryIntegrationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except GitHubAPIError as exc:
        raise_for_github_api_error(exc)
        raise  # pragma: no cover


@org_repositories_router.get(
    "",
    response_model=RepositoryListResponse,
    summary="List repositories connected across an organization",
)
def list_organization_repositories(
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    repository_service: Annotated[RepositoryService, Depends(get_repository_service)],
    project_id: Annotated[uuid.UUID | None, Query()] = None,
    integration_id: Annotated[uuid.UUID | None, Query()] = None,
    index_status: Annotated[RepositoryIndexStatus | None, Query(alias="status")] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RepositoryListResponse:
    """List all project-linked repositories scoped to the organization."""
    return repository_service.list_org_repositories(
        ctx.organization,
        project_id=project_id,
        integration_id=integration_id,
        index_status=index_status,
        search=search,
        limit=limit,
        offset=offset,
    )


@project_repositories_router.get(
    "",
    response_model=RepositoryListResponse,
    summary="List repositories linked to a project",
)
def list_project_repositories(
    project_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    repository_service: Annotated[RepositoryService, Depends(get_repository_service)],
    index_status: Annotated[RepositoryIndexStatus | None, Query(alias="status")] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RepositoryListResponse:
    """List repositories attached to a project verified under organization_id."""
    try:
        return repository_service.list_project_repositories(
            ctx.organization,
            project_id,
            index_status=index_status,
            search=search,
            limit=limit,
            offset=offset,
        )
    except RepositoryProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@project_repositories_router.post(
    "",
    response_model=RepositoryResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf)],
    summary="Link an accessible GitHub repository to a project",
)
def connect_project_repository(
    project_id: uuid.UUID,
    payload: RepositoryConnectRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(
            require_org_role(
                MembershipRole.OWNER,
                MembershipRole.ADMIN,
                MembershipRole.MEMBER,
            )
        ),
    ],
    repository_service: Annotated[RepositoryService, Depends(get_repository_service)],
) -> RepositoryResponse:
    """Verify repository access via installation token, fetch GitHub metadata, and attach."""
    try:
        return repository_service.connect_repository_to_project(
            ctx.organization,
            project_id,
            payload,
            actor_user_id=ctx.user.id,
        )
    except (RepositoryProjectNotFoundError, RepositoryIntegrationNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RepositoryConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except GitHubAPIError as exc:
        raise_for_github_api_error(exc)
        raise  # pragma: no cover


@project_repositories_router.delete(
    "/{repo_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_csrf)],
    summary="Remove a repository association from a project",
)
def remove_project_repository(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    ctx: Annotated[
        OrgAccessContext,
        Depends(
            require_org_role(
                MembershipRole.OWNER,
                MembershipRole.ADMIN,
                MembershipRole.MEMBER,
            )
        ),
    ],
    repository_service: Annotated[RepositoryService, Depends(get_repository_service)],
) -> Response:
    """Unlink a repository from a project strictly scoped by org, project, and repo ID."""
    try:
        repository_service.remove_repository_from_project(
            ctx.organization,
            project_id,
            repo_id,
        )
    except (RepositoryProjectNotFoundError, RepositoryNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
