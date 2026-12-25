"""FastAPI dependencies for authentication, CSRF protection, rate limiting, and org RBAC."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from celery import Celery
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.ai.rag.embeddings import EmbeddingProvider
from app.core.config import Settings, get_settings
from app.core.rate_limit import RateLimitExceededError, get_rate_limiter
from app.core.security import (
    TokenValidationError,
    decode_access_token,
    verify_csrf_tokens,
)
from app.db.session import get_db
from app.integrations.github import GitHubAPIError, GitHubAppClient, GitHubRateLimitError
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.user import User
from app.repositories.membership_repository import MembershipRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.user_repository import UserRepository
from app.services.approval_service import ApprovalService
from app.services.auth_service import AuthService
from app.services.code_analysis_service import CodeAnalysisService
from app.services.document_service import DocumentService
from app.services.execution_service import ActionExecutionService
from app.services.github_token_service import GitHubTokenService
from app.services.integration_service import IntegrationService
from app.services.investigation_service import InvestigationService
from app.services.knowledge_indexing_service import KnowledgeIndexingService
from app.services.mcp_token_service import MCPTokenService
from app.services.membership_service import MembershipService
from app.services.organization_service import OrganizationService
from app.services.project_service import ProjectService
from app.services.repository_service import RepositoryService
from app.services.repository_sync_service import RepositorySyncService
from app.services.retrieval_service import RetrievalService
from app.storage import BlobStorageBackend, LocalBlobStorage
from app.workers.celery_app import create_celery_app


@dataclass(frozen=True)
class OrgAccessContext:
    """Verified organization and caller membership injected by RBAC dependencies."""

    organization: Organization
    membership: Membership
    role: MembershipRole
    user: User


def get_auth_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthService:
    """Provide an AuthService instance scoped to the current request session."""
    return AuthService(db=db, settings=settings)


def get_blob_storage(
    settings: Annotated[Settings, Depends(get_settings)],
) -> BlobStorageBackend:
    """Provide the configured tenant-safe BlobStorageBackend."""
    return LocalBlobStorage(settings.resolved_storage_root)


def get_organization_service(
    db: Annotated[Session, Depends(get_db)],
    storage: Annotated[BlobStorageBackend, Depends(get_blob_storage)],
) -> OrganizationService:
    """Provide an OrganizationService instance scoped to the current request session."""
    return OrganizationService(db=db, storage=storage)


def get_membership_service(
    db: Annotated[Session, Depends(get_db)],
) -> MembershipService:
    """Provide a MembershipService instance scoped to the current request session."""
    return MembershipService(db=db)


def get_project_service(
    db: Annotated[Session, Depends(get_db)],
    storage: Annotated[BlobStorageBackend, Depends(get_blob_storage)],
) -> ProjectService:
    """Provide a ProjectService instance scoped to the current request session."""
    return ProjectService(db=db, storage=storage)


def get_github_client(
    settings: Annotated[Settings, Depends(get_settings)],
) -> GitHubAppClient:
    """Provide a read-only GitHubAppClient configured from backend settings."""
    return GitHubAppClient(settings=settings)


def get_github_redis_client(
    settings: Annotated[Settings, Depends(get_settings)],
) -> object:
    """Provide a Redis client for GitHub App OAuth states and encrypted token caching."""
    from redis import Redis

    return Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


def get_github_token_service(
    settings: Annotated[Settings, Depends(get_settings)],
    github_client: Annotated[GitHubAppClient, Depends(get_github_client)],
    redis_client: Annotated[object, Depends(get_github_redis_client)],
) -> GitHubTokenService:
    """Provide a GitHubTokenService wired to settings, client, and optional Redis cache."""
    from redis import Redis

    resolved_redis = redis_client if isinstance(redis_client, Redis) else None
    return GitHubTokenService(
        settings=settings,
        github_client=github_client,
        redis_client=resolved_redis,
    )


def get_integration_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    github_client: Annotated[GitHubAppClient, Depends(get_github_client)],
    redis_client: Annotated[object, Depends(get_github_redis_client)],
    token_service: Annotated[GitHubTokenService, Depends(get_github_token_service)],
) -> IntegrationService:
    """Provide an IntegrationService wired to DB, Redis, and GitHubAppClient."""
    from redis import Redis

    resolved_redis = redis_client if isinstance(redis_client, Redis) else None
    return IntegrationService(
        db=db,
        settings=settings,
        github_client=github_client,
        redis_client=resolved_redis,
        token_service=token_service,
    )


def get_repository_service(
    db: Annotated[Session, Depends(get_db)],
    github_client: Annotated[GitHubAppClient, Depends(get_github_client)],
    token_service: Annotated[GitHubTokenService, Depends(get_github_token_service)],
) -> RepositoryService:
    """Provide a RepositoryService wired to DB, GitHubAppClient, and token service."""
    return RepositoryService(
        db=db,
        github_client=github_client,
        token_service=token_service,
    )


def get_celery_client(
    settings: Annotated[Settings, Depends(get_settings)],
) -> Celery:
    """Provide a Celery client configured for durable ingestion task dispatch."""
    return create_celery_app(settings)


def get_repository_sync_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    github_client: Annotated[GitHubAppClient, Depends(get_github_client)],
    token_service: Annotated[GitHubTokenService, Depends(get_github_token_service)],
    celery_client: Annotated[Celery, Depends(get_celery_client)],
) -> RepositorySyncService:
    """Provide a RepositorySyncService wired to PostgreSQL, GitHubAppClient, and Celery."""
    return RepositorySyncService(
        db=db,
        settings=settings,
        github_client=github_client,
        token_service=token_service,
        celery_client=celery_client,
    )


def get_document_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    storage: Annotated[BlobStorageBackend, Depends(get_blob_storage)],
    celery_client: Annotated[Celery, Depends(get_celery_client)],
) -> DocumentService:
    """Provide a DocumentService wired to DB, BlobStorageBackend, and Celery."""
    return DocumentService(
        db=db,
        settings=settings,
        storage=storage,
        celery_client=celery_client,
    )


def get_knowledge_indexing_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    celery_client: Annotated[Celery, Depends(get_celery_client)],
) -> KnowledgeIndexingService:
    """Provide a KnowledgeIndexingService wired to PostgreSQL and Celery."""
    return KnowledgeIndexingService(
        db=db,
        settings=settings,
        celery_client=celery_client,
    )


def get_mcp_token_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MCPTokenService:
    """Provide an MCPTokenService wired to DB and application settings."""
    return MCPTokenService(db=db, settings=settings)


def get_code_analysis_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    celery_client: Annotated[Celery, Depends(get_celery_client)],
) -> CodeAnalysisService:
    """Provide a CodeAnalysisService wired to PostgreSQL and Celery."""
    return CodeAnalysisService(
        db=db,
        settings=settings,
        celery_client=celery_client,
    )


def get_retrieval_embedding_provider(
    settings: Annotated[Settings, Depends(get_settings)],
) -> EmbeddingProvider | None:
    """Return optional overridden EmbeddingProvider; default None avoids hidden fallback."""
    _ = settings
    return None


def get_retrieval_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    embedding_provider: Annotated[
        EmbeddingProvider | None, Depends(get_retrieval_embedding_provider)
    ],
) -> RetrievalService:
    """Provide a RetrievalService wired to PostgreSQL/pgvector and optional test provider."""
    return RetrievalService(
        db=db,
        settings=settings,
        embedding_provider=embedding_provider,
    )


def get_investigation_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    celery_client: Annotated[Celery, Depends(get_celery_client)],
) -> InvestigationService:
    """Provide an InvestigationService wired to PostgreSQL and Celery."""
    return InvestigationService(
        db=db,
        settings=settings,
        celery_client=celery_client,
    )


def get_approval_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApprovalService:
    """Provide an ApprovalService scoped to the current DB session and settings."""
    return ApprovalService(db=db, settings=settings)


def get_execution_service(
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    celery_client: Annotated[Celery, Depends(get_celery_client)],
) -> ActionExecutionService:
    """Provide an ActionExecutionService wired to PostgreSQL and Celery."""
    return ActionExecutionService(
        db=db,
        settings=settings,
        celery_client=celery_client,
    )


def raise_for_github_api_error(exc: GitHubAPIError) -> None:
    """Convert an upstream GitHubAPIError into a sanitized FastAPI HTTPException."""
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


def _enforce_rate_limit(
    request: Request,
    settings: Settings,
    *,
    scope: str,
    limit: int,
    window_seconds: int,
) -> None:
    limiter = get_rate_limiter(settings)
    if limiter is None:
        return
    try:
        limiter.check(
            scope=scope,
            identifier=_client_identifier(request),
            limit=limit,
            window_seconds=window_seconds,
        )
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc


def rate_limit_login(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Apply Redis-backed rate limiting to login attempts."""
    _enforce_rate_limit(
        request,
        settings,
        scope="auth_login",
        limit=settings.auth_login_rate_limit,
        window_seconds=settings.auth_rate_limit_window_seconds,
    )


