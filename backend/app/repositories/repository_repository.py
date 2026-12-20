"""Data-access repository for tenant-scoped Repository records."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.repository import Repository


class RepositoryRepository:
    """Encapsulates SQLAlchemy persistence for project-linked GitHub repositories."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_project_and_id(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
    ) -> Repository | None:
        """Fetch a repository strictly scoped by (organization_id, project_id, id)."""
        stmt = select(Repository).where(
            Repository.organization_id == organization_id,
            Repository.project_id == project_id,
            Repository.id == repository_id,
        )
        return self._session.scalar(stmt)

    def list_by_project(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
    ) -> list[Repository]:
        """List all repositories attached to a project inside an organization."""
        stmt = (
            select(Repository)
            .where(
                Repository.organization_id == organization_id,
                Repository.project_id == project_id,
            )
            .order_by(Repository.created_at.desc())
        )
        return list(self._session.scalars(stmt).all())
