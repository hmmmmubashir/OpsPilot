"""Integration tests for document uploads, extraction workers, cleanup, and project jobs."""

import json
import threading
import uuid
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from redis import Redis
from sqlalchemy import Engine, delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_blob_storage, get_celery_client
from app.core.config import Settings
from app.db.session import get_db
from app.main import create_app
from app.models import (
    Document,
    DocumentStatus,
    DocumentVersion,
    Membership,
    MembershipRole,
    Organization,
    Project,
    Repository,
    User,
)
from app.models.ingestion_job import IngestionJobStatus, IngestionJobType
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.services.document_service import (
    DocumentExtractionExecutor,
    DocumentService,
    DuplicateDocumentUploadError,
    RetryableExtractionTaskError,
)
from app.storage import (
    LocalBlobStorage,
    StorageError,
    build_project_uploads_prefix,
    build_upload_storage_key,
)
from app.workers.celery_app import create_celery_app
from app.workers.dispatcher import IngestionDispatcher
from app.workers.ingestion_tasks import extract_document_task

TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-characters-long-12345"
TEST_CSRF_SECRET = "test-csrf-secret-key-different-from-jwt-secret-67890"


def _build_doc_settings(
    storage_root: Path,
    *,
    max_upload_bytes: int = 10 * 1024 * 1024,
    max_docx_uncompressed_bytes: int = 50 * 1024 * 1024,
) -> Settings:
    return Settings(
        app_name="OpsPilot Documents Test API",
        app_env="test",
        log_level="WARNING",
        cors_origins=["http://127.0.0.1:5173"],
        auth_jwt_secret_key=TEST_JWT_SECRET,
        auth_csrf_secret_key=TEST_CSRF_SECRET,
        auth_rate_limit_enabled=False,
        redis_db=15,
        celery_broker_db=15,
        storage_local_root=str(storage_root),
        ingestion_max_upload_bytes=max_upload_bytes,
        ingestion_max_pdf_pages=20,
        ingestion_max_docx_uncompressed_bytes=max_docx_uncompressed_bytes,
        ingestion_preview_max_chars=4000,
    )


def _session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=db_engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )


def _build_pdf_bytes(text: str, *, page_count: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        page = writer.add_blank_page(width=612, height=792)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font_dict)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        stream = DecodedStreamObject()
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1"))
        stream_ref = writer._add_object(stream)
        page[NameObject("/Contents")] = stream_ref
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_blank_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_docx_bytes(
    paragraphs: list[str],
    table_rows: list[list[str]] | None = None,
) -> bytes:
    doc = DocxDocument()
    for para in paragraphs:
        doc.add_paragraph(para)
    if table_rows:
        table = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_idx, row in enumerate(table_rows):
            for c_idx, val in enumerate(row):
                table.cell(r_idx, c_idx).text = val
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _register_and_get_csrf(
    client: TestClient,
    email: str,
    org_name: str,
) -> tuple[uuid.UUID, uuid.UUID, str]:
    csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    resp = client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": email,
            "password": "StrongPassword!123",
            "full_name": email.split("@")[0].title(),
            "organization_name": org_name,
        },
    )
    assert resp.status_code == 201
    user_id = uuid.UUID(resp.json()["id"])
    org_id = uuid.UUID(resp.json()["organizations"][0]["organization_id"])
    csrf = client.cookies.get("opspilot_csrf") or csrf
    return user_id, org_id, csrf


