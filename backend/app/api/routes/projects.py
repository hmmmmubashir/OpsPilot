"""Tenant-scoped Project CRUD HTTP routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.api.deps import (
    OrgAccessContext,
    get_org_context,
    get_project_service,
    require_org_role,
    verify_csrf,
)
from app.models.membership import MembershipRole
from app.models.project import ProjectStatus
from app.schemas.project import (
    ProjectCreateRequest,
    ProjectListResponse,
    ProjectResponse,
    ProjectUpdateRequest,
)
from app.services.project_service import (
    ProjectNotFoundError,
    ProjectService,
    ProjectSlugConflictError,
)

router = APIRouter(prefix="/organizations/{org_id}/projects", tags=["projects"])


@router.get(
    "",
    response_model=ProjectListResponse,
    summary="List projects in an organization",
)
def list_projects(
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    project_service: Annotated[ProjectService, Depends(get_project_service)],
    project_status: Annotated[ProjectStatus | None, Query(alias="status")] = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProjectListResponse:
    """List organization projects with optional status filter, name search, and pagination."""
    return project_service.list_projects(
        ctx.organization,
        status=project_status,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf)],
    summary="Create a project inside an organization",
)
def create_project(
    payload: ProjectCreateRequest,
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
    project_service: Annotated[ProjectService, Depends(get_project_service)],
) -> ProjectResponse:
    """Create a project inside the organization (owner, admin, or member)."""
    try:
        return project_service.create_project(
            ctx.organization,
            payload,
            actor_user_id=ctx.user.id,
        )
    except ProjectSlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get(
    "/{project_id}",
    response_model=ProjectResponse,
    summary="Get project details",
)
def get_project(
    project_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    project_service: Annotated[ProjectService, Depends(get_project_service)],
) -> ProjectResponse:
    """Retrieve a project strictly scoped by (organization_id, project_id)."""
    try:
        return project_service.get_project(ctx.organization, project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    dependencies=[Depends(verify_csrf)],
    summary="Update or archive a project",
)
def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdateRequest,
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
    project_service: Annotated[ProjectService, Depends(get_project_service)],
) -> ProjectResponse:
    """Update a project strictly scoped by (organization_id, project_id)."""
    try:
        return project_service.update_project(
            ctx.organization,
            project_id,
            payload,
            actor_user_id=ctx.user.id,
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProjectSlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_csrf)],
    summary="Delete a project",
)
def delete_project(
    project_id: uuid.UUID,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    project_service: Annotated[ProjectService, Depends(get_project_service)],
) -> Response:
    """Permanently delete a project scoped by (organization_id, project_id) (owner/admin)."""
    try:
        project_service.delete_project(
            ctx.organization,
            project_id,
            actor_user_id=ctx.user.id,
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
