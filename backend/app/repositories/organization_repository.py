"""Data-access repository for Organization and Membership entities."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization


class OrganizationRepository:
    """Encapsulates SQLAlchemy queries for Organization and Membership creation."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def slug_exists(self, slug: str) -> bool:
        """Return True if an organization slug is already taken."""
        stmt = select(Organization.id).where(Organization.slug == slug)
        return self._session.scalar(stmt) is not None

    def create_with_owner(
        self,
        name: str,
        slug: str,
        owner_user_id: uuid.UUID,
    ) -> tuple[Organization, Membership]:
        """Create an Organization and its initial 'owner' Membership atomically."""
        organization = Organization(name=name, slug=slug)
        self._session.add(organization)
        self._session.flush()

        membership = Membership(
            user_id=owner_user_id,
            organization_id=organization.id,
            role=MembershipRole.OWNER.value,
        )
        self._session.add(membership)
        self._session.flush()
        return organization, membership