@pytest.fixture
def redis_db15() -> Iterator[Redis]:
    client = Redis(
        host="127.0.0.1",
        port=6379,
        db=15,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    client.flushdb()
    try:
        yield client
    finally:
        client.flushdb()
        client.close()


def test_upload_validation_rbac_csrf_idor_listing_preview_and_deletion(
    db_session: Session,
    tmp_path: Path,
) -> None:
    settings = _build_doc_settings(tmp_path / "storage", max_upload_bytes=256 * 1024)
    storage = LocalBlobStorage(settings.resolved_storage_root)
    mock_celery = MagicMock()

    app = create_app(settings=settings)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_blob_storage] = lambda: storage
    app.dependency_overrides[get_celery_client] = lambda: mock_celery

    owner_client = TestClient(app)
    other_client = TestClient(app)
    viewer_client = TestClient(app)

    owner_id, org_a, csrf_a = _register_and_get_csrf(
        owner_client,
        "docowner@example.com",
        "Doc Org A",
    )
    _, org_b, _ = _register_and_get_csrf(other_client, "docother@example.com", "Doc Org B")
    viewer_id, _, _ = _register_and_get_csrf(
        viewer_client,
        "docviewer@example.com",
        "Viewer Home",
    )

    db_session.add(
        Membership(organization_id=org_a, user_id=viewer_id, role=MembershipRole.VIEWER.value)
    )
    proj1 = Project(organization_id=org_a, name="Docs Alpha", slug="docs-alpha")
    proj2 = Project(organization_id=org_a, name="Docs Beta", slug="docs-beta")
    db_session.add_all([proj1, proj2])
    db_session.flush()

    v_csrf = viewer_client.get("/api/v1/auth/csrf").json()["csrf_token"]
    login_v = viewer_client.post(
        "/api/v1/auth/login",
        headers={"X-CSRF-Token": v_csrf},
        json={"email": "docviewer@example.com", "password": "StrongPassword!123"},
    )
    assert login_v.status_code == 200
    v_csrf = viewer_client.cookies.get("opspilot_csrf") or v_csrf

    docs_url = f"/api/v1/organizations/{org_a}/projects/{proj1.id}/documents"
    docs_url_p2 = f"/api/v1/organizations/{org_a}/projects/{proj2.id}/documents"

    pdf_bytes = _build_pdf_bytes("OpsPilot Architecture Runbook")
    docx_bytes = _build_docx_bytes(
        ["Service Incident Playbook"],
        [["Step", "Action"], ["1", "Check logs"]],
    )
    md_bytes = ("# System Guide\r\n" + ("A" * 4500)).encode("utf-8")
    txt_bytes = b"Plain text operational notes.\nLine 2."
    rst_bytes = b"API Reference\n=============\n\nEndpoint docs."

    # 1. Missing CSRF -> 403; Viewer role -> 403
    no_csrf_resp = owner_client.post(
        docs_url,
        files={"file": ("notes.txt", txt_bytes, "text/plain")},
    )
    assert no_csrf_resp.status_code == 403

    viewer_upload = viewer_client.post(
        docs_url,
        headers={"X-CSRF-Token": v_csrf},
        files={"file": ("notes.txt", txt_bytes, "text/plain")},
    )
    assert viewer_upload.status_code == 403

    # 2. Traversal filename rejected; valid uploads succeed (202 Accepted)
    traversal_resp = owner_client.post(
        docs_url,
        headers={"X-CSRF-Token": csrf_a},
        data={"title": "OpsPilot Runbook"},
        files={"file": ("../../traversal/runbook.pdf", pdf_bytes, "application/pdf")},
    )
    assert traversal_resp.status_code == 422

    resp_pdf = owner_client.post(
        docs_url,
        headers={"X-CSRF-Token": csrf_a},
        data={"title": "OpsPilot Runbook"},
        files={"file": ("runbook.pdf", pdf_bytes, "application/pdf")},
    )
    assert resp_pdf.status_code == 202
    pdf_body = resp_pdf.json()
    pdf_doc_id = uuid.UUID(pdf_body["document"]["id"])
    assert pdf_body["document"]["title"] == "OpsPilot Runbook"
    assert pdf_body["document"]["filename"] == "runbook.pdf"
    assert pdf_body["document"]["file_size_bytes"] == len(pdf_bytes)
    assert pdf_body["document"]["status"] == "pending"
    assert pdf_body["ingestion_job"]["job_type"] == "doc_extract"
    assert pdf_body["ingestion_job"]["document_id"] == str(pdf_doc_id)
    assert "raw_storage_key" not in json.dumps(pdf_body)
    expected_key = build_upload_storage_key(org_a, proj1.id, pdf_doc_id)
    assert storage.exists(expected_key) is True

    # Duplicate upload in SAME project -> 409 Conflict, and storage count unchanged
    before_keys = storage.list_keys(build_project_uploads_prefix(org_a, proj1.id))
    dup_resp = owner_client.post(
        docs_url,
        headers={"X-CSRF-Token": csrf_a},
        files={"file": ("runbook-dup.pdf", pdf_bytes, "application/pdf")},
    )
    assert dup_resp.status_code == 409
    assert storage.list_keys(build_project_uploads_prefix(org_a, proj1.id)) == before_keys

    # Identical PDF uploaded to DIFFERENT project -> 202 Accepted
    other_proj_resp = owner_client.post(
        docs_url_p2,
        headers={"X-CSRF-Token": csrf_a},
        files={"file": ("runbook.pdf", pdf_bytes, "application/pdf")},
    )
    assert other_proj_resp.status_code == 202

    # Valid DOCX, MD, TXT, RST
    assert (
        owner_client.post(
            docs_url,
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("playbook.docx", docx_bytes, "application/octet-stream")},
        ).status_code
        == 202
    )
    md_resp = owner_client.post(
        docs_url,
        headers={"X-CSRF-Token": csrf_a},
        files={"file": ("guide.md", md_bytes, "text/markdown")},
    )
    assert md_resp.status_code == 202
    md_doc_id = uuid.UUID(md_resp.json()["document"]["id"])
    assert (
        owner_client.post(
            docs_url,
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("notes.txt", txt_bytes, "text/plain")},
        ).status_code
        == 202
    )
    assert (
        owner_client.post(
            docs_url,
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("ref.rst", rst_bytes, "text/x-rst")},
        ).status_code
        == 202
    )

    # 3. Validation failures: unsupported, MIME spoofing, invalid PDF, malformed DOCX, oversized
    assert (
        owner_client.post(
            docs_url,
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("malware.exe", b"MZ\x90\x00", "application/pdf")},
        ).status_code
        == 415
    )
    assert (
        owner_client.post(
            docs_url,
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("spoof.pdf", b"MZ\x90\x00not-a-pdf", "application/pdf")},
        ).status_code
        == 422
    )
    assert (
        owner_client.post(
            docs_url,
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("corrupt.pdf", b"%PDF-1.7\ngarbage-corrupt", "application/pdf")},
        ).status_code
        == 422
    )
    bad_docx_zip = BytesIO()
    with zipfile.ZipFile(bad_docx_zip, mode="w") as zf:
        zf.writestr("not-word.txt", "oops")
    docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert (
        owner_client.post(
            docs_url,
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("bad.docx", bad_docx_zip.getvalue(), docx_mime)},
        ).status_code
        == 422
    )
    oversized = b"# Too big\n" + (b"x" * (300 * 1024))
    assert (
        owner_client.post(
            docs_url,
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("huge.md", oversized, "text/markdown")},
        ).status_code
        == 413
    )

    # 4. List & Detail APIs (metadata default vs ?include_preview=true capped at 4000 chars)
    list_resp = viewer_client.get(f"{docs_url}?search=guide&limit=10&offset=0")
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1
    assert "raw_storage_key" not in list_resp.text

    DocumentRepository(db_session).add_new_version(
        organization_id=org_a,
        project_id=proj1.id,
        document_id=md_doc_id,
        content_hash="b" * 64,
        content_text="# System Guide\n" + ("A" * 4500),
        size_bytes=4515,
        line_count=2,
    )
    db_session.flush()

    detail_default = viewer_client.get(f"{docs_url}/{md_doc_id}").json()
    assert detail_default["preview"] is None
    assert "AAAA" not in json.dumps(detail_default)

    detail_preview = viewer_client.get(f"{docs_url}/{md_doc_id}?include_preview=true").json()
    assert len(detail_preview["preview"]) == 4000
    assert detail_preview["preview_truncated"] is True
    assert "raw_storage_key" not in json.dumps(detail_preview)

    # 5. Cross-tenant IDOR -> 404
    assert other_client.get(docs_url).status_code == 404
    assert other_client.get(f"{docs_url}/{md_doc_id}").status_code == 404
    other_csrf = other_client.cookies.get("opspilot_csrf") or ""
    assert (
        other_client.delete(
            f"{docs_url}/{md_doc_id}",
            headers={"X-CSRF-Token": other_csrf},
        ).status_code
        == 404
    )
    assert org_b != org_a

    # 6. Delete protection: repo_file -> 409; pinned upload -> 409; unpinned upload -> 204
    repo = Repository(
        organization_id=org_a,
        project_id=proj1.id,
        integration_id=None,
        connected_by_user_id=owner_id,
        github_repo_id=919191,
        owner_name="acme",
        repo_name="svc",
        full_name="acme/svc",
        default_branch="main",
        is_private=True,
        html_url="https://github.com/acme/svc",
    )
    db_session.add(repo)
    db_session.flush()
    repo_doc = DocumentRepository(db_session).upsert_repo_file(
        organization_id=org_a,
        project_id=proj1.id,
        repository_id=repo.id,
        file_path="src/main.py",
        title="main.py",
        mime_type="text/plain",
        language="python",
        commit_sha="c1",
    )
    db_session.flush()

    assert (
        owner_client.delete(
            f"{docs_url}/{repo_doc.id}",
            headers={"X-CSRF-Token": csrf_a},
        ).status_code
        == 409
    )

    md_ver = DocumentRepository(db_session).get_current_version(org_a, md_doc_id)
    assert md_ver is not None
    md_ver.is_pinned = True
    db_session.flush()
    assert (
        owner_client.delete(
            f"{docs_url}/{md_doc_id}",
            headers={"X-CSRF-Token": csrf_a},
        ).status_code
        == 409
    )

    assert (
        viewer_client.delete(
            f"{docs_url}/{pdf_doc_id}",
            headers={"X-CSRF-Token": v_csrf},
        ).status_code
        == 403
    )
    del_resp = owner_client.delete(
        f"{docs_url}/{pdf_doc_id}",
        headers={"X-CSRF-Token": csrf_a},
    )
    assert del_resp.status_code == 204
    assert storage.exists(expected_key) is False


