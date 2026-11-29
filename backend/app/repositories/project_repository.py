"""Data-access repository for tenant-scoped Project queries."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.project import Project, ProjectStatus


def _escape_like(value: str) -> str:
    """Escape SQL LIKE wildcards so user search strings match literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ProjectRepository:
    """Encapsulates SQLAlchemy queries for Project records.

    All lookups strictly require organization_id to prevent cross-tenant IDOR.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_id(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
    ) -> Project | None:
        """Fetch a project strictly scoped by both organization_id and project_id."""
        stmt = select(Project).where(
            Project.organization_id == organization_id,
            Project.id == project_id,
        )
        return self._session.scalar(stmt)

    def slug_exists(
        self,
        *,
        organization_id: uuid.UUID,
        slug: str,
        exclude_project_id: uuid.UUID | None = None,
    ) -> bool:
        """Return True if a project slug is already taken within the organization."""
        stmt = select(Project.id).where(
            Project.organization_id == organization_id,
            Project.slug == slug,
        )
        if exclude_project_id is not None:
            stmt = stmt.where(Project.id != exclude_project_id)
        return self._session.scalar(stmt) is not None

    def list_for_organization(
        self,
        *,
        organization_id: uuid.UUID,
        status: ProjectStatus | None = None,
        search: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Project], int]:
        """List projects for an organization with optional status filter, search, and pagination."""
        conditions = [Project.organization_id == organization_id]
        if status is not None:
            conditions.append(Project.status == status.value)
        if search is not None and search.strip():
            pattern = f"%{_escape_like(search.strip())}%"
            conditions.append(Project.name.ilike(pattern, escape="\\"))

        total_stmt = select(func.count(Project.id)).where(*conditions)
        total = int(self._session.scalar(total_stmt) or 0)

        items_stmt = (
            select(Project)
            .where(*conditions)
            .order_by(Project.created_at.desc(), Project.id.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list(self._session.scalars(items_stmt).all())
        return items, total

    def create(
        self,
        *,
        organization_id: uuid.UUID,
        name: str,
        slug: str,
        description: str | None,
    ) -> Project:
        """Persist a new Project row inside the current transaction."""
        project = Project(
            organization_id=organization_id,
            name=name,
            slug=slug,
            description=description,
            status=ProjectStatus.ACTIVE.value,
        )
        self._session.add(project)
        self._session.flush()
        return project

    def delete(self, project: Project) -> None:
        """Delete a Project row inside the current transaction."""
        self._session.delete(project)
        self._session.flush()