def rate_limit_register(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Apply Redis-backed rate limiting to registration attempts."""
    _enforce_rate_limit(
        request,
        settings,
        scope="auth_register",
        limit=settings.auth_register_rate_limit,
        window_seconds=settings.auth_rate_limit_window_seconds,
    )


def rate_limit_knowledge_search(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Apply Redis-backed rate limiting to interactive hybrid retrieval searches."""
    _enforce_rate_limit(
        request,
        settings,
        scope="knowledge_search",
        limit=settings.ai_retrieval_rate_limit,
        window_seconds=settings.ai_retrieval_rate_limit_window_seconds,
    )


def rate_limit_investigation(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Apply Redis-backed rate limiting to AI investigation starts and retries."""
    _enforce_rate_limit(
        request,
        settings,
        scope="investigation_start",
        limit=settings.investigation_rate_limit,
        window_seconds=settings.investigation_rate_limit_window_seconds,
    )


def rate_limit_mcp_tokens(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Apply Redis-backed rate limiting to personal MCP credential mutations."""
    _enforce_rate_limit(
        request,
        settings,
        scope="mcp_token_manage",
        limit=settings.mcp_token_rate_limit,
        window_seconds=settings.mcp_token_rate_limit_window_seconds,
    )


def rate_limit_approvals(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Apply Redis-backed rate limiting to action proposal mutations."""
    _enforce_rate_limit(
        request,
        settings,
        scope="approval_manage",
        limit=settings.approval_rate_limit,
        window_seconds=settings.approval_rate_limit_window_seconds,
    )


def rate_limit_action_executions(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Apply dedicated Redis-backed rate limiting to controlled action executions."""
    _enforce_rate_limit(
        request,
        settings,
        scope="action_execution_manage",
        limit=settings.execution_rate_limit,
        window_seconds=settings.execution_rate_limit_window_seconds,
    )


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

    user = UserRepository(db).get_by_id(user_id)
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


def get_org_context(
    org_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> OrgAccessContext:
    """Verify the organization exists and the current user holds a membership.

    Returns 404 for both missing organizations and organizations the user does
    not belong to, preventing cross-tenant UUID enumeration.
    """
    organization = OrganizationRepository(db).get_by_id(org_id)
    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found.",
        )

    membership = MembershipRepository(db).get_membership(org_id, current_user.id)
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found.",
        )

    return OrgAccessContext(
        organization=organization,
        membership=membership,
        role=MembershipRole(membership.role),
        user=current_user,
    )


def require_org_role(*allowed_roles: MembershipRole) -> Callable[..., OrgAccessContext]:
    """Build a dependency requiring the caller to hold one of the allowed org roles."""

    def _dependency(
        ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    ) -> OrgAccessContext:
        if ctx.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions in this organization.",
            )
        return ctx

    return _dependency
