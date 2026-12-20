"""Local filesystem BlobStorageBackend with strict path-traversal protection."""

import os
import time
import uuid
from pathlib import Path, PurePosixPath

from app.storage.base import (
    BlobStorageBackend,
    StorageNotFoundError,
    StoragePathError,
    build_project_uploads_prefix,
)


def _validate_relative_key(key: str, *, allow_empty: bool = False) -> list[str]:
    """Validate an opaque POSIX storage key and reject any traversal/drive escapes."""
    if not key:
        if allow_empty:
            return []
        raise StoragePathError("Storage key must not be empty.")

    if "\x00" in key or "\\" in key or ":" in key:
        raise StoragePathError("Storage key contains disallowed characters.")

    if key.startswith("/"):
        raise StoragePathError("Storage key must be relative.")

    posix = PurePosixPath(key)
    parts = [part for part in posix.parts if part != ""]
    if not parts and not allow_empty:
        raise StoragePathError("Storage key must not be empty.")

    for part in parts:
        if part in (".", ".."):
            raise StoragePathError("Path traversal segments are forbidden in storage keys.")

    return parts


class LocalBlobStorage(BlobStorageBackend):
    """Stores raw uploaded documents inside a configured local directory or Docker volume."""

    def __init__(self, root_dir: Path | str) -> None:
        self._root = Path(root_dir).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root_dir(self) -> Path:
        return self._root

    def _resolve_target(self, key: str, *, allow_empty: bool = False) -> Path:
        parts = _validate_relative_key(key, allow_empty=allow_empty)
        candidate = self._root.joinpath(*parts)
        resolved = candidate.resolve()
        if resolved != self._root and self._root not in resolved.parents:
            raise StoragePathError("Resolved storage path escapes storage root.")
        return resolved

    def put_bytes(self, key: str, data: bytes) -> str:
        """Write raw bytes atomically via temporary sibling file and os.replace."""
        target = self._resolve_target(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.parent / f".tmp-{uuid.uuid4().hex}"
        try:
            with open(tmp_path, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        return key

    def get_bytes(self, key: str) -> bytes:
        """Read raw bytes from disk cleanly."""
        target = self._resolve_target(key)
        if not target.is_file():
            raise StorageNotFoundError("Requested stored file does not exist.")
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        """Return True if key exists as a regular file inside storage root."""
        target = self._resolve_target(key)
        return target.is_file()

    def _prune_empty_parents(self, start_dir: Path) -> None:
        current = start_dir
        while current != self._root and self._root in current.parents:
            try:
                current.rmdir()
            except OSError:
                break
            current = current.parent

    def delete(self, key: str) -> bool:
        """Idempotently delete a stored blob without raising when absent."""
        target = self._resolve_target(key)
        if not target.exists():
            return False
        if not target.is_file():
            raise StoragePathError("Storage key does not reference a regular file.")
        target.unlink()
        self._prune_empty_parents(target.parent)
        return True

    def delete_prefix(self, prefix: str) -> int:
        """Idempotently remove all blobs under a tenant/project prefix."""
        keys = self.list_keys(prefix)
        deleted = 0
        for key in keys:
            if self.delete(key):
                deleted += 1
        return deleted

    def list_keys(self, prefix: str = "") -> list[str]:
        """List opaque keys matching prefix cleanly."""
        normalized_prefix = prefix.rstrip("/")
        target = self._resolve_target(normalized_prefix, allow_empty=True)
        if not target.exists():
            return []
        if target.is_file():
            return [target.relative_to(self._root).as_posix()]

        keys: list[str] = []
        for path in sorted(target.rglob("*")):
            if path.is_file() and not path.name.startswith(".tmp-"):
                keys.append(path.relative_to(self._root).as_posix())
        return keys


def cleanup_orphaned_project_uploads(
    storage: BlobStorageBackend,
    *,
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
    active_storage_keys: set[str],
    min_age_seconds: float = 0.0,
) -> int:
    """Idempotently delete project upload blobs that are no longer tracked in PostgreSQL."""
    prefix = build_project_uploads_prefix(organization_id, project_id)
    now_ts = time.time()
    removed = 0
    for key in storage.list_keys(prefix):
        if key not in active_storage_keys:
            if min_age_seconds > 0 and isinstance(storage, LocalBlobStorage):
                target = storage._resolve_target(key)
                try:
                    mtime = target.stat().st_mtime
                    if (now_ts - mtime) < min_age_seconds:
                        continue
                except OSError:
                    continue
            if storage.delete(key):
                removed += 1
    return removed
