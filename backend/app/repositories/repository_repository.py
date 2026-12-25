"""Data-access repository for tenant-scoped Repository queries."""

import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.repository import Repository, RepositoryIndexStatus


def _escape_like(value: str) -> str:
    """Escape SQL LIKE wildcards so search strings match literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class RepositoryRepository:
    """Encapsulates SQLAlchemy persistence for project-linked GitHub repositories."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_project_and_id(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> Repository | None:
        """Fetch a repository strictly scoped by (organization_id, project_id, id)."""
        stmt = select(Repository).where(
            Repository.organization_id == organization_id,
            Repository.project_id == project_id,
            Repository.id == repository_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self._session.scalar(stmt)

    def exists_in_project(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        github_repo_id: int,
    ) -> bool:
        """Return True if the GitHub repository is already attached to the project."""
        stmt = select(Repository.id).where(
            Repository.organization_id == organization_id,
            Repository.project_id == project_id,
            Repository.github_repo_id == github_repo_id,
        )
        return self._session.scalar(stmt) is not None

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
            .order_by(Repository.created_at.desc(), Repository.id.desc())
        )
        return list(self._session.scalars(stmt).all())

    def list_filtered(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID | None = None,
        integration_id: uuid.UUID | None = None,
        index_status: RepositoryIndexStatus | None = None,
        search: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Repository], int]:
        """List repositories strictly scoped to organization_id with filters and pagination."""
        conditions = [Repository.organization_id == organization_id]
        if project_id is not None:
            conditions.append(Repository.project_id == project_id)
        if integration_id is not None:
            conditions.append(Repository.integration_id == integration_id)
        if index_status is not None:
            conditions.append(Repository.index_status == index_status.value)
        if search is not None and search.strip():
            pattern = f"%{_escape_like(search.strip())}%"
            conditions.append(
                or_(
                    Repository.full_name.ilike(pattern, escape="\\"),
                    Repository.owner_name.ilike(pattern, escape="\\"),
                    Repository.repo_name.ilike(pattern, escape="\\"),
                )
            )

        total_stmt = select(func.count(Repository.id)).where(*conditions)
        total = int(self._session.scalar(total_stmt) or 0)

        items_stmt = (
            select(Repository)
            .where(*conditions)
            .order_by(Repository.created_at.desc(), Repository.id.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list(self._session.scalars(items_stmt).all())
        return items, total

    def create(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        integration_id: uuid.UUID,
        connected_by_user_id: uuid.UUID,
        github_repo_id: int,
        owner_name: str,
        repo_name: str,
        full_name: str,
        default_branch: str,
        is_private: bool,
        html_url: str,
        description: str | None,
    ) -> Repository:
        """Persist a new tenant-scoped Repository link inside the current transaction."""
        record = Repository(
            organization_id=organization_id,
            project_id=project_id,
            integration_id=integration_id,
            connected_by_user_id=connected_by_user_id,
            github_repo_id=github_repo_id,
            owner_name=owner_name,
            repo_name=repo_name,
            full_name=full_name,
            default_branch=default_branch,
            is_private=is_private,
            html_url=html_url,
            description=description,
            index_status=RepositoryIndexStatus.PENDING.value,
        )
        self._session.add(record)
        self._session.flush()
        return record

    def delete(self, repository: Repository) -> None:
        """Delete a Repository link inside the current transaction."""
        self._session.delete(repository)
        self._session.flush()