def test_concurrent_duplicate_uploads_and_dispatcher_broker_recovery(
    db_engine: Engine,
    tmp_path: Path,
    redis_db15: Redis,
) -> None:
    """Verify concurrent duplicate uploads yield 1 accept + 1 409 and dispatcher recovers."""
    settings = _build_doc_settings(tmp_path / "conc_storage")
    storage = LocalBlobStorage(settings.resolved_storage_root)
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]

    with factory() as session:
        org = Organization(name=f"ConcDoc Org {suffix}", slug=f"concdoc-org-{suffix}")
        session.add(org)
        session.flush()
        proj = Project(organization_id=org.id, name="ConcDoc Proj", slug=f"concdoc-proj-{suffix}")
        session.add(proj)
        session.commit()
        org_id, proj_id = org.id, proj.id

    pdf_bytes = _build_pdf_bytes("Concurrent Upload Test Content")
    broken_celery = MagicMock()
    broken_celery.send_task.side_effect = ConnectionError("Redis temporarily unavailable")

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def _upload_worker(idx: int) -> None:
        with factory() as session:
            org_obj = session.get(Organization, org_id)
            assert org_obj is not None
            svc = DocumentService(
                session,
                settings=settings,
                storage=storage,
                celery_client=broken_celery,
            )
            barrier.wait(timeout=5)
            try:
                svc.upload_document(
                    org_obj,
                    proj_id,
                    filename=f"doc-{idx}.pdf",
                    raw_bytes=pdf_bytes,
                    actor_user_id=None,
                )
                result = "accepted"
            except DuplicateDocumentUploadError:
                result = "duplicate"
            with lock:
                outcomes.append(result)

    try:
        t1 = threading.Thread(target=_upload_worker, args=(1,))
        t2 = threading.Thread(target=_upload_worker, args=(2,))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        assert sorted(outcomes) == ["accepted", "duplicate"]

        stored_keys = storage.list_keys(build_project_uploads_prefix(org_id, proj_id))
        assert len(stored_keys) == 1

        with factory() as session:
            jobs, total = IngestionJobRepository(session).list_project_jobs_paginated(
                org_id,
                proj_id,
            )
            assert total == 1
            assert jobs[0].status == IngestionJobStatus.QUEUED.value
            assert jobs[0].dispatched_at is None
            assert jobs[0].job_type == IngestionJobType.DOC_EXTRACT.value

        real_celery = create_celery_app(settings)
        dispatcher = IngestionDispatcher(
            session_factory=factory,
            celery_client=real_celery,
            settings=settings,
        )
        # During 2s backoff it waits cleanly; once backoff passes, dispatcher recovers to Redis
        assert dispatcher.run_once().claimed == 0
        stats = dispatcher.run_once(now=datetime.now(UTC) + timedelta(seconds=5))
        assert stats.claimed == 1
        assert stats.dispatched == 1
        assert redis_db15.llen("ingestion") == 1
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_extraction_worker_all_formats_failures_retries_and_concurrent_delete(
    db_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test extraction for all formats, scanned PDF/ZIP-bomb errors, retries, and delete race."""
    settings = _build_doc_settings(
        tmp_path / "worker_storage",
        max_docx_uncompressed_bytes=4096,
    )
    storage = LocalBlobStorage(settings.resolved_storage_root)
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]

    with factory() as session:
        org = Organization(name=f"Ext Org {suffix}", slug=f"ext-org-{suffix}")
        session.add(org)
        session.flush()
        proj = Project(organization_id=org.id, name="Ext Proj", slug=f"ext-proj-{suffix}")
        session.add(proj)
        session.commit()
        org_id, proj_id = org.id, proj.id

    executor = DocumentExtractionExecutor(
        session_factory=factory,
        settings=settings,
        storage=storage,
    )

    try:
        # 1. All supported formats succeed + duplicate delivery idempotency
        small_docx = _build_docx_bytes(["Short DOCX"])
        large_settings = _build_doc_settings(tmp_path / "worker_storage")
        large_exec = DocumentExtractionExecutor(
            session_factory=factory,
            settings=large_settings,
            storage=storage,
        )
        samples: list[tuple[str, bytes, str]] = [
            ("arch.pdf", _build_pdf_bytes("PDF Architecture Content"), "pdf"),
            ("spec.docx", small_docx, "docx"),
            ("guide.md", b"# Heading\r\nMarkdown body", "markdown"),
            ("notes.txt", b"Line 1\r\nLine 2\r\nLine 3", "txt"),
            ("index.rst", b"Title\n=====\nRST body", "rst"),
        ]
        for fname, payload, expected_lang in samples:
            with factory() as session:
                org_obj = session.get(Organization, org_id)
                assert org_obj is not None
                svc = DocumentService(session, settings=large_settings, storage=storage)
                doc, job = svc.upload_document(
                    org_obj,
                    proj_id,
                    filename=fname,
                    raw_bytes=payload,
                    actor_user_id=None,
                )
                doc_id, job_id = doc.id, job.id

            res = large_exec.execute_extraction_job(org_id, job_id, queued_via_celery=False)
            assert res.outcome == "completed"
            with factory() as session:
                persisted_doc = DocumentRepository(session).get_by_id(org_id, doc_id)
                ver = DocumentRepository(session).get_current_version(org_id, doc_id)
                assert persisted_doc is not None and ver is not None
                assert persisted_doc.status == DocumentStatus.EXTRACTED.value
                assert persisted_doc.language == expected_lang
                assert ver.is_current is True
                assert (ver.line_count or 0) >= 1

            dup_res = large_exec.execute_extraction_job(org_id, job_id, queued_via_celery=False)
            assert dup_res.outcome == "already_terminal"
            with factory() as session:
                assert len(DocumentRepository(session).list_versions(org_id, doc_id)) == 1

        # 2. Scanned/empty PDF fails permanently with pdf_no_extractable_text
        blank_pdf = _build_blank_pdf_bytes()
        with factory() as session:
            org_obj = session.get(Organization, org_id)
            assert org_obj is not None
            doc_blank, job_blank = DocumentService(
                session, settings=settings, storage=storage
            ).upload_document(
                org_obj,
                proj_id,
                filename="scanned.pdf",
                raw_bytes=blank_pdf,
                actor_user_id=None,
            )
            blank_doc_id, blank_job_id = doc_blank.id, job_blank.id

        blank_res = executor.execute_extraction_job(org_id, blank_job_id, queued_via_celery=False)
        assert blank_res.outcome == "failed"
        with factory() as session:
            d_b = DocumentRepository(session).get_by_id(org_id, blank_doc_id)
            j_b = IngestionJobRepository(session).get_by_id(org_id, blank_job_id)
            assert d_b is not None and j_b is not None
            assert d_b.status == DocumentStatus.FAILED.value
            assert d_b.error_code == "pdf_no_extractable_text"
            assert j_b.status == IngestionJobStatus.FAILED.value
            assert j_b.error_code == "pdf_no_extractable_text"

        # 3. Corrupted UTF-8 / binary NUL & ZIP-bomb DOCX fail permanently inside worker
        bad_key = build_upload_storage_key(org_id, proj_id, uuid.uuid4())
        storage.put_bytes(bad_key, b"\xff\xfe\x00binary")
        bomb_buf = BytesIO()
        with zipfile.ZipFile(bomb_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr("word/document.xml", "B" * 20000)
        bomb_key = build_upload_storage_key(org_id, proj_id, uuid.uuid4())
        storage.put_bytes(bomb_key, bomb_buf.getvalue())

        with factory() as session:
            doc_repo = DocumentRepository(session)
            job_repo = IngestionJobRepository(session)
            bad_doc = doc_repo.create_uploaded_document(
                organization_id=org_id,
                project_id=proj_id,
                title="Corrupt",
                file_path="corrupt.txt",
                mime_type="text/plain",
                language="txt",
                raw_file_sha256="c" * 64,
                raw_file_size_bytes=10,
                raw_storage_key=bad_key,
            )
            bad_job = job_repo.create_doc_extract_job(
                organization_id=org_id,
                project_id=proj_id,
                document_id=bad_doc.id,
            )
            bomb_doc = doc_repo.create_uploaded_document(
                organization_id=org_id,
                project_id=proj_id,
                title="Bomb",
                file_path="bomb.docx",
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                language="docx",
                raw_file_sha256="d" * 64,
                raw_file_size_bytes=len(bomb_buf.getvalue()),
                raw_storage_key=bomb_key,
            )
            bomb_job = job_repo.create_doc_extract_job(
                organization_id=org_id,
                project_id=proj_id,
                document_id=bomb_doc.id,
            )
            session.commit()
            bad_job_id, bad_doc_id = bad_job.id, bad_doc.id
            bomb_job_id, bomb_doc_id = bomb_job.id, bomb_doc.id

        res_bad = executor.execute_extraction_job(org_id, bad_job_id, queued_via_celery=False)
        res_bomb = executor.execute_extraction_job(org_id, bomb_job_id, queued_via_celery=False)
        assert res_bad.outcome == "failed"
        assert res_bomb.outcome == "failed"
        with factory() as session:
            d_bad = DocumentRepository(session).get_by_id(org_id, bad_doc_id)
            d_bomb = DocumentRepository(session).get_by_id(org_id, bomb_doc_id)
            assert d_bad is not None and d_bad.error_code == "binary_content_detected"
            assert d_bomb is not None and d_bomb.error_code == "zip_bomb_detected"

        # 4. Transient storage outage -> schedules retry; recovery succeeds
        flaky_storage = MagicMock(wraps=storage)
        flaky_storage.get_bytes.side_effect = [StorageError("Disk busy"), b"Recovered text\n"]
        flaky_exec = DocumentExtractionExecutor(
            session_factory=factory,
            settings=settings,
            storage=flaky_storage,
        )
        with factory() as session:
            org_obj = session.get(Organization, org_id)
            assert org_obj is not None
            _, j_flaky = DocumentService(
                session, settings=settings, storage=storage
            ).upload_document(
                org_obj,
                proj_id,
                filename="flaky.txt",
                raw_bytes=b"Recovered text\n",
                actor_user_id=None,
            )
            flaky_job_id = j_flaky.id

        with pytest.raises(RetryableExtractionTaskError) as retry_err:
            flaky_exec.execute_extraction_job(org_id, flaky_job_id, queued_via_celery=True)
        assert retry_err.value.code == "storage_temporarily_unavailable"

        retry_ok = flaky_exec.execute_extraction_job(org_id, flaky_job_id, queued_via_celery=True)
        assert retry_ok.outcome == "completed"

        # 5. Document deleted mid-extraction -> worker cancels without recreating deleted rows
        del_storage = MagicMock(wraps=storage)
        with factory() as session:
            org_obj = session.get(Organization, org_id)
            assert org_obj is not None
            d_del, j_del = DocumentService(
                session, settings=settings, storage=storage
            ).upload_document(
                org_obj,
                proj_id,
                filename="racedelete.md",
                raw_bytes=b"# Will be deleted\nBody text.",
                actor_user_id=None,
            )
            del_doc_id, del_job_id = d_del.id, j_del.id

        def _get_and_delete(key: str) -> bytes:
            data = storage.get_bytes(key)
            with factory() as s_del:
                row = s_del.get(Document, del_doc_id)
                if row is not None:
                    s_del.delete(row)
                    s_del.commit()
            return data

        del_storage.get_bytes.side_effect = _get_and_delete
        del_exec = DocumentExtractionExecutor(
            session_factory=factory,
            settings=settings,
            storage=del_storage,
        )
        del_res = del_exec.execute_extraction_job(org_id, del_job_id, queued_via_celery=False)
        assert del_res.outcome == "cancelled"
        with factory() as session:
            assert session.get(Document, del_doc_id) is None
            ver_check = session.scalar(
                select(DocumentVersion).where(DocumentVersion.document_id == del_doc_id)
            )
            assert ver_check is None

        # 6. Celery eager task execution end-to-end
        eager_settings = _build_doc_settings(tmp_path / "worker_storage")
        eager_settings.celery_task_always_eager = True
        create_celery_app(eager_settings)
        monkeypatch.setattr("app.workers.ingestion_tasks.get_settings", lambda: eager_settings)
        monkeypatch.setattr("app.workers.ingestion_tasks.get_session_factory", lambda: factory)

        with factory() as session:
            org_obj = session.get(Organization, org_id)
            assert org_obj is not None
            d_eager, j_eager = DocumentService(
                session, settings=eager_settings, storage=storage
            ).upload_document(
                org_obj,
                proj_id,
                filename="eager.txt",
                raw_bytes=b"Celery eager document",
                actor_user_id=None,
            )
            eager_doc_id, eager_job_id = d_eager.id, j_eager.id

        eager_out = extract_document_task.apply(
            kwargs={"organization_id": str(org_id), "job_id": str(eager_job_id)}
        ).get()
        assert eager_out["outcome"] == "completed"
        with factory() as session:
            d_e = DocumentRepository(session).get_by_id(org_id, eager_doc_id)
            assert d_e is not None and d_e.status == DocumentStatus.EXTRACTED.value
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_project_job_retry_orphan_recovery_and_cascade_storage_cleanup(
    db_engine: Engine,
    tmp_path: Path,
) -> None:
    """Test project job listing/retry APIs, orphan cleanup, and project/org deletion cleanup."""
    settings = _build_doc_settings(tmp_path / "cleanup_storage")
    storage = LocalBlobStorage(settings.resolved_storage_root)
    factory = _session_factory(db_engine)
    mock_celery = MagicMock()

    app = create_app(settings=settings)
    app.dependency_overrides[get_blob_storage] = lambda: storage
    app.dependency_overrides[get_celery_client] = lambda: mock_celery

    def _override_db() -> Iterator[Session]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    owner_client = TestClient(app)
    other_client = TestClient(app)
    viewer_client = TestClient(app)

    owner_email = f"retryowner_{uuid.uuid4().hex[:6]}@example.com"
    other_email = f"retryother_{uuid.uuid4().hex[:6]}@example.com"
    viewer_email = f"retryviewer_{uuid.uuid4().hex[:6]}@example.com"

    owner_id, org_a, csrf_a = _register_and_get_csrf(owner_client, owner_email, "Cleanup Org A")
    other_id, org_b, _ = _register_and_get_csrf(other_client, other_email, "Cleanup Org B")
    viewer_id, viewer_org, _ = _register_and_get_csrf(
        viewer_client,
        viewer_email,
        "Cleanup Viewer",
    )

    with factory() as session:
        session.add(
            Membership(organization_id=org_a, user_id=viewer_id, role=MembershipRole.VIEWER.value)
        )
        p1 = Project(organization_id=org_a, name="Cleanup P1", slug=f"cp1-{uuid.uuid4().hex[:6]}")
        p2 = Project(organization_id=org_a, name="Cleanup P2", slug=f"cp2-{uuid.uuid4().hex[:6]}")
        session.add_all([p1, p2])
        session.commit()
        p1_id, p2_id = p1.id, p2.id

    v_csrf = viewer_client.get("/api/v1/auth/csrf").json()["csrf_token"]
    assert (
        viewer_client.post(
            "/api/v1/auth/login",
            headers={"X-CSRF-Token": v_csrf},
            json={"email": viewer_email, "password": "StrongPassword!123"},
        ).status_code
        == 200
    )
    v_csrf = viewer_client.cookies.get("opspilot_csrf") or v_csrf

    try:
        up1 = owner_client.post(
            f"/api/v1/organizations/{org_a}/projects/{p1_id}/documents",
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("p1.txt", b"Project 1 doc", "text/plain")},
        )
        assert up1.status_code == 202
        job1_id = uuid.UUID(up1.json()["ingestion_job"]["id"])

        up2 = owner_client.post(
            f"/api/v1/organizations/{org_a}/projects/{p2_id}/documents",
            headers={"X-CSRF-Token": csrf_a},
            files={"file": ("p2.txt", b"Project 2 doc", "text/plain")},
        )
        assert up2.status_code == 202

        jobs_base = f"/api/v1/organizations/{org_a}/projects/{p1_id}/ingestion-jobs"

        # 1. Retry rejected with 409 while queued
        retry_queued = owner_client.post(
            f"{jobs_base}/{job1_id}/retry",
            headers={"X-CSRF-Token": csrf_a},
        )
        assert retry_queued.status_code == 409

        # Mark job1 FAILED -> Viewer 403, missing CSRF 403, Org B 404, Owner retries -> 202
        with factory() as session:
            IngestionJobRepository(session).mark_terminal(
                org_a,
                job1_id,
                status=IngestionJobStatus.FAILED,
                error_code="storage_temporarily_unavailable",
                error_message="Disk busy",
            )
            session.commit()

        assert (
            viewer_client.post(
                f"{jobs_base}/{job1_id}/retry",
                headers={"X-CSRF-Token": v_csrf},
            ).status_code
            == 403
        )
        assert owner_client.post(f"{jobs_base}/{job1_id}/retry").status_code == 403
        other_csrf = other_client.cookies.get("opspilot_csrf") or ""
        assert (
            other_client.post(
                f"{jobs_base}/{job1_id}/retry",
                headers={"X-CSRF-Token": other_csrf},
            ).status_code
            == 404
        )
        assert other_client.get(f"{jobs_base}/{job1_id}").status_code == 404

        retry_resp = owner_client.post(
            f"{jobs_base}/{job1_id}/retry",
            headers={"X-CSRF-Token": csrf_a},
        )
        assert retry_resp.status_code == 202
        assert retry_resp.json()["status"] == "queued"
        assert retry_resp.json()["attempt_count"] == 0
        assert retry_resp.json()["error_code"] is None

        list_jobs = viewer_client.get(f"{jobs_base}?job_type=doc_extract&status=queued")
        assert list_jobs.status_code == 200
        assert list_jobs.json()["total"] == 1

        # 2. Orphaned blob on disk recovered by reconcile helper
        orphan_key = build_upload_storage_key(org_a, p1_id, uuid.uuid4())
        storage.put_bytes(orphan_key, b"orphaned-payload")
        with factory() as session:
            cleaned = DocumentService(
                session, settings=settings, storage=storage
            ).reconcile_project_orphaned_uploads(org_a, p1_id)
            assert cleaned == 1
            assert storage.exists(orphan_key) is False

        # 3. Project deletion removes ONLY p1's blobs, leaving p2's blobs untouched
        del_p1 = owner_client.delete(
            f"/api/v1/organizations/{org_a}/projects/{p1_id}",
            headers={"X-CSRF-Token": csrf_a},
        )
        assert del_p1.status_code == 204
        assert storage.list_keys(build_project_uploads_prefix(org_a, p1_id)) == []
        assert len(storage.list_keys(build_project_uploads_prefix(org_a, p2_id))) == 1

        # 4. Organization deletion removes org_a's remaining blobs cleanly
        with factory() as session:
            org_row = session.get(Organization, org_a)
            assert org_row is not None
            org_slug = org_row.slug
        del_org = owner_client.request(
            "DELETE",
            f"/api/v1/organizations/{org_a}",
            headers={"X-CSRF-Token": csrf_a},
            json={"confirm_slug": org_slug},
        )
        assert del_org.status_code == 204
        assert storage.list_keys(f"orgs/{org_a}/") == []
    finally:
        with factory() as cleanup:
            cleanup.execute(
                delete(Organization).where(Organization.id.in_([org_a, org_b, viewer_org]))
            )
            cleanup.execute(delete(User).where(User.id.in_([owner_id, other_id, viewer_id])))
            cleanup.commit()


def test_db_failure_during_extraction_schedules_retry_and_exhaustion(
    db_engine: Engine,
    tmp_path: Path,
) -> None:
    """Verify transient SQLAlchemy OperationalError schedules retry and exhausts cleanly."""
    settings = _build_doc_settings(tmp_path / "db_err_storage")
    storage = LocalBlobStorage(settings.resolved_storage_root)
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]

    with factory() as session:
        org = Organization(name=f"DBErr Org {suffix}", slug=f"dberr-org-{suffix}")
        session.add(org)
        session.flush()
        proj = Project(organization_id=org.id, name="DBErr Proj", slug=f"dberr-proj-{suffix}")
        session.add(proj)
        session.commit()
        org_id, proj_id = org.id, proj.id

    try:
        with factory() as session:
            org_obj = session.get(Organization, org_id)
            assert org_obj is not None
            doc, job = DocumentService(
                session, settings=settings, storage=storage
            ).upload_document(
                org_obj,
                proj_id,
                filename="dbflaky.txt",
                raw_bytes=b"hello world",
                actor_user_id=None,
            )
            doc_id, job_id = doc.id, job.id

        from app.repositories import document_repository as doc_repo_mod

        orig_add = doc_repo_mod.DocumentRepository.add_new_version

        def _failing_add(self, **kwargs):  # type: ignore[no-untyped-def]
            raise OperationalError("SELECT 1", {}, Exception("connection reset"))

        doc_repo_mod.DocumentRepository.add_new_version = _failing_add  # type: ignore[method-assign]
        try:
            exec_inst = DocumentExtractionExecutor(
                session_factory=factory,
                settings=settings,
                storage=storage,
            )
            with pytest.raises(RetryableExtractionTaskError) as err_retry:
                exec_inst.execute_extraction_job(org_id, job_id, queued_via_celery=True)
            assert err_retry.value.code == "database_temporarily_unavailable"

            with factory() as session:
                j_row = IngestionJobRepository(session).get_by_id(org_id, job_id)
                assert j_row is not None
                j_row.attempt_count = j_row.max_attempts
                session.commit()

            exhausted = exec_inst.execute_extraction_job(org_id, job_id, queued_via_celery=True)
            assert exhausted.outcome == "retry_exhausted"
            with factory() as session:
                d_row = DocumentRepository(session).get_by_id(org_id, doc_id)
                assert d_row is not None and d_row.status == DocumentStatus.FAILED.value
        finally:
            doc_repo_mod.DocumentRepository.add_new_version = orig_add  # type: ignore[method-assign]
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()
