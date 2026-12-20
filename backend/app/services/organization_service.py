"""Business workflows for Organization creation, retrieval, updates, and deletion."""

import logging
import secrets
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.user import User
from app.repositories.organization_repository import OrganizationRepository
from app.schemas.common import slugify_label
from app.schemas.organization import (
    OrganizationCreateRequest,
    OrganizationDeleteRequest,
    OrganizationDetailResponse,
    OrganizationSummaryResponse,
    OrganizationUpdateRequest,
)
from app.storage import (
    BlobStorageBackend,
    StorageError,
    build_organization_prefix,
)

logger = logging.getLogger(__name__)


class OrganizationError(Exception):
    """Base domain exception for organization workflows."""


class OrganizationSlugConflictError(OrganizationError):
    """Raised when an organization slug is already taken."""


class OrganizationDeleteConfirmationError(OrganizationError):
    """Raised when the confirmation slug does not match the organization slug."""


class OrganizationService:
    """Coordinates organization lifecycle operations with strict owner/admin rules."""

    def __init__(
        self,
        db: Session,
        storage: BlobStorageBackend | None = None,
    ) -> None:
        self._db = db
        self._storage = storage
        self._organizations = OrganizationRepository(db)

    def _generate_unique_slug(self, name: str) -> str:
        base_slug = slugify_label(name, fallback="org")
        if not self._organizations.slug_exists(base_slug):
            return base_slug
        for _ in range(5):
            candidate = f"{base_slug[:70]}-{secrets.token_hex(3)}"
            if not self._organizations.slug_exists(candidate):
                return candidate
        return f"{base_slug[:64]}-{uuid.uuid4().hex[:8]}"

    def list_for_user(self, user: User) -> list[OrganizationSummaryResponse]:
        """List all organizations the authenticated user belongs to."""
        rows = self._organizations.list_for_user(user.id)
        return [
            OrganizationSummaryResponse(
                id=org.id,
                name=org.name,
                slug=org.slug,
                role=MembershipRole(role),
                project_count=project_count,
                created_at=org.created_at,
                updated_at=org.updated_at,
            )
            for org, role, project_count in rows
        ]

    def create(
        self,
        user: User,
        payload: OrganizationCreateRequest,
    ) -> OrganizationDetailResponse:
        """Create a new organization and assign the creator as its initial owner."""
        if payload.slug is not None:
            if self._organizations.slug_exists(payload.slug):
                raise OrganizationSlugConflictError("Organization slug is already in use.")
            slug = payload.slug
        else:
            slug = self._generate_unique_slug(payload.name)

        try:
            organization, membership = self._organizations.create_with_owner(
                name=payload.name,
                slug=slug,
                owner_user_id=user.id,
            )
            self._db.commit()
            self._db.refresh(organization)
        except IntegrityError as exc:
            self._db.rollback()
            raise OrganizationSlugConflictError("Organization slug is already in use.") from exc
        except Exception:
            self._db.rollback()
            raise

        logger.info("Created organization id=%s by user_id=%s", organization.id, user.id)
        return OrganizationDetailResponse(
            id=organization.id,
            name=organization.name,
            slug=organization.slug,
            role=MembershipRole(membership.role),
            project_count=0,
            member_count=1,
            created_at=organization.created_at,
            updated_at=organization.updated_at,
        )

    def get_detail(
        self,
        organization: Organization,
        membership: Membership,
    ) -> OrganizationDetailResponse:
        """Return detailed organization metadata and aggregate counts."""
        project_count, member_count = self._organizations.get_counts(organization.id)
        return OrganizationDetailResponse(
            id=organization.id,
            name=organization.name,
            slug=organization.slug,
            role=MembershipRole(membership.role),
            project_count=project_count,
            member_count=member_count,
            created_at=organization.created_at,
            updated_at=organization.updated_at,
        )

    def update(
        self,
        organization: Organization,
        membership: Membership,
        payload: OrganizationUpdateRequest,
    ) -> OrganizationDetailResponse:
        """Update organization name and/or slug."""
        if payload.slug is not None and payload.slug != organization.slug:
            if self._organizations.slug_exists(payload.slug, exclude_org_id=organization.id):
                raise OrganizationSlugConflictError("Organization slug is already in use.")
            organization.slug = payload.slug

        if payload.name is not None:
            organization.name = payload.name

        try:
            self._db.commit()
            self._db.refresh(organization)
        except IntegrityError as exc:
            self._db.rollback()
            raise OrganizationSlugConflictError("Organization slug is already in use.") from exc
        except Exception:
            self._db.rollback()
            raise

        return self.get_detail(organization, membership)

    def delete(
        self,
        organization: Organization,
        actor: User,
        payload: OrganizationDeleteRequest,
    ) -> None:
        """Permanently delete an organization after exact slug confirmation.

        Cascades to memberships and projects while preserving user accounts.
        """
        if payload.confirm_slug != organization.slug:
            raise OrganizationDeleteConfirmationError(
                "Confirmation slug does not match this organization's slug."
            )

        org_id = organization.id
        self._organizations.delete(organization)
        self._db.commit()
        if self._storage is not None:
            prefix = build_organization_prefix(org_id)
            try:
                self._storage.delete_prefix(prefix)
            except (StorageError, OSError):
                logger.warning(
                    "Post-commit upload cleanup failed for deleted organization_id=%s",
                    org_id,
                    exc_info=True,
                )
        logger.info("Deleted organization id=%s by owner user_id=%s", org_id, actor.id)
