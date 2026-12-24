"""Tenant-scoped HTTP endpoints for managing personal project-scoped MCP credentials."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import (
    OrgAccessContext,
    get_mcp_token_service,
    get_org_context,
    rate_limit_mcp_tokens,
    verify_csrf,
)
from app.models.mcp_token import MCPToken
from app.schemas.mcp_token import (
    MCPTokenCreatedResponse,
    MCPTokenCreateRequest,
    MCPTokenListResponse,
    MCPTokenResponse,
)
from app.services.mcp_token_service import (
    MCPTokenNotFoundError,
    MCPTokenProjectNotFoundError,
    MCPTokenQuotaExceededError,
    MCPTokenService,
    MCPTokenValidationError,
)

mcp_tokens_router = APIRouter(
    prefix="/organizations/{org_id}/projects/{project_id}/mcp-tokens",
    tags=["mcp-tokens"],
)


def _to_token_response(token: MCPToken, *, now: datetime | None = None) -> MCPTokenResponse:
    current = now or datetime.now(UTC)
    expires_at = (
        token.expires_at
        if token.expires_at.tzinfo is not None
        else token.expires_at.replace(tzinfo=UTC)
    )
    is_active = token.revoked_at is None and expires_at > current
    return MCPTokenResponse(
        id=token.id,
        user_id=token.user_id,
        organization_id=token.organization_id,
        project_id=token.project_id,
        name=token.name,
        token_prefix=token.token_prefix,
        scopes=list(token.scopes_json or []),
        created_at=token.created_at,
        expires_at=token.expires_at,
        revoked_at=token.revoked_at,
        last_used_at=token.last_used_at,
        is_active=is_active,
    )


@mcp_tokens_router.get(
    "",
    response_model=MCPTokenListResponse,
    summary="List personal project-scoped MCP tokens owned by the authenticated user",
)
def list_mcp_tokens(
    project_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[MCPTokenService, Depends(get_mcp_token_service)],
) -> MCPTokenListResponse:
    """List metadata of personal MCP credentials owned by the caller for this project."""
    try:
        items = service.list_user_tokens(ctx.organization, project_id, ctx.user)
    except MCPTokenProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    now = datetime.now(UTC)
    return MCPTokenListResponse(
        items=[_to_token_response(item, now=now) for item in items],
        total=len(items),
    )


@mcp_tokens_router.post(
    "",
    response_model=MCPTokenCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_mcp_tokens)],
    summary="Create a new personal project-scoped read-only MCP token",
)
def create_mcp_token(
    project_id: uuid.UUID,
    payload: MCPTokenCreateRequest,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[MCPTokenService, Depends(get_mcp_token_service)],
) -> MCPTokenCreatedResponse:
    """Mint a read-only personal MCP credential scoped strictly to `(org_id, project_id)`."""
    try:
        record, raw_secret = service.create_token(
            ctx.organization,
            project_id,
            ctx.user,
            name=payload.name,
            expires_in_days=payload.expires_in_days,
            scopes=list(payload.scopes) if payload.scopes is not None else None,
        )
    except MCPTokenProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MCPTokenValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except MCPTokenQuotaExceededError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    base = _to_token_response(record)
    return MCPTokenCreatedResponse(
        **base.model_dump(),
        token=raw_secret,
    )


@mcp_tokens_router.delete(
    "/{token_id}",
    response_model=MCPTokenResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_mcp_tokens)],
    summary="Revoke a personal project-scoped MCP token owned by the authenticated user",
)
def revoke_mcp_token(
    project_id: uuid.UUID,
    token_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[MCPTokenService, Depends(get_mcp_token_service)],
) -> MCPTokenResponse:
    """Revoke one of the caller's own MCP credentials inside this project."""
    try:
        token = service.revoke_token(ctx.organization, project_id, token_id, ctx.user)
    except (MCPTokenProjectNotFoundError, MCPTokenNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _to_token_response(token)
