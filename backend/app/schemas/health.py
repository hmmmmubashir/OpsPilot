"""Health check response schema."""

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Structured response returned by service health endpoints."""

    status: Literal["ok"]
    service: str
    version: str
    environment: str
