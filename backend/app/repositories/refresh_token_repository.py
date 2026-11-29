"""Data-access repository for RefreshToken rotation and family revocation."""

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.refresh_token import RefreshToken


class RefreshTokenRepository:
    """Encapsulates SQLAlchemy queries for persisted opaque refresh tokens."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        *,
        user_id: uuid.UUID,
        token_family_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> RefreshToken:
        """Insert a hashed refresh token row."""
        record = RefreshToken(
            user_id=user_id,
            token_family_id=token_family_id,
            token_hash=token_hash,
            expires_at=expires_at,
            user_agent=user_agent[:512] if user_agent else None,
            ip_address=ip_address[:64] if ip_address else None,
        )
        self._session.add(record)
        self._session.flush()
        return record

    def get_by_token_hash_for_update(self, token_hash: str) -> RefreshToken | None:
        """Fetch and row-lock a refresh token by SHA-256 digest to serialize rotation."""
        stmt = (
            select(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .with_for_update()
        )
        return self._session.scalar(stmt)

    def get_by_id(self, token_id: uuid.UUID) -> RefreshToken | None:
        """Fetch a refresh token by primary key."""
        return self._session.get(RefreshToken, token_id)

    def revoke_family(self, token_family_id: uuid.UUID, revoked_at: datetime) -> None:
        """Revoke all active tokens belonging to a token family."""
        stmt = (
            update(RefreshToken)
            .where(
                RefreshToken.token_family_id == token_family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        self._session.execute(stmt)
