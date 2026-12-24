"""Data-access repository for scoped personal MCP access tokens."""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.mcp_token import MCPToken


class MCPTokenRepository:
    """Encapsulates tenant- and user-scoped persistence for personal MCP tokens."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create(
        self,
        *,
        user_id: uuid.UUID,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        name: str,
        token_prefix: str,
        token_hash: str,
        scopes: list[str],
        expires_at: datetime,
    ) -> MCPToken:
        """Persist a new hashed MCP token row."""
        record = MCPToken(
            user_id=user_id,
            organization_id=organization_id,
            project_id=project_id,
            name=name,
            token_prefix=token_prefix,
            token_hash=token_hash,
            scopes_json=list(scopes),
            expires_at=expires_at,
        )
        self._db.add(record)
        self._db.flush()
        return record

    def count_active_for_user_project(
        self,
        *,
        user_id: uuid.UUID,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        now: datetime,
    ) -> int:
        """Count non-revoked, unexpired MCP tokens owned by a user for one project."""
        stmt = select(func.count(MCPToken.id)).where(
            MCPToken.user_id == user_id,
            MCPToken.organization_id == organization_id,
            MCPToken.project_id == project_id,
            MCPToken.revoked_at.is_(None),
            MCPToken.expires_at > now,
        )
        return int(self._db.scalar(stmt) or 0)

    def list_for_user_project(
        self,
        *,
        user_id: uuid.UUID,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        limit: int = 50,
    ) -> list[MCPToken]:
        """List personal MCP tokens owned by user inside (organization_id, project_id)."""
        stmt = (
            select(MCPToken)
            .where(
                MCPToken.user_id == user_id,
                MCPToken.organization_id == organization_id,
                MCPToken.project_id == project_id,
            )
            .order_by(MCPToken.created_at.desc(), MCPToken.id.desc())
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

    def get_for_user_project(
        self,
        *,
        token_id: uuid.UUID,
        user_id: uuid.UUID,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
    ) -> MCPToken | None:
        """Fetch one token strictly owned by the caller inside the target project."""
        stmt = select(MCPToken).where(
            MCPToken.id == token_id,
            MCPToken.user_id == user_id,
            MCPToken.organization_id == organization_id,
            MCPToken.project_id == project_id,
        )
        return self._db.scalar(stmt)

    def get_by_token_hash(self, token_hash: str) -> MCPToken | None:
        """Look up an MCP token by its SHA-256 hash."""
        stmt = select(MCPToken).where(MCPToken.token_hash == token_hash)
        return self._db.scalar(stmt)

    def revoke(self, token: MCPToken, *, revoked_at: datetime) -> MCPToken:
        """Mark a token revoked idempotently."""
        if token.revoked_at is None:
            token.revoked_at = revoked_at
            self._db.flush()
        return token

    def touch_last_used(self, token: MCPToken, *, used_at: datetime) -> None:
        """Record latest MCP token activity timestamp."""
        token.last_used_at = used_at
        self._db.flush()
