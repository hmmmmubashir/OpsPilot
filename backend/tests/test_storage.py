"""Tests for LocalBlobStorage, tenant key isolation, path traversal guards, and orphan cleanup."""

import uuid
from pathlib import Path

import pytest

from app.core.config import Settings
from app.storage import (
    LocalBlobStorage,
    StorageNotFoundError,
    StoragePathError,
    build_organization_prefix,
    build_project_uploads_prefix,
    build_upload_storage_key,
    cleanup_orphaned_project_uploads,
)


def test_local_blob_storage_round_trip_and_idempotent_delete(tmp_path: Path) -> None:
    storage = LocalBlobStorage(tmp_path)
    org_id = uuid.uuid4()
    project_id = uuid.uuid4()
    doc_id = uuid.uuid4()

    key = build_upload_storage_key(org_id, project_id, doc_id)
    payload = b"%PDF-1.4\nhello world\n"

    returned_key = storage.put_bytes(key, payload)
    assert returned_key == key
    assert storage.exists(key) is True
    assert storage.get_bytes(key) == payload

    assert storage.delete(key) is True
    assert storage.exists(key) is False
    # Idempotent repeat delete
    assert storage.delete(key) is False

    with pytest.raises(StorageNotFoundError):
        storage.get_bytes(key)


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        ".",
        "..",
        "../outside.bin",
        "org/../../etc/passwd",
        "/absolute/path.bin",
        r"org\projects\file.bin",
        "C:/windows/system32/drivers/etc/hosts",
        "org/bad\x00key.bin",
    ],
)
def test_local_blob_storage_rejects_path_traversal_and_unsafe_keys(
    tmp_path: Path,
    bad_key: str,
) -> None:
    storage = LocalBlobStorage(tmp_path)

    with pytest.raises(StoragePathError):
        storage.put_bytes(bad_key, b"data")

    with pytest.raises(StoragePathError):
        storage.get_bytes(bad_key)

    with pytest.raises(StoragePathError):
        storage.exists(bad_key)

    with pytest.raises(StoragePathError):
        storage.delete(bad_key)


def test_local_blob_storage_prefix_isolation_and_orphan_cleanup(tmp_path: Path) -> None:
    storage = LocalBlobStorage(tmp_path)
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    proj_1 = uuid.uuid4()
    proj_2 = uuid.uuid4()

    active_doc = uuid.uuid4()
    orphan_doc = uuid.uuid4()
    other_proj_doc = uuid.uuid4()
    other_org_doc = uuid.uuid4()

    key_active = build_upload_storage_key(org_a, proj_1, active_doc)
    key_orphan = build_upload_storage_key(org_a, proj_1, orphan_doc)
    key_other_proj = build_upload_storage_key(org_a, proj_2, other_proj_doc)
    key_other_org = build_upload_storage_key(org_b, proj_1, other_org_doc)

    storage.put_bytes(key_active, b"active")
    storage.put_bytes(key_orphan, b"orphan")
    storage.put_bytes(key_other_proj, b"other-project")
    storage.put_bytes(key_other_org, b"other-org")

    removed = cleanup_orphaned_project_uploads(
        storage,
        organization_id=org_a,
        project_id=proj_1,
        active_storage_keys={key_active},
    )
    assert removed == 1
    assert storage.exists(key_active) is True
    assert storage.exists(key_orphan) is False
    assert storage.exists(key_other_proj) is True
    assert storage.exists(key_other_org) is True

    # Prefix delete on org_a does not affect org_b
    deleted_org_a = storage.delete_prefix(build_organization_prefix(org_a))
    assert deleted_org_a == 2
    assert storage.list_keys(build_project_uploads_prefix(org_a, proj_1)) == []
    assert storage.exists(key_other_org) is True


def test_settings_resolved_storage_root_anchors_relative_path(tmp_path: Path) -> None:
    rel_settings = Settings(storage_local_root=".local_storage")
    assert rel_settings.resolved_storage_root.is_absolute()
    assert rel_settings.resolved_storage_root.name == ".local_storage"
    assert rel_settings.resolved_storage_root.parent.name == "backend"

    abs_target = tmp_path / "shared_blobs"
    abs_settings = Settings(storage_local_root=str(abs_target))
    assert abs_settings.resolved_storage_root == abs_target.resolve()
