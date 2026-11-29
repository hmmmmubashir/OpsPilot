"""FastAPI dependencies for authentication, CSRF protection, and rate limiting."""

import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.rate_limit import RateLimitExceededError, get_rate_limiter
from app.core.security import (
    TokenValidationError,
    decode_access_token,
    verify_csrf_tokens,
)
from app.db.session import get_db
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services.auth_service import AuthService


def get_auth_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthService:
    """Provide an AuthService instance scoped to the current request session."""
    return AuthService(db=db, settings=settings)


def verify_csrf(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Enforce HMAC-signed double-submit CSRF validation on state-changing requests."""
    cookie_token = request.cookies.get(settings.auth_csrf_cookie_name)
    header_token = request.headers.get(settings.auth_csrf_header_name)
    if not verify_csrf_tokens(cookie_token, header_token, settings):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF validation failed.",
        )


def _client_identifier(request: Request) -> str:
    """Extract a stable client IP identifier for local rate limiting."""
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit_login(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Apply Redis-backed rate limiting to login attempts."""
    limiter = get_rate_limiter(settings)
    if limiter is None:
        return
    try:
        limiter.check(
            scope="auth_login",
            identifier=_client_identifier(request),
            limit=settings.auth_login_rate_limit,
            window_seconds=settings.auth_rate_limit_window_seconds,
        )
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc


def rate_limit_register(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Apply Redis-backed rate limiting to registration attempts."""
    limiter = get_rate_limiter(settings)
    if limiter is None:
        return
    try:
        limiter.check(
            scope="auth_register",
            identifier=_client_identifier(request),
            limit=settings.auth_register_rate_limit,
            window_seconds=settings.auth_rate_limit_window_seconds,
        )
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc


def get_current_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> User:
    """Authenticate the current user from the HttpOnly access token cookie."""
    access_token = request.cookies.get(settings.auth_access_cookie_name)
    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    try:
        user_id: uuid.UUID = decode_access_token(access_token, settings)
    except TokenValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
        ) from exc

    user = UserRepository(db).get_by_id_with_memberships(user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user not found.",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive.",
        )
    return user
