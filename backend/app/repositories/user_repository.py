"""Data-access repository for User entities."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.membership import Membership
from app.models.user import User


class UserRepository:
    """Encapsulates SQLAlchemy queries for User records."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_id(self, user_id: uuid.UUID) -> User | None:
        """Fetch a user by primary key."""
        return self._session.get(User, user_id)

    def get_by_id_with_memberships(self, user_id: uuid.UUID) -> User | None:
        """Fetch a user eager-loading organization memberships."""
        stmt = (
            select(User)
            .where(User.id == user_id)
            .options(selectinload(User.memberships).selectinload(Membership.organization))
        )
        return self._session.scalar(stmt)

    def get_by_email(self, email: str) -> User | None:
        """Fetch a user by normalized email address."""
        stmt = (
            select(User)
            .where(User.email == email)
            .options(selectinload(User.memberships).selectinload(Membership.organization))
        )
        return self._session.scalar(stmt)

    def create(self, email: str, password_hash: str, full_name: str) -> User:
        """Persist a new User row inside the current transaction."""
        user = User(
            email=email,
            password_hash=password_hash,
            full_name=full_name,
            is_active=True,
        )
        self._session.add(user)
        self._session.flush()
        return user
