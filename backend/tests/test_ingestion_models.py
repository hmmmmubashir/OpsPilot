"""PostgreSQL integration tests for Document, DocumentVersion, and IngestionJob constraints."""

import threading
import uuid

import pytest
from sqlalchemy import Engine, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.document import (
    Document,
    DocumentSourceType,
    DocumentStatus,
    DocumentVersion,
)
from app.models.ingestion_job import (
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
)
from app.models.organization import Organization
from app.models.project import Project
from app.models.repository import Repository
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository


def _create_tenant_graph(
    db: Session,
    *,
    slug_suffix: str,
    github_repo_id: int,
) -> tuple[Organization, Project, Repository]:
    org = Organization(name=f"Org {slug_suffix}", slug=f"org-{slug_suffix}")
    db.add(org)
    db.flush()

    project = Project(
        organization_id=org.id,
        name=f"Project {slug_suffix}",
        slug=f"proj-{slug_suffix}",
    )
    db.add(project)
    db.flush()

    repo = Repository(
        organization_id=org.id,
        project_id=project.id,
        integration_id=None,
        github_repo_id=github_repo_id,
        owner_name="acme",
        repo_name=f"service-{slug_suffix}",
        full_name=f"acme/service-{slug_suffix}",
        default_branch="main",
        is_private=True,
        html_url=f"https://github.com/acme/service-{slug_suffix}",
    )
    db.add(repo)
    db.flush()
    return org, project, repo


def test_composite_foreign_keys_reject_cross_tenant_associations(db_session: Session) -> None:
    org_a, proj_a, repo_a = _create_tenant_graph(
        db_session,
        slug_suffix=uuid.uuid4().hex[:8],
        github_repo_id=10101,
    )
    org_b, proj_b, repo_b = _create_tenant_graph(
        db_session,
        slug_suffix=uuid.uuid4().hex[:8],
        github_repo_id=20202,
    )

    # Document with Org A + Org B's project must fail composite FK
    with pytest.raises(IntegrityError), db_session.begin_nested():
        cross_doc = Document(
            organization_id=org_a.id,
            project_id=proj_b.id,
            repository_id=None,
            source_type=DocumentSourceType.UPLOADED_DOC.value,
            title="Cross Tenant Doc",
            file_path="spec.md",
            mime_type="text/markdown",
            raw_file_sha256="a" * 64,
            raw_storage_key=f"org/{org_a.id}/projects/{proj_b.id}/uploads/1.bin",
        )
        db_session.add(cross_doc)
        db_session.flush()

    # DocumentVersion referencing Org B's Document under Org A must fail composite FK
    valid_doc_b = DocumentRepository(db_session).create_uploaded_document(
        organization_id=org_b.id,
        project_id=proj_b.id,
        title="Spec B",
        file_path="spec.md",
        mime_type="text/markdown",
        language="markdown",
        raw_file_sha256="b" * 64,
        raw_storage_key=f"org/{org_b.id}/projects/{proj_b.id}/uploads/b.bin",
    )
    with pytest.raises(IntegrityError), db_session.begin_nested():
        cross_ver = DocumentVersion(
            organization_id=org_a.id,
            project_id=proj_a.id,
            document_id=valid_doc_b.id,
            version_number=1,
            content_hash="c" * 64,
            size_bytes=5,
            content_text="hello",
            is_current=True,
        )
        db_session.add(cross_ver)
        db_session.flush()

    # IngestionJob referencing Org A + Org B's repository must fail composite FK
    with pytest.raises(IntegrityError), db_session.begin_nested():
        cross_job = IngestionJob(
            organization_id=org_a.id,
            project_id=proj_a.id,
            repository_id=repo_b.id,
            job_type=IngestionJobType.REPO_SYNC.value,
        )
        db_session.add(cross_job)
        db_session.flush()
    assert repo_a.id != repo_b.id


