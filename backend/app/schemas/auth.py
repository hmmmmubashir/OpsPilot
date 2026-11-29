"""Pydantic schemas for authentication and session responses."""

import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    """Payload for registering a new user and initial organization workspace."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=255)
    organization_name: str | None = Field(default=None, max_length=255)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Full name cannot be blank.")
        return stripped

    @field_validator("organization_name")
    @classmethod
    def normalize_organization_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class LoginRequest(BaseModel):
    """Payload for authenticating with email and password."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class OrganizationMembershipSummary(BaseModel):
    """Tenant membership context exposed for the authenticated user."""

    organization_id: uuid.UUID
    organization_name: str
    organization_slug: str
    role: str


class AuthenticatedUserResponse(BaseModel):
    """Safe authenticated user payload (never includes password hashes or tokens)."""

    id: uuid.UUID
    email: EmailStr
    full_name: str
    is_active: bool
    created_at: datetime
    organizations: list[OrganizationMembershipSummary]


class CsrfTokenResponse(BaseModel):
    """CSRF token payload for cross-port SPA double-submit protection."""

    csrf_token: str


class AuthStatusResponse(BaseModel):
    """Generic status confirmation for logout or session actions."""

    message: str
