"""Organization and Membership management HTTP routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Response, status

from app.api.deps import (
    OrgAccessContext,
    get_current_user,
    get_membership_service,
    get_org_context,
    get_organization_service,
    require_org_role,
    verify_csrf,
)
from app.models.membership import MembershipRole
from app.models.user import User
from app.schemas.organization import (
    MemberAddRequest,
    MemberRoleUpdateRequest,
    OrganizationCreateRequest,
    OrganizationDeleteRequest,
    OrganizationDetailResponse,
    OrganizationMemberResponse,
    OrganizationSummaryResponse,
    OrganizationUpdateRequest,
    OwnershipTransferRequest,
)
from app.services.membership_service import (
    DuplicateMembershipError,
    InvalidMembershipActionError,
    LastOwnerError,
    MembershipPermissionError,
    MembershipService,
    MembershipTargetNotFoundError,
)
from app.services.organization_service import (
    OrganizationDeleteConfirmationError,
    OrganizationService,
    OrganizationSlugConflictError,
)

router = APIRouter(prefix="/organizations", tags=["organizations"])


@router.get(
    "",
    response_model=list[OrganizationSummaryResponse],
    summary="List organizations for the authenticated user",
)
def list_organizations(
    current_user: Annotated[User, Depends(get_current_user)],
    org_service: Annotated[OrganizationService, Depends(get_organization_service)],
) -> list[OrganizationSummaryResponse]:
    """Return all organizations the caller belongs to with role and project counts."""
    return org_service.list_for_user(current_user)


@router.post(
    "",
    response_model=OrganizationDetailResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf)],
    summary="Create a new organization",
)
def create_organization(
    payload: OrganizationCreateRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    org_service: Annotated[OrganizationService, Depends(get_organization_service)],
) -> OrganizationDetailResponse:
    """Create a new organization and assign the creator as its owner."""
    try:
        return org_service.create(current_user, payload)
    except OrganizationSlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get(
    "/{org_id}",
    response_model=OrganizationDetailResponse,
    summary="Get organization details",
)
def get_organization(
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    org_service: Annotated[OrganizationService, Depends(get_organization_service)],
) -> OrganizationDetailResponse:
    """Return details for an organization the caller belongs to."""
    return org_service.get_detail(ctx.organization, ctx.membership)


@router.patch(
    "/{org_id}",
    response_model=OrganizationDetailResponse,
    dependencies=[Depends(verify_csrf)],
    summary="Update organization settings",
)
def update_organization(
    payload: OrganizationUpdateRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    org_service: Annotated[OrganizationService, Depends(get_organization_service)],
) -> OrganizationDetailResponse:
    """Update organization name or slug (owner or admin only)."""
    try:
        return org_service.update(ctx.organization, ctx.membership, payload)
    except OrganizationSlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.delete(
    "/{org_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_csrf)],
    summary="Permanently delete an organization",
)
def delete_organization(
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER)),
    ],
    org_service: Annotated[OrganizationService, Depends(get_organization_service)],
    payload: Annotated[OrganizationDeleteRequest, Body(...)],
) -> Response:
    """Delete an organization after exact slug confirmation (owner only)."""
    try:
        org_service.delete(ctx.organization, ctx.user, payload)
    except OrganizationDeleteConfirmationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{org_id}/members",
    response_model=list[OrganizationMemberResponse],
    summary="List organization members",
)
def list_members(
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    membership_service: Annotated[MembershipService, Depends(get_membership_service)],
) -> list[OrganizationMemberResponse]:
    """List all members and roles inside an accessible organization."""
    return membership_service.list_members(ctx.organization.id)


@router.post(
    "/{org_id}/members",
    response_model=OrganizationMemberResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf)],
    summary="Add an existing registered user to the organization",
)
def add_member(
    payload: MemberAddRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    membership_service: Annotated[MembershipService, Depends(get_membership_service)],
) -> OrganizationMemberResponse:
    """Add a registered OpsPilot user by email respecting admin/owner role limits."""
    try:
        return membership_service.add_member(
            organization=ctx.organization,
            actor_membership=ctx.membership,
            payload=payload,
        )
    except MembershipPermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except MembershipTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DuplicateMembershipError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except InvalidMembershipActionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.patch(
    "/{org_id}/members/{user_id}",
    response_model=OrganizationMemberResponse,
    dependencies=[Depends(verify_csrf)],
    summary="Update an organization member's role",
)
def update_member_role(
    user_id: uuid.UUID,
    payload: MemberRoleUpdateRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    membership_service: Annotated[MembershipService, Depends(get_membership_service)],
) -> OrganizationMemberResponse:
    """Update a member's role enforcing anti-escalation and last-owner protection."""
    try:
        return membership_service.update_role(
            organization=ctx.organization,
            actor_membership=ctx.membership,
            target_user_id=user_id,
            payload=payload,
        )
    except MembershipPermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except MembershipTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except LastOwnerError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.delete(
    "/{org_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_csrf)],
    summary="Remove a member or leave the organization",
)
def remove_member(
    user_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    membership_service: Annotated[MembershipService, Depends(get_membership_service)],
) -> Response:
    """Remove a member (owner/admin) or leave the organization (self)."""
    try:
        membership_service.remove_member(
            organization=ctx.organization,
            actor=ctx.user,
            actor_membership=ctx.membership,
            target_user_id=user_id,
        )
    except MembershipPermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except MembershipTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except LastOwnerError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{org_id}/transfer-ownership",
    response_model=list[OrganizationMemberResponse],
    dependencies=[Depends(verify_csrf)],
    summary="Transfer organization ownership to another member",
)
def transfer_ownership(
    payload: OwnershipTransferRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER)),
    ],
    membership_service: Annotated[MembershipService, Depends(get_membership_service)],
) -> list[OrganizationMemberResponse]:
    """Atomically promote another member to owner and demote the current owner."""
    try:
        return membership_service.transfer_ownership(
            organization=ctx.organization,
            actor_membership=ctx.membership,
            payload=payload,
        )
    except MembershipTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidMembershipActionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
