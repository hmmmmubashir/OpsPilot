"""Business workflows for organization membership, RBAC enforcement, and ownership transfer."""

import logging
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.user import User
from app.repositories.membership_repository import MembershipRepository
from app.repositories.user_repository import UserRepository
from app.schemas.organization import (
    MemberAddRequest,
    MemberRoleUpdateRequest,
    OrganizationMemberResponse,
    OwnershipTransferRequest,
)

logger = logging.getLogger(__name__)


class MembershipError(Exception):
    """Base domain exception for membership workflows."""


class MembershipPermissionError(MembershipError):
    """Raised when the caller lacks authority for a role or member operation."""


class MembershipTargetNotFoundError(MembershipError):
    """Raised when the target user or membership does not exist."""


class DuplicateMembershipError(MembershipError):
    """Raised when a user is already a member of the organization."""


class LastOwnerError(MembershipError):
    """Raised when an operation would leave an organization without any owner."""


class InvalidMembershipActionError(MembershipError):
    """Raised for invalid self-transfer or inactive target user actions."""


def _to_member_response(membership: Membership) -> OrganizationMemberResponse:
    return OrganizationMemberResponse(
        id=membership.id,
        user_id=membership.user_id,
        email=membership.user.email,
        full_name=membership.user.full_name,
        is_active=membership.user.is_active,
        role=MembershipRole(membership.role),
        created_at=membership.created_at,
    )


class MembershipService:
    """Coordinates adding, updating, removing, and transferring organization memberships."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._memberships = MembershipRepository(db)
        self._users = UserRepository(db)

    def list_members(self, organization_id: uuid.UUID) -> list[OrganizationMemberResponse]:
        """List all members belonging to the given organization."""
        memberships = self._memberships.list_for_organization(organization_id)
        return [_to_member_response(item) for item in memberships]

    def add_member(
        self,
        *,
        organization: Organization,
        actor_membership: Membership,
        payload: MemberAddRequest,
    ) -> OrganizationMemberResponse:
        """Add an existing registered user to the organization by email."""
        actor_role = MembershipRole(actor_membership.role)
        if actor_role == MembershipRole.ADMIN and payload.role in (
            MembershipRole.ADMIN,
            MembershipRole.OWNER,
        ):
            raise MembershipPermissionError(
                "Only organization owners can add members with admin or owner roles."
            )

        target_user = self._users.get_by_email(payload.email)
        if target_user is None:
            raise MembershipTargetNotFoundError(
                "No registered OpsPilot user found with that email address."
            )
        if not target_user.is_active:
            raise InvalidMembershipActionError("Cannot add an inactive user account.")

        existing = self._memberships.get_membership(organization.id, target_user.id)
        if existing is not None:
            raise DuplicateMembershipError("User is already a member of this organization.")

        try:
            created = self._memberships.create(
                organization_id=organization.id,
                user_id=target_user.id,
                role=payload.role,
            )
            self._db.commit()
        except IntegrityError as exc:
            self._db.rollback()
            raise DuplicateMembershipError(
                "User is already a member of this organization."
            ) from exc
        except Exception:
            self._db.rollback()
            raise

        hydrated = self._memberships.get_membership_with_user(organization.id, target_user.id)
        if hydrated is None:
            raise RuntimeError("Created membership could not be loaded.")

        logger.info(
            "Added member user_id=%s role=%s to organization_id=%s by actor_user_id=%s",
            target_user.id,
            created.role,
            organization.id,
            actor_membership.user_id,
        )
        return _to_member_response(hydrated)

    def update_role(
        self,
        *,
        organization: Organization,
        actor_membership: Membership,
        target_user_id: uuid.UUID,
        payload: MemberRoleUpdateRequest,
    ) -> OrganizationMemberResponse:
        """Update an existing member's role with anti-escalation and last-owner locking."""
        actor_role = MembershipRole(actor_membership.role)

        target = self._memberships.get_membership_with_user(organization.id, target_user_id)
        if target is None:
            raise MembershipTargetNotFoundError("Member not found in this organization.")

        target_current_role = MembershipRole(target.role)

        # Admins can only manage members and viewers, and cannot grant admin or owner.
        if actor_role == MembershipRole.ADMIN:
            if target_current_role in (MembershipRole.OWNER, MembershipRole.ADMIN):
                raise MembershipPermissionError(
                    "Admins cannot modify existing owners or admins."
                )
            if payload.role in (MembershipRole.OWNER, MembershipRole.ADMIN):
                raise MembershipPermissionError(
                    "Only organization owners can grant admin or owner privileges."
                )

        # Enforce last-owner invariant using row-level FOR UPDATE locking.
        if (
            target_current_role == MembershipRole.OWNER
            and payload.role != MembershipRole.OWNER
        ):
            locked_owners = self._memberships.lock_owners(organization.id)
            if len(locked_owners) <= 1:
                raise LastOwnerError("Cannot demote the last organization owner.")

        target.role = payload.role.value
        self._db.commit()
        self._db.refresh(target)
        logger.info(
            "Updated role for user_id=%s to %s in organization_id=%s by actor_user_id=%s",
            target_user_id,
            payload.role.value,
            organization.id,
            actor_membership.user_id,
        )
        return _to_member_response(target)

    def remove_member(
        self,
        *,
        organization: Organization,
        actor: User,
        actor_membership: Membership,
        target_user_id: uuid.UUID,
    ) -> None:
        """Remove a member (or allow a user to leave) while protecting the last owner."""
        actor_role = MembershipRole(actor_membership.role)
        is_self = target_user_id == actor.id

        if not is_self and actor_role not in (MembershipRole.OWNER, MembershipRole.ADMIN):
            raise MembershipPermissionError("Insufficient permissions to remove members.")

        target = self._memberships.get_membership(organization.id, target_user_id)
        if target is None:
            raise MembershipTargetNotFoundError("Member not found in this organization.")

        target_role = MembershipRole(target.role)

        if (
            not is_self
            and actor_role == MembershipRole.ADMIN
            and target_role in (MembershipRole.OWNER, MembershipRole.ADMIN)
        ):
            raise MembershipPermissionError("Admins cannot remove owners or other admins.")

        if target_role == MembershipRole.OWNER:
            locked_owners = self._memberships.lock_owners(organization.id)
            if len(locked_owners) <= 1:
                raise LastOwnerError("Cannot remove the last organization owner.")

        self._memberships.delete(target)
        self._db.commit()
        logger.info(
            "Removed user_id=%s from organization_id=%s by actor_user_id=%s",
            target_user_id,
            organization.id,
            actor.id,
        )

    def transfer_ownership(
        self,
        *,
        organization: Organization,
        actor_membership: Membership,
        payload: OwnershipTransferRequest,
    ) -> list[OrganizationMemberResponse]:
        """Atomically promote a target member to owner and demote the current owner."""
        if payload.target_user_id == actor_membership.user_id:
            raise InvalidMembershipActionError(
                "Select a different organization member to transfer ownership to."
            )

        # Lock existing owner rows to serialize concurrent ownership changes.
        self._memberships.lock_owners(organization.id)

        target = self._memberships.get_membership_with_user(
            organization.id,
            payload.target_user_id,
        )
        if target is None:
            raise MembershipTargetNotFoundError("Target user is not a member of this organization.")

        target.role = MembershipRole.OWNER.value
        actor_membership.role = payload.demote_current_owner_to
        self._db.commit()

        logger.info(
            "Transferred ownership in organization_id=%s from user_id=%s to user_id=%s",
            organization.id,
            actor_membership.user_id,
            payload.target_user_id,
        )
        return self.list_members(organization.id)
