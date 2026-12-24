"""Business workflows for scoped personal read-only MCP token management."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import generate_mcp_token, hash_mcp_token
from app.models.mcp_token import ALLOWED_MCP_READ_SCOPES, MCPToken
from app.models.organization import Organization
from app.models.project import Project
from app.models.user import User
from app.repositories.mcp_token_repository import MCPTokenRepository
from app.repositories.project_repository import ProjectRepository


class MCPTokenServiceError(Exception):
    """Base error for MCP credential management operations."""


class MCPTokenProjectNotFoundError(MCPTokenServiceError):
    """Raised when the target project does not exist in the caller's organization."""


class MCPTokenNotFoundError(MCPTokenServiceError):
    """Raised when the requested personal MCP token does not exist for the caller."""


class MCPTokenValidationError(MCPTokenServiceError):
    """Raised when token TTL, label, or requested scopes are invalid."""


class MCPTokenQuotaExceededError(MCPTokenServiceError):
    """Raised when a user exceeds the active MCP token limit for a project."""


class MCPTokenService:
    """Orchestrates creation, listing, and revocation of personal project MCP tokens."""

    def __init__(self, db: Session, *, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._projects = ProjectRepository(db)
        self._tokens = MCPTokenRepository(db)

    def _ensure_project(self, organization: Organization, project_id: uuid.UUID) -> Project:
        project = self._projects.get_by_id(
            organization_id=organization.id,
            project_id=project_id,
        )
        if project is None:
            raise MCPTokenProjectNotFoundError("Project not found.")
        return project

    def _normalize_scopes(self, scopes: list[str] | None) -> list[str]:
        if scopes is None or len(scopes) == 0:
            return list(ALLOWED_MCP_READ_SCOPES)
        normalized: list[str] = []
        allowed_set = set(ALLOWED_MCP_READ_SCOPES)
        for item in scopes:
            clean = item.strip()
            if clean not in allowed_set:
                raise MCPTokenValidationError(
                    f"Unsupported MCP scope '{clean}'. Only read-only scopes are permitted."
                )
            if clean not in normalized:
                normalized.append(clean)
        return normalized

    def list_user_tokens(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        user: User,
    ) -> list[MCPToken]:
        """List all personal MCP tokens belonging strictly to `user` in this project."""
        self._ensure_project(organization, project_id)
        return self._tokens.list_for_user_project(
            user_id=user.id,
            organization_id=organization.id,
            project_id=project_id,
        )

    def create_token(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        user: User,
        *,
        name: str,
        expires_in_days: int | None = None,
        scopes: list[str] | None = None,
    ) -> tuple[MCPToken, str]:
        """Create a project-scoped read-only personal MCP credential and return secret once."""
        self._ensure_project(organization, project_id)

        clean_name = " ".join(name.split())
        if len(clean_name) < 2 or len(clean_name) > 120:
            raise MCPTokenValidationError("Token name must be between 2 and 120 characters.")

        ttl_days = (
            expires_in_days
            if expires_in_days is not None
            else self._settings.mcp_token_default_ttl_days
        )
        if ttl_days < 1 or ttl_days > self._settings.mcp_token_max_ttl_days:
            max_days = self._settings.mcp_token_max_ttl_days
            raise MCPTokenValidationError(
                f"Token expiration must be between 1 and {max_days} days."
            )

        clean_scopes = self._normalize_scopes(scopes)

        # Row-lock project row to serialize per-user active token quota checks cleanly.
        self._db.scalar(
            select(Project.id)
            .where(Project.organization_id == organization.id, Project.id == project_id)
            .with_for_update()
        )
        now = datetime.now(UTC)
        active_count = self._tokens.count_active_for_user_project(
            user_id=user.id,
            organization_id=organization.id,
            project_id=project_id,
            now=now,
        )
        if active_count >= self._settings.mcp_token_max_per_user_per_project:
            raise MCPTokenQuotaExceededError(
                "Maximum active MCP credentials reached for this project. "
                "Revoke an unused token before creating a new one."
            )

        raw_token, token_prefix = generate_mcp_token()
        token_hash = hash_mcp_token(raw_token)
        expires_at = now + timedelta(days=ttl_days)

        record = self._tokens.create(
            user_id=user.id,
            organization_id=organization.id,
            project_id=project_id,
            name=clean_name,
            token_prefix=token_prefix,
            token_hash=token_hash,
            scopes=clean_scopes,
            expires_at=expires_at,
        )
        self._db.commit()
        self._db.refresh(record)
        return record, raw_token

    def revoke_token(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        token_id: uuid.UUID,
        user: User,
    ) -> MCPToken:
        """Revoke one personal MCP credential owned by `user` inside this project."""
        self._ensure_project(organization, project_id)
        token = self._tokens.get_for_user_project(
            token_id=token_id,
            user_id=user.id,
            organization_id=organization.id,
            project_id=project_id,
        )
        if token is None:
            raise MCPTokenNotFoundError("MCP token not found.")

        self._tokens.revoke(token, revoked_at=datetime.now(UTC))
        self._db.commit()
        self._db.refresh(token)
        return token