def test_duplicate_uploaded_raw_sha256_unique_within_project_only(db_session: Session) -> None:
    org_a, proj_a1, _ = _create_tenant_graph(
        db_session,
        slug_suffix=uuid.uuid4().hex[:8],
        github_repo_id=30303,
    )
    proj_a2 = Project(organization_id=org_a.id, name="Second", slug=f"proj2-{uuid.uuid4().hex[:6]}")
    db_session.add(proj_a2)
    db_session.flush()

    repo = DocumentRepository(db_session)
    shared_sha = "f" * 64
    doc1_id = uuid.uuid4()
    doc2_id = uuid.uuid4()

    repo.create_uploaded_document(
        document_id=doc1_id,
        organization_id=org_a.id,
        project_id=proj_a1.id,
        title="Runbook",
        file_path="runbook.pdf",
        mime_type="application/pdf",
        language="pdf",
        raw_file_sha256=shared_sha,
        raw_storage_key=f"org/{org_a.id}/projects/{proj_a1.id}/uploads/{doc1_id}.bin",
    )

    # Duplicate upload of same binary in same project raises IntegrityError atomically
    with pytest.raises(IntegrityError), db_session.begin_nested():
        repo.create_uploaded_document(
            document_id=doc2_id,
            organization_id=org_a.id,
            project_id=proj_a1.id,
            title="Runbook Duplicate",
            file_path="runbook-copy.pdf",
            mime_type="application/pdf",
            language="pdf",
            raw_file_sha256=shared_sha,
            raw_storage_key=f"org/{org_a.id}/projects/{proj_a1.id}/uploads/{doc2_id}.bin",
        )

    # Same file uploaded into a DIFFERENT project succeeds
    doc_other_proj_id = uuid.uuid4()
    doc_other = repo.create_uploaded_document(
        document_id=doc_other_proj_id,
        organization_id=org_a.id,
        project_id=proj_a2.id,
        title="Runbook Project 2",
        file_path="runbook.pdf",
        mime_type="application/pdf",
        language="pdf",
        raw_file_sha256=shared_sha,
        raw_storage_key=f"org/{org_a.id}/projects/{proj_a2.id}/uploads/{doc_other_proj_id}.bin",
    )
    assert doc_other.project_id == proj_a2.id


def test_historical_repo_versions_pinning_retention_and_preview_contract(
    db_session: Session,
) -> None:
    org, project, repo = _create_tenant_graph(
        db_session,
        slug_suffix=uuid.uuid4().hex[:8],
        github_repo_id=40404,
    )
    doc_repo = DocumentRepository(db_session)

    doc = doc_repo.upsert_repo_file(
        organization_id=org.id,
        project_id=project.id,
        repository_id=repo.id,
        file_path="backend/app/auth.py",
        title="auth.py",
        mime_type="text/plain",
        language="python",
        commit_sha="commit_111",
    )

    # Create v1 at commit_111 and pin it (simulating investigation evidence reference)
    v1 = doc_repo.add_new_version(
        organization_id=org.id,
        project_id=project.id,
        document_id=doc.id,
        content_hash="1" * 64,
        git_blob_sha="blob_1",
        commit_sha="commit_111",
        content_text="def auth():\n    return 'v1'\n",
        size_bytes=27,
        line_count=2,
        is_pinned=True,
    )
    assert v1.version_number == 1
    assert v1.is_current is True

    # Unchanged file observed at commit_222 updates last_seen_commit_sha instead of duplicating row
    doc_repo.mark_version_seen_at_commit(org.id, v1.id, "commit_222")
    assert doc_repo.get_version_by_commit(org.id, doc.id, "commit_222") == v1

    # Add versions 2..5 (changing content each time)
    for idx in range(2, 6):
        text_body = ("Z" * 4500) + f"\nversion={idx}"
        doc_repo.add_new_version(
            organization_id=org.id,
            project_id=project.id,
            document_id=doc.id,
            content_hash=f"{idx}" * 64,
            git_blob_sha=f"blob_{idx}",
            commit_sha=f"commit_{idx * 111}",
            content_text=text_body,
            size_bytes=len(text_body.encode("utf-8")),
            line_count=2,
        )

    versions_before_prune = doc_repo.list_versions(org.id, doc.id)
    assert [v.version_number for v in versions_before_prune] == [5, 4, 3, 2, 1]
    assert [v.is_current for v in versions_before_prune] == [True, False, False, False, False]

    # Single current partial unique index rejects concurrent second is_current=True row
    with pytest.raises(IntegrityError), db_session.begin_nested():
        dup_current = DocumentVersion(
            organization_id=org.id,
            project_id=project.id,
            document_id=doc.id,
            version_number=99,
            content_hash="9" * 64,
            content_text="illegal current",
            size_bytes=15,
            is_current=True,
        )
        db_session.add(dup_current)
        db_session.flush()

    # Prune unpinned versions with retention_limit=3:
    # keeps current v5 + recent unpinned v4, v3 -> deletes unpinned v2, keeps pinned v1
    deleted_count = doc_repo.prune_unpinned_versions(org.id, doc.id, retention_limit=3)
    assert deleted_count == 1
    remaining = [v.version_number for v in doc_repo.list_versions(org.id, doc.id)]
    assert remaining == [5, 4, 3, 1]

    # Preview obeys 4000-char cap and cross-tenant isolation
    preview = doc_repo.get_document_preview(org.id, doc.id, max_chars=4000)
    assert preview is not None
    assert len(preview.preview) == 4000
    assert preview.truncated is True
    assert preview.version_number == 5
    assert doc_repo.get_document_preview(uuid.uuid4(), doc.id) is None


