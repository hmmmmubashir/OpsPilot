"""PostgreSQL, pgvector, worker retry, API RBAC, and dispatcher tests for knowledge indexing."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.ai.rag.embeddings import (
    DeterministicTestEmbeddingProvider,
    EmbeddingModelMetadata,
    EmbeddingTimeoutError,
    build_embedding_provider,
)
from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.main import create_app
from app.models.document import Document, DocumentSourceType, DocumentStatus
from app.models.document_chunk import DocumentChunk
from app.models.ingestion_job import IngestionJob, IngestionJobStatus, IngestionJobType
from app.models.integration import Integration, IntegrationProvider, IntegrationStatus
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
from app.repositories.document_chunk_repository import DocumentChunkRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.services.knowledge_indexing_service import (
    KnowledgeConflictError,
    KnowledgeIndexingExecutor,
    KnowledgeIndexingService,
    RetryableIndexingTaskError,
    enqueue_auto_knowledge_index_best_effort,
)
from app.workers.celery_app import create_celery_app
from app.workers.dispatcher import IngestionDispatcher


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _indexing_settings(**overrides: object) -> Settings:
    base = load_app_settings()
    update_map: dict[str, object] = {
        "app_env": "test",
        "log_level": "WARNING",
        "auth_rate_limit_enabled": False,
        "redis_db": 15,
        "celery_broker_db": 15,
        "ai_embedding_provider": "deterministic",
        "ai_embedding_model": "nomic-embed-text:v1.5",
        "ai_embedding_model_revision": "v1.5",
        "ai_embedding_dim": 768,
        "ai_embedding_batch_size": 2,
        "ai_chunk_target_tokens": 80,
        "ai_chunk_overlap_tokens": 15,
        "ai_chunk_max_tokens": 160,
        "ai_chunk_min_tokens": 10,
    }
    update_map.update(overrides)
    return base.model_copy(update=update_map)


@dataclass
class _CountingProvider:
    inner: DeterministicTestEmbeddingProvider
    calls: int = 0

    @property
    def metadata(self) -> EmbeddingModelMetadata:
        return self.inner.metadata

    def embed_query(self, text: str) -> list[float]:
        return self.inner.embed_query(text)

    def embed_documents(self, items: list[str | tuple[str, str | None]]) -> list[list[float]]:
        self.calls += 1
        return self.inner.embed_documents(items)


class _TimeoutProvider:
    def __init__(self, settings: Settings) -> None:
        self._meta = EmbeddingModelMetadata(
            provider_name="mock-timeout",
            model_name=settings.ai_embedding_model,
            model_revision=settings.ai_embedding_model_revision,
            dimensions=settings.ai_embedding_dim,
            max_input_tokens=settings.ai_embedding_max_input_tokens,
            max_input_chars=settings.ai_embedding_max_input_chars,
        )

    @property
    def metadata(self) -> EmbeddingModelMetadata:
        return self._meta

    def embed_query(self, text: str) -> list[float]:
        raise EmbeddingTimeoutError("Simulated local Ollama timeout")

    def embed_documents(self, items: list[str | tuple[str, str | None]]) -> list[list[float]]:
        raise EmbeddingTimeoutError("Simulated local Ollama timeout")


class _WrongDimProvider:
    def __init__(self, settings: Settings) -> None:
        self._meta = EmbeddingModelMetadata(
            provider_name="mock-bad-dim",
            model_name=settings.ai_embedding_model,
            model_revision=settings.ai_embedding_model_revision,
            dimensions=768,
            max_input_tokens=settings.ai_embedding_max_input_tokens,
            max_input_chars=settings.ai_embedding_max_input_chars,
        )

    @property
    def metadata(self) -> EmbeddingModelMetadata:
        return self._meta

    def embed_query(self, text: str) -> list[float]:
        return [0.1] * 384

    def embed_documents(self, items: list[str | tuple[str, str | None]]) -> list[list[float]]:
        return [[0.1] * 384 for _ in items]


def _register_csrf_and_login(
    client: TestClient,
    *,
    email: str,
    password: str = "StrongPassword!123",
    full_name: str = "Test User",
) -> tuple[uuid.UUID, uuid.UUID]:
    csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    reg = client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert reg.status_code == 201
    body = reg.json()
    return uuid.UUID(str(body["id"])), uuid.UUID(str(body["organizations"][0]["organization_id"]))


def test_knowledge_indexing_idempotency_replace_safety_and_historical_versions(
    db_engine: Engine,
) -> None:
    """Verify full indexing, idempotent skip, replace-after-success, and v1/v2 history."""
    factory = _session_factory(db_engine)
    settings = _indexing_settings()
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"Index Org {suffix}", slug=f"idx-org-{suffix}")
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name="Index Proj", slug=f"idx-proj-{suffix}")
        db.add(proj)
        db.flush()

        integ = Integration(
            organization_id=org.id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=910_000 + int(suffix[:4], 16),
            external_account_id=810_000 + int(suffix[:4], 16),
            external_account_login=f"org-{suffix}",
            external_account_type="Organization",
            repository_selection="all",
            status=IntegrationStatus.ACTIVE.value,
        )
        db.add(integ)
        db.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=integ.id,
            github_repo_id=500_000 + int(suffix[:4], 16),
            owner_name="acme",
            repo_name="core",
            full_name="acme/core",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/core",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()

        doc_code = Document(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            source_type=DocumentSourceType.REPO_FILE.value,
            title="auth_service.py",
            file_path="src/auth_service.py",
            mime_type="text/x-python",
            language="python",
            status=DocumentStatus.EXTRACTED.value,
            last_commit_sha="1111aaaa",
        )
        doc_md = Document(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=None,
            source_type=DocumentSourceType.UPLOADED_DOC.value,
            title="Runbook",
            file_path="runbook.md",
            mime_type="text/markdown",
            language="markdown",
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=128,
            raw_storage_key=f"orgs/{org.id}/projects/{proj.id}/uploads/{uuid.uuid4()}.bin",
            status=DocumentStatus.EXTRACTED.value,
        )
        db.add_all([doc_code, doc_md])
        db.flush()

        doc_repo = DocumentRepository(db)
        v1_code = doc_repo.add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc_code.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="\n".join(
                [
                    "import uuid",
                    "",
                    "class Authenticator:",
                    "    def authenticate(self, token: str) -> str:",
                    "        return f'user:{token}'",
                ]
            ),
            size_bytes=120,
            line_count=5,
            git_blob_sha="blob_v1",
            commit_sha="1111aaaa",
        )
        v1_md = doc_repo.add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc_md.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text=(
                "# Incident Runbook\nCheck Redis and PostgreSQL health before failing over."
            ),
            size_bytes=75,
            line_count=2,
        )
        job1 = IngestionJobRepository(db).create_knowledge_index_job(
            organization_id=org.id,
            project_id=proj.id,
            idempotency_key=f"idx-1-{suffix}",
        )
        db.commit()
        org_id, proj_id, code_doc_id, v1_code_id, v1_md_id, job1_id = (
            org.id,
            proj.id,
            doc_code.id,
            v1_code.id,
            v1_md.id,
            job1.id,
        )

    counting_provider = _CountingProvider(DeterministicTestEmbeddingProvider())
    executor = KnowledgeIndexingExecutor(
        session_factory=factory,
        settings=settings,
        embedding_provider_factory=lambda _cfg: counting_provider,
    )

    try:
        # 1. Initial project indexing writes vectors and TSVectors cleanly
        res1 = executor.execute_indexing_job(org_id, job1_id, queued_via_celery=False)
        assert res1.outcome == IngestionJobStatus.COMPLETED.value
        assert res1.processed_items == 2
        assert res1.skipped_items == 0
        assert res1.failed_items == 0
        assert res1.chunks_written >= 2
        assert counting_provider.calls >= 2

        with factory() as db:
            code_row = db.get(Document, code_doc_id)
            assert code_row is not None and code_row.status == DocumentStatus.INDEXED.value
            v1_chunks = list(
                db.scalars(
                    select(DocumentChunk)
                    .where(DocumentChunk.document_version_id == v1_code_id)
                    .order_by(DocumentChunk.chunk_index.asc())
                ).all()
            )
            assert len(v1_chunks) >= 2
            assert all(len(c.embedding) == 768 for c in v1_chunks)
            assert all(c.search_tsv is not None for c in v1_chunks)
            # Duplicate delivery on completed job is terminal no-op
            dup = executor.execute_indexing_job(org_id, job1_id, queued_via_celery=False)
            assert dup.outcome == "already_terminal"

        # 2. Second non-forced run skips unchanged chunks without calling embedding provider
        calls_before = counting_provider.calls
        with factory() as db:
            job2 = IngestionJobRepository(db).create_knowledge_index_job(
                organization_id=org_id,
                project_id=proj_id,
                idempotency_key=f"idx-2-{suffix}",
            )
            db.commit()
            job2_id = job2.id

        res2 = executor.execute_indexing_job(org_id, job2_id, queued_via_celery=False)
        assert res2.outcome == IngestionJobStatus.COMPLETED.value
        assert res2.processed_items == 0
        assert res2.skipped_items == 2
        assert counting_provider.calls == calls_before

        # 3. Replace-only-after-success: failing forced re-index preserves old chunks!
        with factory() as db:
            job_fail = IngestionJobRepository(db).create_knowledge_index_job(
                organization_id=org_id,
                project_id=proj_id,
                document_id=code_doc_id,
                force_reindex=True,
                idempotency_key=f"idx-fail-{suffix}",
                max_attempts=1,
            )
            db.commit()
            job_fail_id = job_fail.id

        bad_exec = KnowledgeIndexingExecutor(
            session_factory=factory,
            settings=settings,
            embedding_provider_factory=lambda cfg: _WrongDimProvider(cfg),
        )
        res_fail = bad_exec.execute_indexing_job(org_id, job_fail_id, queued_via_celery=False)
        assert res_fail.outcome == IngestionJobStatus.FAILED.value
        assert res_fail.failed_items == 1
        with factory() as db:
            # Valid v1 chunks survived the failed replacement!
            assert (
                DocumentChunkRepository(db).count_chunks_for_version(
                    org_id, proj_id, v1_code_id
                )
                >= 2
            )

        # 4. New version v2 preserves v1 historical chunks independently
        with factory() as db:
            v2_code = DocumentRepository(db).add_new_version(
                organization_id=org_id,
                project_id=proj_id,
                document_id=code_doc_id,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                content_text=(
                    "class Authenticator:\n    def authenticate(self) -> bool:\n        return True"
                ),
                size_bytes=80,
                line_count=3,
                git_blob_sha="blob_v2",
                commit_sha="2222bbbb",
            )
            job_v2 = IngestionJobRepository(db).create_knowledge_index_job(
                organization_id=org_id,
                project_id=proj_id,
                document_id=code_doc_id,
                idempotency_key=f"idx-v2-{suffix}",
            )
            db.commit()
            v2_code_id, job_v2_id = v2_code.id, job_v2.id

        res_v2 = executor.execute_indexing_job(org_id, job_v2_id, queued_via_celery=False)
        assert res_v2.outcome == IngestionJobStatus.COMPLETED.value
        assert res_v2.processed_items == 1
        with factory() as db:
            chunk_repo = DocumentChunkRepository(db)
            assert chunk_repo.count_chunks_for_version(org_id, proj_id, v1_code_id) >= 2
            assert chunk_repo.count_chunks_for_version(org_id, proj_id, v2_code_id) >= 1
            assert chunk_repo.count_chunks_for_version(org_id, proj_id, v1_md_id) >= 1
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_transient_timeout_schedules_retry_and_exhaustion_preserves_extracted_doc(
    db_engine: Engine,
) -> None:
    """Transient embedding outages retry with Celery signal and never mark extracted docs failed."""
    factory = _session_factory(db_engine)
    settings = _indexing_settings()
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"Retry Org {suffix}", slug=f"retry-org-{suffix}")
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name="Retry Proj", slug=f"retry-proj-{suffix}")
        db.add(proj)
        db.flush()
        doc = Document(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=None,
            source_type=DocumentSourceType.UPLOADED_DOC.value,
            title="Notes",
            file_path="notes.txt",
            mime_type="text/plain",
            language="txt",
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=42,
            raw_storage_key=f"orgs/{org.id}/projects/{proj.id}/uploads/{uuid.uuid4()}.bin",
            status=DocumentStatus.EXTRACTED.value,
        )
        db.add(doc)
        db.flush()
        DocumentRepository(db).add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="Retryable embedding document payload.",
            size_bytes=37,
            line_count=1,
        )
        job = IngestionJobRepository(db).create_knowledge_index_job(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc.id,
            max_attempts=2,
        )
        db.commit()
        org_id, doc_id, job_id = org.id, doc.id, job.id

    timeout_exec = KnowledgeIndexingExecutor(
        session_factory=factory,
        settings=settings,
        embedding_provider_factory=lambda cfg: _TimeoutProvider(cfg),
    )

    try:
        # Attempt 1 -> RetryableIndexingTaskError raised for Celery retry
        with pytest.raises(RetryableIndexingTaskError) as exc_info:
            timeout_exec.execute_indexing_job(org_id, job_id, queued_via_celery=True)
        assert exc_info.value.delay_seconds >= 5

        with factory() as db:
            j1 = db.get(IngestionJob, job_id)
            assert j1 is not None and j1.status == IngestionJobStatus.QUEUED.value
            assert j1.attempt_count == 1

        # Attempt 2 exhausts max_attempts=2 -> FAILED, Document stays EXTRACTED
        res2 = timeout_exec.execute_indexing_job(org_id, job_id, queued_via_celery=True)
        assert res2.outcome == "failed"
        with factory() as db:
            j2 = db.get(IngestionJob, job_id)
            d2 = db.get(Document, doc_id)
            assert j2 is not None and j2.status == IngestionJobStatus.FAILED.value
            assert j2.error_code == "embedding_provider_unavailable"
            assert d2 is not None and d2.status == DocumentStatus.EXTRACTED.value
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_knowledge_indexing_api_rbac_csrf_idor_status_retry_and_dispatcher(
    db_engine: Engine,
) -> None:
    """Verify full API lifecycle, RBAC 403, cross-tenant IDOR 404, CSRF, retry, and dispatcher."""
    settings = _indexing_settings()
    factory = _session_factory(db_engine)
    redis_db15 = Redis(host=settings.redis_host, port=settings.redis_port, db=15)
    redis_db15.flushdb()

    app = create_app(settings)
    mock_celery = MagicMock()
    mock_celery.send_task.return_value = MagicMock(id="celery-knowledge-123")
    from app.api.deps import get_celery_client

    def _override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_celery_client] = lambda: mock_celery

    suffix = uuid.uuid4().hex[:8]
    client_owner = TestClient(app)
    client_viewer = TestClient(app)
    client_other = TestClient(app)

    owner_id, org_a = _register_csrf_and_login(
        client_owner, email=f"idx-owner-{suffix}@example.com"
    )
    viewer_id, org_viewer = _register_csrf_and_login(
        client_viewer, email=f"idx-viewer-{suffix}@example.com"
    )
    other_id, org_other = _register_csrf_and_login(
        client_other, email=f"idx-other-{suffix}@example.com"
    )

    with factory() as db:
        db.add(
            Membership(
                organization_id=org_a,
                user_id=viewer_id,
                role=MembershipRole.VIEWER.value,
            )
        )
        proj = Project(organization_id=org_a, name="RAG Project", slug=f"rag-proj-{suffix}")
        db.add(proj)
        db.flush()
        doc = Document(
            organization_id=org_a,
            project_id=proj.id,
            repository_id=None,
            source_type=DocumentSourceType.UPLOADED_DOC.value,
            title="API Spec",
            file_path="spec.md",
            mime_type="text/markdown",
            language="markdown",
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=64,
            raw_storage_key=f"orgs/{org_a}/projects/{proj.id}/uploads/{uuid.uuid4()}.bin",
            status=DocumentStatus.EXTRACTED.value,
        )
        db.add(doc)
        db.flush()
        DocumentRepository(db).add_new_version(
            organization_id=org_a,
            project_id=proj.id,
            document_id=doc.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="# Spec\nTenant isolated indexing route test.",
            size_bytes=45,
            line_count=2,
        )
        db.commit()
        proj_id = proj.id

    try:
        base = f"/api/v1/organizations/{org_a}/projects/{proj_id}"
        csrf_owner = client_owner.cookies.get("opspilot_csrf") or ""
        csrf_viewer = client_viewer.cookies.get("opspilot_csrf") or ""
        csrf_other = client_other.cookies.get("opspilot_csrf") or ""

        # Missing CSRF -> 403
        assert client_owner.post(f"{base}/knowledge/index").status_code == 403

        # Viewer trigger -> 403
        assert (
            client_viewer.post(
                f"{base}/knowledge/index",
                headers={"X-CSRF-Token": csrf_viewer},
                json={},
            ).status_code
            == 403
        )

        # Cross-tenant user -> 404 on every knowledge endpoint
        assert (
            client_other.post(
                f"{base}/knowledge/index",
                headers={"X-CSRF-Token": csrf_other},
                json={},
            ).status_code
            == 404
        )
        assert client_other.get(f"{base}/knowledge/status").status_code == 404

        # Owner triggers project indexing -> 202 Accepted + 409 on duplicate
        resp = client_owner.post(
            f"{base}/knowledge/index",
            headers={"X-CSRF-Token": csrf_owner},
            json={"force": False},
        )
        assert resp.status_code == 202
        job_payload = resp.json()
        job_id = uuid.UUID(job_payload["id"])
        assert job_payload["job_type"] == IngestionJobType.KNOWLEDGE_INDEX.value
        assert "embedding" not in str(job_payload)
        assert (
            client_owner.post(
                f"{base}/knowledge/index",
                headers={"X-CSRF-Token": csrf_owner},
                json={},
            ).status_code
            == 409
        )

        # Simulate durable dispatcher recovery after reset to un-dispatched state
        with factory() as db:
            j = db.get(IngestionJob, job_id)
            assert j is not None
            j.dispatched_at = None
            j.dispatch_claimed_by = None
            j.dispatch_claim_expires_at = None
            db.commit()

        real_celery = create_celery_app(settings)
        dispatcher = IngestionDispatcher(
            session_factory=factory,
            celery_client=real_celery,
            settings=settings,
        )
        dispatch_stats = dispatcher.run_once()
        assert dispatch_stats.claimed >= 1
        assert dispatch_stats.dispatched >= 1
        assert redis_db15.llen("ingestion") >= 1

        # Execute job via worker executor
        executor = KnowledgeIndexingExecutor(
            session_factory=factory,
            settings=settings,
            embedding_provider_factory=lambda cfg: build_embedding_provider(cfg),
        )
        exec_res = executor.execute_indexing_job(org_a, job_id, queued_via_celery=False)
        assert exec_res.outcome == "completed"

        # Viewer CAN inspect indexing status & jobs (no vectors leaked)
        status_resp = client_viewer.get(f"{base}/knowledge/status")
        assert status_resp.status_code == 200
        status_body = status_resp.json()
        assert status_body["total_eligible_documents"] == 1
        assert status_body["indexed_documents"] == 1
        assert status_body["total_chunks"] >= 1
        assert status_body["active_model"] == "nomic-embed-text:v1.5"
        assert client_viewer.get(f"{base}/knowledge/jobs/{job_id}").status_code == 200

        # Mark job failed and verify manual retry endpoint
        with factory() as db:
            j_edit = db.get(IngestionJob, job_id)
            assert j_edit is not None
            j_edit.status = IngestionJobStatus.FAILED.value
            db.commit()

        assert (
            client_viewer.post(
                f"{base}/knowledge/jobs/{job_id}/retry",
                headers={"X-CSRF-Token": csrf_viewer},
            ).status_code
            == 403
        )
        retry_resp = client_owner.post(
            f"{base}/knowledge/jobs/{job_id}/retry",
            headers={"X-CSRF-Token": csrf_owner},
        )
        assert retry_resp.status_code == 202
        assert retry_resp.json()["status"] == "queued"

        # Confirm document-level endpoint validates doc status & returns 409 for pending docs
        with factory() as db:
            pending_doc = Document(
                organization_id=org_a,
                project_id=proj_id,
                repository_id=None,
                source_type=DocumentSourceType.UPLOADED_DOC.value,
                title="Pending Doc",
                file_path="pending.txt",
                mime_type="text/plain",
                language="txt",
                raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                raw_file_size_bytes=12,
                raw_storage_key=f"orgs/{org_a}/projects/{proj_id}/uploads/{uuid.uuid4()}.bin",
                status=DocumentStatus.PENDING.value,
            )
            db.add(pending_doc)
            db.commit()
            pending_id = pending_doc.id

        assert (
            client_owner.post(
                f"{base}/documents/{pending_id}/index",
                headers={"X-CSRF-Token": csrf_owner},
                json={},
            ).status_code
            == 409
        )

        # Repository-level indexing validates repo existence and returns 404 when missing
        missing_repo_id = uuid.uuid4()
        assert (
            client_owner.post(
                f"{base}/repositories/{missing_repo_id}/index",
                headers={"X-CSRF-Token": csrf_owner},
                json={},
            ).status_code
            == 404
        )
    finally:
        redis_db15.flushdb()
        redis_db15.close()
        app.dependency_overrides.clear()
        with factory() as cleanup:
            cleanup.execute(
                delete(Organization).where(Organization.id.in_([org_a, org_viewer, org_other]))
            )
            cleanup.execute(delete(User).where(User.id.in_([owner_id, viewer_id, other_id])))
            cleanup.commit()


def test_partial_indexing_and_non_blocking_auto_enqueue(db_engine: Engine) -> None:
    """Verify PARTIAL job reporting on mixed batch and idempotent auto-enqueue helper."""
    factory = _session_factory(db_engine)
    settings = _indexing_settings()
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"Partial Org {suffix}", slug=f"partial-org-{suffix}")
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name="Partial Proj", slug=f"partial-proj-{suffix}")
        db.add(proj)
        db.flush()

        doc_ok = Document(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=None,
            source_type=DocumentSourceType.UPLOADED_DOC.value,
            title="Healthy Doc",
            file_path="healthy.md",
            mime_type="text/markdown",
            language="markdown",
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=50,
            raw_storage_key=f"orgs/{org.id}/projects/{proj.id}/uploads/{uuid.uuid4()}.bin",
            status=DocumentStatus.EXTRACTED.value,
        )
        doc_bad = Document(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=None,
            source_type=DocumentSourceType.UPLOADED_DOC.value,
            title="Bad Vector Doc",
            file_path="bad.md",
            mime_type="text/markdown",
            language="markdown",
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=50,
            raw_storage_key=f"orgs/{org.id}/projects/{proj.id}/uploads/{uuid.uuid4()}.bin",
            status=DocumentStatus.EXTRACTED.value,
        )
        db.add_all([doc_ok, doc_bad])
        db.flush()
        doc_repo = DocumentRepository(db)
        doc_repo.add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc_ok.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="# Healthy\nValid markdown section content.",
            size_bytes=40,
            line_count=2,
        )
        doc_repo.add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc_bad.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="# Broken\nTrigger_dimension_error payload.",
            size_bytes=40,
            line_count=2,
        )
        db.commit()
        org_id, proj_id, ok_id, bad_id = org.id, proj.id, doc_ok.id, doc_bad.id

    class _SelectiveFailureProvider:
        def __init__(self, cfg: Settings) -> None:
            self._inner = build_embedding_provider(cfg)

        @property
        def metadata(self) -> EmbeddingModelMetadata:
            return self._inner.metadata

        def embed_query(self, text: str) -> list[float]:
            return self._inner.embed_query(text)

        def embed_documents(self, items: list[str | tuple[str, str | None]]) -> list[list[float]]:
            def _extract_body(entry: str | tuple[str, str | None]) -> str:
                return entry[0] if isinstance(entry, tuple) else entry

            if any("Trigger_dimension_error" in _extract_body(item) for item in items):
                return [[0.0] * 128 for _ in items]
            return self._inner.embed_documents(items)

    try:
        auto_job_1 = enqueue_auto_knowledge_index_best_effort(
            factory,
            organization_id=org_id,
            project_id=proj_id,
            repository_id=None,
            document_id=ok_id,
            settings=settings,
            celery_client=None,
        )
        auto_job_2 = enqueue_auto_knowledge_index_best_effort(
            factory,
            organization_id=org_id,
            project_id=proj_id,
            repository_id=None,
            document_id=ok_id,
            settings=settings,
            celery_client=None,
        )
        assert auto_job_1 is not None and auto_job_2 == auto_job_1

        with factory() as db:
            proj_job = IngestionJobRepository(db).create_knowledge_index_job(
                organization_id=org_id,
                project_id=proj_id,
                idempotency_key=f"partial-{suffix}",
            )
            db.commit()
            proj_job_id = proj_job.id

        partial_exec = KnowledgeIndexingExecutor(
            session_factory=factory,
            settings=settings,
            embedding_provider_factory=lambda cfg: _SelectiveFailureProvider(cfg),
        )
        res = partial_exec.execute_indexing_job(org_id, proj_job_id, queued_via_celery=False)
        assert res.outcome == IngestionJobStatus.PARTIAL.value
        assert res.processed_items == 1
        assert res.failed_items == 1
        assert res.error_code == "embedding_dimension_mismatch"

        with factory() as db:
            ok_row = db.get(Document, ok_id)
            bad_row = db.get(Document, bad_id)
            assert ok_row is not None and ok_row.status == DocumentStatus.INDEXED.value
            assert bad_row is not None and bad_row.status == DocumentStatus.EXTRACTED.value
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_auto_rescan_captures_new_version_during_running_job_and_coalesces(
    db_engine: Engine,
) -> None:
    """New versions committed during running indexing trigger one coalesced follow-up job."""
    factory = _session_factory(db_engine)
    settings = _indexing_settings()
    redis_db15 = Redis(host=settings.redis_host, port=settings.redis_port, db=15)
    redis_db15.flushdb()
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"Rescan Org {suffix}", slug=f"rescan-org-{suffix}")
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name="Rescan Proj", slug=f"rescan-proj-{suffix}")
        db.add(proj)
        db.flush()
        integ = Integration(
            organization_id=org.id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=920_000 + int(suffix[:4], 16),
            external_account_id=820_000 + int(suffix[:4], 16),
            external_account_login=f"rescan-{suffix}",
            external_account_type="Organization",
            repository_selection="all",
            status=IntegrationStatus.ACTIVE.value,
        )
        db.add(integ)
        db.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=integ.id,
            github_repo_id=600_000 + int(suffix[:4], 16),
            owner_name="acme",
            repo_name="svc",
            full_name="acme/svc",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/svc",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()
        doc1 = Document(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            source_type=DocumentSourceType.REPO_FILE.value,
            title="app.py",
            file_path="app.py",
            mime_type="text/x-python",
            language="python",
            status=DocumentStatus.EXTRACTED.value,
            last_commit_sha="aaaa1111",
        )
        db.add(doc1)
        db.flush()
        v1 = DocumentRepository(db).add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc1.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="def handler() -> str:\n    return 'v1'",
            size_bytes=35,
            line_count=2,
            git_blob_sha="blob_v1",
            commit_sha="aaaa1111",
        )
        job1 = IngestionJobRepository(db).create_knowledge_index_job(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            idempotency_key=f"rescan-init-{suffix}",
        )
        db.commit()
        org_id, proj_id, repo_id, doc1_id, v1_id, job1_id = (
            org.id,
            proj.id,
            repo.id,
            doc1.id,
            v1.id,
            job1.id,
        )

    entered_embed = threading.Event()
    release_embed = threading.Event()

    class _BarrierProvider:
        def __init__(self, cfg: Settings) -> None:
            self._inner = build_embedding_provider(cfg)
            self._paused_once = False

        @property
        def metadata(self) -> EmbeddingModelMetadata:
            return self._inner.metadata

        def embed_query(self, text: str) -> list[float]:
            return self._inner.embed_query(text)

        def embed_documents(self, items: list[str | tuple[str, str | None]]) -> list[list[float]]:
            if not self._paused_once:
                self._paused_once = True
                entered_embed.set()
                assert release_embed.wait(timeout=10)
            return self._inner.embed_documents(items)

    try:
        executor1 = KnowledgeIndexingExecutor(
            session_factory=factory,
            settings=settings,
            embedding_provider_factory=lambda cfg: _BarrierProvider(cfg),
        )
        thread_result: list[object] = []
        worker_thread = threading.Thread(
            target=lambda: thread_result.append(
                executor1.execute_indexing_job(org_id, job1_id, queued_via_celery=False)
            )
        )
        worker_thread.start()
        assert entered_embed.wait(timeout=10)

        # While job1 is genuinely RUNNING mid-embed, commit v2 + doc2 and repeat auto-triggers
        with factory() as db:
            doc_repo = DocumentRepository(db)
            v2 = doc_repo.add_new_version(
                organization_id=org_id,
                project_id=proj_id,
                document_id=doc1_id,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                content_text="def handler() -> str:\n    return 'v2-updated'",
                size_bytes=44,
                line_count=2,
                git_blob_sha="blob_v2",
                commit_sha="bbbb2222",
            )
            doc2 = Document(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                source_type=DocumentSourceType.REPO_FILE.value,
                title="worker.py",
                file_path="worker.py",
                mime_type="text/x-python",
                language="python",
                status=DocumentStatus.EXTRACTED.value,
                last_commit_sha="bbbb2222",
            )
            db.add(doc2)
            db.flush()
            v_doc2 = doc_repo.add_new_version(
                organization_id=org_id,
                project_id=proj_id,
                document_id=doc2.id,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                content_text="def run_worker() -> None:\n    pass",
                size_bytes=32,
                line_count=2,
                git_blob_sha="blob_doc2",
                commit_sha="bbbb2222",
            )
            db.commit()
            v2_id, v_doc2_id = v2.id, v_doc2.id

        returned_ids = [
            enqueue_auto_knowledge_index_best_effort(
                factory,
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                document_id=None,
                settings=settings,
                celery_client=None,
            )
            for _ in range(5)
        ]
        assert returned_ids == [job1_id] * 5

        with factory() as db:
            j1_mid = db.get(IngestionJob, job1_id)
            assert j1_mid is not None
            assert j1_mid.rescan_requested is True
            total_jobs_mid = len(
                list(
                    db.scalars(
                        select(IngestionJob).where(IngestionJob.project_id == proj_id)
                    ).all()
                )
            )
            assert total_jobs_mid == 1

        release_embed.set()
        worker_thread.join(timeout=15)
        assert len(thread_result) == 1

        # Verify job1 finished cleanly, spawned ONE queued follow-up job, and dispatcher picks it up
        with factory() as db:
            all_jobs = list(
                db.scalars(
                    select(IngestionJob)
                    .where(IngestionJob.project_id == proj_id)
                    .order_by(IngestionJob.created_at.asc(), IngestionJob.id.asc())
                ).all()
            )
            assert len(all_jobs) == 2
            j1_done, j2 = all_jobs[0], all_jobs[1]
            assert j1_done.status == IngestionJobStatus.COMPLETED.value
            assert j1_done.rescan_requested is False
            assert j2.status == IngestionJobStatus.QUEUED.value
            assert j2.repository_id == repo_id
            assert j2.dispatched_at is None
            assert j2.rescan_requested is False
            j2_id = j2.id

        real_celery = create_celery_app(settings)
        stats = IngestionDispatcher(
            session_factory=factory,
            celery_client=real_celery,
            settings=settings,
        ).run_once()
        assert stats.dispatched >= 1
        assert redis_db15.llen("ingestion") >= 1

        executor2 = KnowledgeIndexingExecutor(
            session_factory=factory,
            settings=settings,
            embedding_provider_factory=lambda cfg: build_embedding_provider(cfg),
        )
        res2 = executor2.execute_indexing_job(org_id, j2_id, queued_via_celery=False)
        assert res2.outcome == IngestionJobStatus.COMPLETED.value
        assert res2.processed_items == 2

        with factory() as db:
            chunk_repo = DocumentChunkRepository(db)
            # v1 historical chunks preserved, v2 + doc2 indexed, NO extra 3rd job spawned!
            assert chunk_repo.count_chunks_for_version(org_id, proj_id, v1_id) >= 1
            assert chunk_repo.count_chunks_for_version(org_id, proj_id, v2_id) >= 1
            assert chunk_repo.count_chunks_for_version(org_id, proj_id, v_doc2_id) >= 1
            final_jobs = list(
                db.scalars(select(IngestionJob).where(IngestionJob.project_id == proj_id)).all()
            )
            assert len(final_jobs) == 2

        # Narrow active doc job widened by repo auto-sync creates repo-level follow-up on exit
        with factory() as db:
            doc_job = IngestionJobRepository(db).create_knowledge_index_job(
                organization_id=org_id,
                project_id=proj_id,
                document_id=doc1_id,
                idempotency_key=f"narrow-doc-{suffix}",
            )
            doc_job.status = IngestionJobStatus.RUNNING.value
            db.commit()
            narrow_id = doc_job.id

        coalesced_id = enqueue_auto_knowledge_index_best_effort(
            factory,
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
            document_id=None,
            settings=settings,
            celery_client=None,
        )
        assert coalesced_id == narrow_id
        with factory() as db:
            narrow_row = db.get(IngestionJob, narrow_id)
            assert narrow_row is not None
            assert narrow_row.rescan_requested is True
            assert narrow_row.rescan_repository_id == repo_id
    finally:
        redis_db15.flushdb()
        redis_db15.close()
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_overlapping_job_hierarchy_and_concurrent_triggers(db_engine: Engine) -> None:
    """Enforce project/repo/doc hierarchy exclusion across sequential and concurrent triggers."""
    factory = _session_factory(db_engine)
    settings = _indexing_settings()
    suffix = uuid.uuid4().hex[:8]

    with factory() as db:
        org = Organization(name=f"Overlap Org {suffix}", slug=f"overlap-org-{suffix}")
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name="Overlap Proj", slug=f"overlap-proj-{suffix}")
        db.add(proj)
        db.flush()
        integ = Integration(
            organization_id=org.id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=930_000 + int(suffix[:4], 16),
            external_account_id=830_000 + int(suffix[:4], 16),
            external_account_login=f"overlap-{suffix}",
            external_account_type="Organization",
            repository_selection="all",
            status=IntegrationStatus.ACTIVE.value,
        )
        db.add(integ)
        db.flush()
        repo1 = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=integ.id,
            github_repo_id=700_000 + int(suffix[:4], 16),
            owner_name="acme",
            repo_name="r1",
            full_name="acme/r1",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/r1",
            index_status=RepositoryIndexStatus.READY.value,
        )
        repo2 = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=integ.id,
            github_repo_id=710_000 + int(suffix[:4], 16),
            owner_name="acme",
            repo_name="r2",
            full_name="acme/r2",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/r2",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add_all([repo1, repo2])
        db.flush()

        doc_r1 = Document(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo1.id,
            source_type=DocumentSourceType.REPO_FILE.value,
            title="r1_file.py",
            file_path="r1_file.py",
            mime_type="text/x-python",
            language="python",
            status=DocumentStatus.EXTRACTED.value,
            last_commit_sha="11111111",
        )
        doc_up = Document(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=None,
            source_type=DocumentSourceType.UPLOADED_DOC.value,
            title="Uploaded Guide",
            file_path="guide.md",
            mime_type="text/markdown",
            language="markdown",
            raw_file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            raw_file_size_bytes=40,
            raw_storage_key=f"orgs/{org.id}/projects/{proj.id}/uploads/{uuid.uuid4()}.bin",
            status=DocumentStatus.EXTRACTED.value,
        )
        db.add_all([doc_r1, doc_up])
        db.flush()
        doc_repo = DocumentRepository(db)
        doc_repo.add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc_r1.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="x = 1",
            size_bytes=5,
            line_count=1,
        )
        doc_repo.add_new_version(
            organization_id=org.id,
            project_id=proj.id,
            document_id=doc_up.id,
            content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            content_text="# Guide\nDocs",
            size_bytes=12,
            line_count=2,
        )
        db.commit()
        org_id, proj_id, r1_id, r2_id, doc_r1_id, doc_up_id = (
            org.id,
            proj.id,
            repo1.id,
            repo2.id,
            doc_r1.id,
            doc_up.id,
        )

    try:
        # 1. Project-wide job blocks repo-level and doc-level triggers
        with factory() as db:
            org_obj = db.get(Organization, org_id)
            assert org_obj is not None
            svc = KnowledgeIndexingService(db, settings=settings, celery_client=None)
            proj_job = svc.trigger_project_indexing(org_obj, proj_id, actor_user_id=None)

            with pytest.raises(KnowledgeConflictError):
                svc.trigger_repository_indexing(org_obj, proj_id, r1_id, actor_user_id=None)
            with pytest.raises(KnowledgeConflictError):
                svc.trigger_document_indexing(org_obj, proj_id, doc_r1_id, actor_user_id=None)
            with pytest.raises(KnowledgeConflictError):
                svc.trigger_document_indexing(org_obj, proj_id, doc_up_id, actor_user_id=None)

            # Clear project job
            j = db.get(IngestionJob, proj_job.id)
            assert j is not None
            j.status = IngestionJobStatus.COMPLETED.value
            db.commit()

        # 2. Repo1 active blocks Project-wide and Repo1 doc; disjoint Repo2 & upload allowed
        with factory() as db:
            org_obj = db.get(Organization, org_id)
            assert org_obj is not None
            svc = KnowledgeIndexingService(db, settings=settings, celery_client=None)
            r1_job = svc.trigger_repository_indexing(org_obj, proj_id, r1_id, actor_user_id=None)

            with pytest.raises(KnowledgeConflictError):
                svc.trigger_project_indexing(org_obj, proj_id, actor_user_id=None)
            with pytest.raises(KnowledgeConflictError):
                svc.trigger_document_indexing(org_obj, proj_id, doc_r1_id, actor_user_id=None)

            r2_job = svc.trigger_repository_indexing(org_obj, proj_id, r2_id, actor_user_id=None)
            up_job = svc.trigger_document_indexing(org_obj, proj_id, doc_up_id, actor_user_id=None)
            assert r2_job.id != r1_job.id and up_job.id != r1_job.id

            # Retry of a failed project job conflicts while repo jobs are active
            j_fail = IngestionJobRepository(db).create_knowledge_index_job(
                organization_id=org_id,
                project_id=proj_id,
                idempotency_key=f"failed-proj-{suffix}",
            )
            j_fail.status = IngestionJobStatus.FAILED.value
            db.commit()
            with pytest.raises(KnowledgeConflictError):
                svc.retry_knowledge_job(org_obj, proj_id, j_fail.id, actor_user_id=None)

            # Clean active jobs before concurrent test
            for jid in (r1_job.id, r2_job.id, up_job.id):
                row = db.get(IngestionJob, jid)
                assert row is not None
                row.status = IngestionJobStatus.COMPLETED.value
            db.commit()

        # 3. Concurrent PostgreSQL triggers: project-wide vs repo-level cannot bypass lock
        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        outcome_lock = threading.Lock()

        def _worker(kind: str) -> None:
            with factory() as db:
                org_obj = db.get(Organization, org_id)
                assert org_obj is not None
                svc = KnowledgeIndexingService(db, settings=settings, celery_client=None)
                barrier.wait(timeout=10)
                try:
                    if kind == "project":
                        svc.trigger_project_indexing(org_obj, proj_id, actor_user_id=None)
                    else:
                        svc.trigger_repository_indexing(org_obj, proj_id, r1_id, actor_user_id=None)
                    result = "accepted"
                except KnowledgeConflictError:
                    result = "conflict"
                with outcome_lock:
                    outcomes.append(result)

        t1 = threading.Thread(target=_worker, args=("project",))
        t2 = threading.Thread(target=_worker, args=("repo",))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)
        assert sorted(outcomes) == ["accepted", "conflict"]

        with factory() as db:
            active_jobs = IngestionJobRepository(db).find_overlapping_knowledge_index_jobs(
                org_id,
                proj_id,
            )
            assert len(active_jobs) == 1
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()
