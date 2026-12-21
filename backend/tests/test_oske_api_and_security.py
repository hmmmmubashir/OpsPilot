"""Security, RBAC, IDOR, CSRF, and PostgreSQL composite-FK integrity tests for OSKE."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_celery_client
from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.main import create_app
from app.models.document import DocumentStatus
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import (
    CodeAnalysisRun,
    CodeAnalysisStatus,
    CodeEntity,
    CodeEntityType,
    CodeRelationship,
    CodeRelationshipType,
    RelationshipProvenance,
    RelationshipResolutionStatus,
    RepositorySnapshot,
    RepositorySnapshotFile,
    RepositorySnapshotStatus,
)
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.services.code_analysis_service import CodeAnalysisExecutor


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _api_settings() -> Settings:
    base = load_app_settings()
    return base.model_copy(
        update={
            "app_env": "test",
            "log_level": "WARNING",
            "auth_rate_limit_enabled": False,
            "redis_db": 15,
            "celery_broker_db": 15,
        }
    )


def _register(client: TestClient, email: str) -> tuple[uuid.UUID, uuid.UUID]:
    csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    resp = client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={"email": email, "password": "StrongPassword!123", "full_name": "Tester"},
    )
    assert resp.status_code == 201
    data = resp.json()
    return uuid.UUID(str(data["id"])), uuid.UUID(str(data["organizations"][0]["organization_id"]))


def test_oske_database_composite_fk_constraints_prevent_cross_run_and_cross_snapshot_edges(
    db_engine: Engine,
) -> None:
    """Verify PostgreSQL composite FKs reject cross-run/cross-snapshot edges & bad versions."""
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"FK Org {suffix}", slug=f"fk-org-{suffix}")
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name="FK Proj", slug=f"fk-proj-{suffix}")
        db.add(proj)
        db.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=None,
            github_repo_id=333_000 + int(suffix[:4], 16),
            owner_name="acme",
            repo_name="fkcheck",
            full_name="acme/fkcheck",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/fkcheck",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()

        doc = DocumentRepository(db).upsert_repo_file(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            file_path="main.py",
            title="main.py",
            mime_type="text/plain",
            language="python",
            commit_sha="c1",
            status=DocumentStatus.EXTRACTED,
        )
        v1 = DocumentRepository(db).add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="def f(): pass",
            size_bytes=13,
            line_count=1,
            git_blob_sha="b1",
            commit_sha="c1",
        )
        v_outside = DocumentRepository(db).add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="def g(): pass",
            size_bytes=13,
            line_count=1,
            git_blob_sha="b2",
            commit_sha="c2",
        )

        oske = OSKERepository(db)
        snap1 = oske.record_snapshot_with_manifest(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            commit_sha="c1",
            tree_sha="t1",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=1,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=doc.id,
                    document_version_id=v1.id,
                    file_path="main.py",
                    git_blob_sha="b1",
                    language="python",
                )
            ],
        )
        snap2 = oske.record_snapshot_with_manifest(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            commit_sha="c2",
            tree_sha="t2",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=1,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=doc.id,
                    document_version_id=v_outside.id,
                    file_path="main.py",
                    git_blob_sha="b2",
                    language="python",
                )
            ],
        )
        from datetime import UTC, datetime

        run1 = oske.create_analysis_run(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            snapshot_id=snap1.id,
            parser_version="v1",
            grammar_fingerprint="g1",
            started_at=datetime.now(UTC),
        )
        run2 = oske.create_analysis_run(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            snapshot_id=snap2.id,
            parser_version="v1",
            grammar_fingerprint="g1",
            started_at=datetime.now(UTC),
        )
        e1 = CodeEntity(
            id=uuid.uuid4(),
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            snapshot_id=snap1.id,
            analysis_run_id=run1.id,
            parent_entity_id=None,
            source_document_version_id=v1.id,
            entity_type=CodeEntityType.FILE.value,
            name="main.py",
            qualified_name="main.py",
            entity_fingerprint=uuid.uuid4().hex,
            path="main.py",
            language="python",
        )
        e2 = CodeEntity(
            id=uuid.uuid4(),
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            snapshot_id=snap2.id,
            analysis_run_id=run2.id,
            parent_entity_id=None,
            source_document_version_id=v_outside.id,
            entity_type=CodeEntityType.FILE.value,
            name="main.py",
            qualified_name="main.py",
            entity_fingerprint=uuid.uuid4().hex,
            path="main.py",
            language="python",
        )
        db.add_all([e1, e2])
        db.commit()
        org_id, proj_id, repo_id, snap1_id, run1_id, e1_id, e2_id, v_outside_id = (
            org.id,
            proj.id,
            repo.id,
            snap1.id,
            run1.id,
            e1.id,
            e2.id,
            v_outside.id,
        )

    try:
        # 1. Cross-analysis-run parent_entity_id rejected by PostgreSQL composite FK
        with factory() as db:
            db.add(
                CodeEntity(
                    id=uuid.uuid4(),
                    organization_id=org_id,
                    project_id=proj_id,
                    repository_id=repo_id,
                    snapshot_id=snap1_id,
                    analysis_run_id=run1_id,
                    parent_entity_id=e2_id,
                    source_document_version_id=None,
                    entity_type=CodeEntityType.FUNCTION.value,
                    name="bad_child",
                    qualified_name="bad_child",
                    entity_fingerprint=uuid.uuid4().hex,
                    path="main.py",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        # 2. Entity citing DocumentVersion outside its snapshot manifest rejected
        with factory() as db:
            db.add(
                CodeEntity(
                    id=uuid.uuid4(),
                    organization_id=org_id,
                    project_id=proj_id,
                    repository_id=repo_id,
                    snapshot_id=snap1_id,
                    analysis_run_id=run1_id,
                    parent_entity_id=None,
                    source_document_version_id=v_outside_id,
                    entity_type=CodeEntityType.FILE.value,
                    name="main.py",
                    qualified_name="main.py",
                    entity_fingerprint=uuid.uuid4().hex,
                    path="main.py",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        # 3. Cross-snapshot/cross-run relationship rejected
        with factory() as db:
            db.add(
                CodeRelationship(
                    organization_id=org_id,
                    project_id=proj_id,
                    repository_id=repo_id,
                    snapshot_id=snap1_id,
                    analysis_run_id=run1_id,
                    source_entity_id=e1_id,
                    target_entity_id=e2_id,
                    relationship_type=CodeRelationshipType.CALLS.value,
                    relationship_fingerprint=uuid.uuid4().hex,
                    target_name="bad",
                    source_path="main.py",
                    resolution_status=RelationshipResolutionStatus.RESOLVED.value,
                    resolution_provenance=RelationshipProvenance.STATICALLY_RESOLVED.value,
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_oske_database_enforces_project_repo_doc_and_version_consistency(
    db_engine: Engine,
) -> None:
    """Verify PostgreSQL composite FKs block cross-project/repo/doc/version mismatches directly."""
    from datetime import UTC, datetime

    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"Tenant Inv {suffix}", slug=f"tenant-inv-{suffix}")
        db.add(org)
        db.flush()

        proj_a = Project(organization_id=org.id, name="Proj A", slug=f"proj-a-{suffix}")
        proj_b = Project(organization_id=org.id, name="Proj B", slug=f"proj-b-{suffix}")
        db.add_all([proj_a, proj_b])
        db.flush()

        base_repo_id = 440_000 + int(suffix[:4], 16)
        repo_a = Repository(
            organization_id=org.id,
            project_id=proj_a.id,
            integration_id=None,
            github_repo_id=base_repo_id,
            owner_name="acme",
            repo_name="repo-a",
            full_name="acme/repo-a",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/repo-a",
            index_status=RepositoryIndexStatus.READY.value,
        )
        repo_b = Repository(
            organization_id=org.id,
            project_id=proj_b.id,
            integration_id=None,
            github_repo_id=base_repo_id + 1,
            owner_name="acme",
            repo_name="repo-b",
            full_name="acme/repo-b",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/repo-b",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add_all([repo_a, repo_b])
        db.flush()

        doc_repo = DocumentRepository(db)
        doc_a = doc_repo.upsert_repo_file(
            organization_id=org.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            file_path="a.py",
            title="a.py",
            language="python",
            mime_type="text/x-python",
            commit_sha="ca1",
            status=DocumentStatus.EXTRACTED,
        )
        ver_a = doc_repo.add_new_version(
            organization_id=org.id,
            project_id=proj_a.id,
            document_id=doc_a.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="def a(): return 1\n",
            size_bytes=18,
            line_count=1,
            git_blob_sha="ba1",
            commit_sha="ca1",
        )
        doc_b = doc_repo.upsert_repo_file(
            organization_id=org.id,
            project_id=proj_b.id,
            repository_id=repo_b.id,
            file_path="b.py",
            title="b.py",
            language="python",
            mime_type="text/x-python",
            commit_sha="cb1",
            status=DocumentStatus.EXTRACTED,
        )
        ver_b = doc_repo.add_new_version(
            organization_id=org.id,
            project_id=proj_b.id,
            document_id=doc_b.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="def b(): return 2\n",
            size_bytes=18,
            line_count=1,
            git_blob_sha="bb1",
            commit_sha="cb1",
        )

        oske = OSKERepository(db)
        snap_a = oske.record_snapshot_with_manifest(
            organization_id=org.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            commit_sha="ca1",
            tree_sha="ta1",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=1,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=doc_a.id,
                    document_version_id=ver_a.id,
                    file_path="a.py",
                    git_blob_sha="ba1",
                    language="python",
                )
            ],
        )
        run_a = oske.create_analysis_run(
            organization_id=org.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            snapshot_id=snap_a.id,
            parser_version="v1",
            grammar_fingerprint="g1",
            started_at=datetime.now(UTC),
        )
        ent_a = CodeEntity(
            id=uuid.uuid4(),
            organization_id=org.id,
            project_id=proj_a.id,
            repository_id=repo_a.id,
            snapshot_id=snap_a.id,
            analysis_run_id=run_a.id,
            parent_entity_id=None,
            source_document_version_id=ver_a.id,
            entity_type=CodeEntityType.FILE.value,
            name="a.py",
            qualified_name="a.py",
            entity_fingerprint=uuid.uuid4().hex,
            path="a.py",
            language="python",
        )
        db.add(ent_a)
        db.commit()

        ids = {
            "org": org.id,
            "proj_a": proj_a.id,
            "proj_b": proj_b.id,
            "repo_a": repo_a.id,
            "repo_b": repo_b.id,
            "doc_a": doc_a.id,
            "doc_b": doc_b.id,
            "ver_a": ver_a.id,
            "ver_b": ver_b.id,
            "snap_a": snap_a.id,
            "run_a": run_a.id,
            "ent_a": ent_a.id,
        }

    try:
        # A. Snapshot referencing repository from another project in the same org -> rejected
        with factory() as db:
            db.add(
                RepositorySnapshot(
                    organization_id=ids["org"],
                    project_id=ids["proj_b"],
                    repository_id=ids["repo_a"],
                    commit_sha="c_bad",
                    tree_sha="t_bad",
                    status=RepositorySnapshotStatus.COMPLETE.value,
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        # B1. Manifest referencing a document from another repository/project -> rejected
        with factory() as db:
            db.add(
                RepositorySnapshotFile(
                    organization_id=ids["org"],
                    project_id=ids["proj_a"],
                    repository_id=ids["repo_a"],
                    snapshot_id=ids["snap_a"],
                    document_id=ids["doc_b"],
                    document_version_id=ids["ver_b"],
                    file_path="stolen.py",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        # B2. Manifest pairing Document A with Document B's version -> rejected
        with factory() as db:
            db.add(
                RepositorySnapshotFile(
                    organization_id=ids["org"],
                    project_id=ids["proj_a"],
                    repository_id=ids["repo_a"],
                    snapshot_id=ids["snap_a"],
                    document_id=ids["doc_a"],
                    document_version_id=ids["ver_b"],
                    file_path="mismatch_ver.py",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        # B3. Manifest with mismatched project/repository against parent snapshot -> rejected
        with factory() as db:
            db.add(
                RepositorySnapshotFile(
                    organization_id=ids["org"],
                    project_id=ids["proj_b"],
                    repository_id=ids["repo_b"],
                    snapshot_id=ids["snap_a"],
                    document_id=ids["doc_b"],
                    document_version_id=ids["ver_b"],
                    file_path="wrong_parent_proj.py",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        # C. Analysis run referencing mismatched project/repo for snapshot -> rejected
        with factory() as db:
            db.add(
                CodeAnalysisRun(
                    organization_id=ids["org"],
                    project_id=ids["proj_b"],
                    repository_id=ids["repo_a"],
                    snapshot_id=ids["snap_a"],
                    parser_version="v1",
                    grammar_fingerprint="g1",
                    analysis_key=uuid.uuid4().hex,
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        # D. Entity referencing mismatched project/repo for snapshot/run -> rejected
        with factory() as db:
            db.add(
                CodeEntity(
                    organization_id=ids["org"],
                    project_id=ids["proj_b"],
                    repository_id=ids["repo_a"],
                    snapshot_id=ids["snap_a"],
                    analysis_run_id=ids["run_a"],
                    parent_entity_id=None,
                    source_document_version_id=None,
                    entity_type=CodeEntityType.FILE.value,
                    name="bad.py",
                    qualified_name="bad.py",
                    entity_fingerprint=uuid.uuid4().hex,
                    path="bad.py",
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        # E. Relationship referencing mismatched project/repo for snapshot/run -> rejected
        with factory() as db:
            db.add(
                CodeRelationship(
                    organization_id=ids["org"],
                    project_id=ids["proj_b"],
                    repository_id=ids["repo_a"],
                    snapshot_id=ids["snap_a"],
                    analysis_run_id=ids["run_a"],
                    source_entity_id=ids["ent_a"],
                    target_entity_id=None,
                    relationship_type=CodeRelationshipType.CALLS.value,
                    relationship_fingerprint=uuid.uuid4().hex,
                    target_name="foo",
                    source_path="a.py",
                    resolution_status=RelationshipResolutionStatus.UNRESOLVED.value,
                    resolution_provenance=RelationshipProvenance.UNRESOLVED.value,
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

        # Existing valid records remain intact and queryable
        with factory() as db:
            repo_q = OSKERepository(db)
            loaded_snap = repo_q.get_snapshot_by_id(
                ids["org"], ids["proj_a"], ids["repo_a"], ids["snap_a"]
            )
            assert loaded_snap is not None
            manifest = repo_q.list_snapshot_manifest_with_versions(ids["org"], ids["snap_a"])
            assert len(manifest) == 1 and manifest[0][1].id == ids["ver_a"]
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == ids["org"]))
            cleanup.commit()


def test_oske_api_rbac_idor_csrf_incomplete_snapshot_and_retry(db_engine: Engine) -> None:
    """Verify /code-structure routes enforce CSRF, 403 viewer, 404 IDOR, and 409 conflicts."""
    settings = _api_settings()
    factory = _session_factory(db_engine)
    app = create_app(settings)
    mock_celery = MagicMock()
    mock_celery.send_task.return_value = MagicMock(id="celery-oske-1")

    def _override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_celery_client] = lambda: mock_celery

    suffix = uuid.uuid4().hex[:8]
    c_owner = TestClient(app)
    c_viewer = TestClient(app)
    c_other = TestClient(app)

    owner_id, org_a = _register(c_owner, f"oske-owner-{suffix}@example.com")
    viewer_id, org_v = _register(c_viewer, f"oske-viewer-{suffix}@example.com")
    other_id, org_o = _register(c_other, f"oske-other-{suffix}@example.com")

    with factory() as db:
        db.add(
            Membership(organization_id=org_a, user_id=viewer_id, role=MembershipRole.VIEWER.value)
        )
        proj = Project(organization_id=org_a, name="OSKE API", slug=f"oske-api-{suffix}")
        db.add(proj)
        db.flush()
        repo = Repository(
            organization_id=org_a,
            project_id=proj.id,
            integration_id=None,
            github_repo_id=444_000 + int(suffix[:4], 16),
            owner_name="acme",
            repo_name="api",
            full_name="acme/api",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/api",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()
        doc = DocumentRepository(db).upsert_repo_file(
            organization_id=org_a,
            project_id=proj.id,
            repository_id=repo.id,
            file_path="app/main.py",
            title="main.py",
            mime_type="text/plain",
            language="python",
            commit_sha="abc123",
            status=DocumentStatus.EXTRACTED,
        )
        ver = DocumentRepository(db).add_new_version(
            organization_id=org_a,
            project_id=proj.id,
            document_id=doc.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="def greet() -> str:\n    return 'hi'\n",
            size_bytes=33,
            line_count=2,
            git_blob_sha="blob_main",
            commit_sha="abc123",
        )
        oske = OSKERepository(db)
        snap = oske.record_snapshot_with_manifest(
            organization_id=org_a,
            project_id=proj.id,
            repository_id=repo.id,
            commit_sha="abc123",
            tree_sha="tree123",
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=1,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=doc.id,
                    document_version_id=ver.id,
                    file_path="app/main.py",
                    git_blob_sha="blob_main",
                    language="python",
                )
            ],
        )
        bad_snap = oske.record_snapshot_with_manifest(
            organization_id=org_a,
            project_id=proj.id,
            repository_id=repo.id,
            commit_sha="inc999",
            tree_sha="tinc999",
            status=RepositorySnapshotStatus.INCOMPLETE,
            expected_file_count=2,
            manifest_entries=[],
        )
        db.commit()
        proj_id, repo_id, snap_id, bad_snap_id = proj.id, repo.id, snap.id, bad_snap.id

    try:
        base = (
            f"/api/v1/organizations/{org_a}/projects/{proj_id}/repositories/{repo_id}"
            "/code-structure"
        )
        csrf_owner = c_owner.cookies.get("opspilot_csrf") or ""
        csrf_viewer = c_viewer.cookies.get("opspilot_csrf") or ""
        csrf_other = c_other.cookies.get("opspilot_csrf") or ""

        # Missing CSRF -> 403
        assert (
            c_owner.post(f"{base}/analyze", json={"snapshot_id": str(snap_id)}).status_code == 403
        )

        # Viewer forbidden from triggering analysis -> 403
        assert (
            c_viewer.post(
                f"{base}/analyze",
                headers={"X-CSRF-Token": csrf_viewer},
                json={"snapshot_id": str(snap_id)},
            ).status_code
            == 403
        )

        # Cross-tenant Org B receives 404 across all endpoints
        assert (
            c_other.post(
                f"{base}/analyze",
                headers={"X-CSRF-Token": csrf_other},
                json={"snapshot_id": str(snap_id)},
            ).status_code
            == 404
        )
        assert c_other.get(f"{base}/status").status_code == 404
        assert c_other.get(f"{base}/snapshots").status_code == 404

        # Incomplete snapshot trigger -> 409 Conflict
        assert (
            c_owner.post(
                f"{base}/analyze",
                headers={"X-CSRF-Token": csrf_owner},
                json={"snapshot_id": str(bad_snap_id)},
            ).status_code
            == 409
        )

        # Owner triggers valid snapshot analysis -> 202 + duplicate 409
        trig = c_owner.post(
            f"{base}/analyze",
            headers={"X-CSRF-Token": csrf_owner},
            json={"snapshot_id": str(snap_id)},
        )
        assert trig.status_code == 202
        job_id = uuid.UUID(trig.json()["id"])
        assert (
            c_owner.post(
                f"{base}/analyze",
                headers={"X-CSRF-Token": csrf_owner},
                json={"snapshot_id": str(snap_id)},
            ).status_code
            == 409
        )

        # Execute worker & query status, runs, summary, entities, & relationships as Viewer
        exec_res = CodeAnalysisExecutor(
            session_factory=factory, settings=settings
        ).execute_analysis_job(org_a, job_id, queued_via_celery=False)
        assert exec_res.outcome == CodeAnalysisStatus.COMPLETED.value

        assert c_viewer.get(f"{base}/status").status_code == 200
        assert c_viewer.get(f"{base}/snapshots").json()["total"] == 2
        assert c_viewer.get(f"{base}/runs").json()["total"] == 1
        assert c_viewer.get(f"{base}/summary").json()["entities_count"] >= 4

        ent_resp = c_viewer.get(f"{base}/entities?entity_type=function").json()
        assert ent_resp["total"] == 1
        fn_id = ent_resp["items"][0]["id"]
        assert ent_resp["items"][0]["name"] == "greet"

        detail = c_viewer.get(f"{base}/entities/{fn_id}").json()
        assert len(detail["ancestors"]) >= 2
        assert (
            c_viewer.get(f"{base}/entities/{fn_id}/relationships?direction=both").status_code == 200
        )
        assert c_other.get(f"{base}/entities/{fn_id}").status_code == 404

        # Retry workflow test: mark job failed -> viewer 403 -> owner 202
        with factory() as db:
            jrow = IngestionJobRepository(db).get_by_id(org_a, job_id)
            assert jrow is not None
            jrow.status = "failed"
            db.commit()
        assert (
            c_viewer.post(
                f"{base}/jobs/{job_id}/retry", headers={"X-CSRF-Token": csrf_viewer}
            ).status_code
            == 403
        )
        assert (
            c_owner.post(
                f"{base}/jobs/{job_id}/retry", headers={"X-CSRF-Token": csrf_owner}
            ).status_code
            == 202
        )
    finally:
        app.dependency_overrides.clear()
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id.in_([org_a, org_v, org_o])))
            cleanup.execute(delete(User).where(User.id.in_([owner_id, viewer_id, other_id])))
            cleanup.commit()
