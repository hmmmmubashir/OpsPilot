"""HTTP routes for organization-scoped GitHub App integrations and callbacks."""

import uuid
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import RedirectResponse

from app.api.deps import (
    OrgAccessContext,
    get_current_user,
    get_integration_service,
    get_org_context,
    require_org_role,
    verify_csrf,
)
from app.core.config import Settings, get_settings
from app.integrations.github import (
    GitHubAPIError,
    GitHubInstallationRevokedError,
    GitHubInstallationSuspendedError,
    GitHubInsufficientPermissionsError,
    GitHubRateLimitError,
)
from app.models.membership import MembershipRole
from app.models.user import User
from app.schemas.integration import GitHubAuthorizeResponse, IntegrationResponse
from app.services.integration_service import (
    GitHubOAuthCancelledError,
    GitHubPendingApprovalError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationService,
    InvalidOAuthStateError,
    OAuthPermissionDeniedError,
)

org_integrations_router = APIRouter(
    prefix="/organizations/{org_id}/integrations",
    tags=["integrations"],
)
github_callbacks_router = APIRouter(
    prefix="/integrations/github",
    tags=["integrations"],
)

_CALLBACK_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
}


def _frontend_redirect(
    settings: Settings,
    params: dict[str, str],
) -> RedirectResponse:
    """Redirect back to the frontend Integrations page with no-store & no-referrer headers."""
    base = settings.frontend_base_url.rstrip("/")
    query = urlencode(params)
    return RedirectResponse(
        url=f"{base}/integrations?{query}",
        status_code=status.HTTP_302_FOUND,
        headers=_CALLBACK_SECURITY_HEADERS,
    )


def _raise_for_github_api_error(exc: GitHubAPIError) -> None:
    """Convert upstream GitHubAPIError into sanitized FastAPI HTTPException."""
    headers = (
        {"Retry-After": str(exc.retry_after_seconds)}
        if isinstance(exc, GitHubRateLimitError)
        else None
    )
    raise HTTPException(
        status_code=exc.http_status,
        detail={"code": exc.code, "message": str(exc)},
        headers=headers,
    ) from exc


@org_integrations_router.post(
    "/github/authorize",
    response_model=GitHubAuthorizeResponse,
    dependencies=[Depends(verify_csrf)],
    summary="Start two-stage GitHub App installation flow",
)
def authorize_github_app(
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    integration_service: Annotated[IntegrationService, Depends(get_integration_service)],
) -> GitHubAuthorizeResponse:
    """Generate single-use Stage 1 state and return the GitHub App installation URL."""
    try:
        authorize_url = integration_service.start_github_installation(
            ctx.organization,
            ctx.user,
        )
        return GitHubAuthorizeResponse(authorize_url=authorize_url)
    except GitHubAPIError as exc:
        _raise_for_github_api_error(exc)
        raise  # pragma: no cover
    except IntegrationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@github_callbacks_router.get(
    "/installation-callback",
    summary="Stage 1 GitHub App setup callback redirecting to PKCE OAuth authorization",
)
def github_installation_callback(
    current_user: Annotated[User, Depends(get_current_user)],
    integration_service: Annotated[IntegrationService, Depends(get_integration_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    installation_id: Annotated[int | None, Query()] = None,
    setup_action: Annotated[str | None, Query()] = None,
    state: Annotated[str | None, Query()] = None,
) -> RedirectResponse:
    """Validate installation state/permissions and initiate Stage 2 OAuth PKCE redirect."""
    try:
        oauth_url = integration_service.handle_installation_callback(
            current_user=current_user,
            state=state,
            installation_id=installation_id,
            setup_action=setup_action,
        )
        return RedirectResponse(
            url=oauth_url,
            status_code=status.HTTP_302_FOUND,
            headers=_CALLBACK_SECURITY_HEADERS,
        )
    except GitHubPendingApprovalError:
        return _frontend_redirect(
            settings,
            {"github": "pending_approval"},
        )
    except (InvalidOAuthStateError, OAuthPermissionDeniedError) as exc:
        return _frontend_redirect(
            settings,
            {"github": "error", "reason": type(exc).__name__},
        )
    except (GitHubAPIError, IntegrationError):
        return _frontend_redirect(
            settings,
            {"github": "error", "reason": "installation_callback_failed"},
        )


@github_callbacks_router.get(
    "/oauth-callback",
    summary="Stage 2 GitHub OAuth PKCE callback verifying installation ownership",
)
def github_oauth_callback(
    current_user: Annotated[User, Depends(get_current_user)],
    integration_service: Annotated[IntegrationService, Depends(get_integration_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    code: Annotated[str | None, Query()] = None,
    state: Annotated[str | None, Query()] = None,
    error: Annotated[str | None, Query()] = None,
) -> RedirectResponse:
    """Exchange PKCE code, verify user access to installation, and persist integration."""
    try:
        result = integration_service.handle_oauth_callback(
            current_user=current_user,
            state=state,
            code=code,
            error=error,
        )
        return _frontend_redirect(
            settings,
            {"github": "connected", "integration_id": str(result.id)},
        )
    except GitHubOAuthCancelledError:
        return _frontend_redirect(
            settings,
            {"github": "cancelled"},
        )
    except GitHubInstallationSuspendedError:
        return _frontend_redirect(
            settings,
            {"github": "error", "reason": "installation_suspended"},
        )
    except GitHubInsufficientPermissionsError:
        return _frontend_redirect(
            settings,
            {"github": "error", "reason": "insufficient_permissions"},
        )
    except (InvalidOAuthStateError, OAuthPermissionDeniedError) as exc:
        return _frontend_redirect(
            settings,
            {"github": "error", "reason": type(exc).__name__},
        )
    except (GitHubAPIError, IntegrationError):
        return _frontend_redirect(
            settings,
            {"github": "error", "reason": "oauth_callback_failed"},
        )


@org_integrations_router.get(
    "",
    response_model=list[IntegrationResponse],
    summary="List organization GitHub App installations",
)
def list_integrations(
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    integration_service: Annotated[IntegrationService, Depends(get_integration_service)],
) -> list[IntegrationResponse]:
    """List all GitHub App installations linked to the organization."""
    return integration_service.list_integrations(ctx.organization)


@org_integrations_router.post(
    "/{integration_id}/refresh",
    response_model=IntegrationResponse,
    dependencies=[Depends(verify_csrf)],
    summary="Re-validate a GitHub App installation against GitHub",
)
def refresh_integration(
    integration_id: uuid.UUID,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    integration_service: Annotated[IntegrationService, Depends(get_integration_service)],
) -> IntegrationResponse:
    """Refresh GitHub App installation metadata, status, and permissions."""
    try:
        return integration_service.refresh_integration(ctx.organization, integration_id)
    except IntegrationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (GitHubInstallationRevokedError, GitHubInstallationSuspendedError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except GitHubAPIError as exc:
        _raise_for_github_api_error(exc)


@org_integrations_router.delete(
    "/{integration_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_csrf)],
    summary="Disconnect a GitHub App installation",
)
def disconnect_integration(
    integration_id: uuid.UUID,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    integration_service: Annotated[IntegrationService, Depends(get_integration_service)],
) -> Response:
    """Disconnect an integration while keeping project repository links intact."""
    try:
        integration_service.disconnect_integration(ctx.organization, integration_id)
    except IntegrationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