def test_repository_unlink_cascades_repo_files_only_and_preserves_uploads(
    db_session: Session,
) -> None:
    org, project, repo = _create_tenant_graph(
        db_session,
        slug_suffix=uuid.uuid4().hex[:8],
        github_repo_id=50505,
    )
    doc_repo = DocumentRepository(db_session)

    repo_doc = doc_repo.upsert_repo_file(
        organization_id=org.id,
        project_id=project.id,
        repository_id=repo.id,
        file_path="src/main.py",
        title="main.py",
        mime_type="text/plain",
        language="python",
        commit_sha="abc123",
    )
    doc_repo.add_new_version(
        organization_id=org.id,
        project_id=project.id,
        document_id=repo_doc.id,
        content_hash="d" * 64,
        commit_sha="abc123",
        content_text="print('hi')",
        size_bytes=11,
    )

    upload_id = uuid.uuid4()
    upload_doc = doc_repo.create_uploaded_document(
        document_id=upload_id,
        organization_id=org.id,
        project_id=project.id,
        title="Design Spec",
        file_path="design-spec.pdf",
        mime_type="application/pdf",
        language="pdf",
        raw_file_sha256="e" * 64,
        raw_storage_key=f"org/{org.id}/projects/{project.id}/uploads/{upload_id}.bin",
        status=DocumentStatus.EXTRACTED,
    )
    db_session.flush()

    db_session.delete(repo)
    db_session.flush()

    assert doc_repo.get_by_id(org.id, repo_doc.id) is None
    assert (
        db_session.scalar(select(DocumentVersion).where(DocumentVersion.document_id == repo_doc.id))
        is None
    )
    assert doc_repo.get_by_id(org.id, upload_doc.id) is not None


