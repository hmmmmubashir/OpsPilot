"""Pydantic v2 request and response schemas for personal project-scoped MCP tokens."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

MCPReadScope = Literal["knowledge:read", "oske:read", "investigations:read"]


class MCPTokenCreateRequest(BaseModel):
    """Payload to create a personal read-only MCP token scoped to one project."""

    name: str = Field(min_length=2, max_length=120)
    expires_in_days: int = Field(default=30, ge=1, le=90)
    scopes: list[MCPReadScope] | None = Field(default=None, min_length=1, max_length=3)


class MCPTokenResponse(BaseModel):
    """Safe metadata representation of a personal MCP token (never contains secret)."""

    id: uuid.UUID
    user_id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    name: str
    token_prefix: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None
    is_active: bool


class MCPTokenCreatedResponse(MCPTokenResponse):
    """One-time response returning the plaintext MCP credential immediately upon creation."""

    token: str


class MCPTokenListResponse(BaseModel):
    """List of personal MCP token metadata rows owned by the authenticated caller."""

    items: list[MCPTokenResponse]
    total: int
