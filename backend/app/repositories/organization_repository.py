"""Data-access repository for Organization and Membership entities."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.project import Project


class OrganizationRepository:
    """Encapsulates SQLAlchemy queries for Organization and aggregate tenant counts."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_id(self, organization_id: uuid.UUID) -> Organization | None:
        """Fetch an organization by primary key."""
        return self._session.get(Organization, organization_id)

    def slug_exists(self, slug: str, *, exclude_org_id: uuid.UUID | None = None) -> bool:
        """Return True if an organization slug is already taken."""
        stmt = select(Organization.id).where(Organization.slug == slug)
        if exclude_org_id is not None:
            stmt = stmt.where(Organization.id != exclude_org_id)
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

    def list_for_user(self, user_id: uuid.UUID) -> list[tuple[Organization, str, int]]:
        """Return all organizations a user belongs to with role and project count (no N+1)."""
        project_count_sq = (
            select(func.count(Project.id))
            .where(Project.organization_id == Organization.id)
            .correlate(Organization)
            .scalar_subquery()
        )
        stmt = (
            select(Organization, Membership.role, project_count_sq)
            .join(Membership, Membership.organization_id == Organization.id)
            .where(Membership.user_id == user_id)
            .order_by(Organization.created_at.asc())
        )
        rows = self._session.execute(stmt).all()
        return [(row[0], str(row[1]), int(row[2] or 0)) for row in rows]

    def get_counts(self, organization_id: uuid.UUID) -> tuple[int, int]:
        """Return (project_count, member_count) for an organization in a single query."""
        project_count_sq = (
            select(func.count(Project.id))
            .where(Project.organization_id == organization_id)
            .scalar_subquery()
        )
        member_count_sq = (
            select(func.count(Membership.id))
            .where(Membership.organization_id == organization_id)
            .scalar_subquery()
        )
        row = self._session.execute(select(project_count_sq, member_count_sq)).one()
        return int(row[0] or 0), int(row[1] or 0)

    def delete(self, organization: Organization) -> None:
        """Delete an organization and cascade its memberships and projects."""
        self._session.delete(organization)
        self._session.flush()
