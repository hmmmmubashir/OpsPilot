"""Business workflows for tenant-scoped Project CRUD operations."""

import logging
import secrets
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.organization import Organization
from app.models.project import Project, ProjectStatus
from app.repositories.project_repository import ProjectRepository
from app.schemas.common import slugify_label
from app.schemas.project import (
    ProjectCreateRequest,
    ProjectListResponse,
    ProjectResponse,
    ProjectUpdateRequest,
)
from app.storage import (
    BlobStorageBackend,
    StorageError,
    build_project_uploads_prefix,
)

logger = logging.getLogger(__name__)


class ProjectError(Exception):
    """Base domain exception for project workflows."""


class ProjectNotFoundError(ProjectError):
    """Raised when a project does not exist within the caller's organization."""


class ProjectSlugConflictError(ProjectError):
    """Raised when a project slug is already used inside the same organization."""


def _to_project_response(project: Project) -> ProjectResponse:
    return ProjectResponse(
        id=project.id,
        organization_id=project.organization_id,
        name=project.name,
        slug=project.slug,
        description=project.description,
        status=ProjectStatus(project.status),
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


class ProjectService:
    """Coordinates project listing, creation, retrieval, updates, and deletion."""

    def __init__(
        self,
        db: Session,
        storage: BlobStorageBackend | None = None,
    ) -> None:
        self._db = db
        self._storage = storage
        self._projects = ProjectRepository(db)

    def _generate_unique_slug(self, organization_id: uuid.UUID, name: str) -> str:
        base_slug = slugify_label(name, fallback="project")
        if not self._projects.slug_exists(organization_id=organization_id, slug=base_slug):
            return base_slug
        for _ in range(5):
            candidate = f"{base_slug[:70]}-{secrets.token_hex(3)}"
            if not self._projects.slug_exists(organization_id=organization_id, slug=candidate):
                return candidate
        return f"{base_slug[:64]}-{uuid.uuid4().hex[:8]}"

    def list_projects(
        self,
        organization: Organization,
        *,
        status: ProjectStatus | None = None,
        search: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> ProjectListResponse:
        """List projects belonging to the verified organization."""
        items, total = self._projects.list_for_organization(
            organization_id=organization.id,
            status=status,
            search=search,
            limit=limit,
            offset=offset,
        )
        return ProjectListResponse(
            items=[_to_project_response(item) for item in items],
            total=total,
            limit=limit,
            offset=offset,
        )

    def create_project(
        self,
        organization: Organization,
        payload: ProjectCreateRequest,
        *,
        actor_user_id: uuid.UUID,
    ) -> ProjectResponse:
        """Create a project inside the verified organization."""
        if payload.slug is not None:
            if self._projects.slug_exists(
                organization_id=organization.id,
                slug=payload.slug,
            ):
                raise ProjectSlugConflictError(
                    "A project with this slug already exists in this organization."
                )
            slug = payload.slug
        else:
            slug = self._generate_unique_slug(organization.id, payload.name)

        try:
            project = self._projects.create(
                organization_id=organization.id,
                name=payload.name,
                slug=slug,
                description=payload.description,
            )
            self._db.commit()
            self._db.refresh(project)
        except IntegrityError as exc:
            self._db.rollback()
            raise ProjectSlugConflictError(
                "A project with this slug already exists in this organization."
            ) from exc
        except Exception:
            self._db.rollback()
            raise

        logger.info(
            "Created project id=%s in organization_id=%s by user_id=%s",
            project.id,
            organization.id,
            actor_user_id,
        )
        return _to_project_response(project)

    def get_project(
        self,
        organization: Organization,
        project_id: uuid.UUID,
    ) -> ProjectResponse:
        """Retrieve a project strictly scoped by (organization_id, project_id)."""
        project = self._projects.get_by_id(
            organization_id=organization.id,
            project_id=project_id,
        )
        if project is None:
            raise ProjectNotFoundError("Project not found.")
        return _to_project_response(project)

    def update_project(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        payload: ProjectUpdateRequest,
        *,
        actor_user_id: uuid.UUID,
    ) -> ProjectResponse:
        """Update project metadata or archival status inside the organization."""
        project = self._projects.get_by_id(
            organization_id=organization.id,
            project_id=project_id,
        )
        if project is None:
            raise ProjectNotFoundError("Project not found.")

        fields = payload.model_fields_set
        if "slug" in fields and payload.slug is not None and payload.slug != project.slug:
            if self._projects.slug_exists(
                organization_id=organization.id,
                slug=payload.slug,
                exclude_project_id=project.id,
            ):
                raise ProjectSlugConflictError(
                    "A project with this slug already exists in this organization."
                )
            project.slug = payload.slug

        if "name" in fields and payload.name is not None:
            project.name = payload.name
        if "description" in fields:
            project.description = payload.description
        if "status" in fields and payload.status is not None:
            project.status = payload.status.value

        try:
            self._db.commit()
            self._db.refresh(project)
        except IntegrityError as exc:
            self._db.rollback()
            raise ProjectSlugConflictError(
                "A project with this slug already exists in this organization."
            ) from exc
        except Exception:
            self._db.rollback()
            raise

        logger.info(
            "Updated project id=%s in organization_id=%s by user_id=%s",
            project.id,
            organization.id,
            actor_user_id,
        )
        return _to_project_response(project)

    def delete_project(
        self,
        organization: Organization,
        project_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
    ) -> None:
        """Permanently delete a project scoped by (organization_id, project_id)."""
        project = self._projects.get_by_id(
            organization_id=organization.id,
            project_id=project_id,
        )
        if project is None:
            raise ProjectNotFoundError("Project not found.")

        self._projects.delete(project)
        self._db.commit()
        if self._storage is not None:
            prefix = build_project_uploads_prefix(organization.id, project_id)
            try:
                self._storage.delete_prefix(prefix)
            except (StorageError, OSError):
                logger.warning(
                    "Post-commit upload cleanup failed for deleted project_id=%s org_id=%s",
                    project_id,
                    organization.id,
                    exc_info=True,
                )
        logger.info(
            "Deleted project id=%s in organization_id=%s by user_id=%s",
            project_id,
            organization.id,
            actor_user_id,
        )
