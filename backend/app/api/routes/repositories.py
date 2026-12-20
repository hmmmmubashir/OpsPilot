"""HTTP routes for GitHub repository discovery and tenant-scoped project linking."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status

from app.api.deps import (
    OrgAccessContext,
    get_org_context,
    get_repository_service,
    get_repository_sync_service,
    raise_for_github_api_error,
    require_org_role,
    verify_csrf,
)
from app.integrations.github import GitHubAPIError
from app.models.document import Document, DocumentStatus
from app.models.ingestion_job import IngestionJob, IngestionJobStatus
from app.models.membership import MembershipRole
from app.models.repository import RepositoryIndexStatus
from app.schemas.ingestion import (
    IngestionJobListResponse,
    IngestionJobResponse,
    RepositorySyncRequest,
    SyncedFileVersionResponse,
    SyncedRepositoryFileListResponse,
    SyncedRepositoryFileResponse,
)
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
from app.services.repository_sync_service import (
    RepositorySyncService,
    SyncConflictError,
    SyncIntegrationUnavailableError,
    SyncJobNotFoundError,
    SyncProjectNotFoundError,
    SyncRepositoryNotFoundError,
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


def _to_job_response(job: IngestionJob) -> IngestionJobResponse:
    return IngestionJobResponse.model_validate(job)


@project_repositories_router.post(
    "/{repo_id}/sync",
    response_model=IngestionJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf)],
    summary="Queue background GitHub repository synchronization",
)
def trigger_repository_sync(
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
    sync_service: Annotated[RepositorySyncService, Depends(get_repository_sync_service)],
    payload: Annotated[RepositorySyncRequest | None, Body()] = None,
) -> IngestionJobResponse:
    """Create a durable PostgreSQL sync job and enqueue background synchronization."""
    force = payload.force if payload is not None else False
    try:
        job = sync_service.trigger_repository_sync(
            ctx.organization,
            project_id,
            repo_id,
            actor_user_id=ctx.user.id,
            force=force,
        )
    except (SyncProjectNotFoundError, SyncRepositoryNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (SyncConflictError, SyncIntegrationUnavailableError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _to_job_response(job)


@project_repositories_router.get(
    "/{repo_id}/jobs",
    response_model=IngestionJobListResponse,
    summary="List synchronization job history for a repository",
)
def list_repository_sync_jobs(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    sync_service: Annotated[RepositorySyncService, Depends(get_repository_sync_service)],
    job_status: Annotated[IngestionJobStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IngestionJobListResponse:
    """List repository synchronization jobs scoped to org, project, and repository."""
    try:
        jobs, total = sync_service.list_repository_sync_jobs(
            ctx.organization,
            project_id,
            repo_id,
            status=job_status,
            limit=limit,
            offset=offset,
        )
    except (SyncProjectNotFoundError, SyncRepositoryNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return IngestionJobListResponse(
        items=[_to_job_response(item) for item in jobs],
        total=total,
        limit=limit,
        offset=offset,
    )


@project_repositories_router.get(
    "/{repo_id}/jobs/{job_id}",
    response_model=IngestionJobResponse,
    summary="Get synchronization job status for a repository",
)
def get_repository_sync_job(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    job_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    sync_service: Annotated[RepositorySyncService, Depends(get_repository_sync_service)],
) -> IngestionJobResponse:
    """Retrieve a single synchronization job strictly scoped to org, project, and repo."""
    try:
        job = sync_service.get_repository_sync_job(
            ctx.organization,
            project_id,
            repo_id,
            job_id,
        )
    except (SyncProjectNotFoundError, SyncRepositoryNotFoundError, SyncJobNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _to_job_response(job)


@project_repositories_router.get(
    "/{repo_id}/files",
    response_model=SyncedRepositoryFileListResponse,
    summary="List metadata for synced repository source files",
)
def list_synced_repository_files(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    sync_service: Annotated[RepositorySyncService, Depends(get_repository_sync_service)],
    file_status: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SyncedRepositoryFileListResponse:
    """List metadata and current version summaries for synced repository files."""
    try:
        rows, total = sync_service.list_synced_repository_files(
            ctx.organization,
            project_id,
            repo_id,
            status=file_status,
            search=search,
            limit=limit,
            offset=offset,
        )
    except (SyncProjectNotFoundError, SyncRepositoryNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    items: list[SyncedRepositoryFileResponse] = []
    for doc_obj, ver_obj in rows:
        assert isinstance(doc_obj, Document)
        version_dto = (
            SyncedFileVersionResponse.model_validate(ver_obj) if ver_obj is not None else None
        )
        items.append(
            SyncedRepositoryFileResponse(
                id=doc_obj.id,
                organization_id=doc_obj.organization_id,
                project_id=doc_obj.project_id,
                repository_id=doc_obj.repository_id or repo_id,
                file_path=doc_obj.file_path,
                title=doc_obj.title,
                mime_type=doc_obj.mime_type,
                language=doc_obj.language,
                status=DocumentStatus(doc_obj.status),
                last_commit_sha=doc_obj.last_commit_sha,
                error_code=doc_obj.error_code,
                error_message=doc_obj.error_message,
                created_at=doc_obj.created_at,
                updated_at=doc_obj.updated_at,
                current_version=version_dto,
            )
        )
    return SyncedRepositoryFileListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )
