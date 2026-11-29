"""Pydantic v2 schemas for Organization and Membership management."""

import re
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.models.membership import MembershipRole

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _validate_slug_value(value: str) -> str:
    normalized = value.strip().lower()
    if len(normalized) < 2 or len(normalized) > 120 or not SLUG_PATTERN.match(normalized):
        raise ValueError(
            "Slug must be 2-120 characters using lowercase letters, numbers, and single hyphens."
        )
    return normalized


class OrganizationCreateRequest(BaseModel):
    """Payload for creating a new organization workspace."""

    name: str = Field(min_length=2, max_length=255)
    slug: str | None = Field(default=None, min_length=2, max_length=120)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 2:
            raise ValueError("Organization name must be at least 2 characters.")
        return stripped

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_slug_value(value)


class OrganizationUpdateRequest(BaseModel):
    """Payload for updating organization metadata."""

    name: str | None = Field(default=None, min_length=2, max_length=255)
    slug: str | None = Field(default=None, min_length=2, max_length=120)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if len(stripped) < 2:
            raise ValueError("Organization name must be at least 2 characters.")
        return stripped

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_slug_value(value)

    @model_validator(mode="after")
    def ensure_at_least_one_field(self) -> "OrganizationUpdateRequest":
        if self.name is None and self.slug is None:
            raise ValueError("Provide at least one field to update (name or slug).")
        return self


class OrganizationDeleteRequest(BaseModel):
    """Confirmation payload required to permanently delete an organization."""

    confirm_slug: str = Field(min_length=1, max_length=120)

    @field_validator("confirm_slug")
    @classmethod
    def normalize_confirm_slug(cls, value: str) -> str:
        return value.strip().lower()


class OrganizationSummaryResponse(BaseModel):
    """Organization summary returned when listing a user's organizations."""

    id: uuid.UUID
    name: str
    slug: str
    role: MembershipRole
    project_count: int
    created_at: datetime
    updated_at: datetime


class OrganizationDetailResponse(OrganizationSummaryResponse):
    """Detailed organization view including member count."""

    member_count: int


class MemberAddRequest(BaseModel):
    """Payload for adding an existing registered user to an organization."""

    email: EmailStr
    role: MembershipRole = MembershipRole.MEMBER

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class MemberRoleUpdateRequest(BaseModel):
    """Payload for changing a member's organization role."""

    role: MembershipRole


class OwnershipTransferRequest(BaseModel):
    """Payload for transferring primary organization ownership to an existing member."""

    target_user_id: uuid.UUID
    demote_current_owner_to: Literal["admin", "member"] = "admin"


class OrganizationMemberResponse(BaseModel):
    """Serialized organization membership record with user identity fields."""

    id: uuid.UUID
    user_id: uuid.UUID
    email: EmailStr
    full_name: str
    is_active: bool
    role: MembershipRole
    created_at: datetime