def test_ingestion_job_constraints_and_durable_dispatch_state(db_session: Session) -> None:
    org, project, repo = _create_tenant_graph(
        db_session,
        slug_suffix=uuid.uuid4().hex[:8],
        github_repo_id=60606,
    )
    job_repo = IngestionJobRepository(db_session)

    job = job_repo.create_repo_sync_job(
        organization_id=org.id,
        project_id=project.id,
        repository_id=repo.id,
        target_commit_sha="head123",
        idempotency_key="repo-sync:1",
    )
    assert job.status == IngestionJobStatus.QUEUED.value
    assert job.dispatched_at is None

    # Durable reconciler discovers undispatched queued jobs
    undispatched = job_repo.list_undispatched_queued_jobs()
    assert any(item.id == job.id for item in undispatched)

    # Partial unique index blocks duplicate active repo_sync for the same repository
    with pytest.raises(IntegrityError), db_session.begin_nested():
        job_repo.create_repo_sync_job(
            organization_id=org.id,
            project_id=project.id,
            repository_id=repo.id,
        )

    # After completing job, a new repo_sync job is allowed
    org2, proj2, repo2 = _create_tenant_graph(
        db_session,
        slug_suffix=uuid.uuid4().hex[:8],
        github_repo_id=70707,
    )
    job2 = job_repo.create_repo_sync_job(
        organization_id=org2.id,
        project_id=proj2.id,
        repository_id=repo2.id,
    )
    job_repo.mark_dispatched(org2.id, job2.id, celery_task_id="celery-task-1")
    undispatched_after = job_repo.list_undispatched_queued_jobs()
    assert any(item.id == job.id for item in undispatched_after)
    assert all(item.id != job2.id for item in undispatched_after)
    job_repo.mark_running(org2.id, job2.id)
    assert job2.attempt_count == 1
    job_repo.mark_terminal(
        org2.id,
        job2.id,
        status=IngestionJobStatus.COMPLETED,
        total_items=10,
        processed_items=9,
        skipped_items=1,
        failed_items=0,
    )
    follow_up = job_repo.create_repo_sync_job(
        organization_id=org2.id,
        project_id=proj2.id,
        repository_id=repo2.id,
    )
    assert follow_up.id != job2.id

    # Invalid job target constraint (both repository_id and document_id NULL) must fail
    with pytest.raises(IntegrityError), db_session.begin_nested():
        invalid_job = IngestionJob(
            organization_id=org2.id,
            project_id=proj2.id,
            repository_id=None,
            document_id=None,
            job_type=IngestionJobType.REPO_SYNC.value,
        )
        db_session.add(invalid_job)
        db_session.flush()


def test_concurrent_duplicate_uploaded_raw_sha256_prevented_across_sessions(
    db_engine: Engine,
) -> None:
    """Verify concurrent identical uploads yield one commit and one IntegrityError."""
    suffix = uuid.uuid4().hex[:8]
    with Session(db_engine) as setup_session:
        org = Organization(name=f"Conc Org {suffix}", slug=f"conc-org-{suffix}")
        setup_session.add(org)
        setup_session.flush()
        project = Project(
            organization_id=org.id,
            name=f"Conc Proj {suffix}",
            slug=f"conc-proj-{suffix}",
        )
        setup_session.add(project)
        setup_session.commit()
        org_id = org.id
        project_id = project.id

    shared_sha = "7" * 64
    barrier = threading.Barrier(2)
    results: list[str] = []
    results_lock = threading.Lock()

    def _upload_worker(worker_idx: int) -> None:
        doc_id = uuid.uuid4()
        with Session(db_engine) as session:
            barrier.wait(timeout=5)
            try:
                DocumentRepository(session).create_uploaded_document(
                    document_id=doc_id,
                    organization_id=org_id,
                    project_id=project_id,
                    title=f"concurrent-{worker_idx}.pdf",
                    file_path=f"concurrent-{worker_idx}.pdf",
                    mime_type="application/pdf",
                    language="pdf",
                    raw_file_sha256=shared_sha,
                    raw_storage_key=f"org/{org_id}/projects/{project_id}/uploads/{doc_id}.bin",
                )
                session.commit()
                outcome = "committed"
            except IntegrityError:
                session.rollback()
                outcome = "integrity_error"
            with results_lock:
                results.append(outcome)

    try:
        threads = [
            threading.Thread(target=_upload_worker, args=(1,)),
            threading.Thread(target=_upload_worker, args=(2,)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        assert sorted(results) == ["committed", "integrity_error"]
    finally:
        with Session(db_engine) as cleanup_session:
            cleanup_session.execute(delete(Organization).where(Organization.id == org_id))
            cleanup_session.commit()
