"""Blob storage protocol, tenant-safe key helpers, and storage exceptions."""

import uuid
from typing import Protocol


class StorageError(Exception):
    """Base error for blob storage operations."""


class StoragePathError(StorageError):
    """Raised when a storage key attempts path traversal or uses illegal segments."""


class StorageNotFoundError(StorageError):
    """Raised when a requested blob does not exist in storage."""


def build_upload_storage_key(
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
    document_id: uuid.UUID,
) -> str:
    """Build an opaque, tenant-scoped storage key free of client filenames."""
    return f"orgs/{organization_id}/projects/{project_id}/uploads/{document_id}.bin"


def build_project_uploads_prefix(
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
) -> str:
    """Return the storage key prefix owning all uploaded blobs for a project."""
    return f"orgs/{organization_id}/projects/{project_id}/uploads/"


def build_organization_prefix(organization_id: uuid.UUID) -> str:
    """Return the storage key prefix owning all uploaded blobs for an organization."""
    return f"orgs/{organization_id}/"


class BlobStorageBackend(Protocol):
    """Abstract storage contract allowing future object storage replacement."""

    def put_bytes(self, key: str, data: bytes) -> str:
        """Persist raw bytes under key atomically and return the stored key."""
        ...

    def get_bytes(self, key: str) -> bytes:
        """Read raw bytes stored under key, raising StorageNotFoundError if missing."""
        ...

    def exists(self, key: str) -> bool:
        """Return True when a blob exists for key."""
        ...

    def delete(self, key: str) -> bool:
        """Idempotently delete blob at key; returns True if deleted, False if absent."""
        ...

    def delete_prefix(self, prefix: str) -> int:
        """Idempotently remove all blobs under prefix; returns deleted count."""
        ...

    def list_keys(self, prefix: str = "") -> list[str]:
        """List stored opaque keys matching prefix."""
        ...
