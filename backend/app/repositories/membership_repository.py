"""Data-access repository for organization Membership records."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models.membership import Membership, MembershipRole


class MembershipRepository:
    """Encapsulates SQLAlchemy queries and row locking for Membership records."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_membership(
        self,
        organization_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> Membership | None:
        """Fetch a user's membership in an organization."""
        stmt = select(Membership).where(
            Membership.organization_id == organization_id,
            Membership.user_id == user_id,
        )
        return self._session.scalar(stmt)

    def get_membership_with_user(
        self,
        organization_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> Membership | None:
        """Fetch a membership eager-loading the associated User."""
        stmt = (
            select(Membership)
            .where(
                Membership.organization_id == organization_id,
                Membership.user_id == user_id,
            )
            .options(joinedload(Membership.user))
        )
        return self._session.scalar(stmt)

    def list_for_organization(self, organization_id: uuid.UUID) -> list[Membership]:
        """List all memberships for an organization ordered by creation time."""
        stmt = (
            select(Membership)
            .where(Membership.organization_id == organization_id)
            .options(joinedload(Membership.user))
            .order_by(Membership.created_at.asc())
        )
        return list(self._session.scalars(stmt).all())

    def lock_owners(self, organization_id: uuid.UUID) -> list[Membership]:
        """Lock all owner memberships for an organization to serialize owner mutations."""
        stmt = (
            select(Membership)
            .where(
                Membership.organization_id == organization_id,
                Membership.role == MembershipRole.OWNER.value,
            )
            .order_by(Membership.id.asc())
            .with_for_update()
        )
        return list(self._session.scalars(stmt).all())

    def create(
        self,
        *,
        organization_id: uuid.UUID,
        user_id: uuid.UUID,
        role: MembershipRole,
    ) -> Membership:
        """Insert a new Membership row inside the active transaction."""
        membership = Membership(
            organization_id=organization_id,
            user_id=user_id,
            role=role.value,
        )
        self._session.add(membership)
        self._session.flush()
        return membership

    def delete(self, membership: Membership) -> None:
        """Delete a Membership row inside the active transaction."""
        self._session.delete(membership)
        self._session.flush()
