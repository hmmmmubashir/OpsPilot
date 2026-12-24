"""Dedicated read-only authentication and tenant-scope boundary for OpsPilot MCP."""

from __future__ import annotations

import hmac
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.security import MCP_TOKEN_PREFIX, hash_mcp_token
from app.models.mcp_token import ALLOWED_MCP_READ_SCOPES, MCPToken
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.project import Project
from app.models.user import User
from app.repositories.mcp_token_repository import MCPTokenRepository
from app.repositories.membership_repository import MembershipRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.user_repository import UserRepository


class MCPAuthError(Exception):
    """Raised when an MCP credential is missing, invalid, expired, or revoked."""


class MCPScopeError(MCPAuthError):
    """Raised when an MCP credential lacks the required read scope or project access."""


@dataclass(frozen=True, slots=True)
class MCPAccessContext:
    """Verified caller identity, active membership, and strict single-project scope."""

    token: MCPToken
    user: User
    organization: Organization
    project: Project
    membership: Membership
    role: MembershipRole
    scopes: frozenset[str]
    token_prefix: str


def authenticate_mcp_request(
    db: Session,
    raw_token: str | None,
    *,
    required_scope: str | None = None,
    requested_project_id: uuid.UUID | None = None,
    now: datetime | None = None,
    record_usage: bool = True,
) -> MCPAccessContext:
    """Validate an MCP credential and re-verify active user, membership, and project scope."""
    if not raw_token or not raw_token.startswith(MCP_TOKEN_PREFIX) or len(raw_token) < 24:
        raise MCPAuthError("MCP authentication failed.")

    token_hash = hash_mcp_token(raw_token)
    repo = MCPTokenRepository(db)
    token_row = repo.get_by_token_hash(token_hash)
    if token_row is None or not hmac.compare_digest(token_row.token_hash, token_hash):
        raise MCPAuthError("MCP authentication failed.")

    current = now or datetime.now(UTC)
    if token_row.revoked_at is not None:
        raise MCPAuthError("MCP authentication failed.")

    expires_at = (
        token_row.expires_at
        if token_row.expires_at.tzinfo is not None
        else token_row.expires_at.replace(tzinfo=UTC)
    )
    if expires_at <= current:
        raise MCPAuthError("MCP authentication failed.")

    allowed_set = set(ALLOWED_MCP_READ_SCOPES)
    raw_scopes = list(token_row.scopes_json or [])
    if not raw_scopes or any(s not in allowed_set for s in raw_scopes):
        raise MCPScopeError("MCP credential contains unsupported scopes.")

    scope_set = frozenset(raw_scopes)
    if required_scope is not None and required_scope not in scope_set:
        raise MCPScopeError(f"MCP credential lacks required scope '{required_scope}'.")

    # Never trust a client-supplied project identifier outside the credential's bound project.
    if requested_project_id is not None and requested_project_id != token_row.project_id:
        raise MCPScopeError("MCP credential is not authorized for the requested project.")

    user = UserRepository(db).get_by_id(token_row.user_id)
    if user is None or not user.is_active:
        raise MCPAuthError("MCP authentication failed.")

    organization = OrganizationRepository(db).get_by_id(token_row.organization_id)
    if organization is None:
        raise MCPAuthError("MCP authentication failed.")

    # Re-check active organization membership on every single MCP call.
    membership = MembershipRepository(db).get_membership(
        token_row.organization_id,
        token_row.user_id,
    )
    if membership is None:
        raise MCPAuthError("MCP authentication failed.")

    project = ProjectRepository(db).get_by_id(
        organization_id=token_row.organization_id,
        project_id=token_row.project_id,
    )
    if project is None:
        raise MCPAuthError("MCP authentication failed.")

    if record_usage:
        repo.touch_last_used(token_row, used_at=current)

    return MCPAccessContext(
        token=token_row,
        user=user,
        organization=organization,
        project=project,
        membership=membership,
        role=MembershipRole(membership.role),
        scopes=scope_set,
        token_prefix=token_row.token_prefix,
    )
