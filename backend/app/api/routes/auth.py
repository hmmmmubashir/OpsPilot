"""Authentication HTTP routes using HttpOnly cookies and CSRF protection."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_auth_service,
    get_current_user,
    rate_limit_login,
    rate_limit_register,
    verify_csrf,
)
from app.core.config import Settings, get_settings
from app.core.security import generate_csrf_token, verify_csrf_tokens
from app.db.session import get_db
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    AuthenticatedUserResponse,
    AuthStatusResponse,
    CsrfTokenResponse,
    LoginRequest,
    RegisterRequest,
)
from app.services.auth_service import (
    AuthService,
    EmailAlreadyExistsError,
    InactiveUserError,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    to_authenticated_user_response,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_auth_cookies(
    response: Response,
    settings: Settings,
    *,
    access_token: str,
    refresh_token: str | None,
    csrf_token: str,
) -> None:
    """Attach HttpOnly access/refresh cookies and readable CSRF cookie."""
    response.set_cookie(
        key=settings.auth_access_cookie_name,
        value=access_token,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        max_age=settings.auth_access_token_expire_minutes * 60,
        path="/",
    )
    if refresh_token is not None:
        response.set_cookie(
            key=settings.auth_refresh_cookie_name,
            value=refresh_token,
            httponly=True,
            secure=settings.auth_cookie_secure,
            samesite=settings.auth_cookie_samesite,
            max_age=settings.auth_refresh_token_expire_days * 24 * 60 * 60,
            path=f"{settings.api_v1_prefix}/auth",
        )
    response.set_cookie(
        key=settings.auth_csrf_cookie_name,
        value=csrf_token,
        httponly=False,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        max_age=settings.auth_refresh_token_expire_days * 24 * 60 * 60,
        path="/",
    )


def _clear_auth_cookies(response: Response, settings: Settings) -> None:
    """Delete access, refresh, and CSRF cookies from the client."""
    response.delete_cookie(
        key=settings.auth_access_cookie_name,
        path="/",
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
    )
    response.delete_cookie(
        key=settings.auth_refresh_cookie_name,
        path=f"{settings.api_v1_prefix}/auth",
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
    )
    response.delete_cookie(
        key=settings.auth_csrf_cookie_name,
        path="/",
        httponly=False,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
    )


@router.get(
    "/csrf",
    response_model=CsrfTokenResponse,
    summary="Issue or retrieve CSRF token",
)
def get_csrf_token(
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> CsrfTokenResponse:
    """Set and return an HMAC-signed CSRF cookie for double-submit validation."""
    existing = request.cookies.get(settings.auth_csrf_cookie_name)
    token = (
        existing
        if existing and verify_csrf_tokens(existing, existing, settings)
        else generate_csrf_token(settings)
    )
    response.set_cookie(
        key=settings.auth_csrf_cookie_name,
        value=token,
        httponly=False,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        max_age=settings.auth_refresh_token_expire_days * 24 * 60 * 60,
        path="/",
    )
    return CsrfTokenResponse(csrf_token=token)


@router.post(
    "/register",
    response_model=AuthenticatedUserResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_register)],
    summary="Register a new user and initial workspace",
)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthenticatedUserResponse:
    """Create a user, default organization, and 'owner' membership, then issue cookies."""
    try:
        result = auth_service.register(
            payload,
            user_agent=request.headers.get("user-agent"),
            ip_address=request.client.host if request.client else None,
        )
    except EmailAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    _set_auth_cookies(
        response,
        settings,
        access_token=result.access_token,
        refresh_token=result.refresh_token,
        csrf_token=generate_csrf_token(settings),
    )
    return result.user


@router.post(
    "/login",
    response_model=AuthenticatedUserResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_login)],
    summary="Authenticate with email and password",
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthenticatedUserResponse:
    """Verify credentials and set HttpOnly access and refresh cookies."""
    try:
        result = auth_service.login(
            payload,
            user_agent=request.headers.get("user-agent"),
            ip_address=request.client.host if request.client else None,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    except InactiveUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    _set_auth_cookies(
        response,
        settings,
        access_token=result.access_token,
        refresh_token=result.refresh_token,
        csrf_token=generate_csrf_token(settings),
    )
    return result.user


@router.post(
    "/refresh",
    response_model=AuthenticatedUserResponse,
    dependencies=[Depends(verify_csrf)],
    summary="Rotate refresh token and renew short-lived access cookie",
)
def refresh_session(
    request: Request,
    response: Response,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthenticatedUserResponse:
    """Rotate refresh token (with reuse detection and short multi-tab grace window)."""
    raw_refresh = request.cookies.get(settings.auth_refresh_cookie_name)
    try:
        result = auth_service.refresh_session(
            raw_refresh,
            user_agent=request.headers.get("user-agent"),
            ip_address=request.client.host if request.client else None,
        )
    except InvalidRefreshTokenError as exc:
        _clear_auth_cookies(response, settings)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    except InactiveUserError as exc:
        _clear_auth_cookies(response, settings)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    csrf_token = request.cookies.get(settings.auth_csrf_cookie_name) or generate_csrf_token(
        settings
    )
    _set_auth_cookies(
        response,
        settings,
        access_token=result.access_token,
        refresh_token=result.refresh_token,
        csrf_token=csrf_token,
    )
    return result.user


@router.post(
    "/logout",
    response_model=AuthStatusResponse,
    dependencies=[Depends(verify_csrf)],
    summary="Revoke refresh token family and clear authentication cookies",
)
def logout(
    request: Request,
    response: Response,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthStatusResponse:
    """Invalidate the current refresh token family and clear browser cookies.

    Note: Already-issued stateless JWT access tokens cannot be centrally revoked
    without a denylist; their residual validity is bounded by the short 15-minute
    access token expiration.
    """
    raw_refresh = request.cookies.get(settings.auth_refresh_cookie_name)
    auth_service.logout(raw_refresh)
    _clear_auth_cookies(response, settings)
    return AuthStatusResponse(message="Logged out successfully.")


@router.get(
    "/me",
    response_model=AuthenticatedUserResponse,
    summary="Get current authenticated user and tenant memberships",
)
def get_me(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> AuthenticatedUserResponse:
    """Return the authenticated user's profile and organization memberships."""
    hydrated = UserRepository(db).get_by_id_with_memberships(current_user.id)
    return to_authenticated_user_response(hydrated or current_user)
