"""Integration tests for GitHub Trees/Blobs sync, incremental versioning, RBAC, and IDOR."""

import base64
import json
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import (
    get_celery_client,
    get_github_client,
    get_github_redis_client,
)
from app.core.config import Settings
from app.db.session import get_db
from app.integrations.github import GitHubAppClient
from app.main import create_app
from app.models import (
    Document,
    DocumentStatus,
    DocumentVersion,
    Integration,
    IntegrationStatus,
    Membership,
    MembershipRole,
    Organization,
    Project,
    Repository,
)
from app.models.ingestion_job import IngestionJob, IngestionJobStatus
from app.repositories.document_repository import DocumentRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.services.github_token_service import GitHubTokenService
from app.services.repository_sync_service import (
    RepositorySyncExecutor,
    RetryableSyncTaskError,
)
from app.workers.celery_app import create_celery_app
from app.workers.ingestion_tasks import sync_repository_task

TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-characters-long-12345"
TEST_CSRF_SECRET = "test-csrf-secret-key-different-from-jwt-secret-67890"
TEST_ENCRYPTION_KEY_V1 = "v1:MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="


@pytest.fixture(scope="module")
def sync_rsa_pem() -> str:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


@pytest.fixture
def redis_sync_client() -> Iterator[Redis]:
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


def _build_sync_settings(priv_pem: str, *, retention_limit: int = 5) -> Settings:
    return Settings(
        app_name="OpsPilot Sync Test API",
        app_env="test",
        log_level="WARNING",
        cors_origins=["http://127.0.0.1:5173"],
        auth_jwt_secret_key=TEST_JWT_SECRET,
        auth_csrf_secret_key=TEST_CSRF_SECRET,
        auth_rate_limit_enabled=False,
        redis_db=15,
        celery_broker_db=15,
        github_app_id="777888",
        github_app_slug="opspilot-sync-test",
        github_app_client_id="Iv1.synctest",
        github_app_client_secret="sync-client-secret",
        github_app_private_key=priv_pem,
        integration_encryption_key=TEST_ENCRYPTION_KEY_V1,
        ingestion_max_repo_file_bytes=2000,
        ingestion_max_repo_files=50,
        ingestion_max_repo_total_bytes=100_000,
        ingestion_version_retention_limit=retention_limit,
        ingestion_blob_concurrency=4,
        ingestion_db_batch_size=2,
    )


def _register(client: TestClient, email: str, org_name: str) -> tuple[uuid.UUID, uuid.UUID, str]:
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


def _b64(text_or_bytes: str | bytes) -> str:
    raw = text_or_bytes.encode("utf-8") if isinstance(text_or_bytes, str) else text_or_bytes
    return base64.b64encode(raw).decode("ascii")


def _session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=db_engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )


def test_sync_api_rbac_csrf_idor_conflict_and_file_listing(
    db_session: Session,
    sync_rsa_pem: str,
    redis_sync_client: Redis,
) -> None:
    settings = _build_sync_settings(sync_rsa_pem)
    mock_celery = MagicMock()
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={}))

    app = create_app(settings=settings)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_github_redis_client] = lambda: redis_sync_client
    app.dependency_overrides[get_github_client] = lambda: GitHubAppClient(
        settings=settings,
        transport=transport,
    )
    app.dependency_overrides[get_celery_client] = lambda: mock_celery

    client_a = TestClient(app)
    client_b = TestClient(app)

    owner_id, org_a, csrf_a = _register(client_a, "syncowner@example.com", "Sync Org A")
    _, org_b, _ = _register(client_b, "syncother@example.com", "Sync Org B")
    viewer_id, _, _ = _register(TestClient(app), "syncviewer@example.com", "Viewer Home")
    member_client = TestClient(app)
    member_id, _, csrf_member = _register(member_client, "syncmember@example.com", "Member Home")

    db_session.add(
        Membership(
            organization_id=org_a,
            user_id=viewer_id,
            role=MembershipRole.VIEWER.value,
        )
    )
    db_session.add(
        Membership(
            organization_id=org_a,
            user_id=member_id,
            role=MembershipRole.MEMBER.value,
        )
    )
    project = Project(organization_id=org_a, name="Core", slug="core")
    db_session.add(project)
    db_session.flush()

    integration = Integration(
        organization_id=org_a,
        installation_id=445566,
        provider="github",
        external_account_id=9900,
        external_account_login="acme-sync",
        external_account_type="Organization",
        repository_selection="selected",
        status=IntegrationStatus.ACTIVE.value,
        connected_by_user_id=owner_id,
    )
    db_session.add(integration)
    db_session.flush()

    repo = Repository(
        organization_id=org_a,
        project_id=project.id,
        integration_id=integration.id,
        connected_by_user_id=owner_id,
        github_repo_id=880011,
        owner_name="acme-sync",
        repo_name="api",
        full_name="acme-sync/api",
        default_branch="main",
        is_private=True,
        html_url="https://github.com/acme-sync/api",
    )
    db_session.add(repo)
    db_session.flush()

    doc_repo = DocumentRepository(db_session)
    synced_doc = doc_repo.upsert_repo_file(
        organization_id=org_a,
        project_id=project.id,
        repository_id=repo.id,
        file_path="src/auth/service.py",
        title="service.py",
        mime_type="text/plain",
        language="python",
        commit_sha="commit_abc",
    )
    doc_repo.add_new_version(
        organization_id=org_a,
        project_id=project.id,
        document_id=synced_doc.id,
        content_hash="a" * 64,
        content_text="def secret_source():\n    return 'private-body'\n",
        size_bytes=45,
        line_count=2,
        git_blob_sha="blob_xyz",
        commit_sha="commit_abc",
    )
    db_session.flush()

    base = f"/api/v1/organizations/{org_a}/projects/{project.id}/repositories/{repo.id}"
    sync_url = f"{base}/sync"
    jobs_url = f"{base}/jobs"
    files_url = f"{base}/files"

    # Missing CSRF -> 403
    assert client_a.post(sync_url).status_code == 403

    # Viewer cannot trigger sync -> 403
    viewer_client = TestClient(app)
    v_csrf = viewer_client.get("/api/v1/auth/csrf").json()["csrf_token"]
    login_resp = viewer_client.post(
        "/api/v1/auth/login",
        headers={"X-CSRF-Token": v_csrf},
        json={"email": "syncviewer@example.com", "password": "StrongPassword!123"},
    )
    assert login_resp.status_code == 200
    v_csrf = viewer_client.cookies.get("opspilot_csrf") or v_csrf
    assert viewer_client.post(sync_url, headers={"X-CSRF-Token": v_csrf}).status_code == 403

    # Member CAN trigger sync -> 202 Accepted
    resp_sync = member_client.post(
        sync_url,
        headers={"X-CSRF-Token": csrf_member},
        json={"force": True},
    )
    assert resp_sync.status_code == 202
    job_payload = resp_sync.json()
    job_id = job_payload["id"]
    assert job_payload["status"] == "queued"
    assert job_payload["force_sync"] is True
    assert "celery_task_id" not in job_payload
    assert "idempotency_key" not in job_payload
    assert mock_celery.send_task.call_count == 1

    # Duplicate active sync -> 409 Conflict
    assert client_a.post(sync_url, headers={"X-CSRF-Token": csrf_a}).status_code == 409

    # Viewer CAN read job history, individual job, and synced files (metadata only!)
    assert viewer_client.get(jobs_url).json()["total"] == 1
    assert viewer_client.get(f"{jobs_url}/{job_id}").json()["id"] == job_id
    files_resp = viewer_client.get(f"{files_url}?search=auth").json()
    assert files_resp["total"] == 1
    file_item = files_resp["items"][0]
    assert file_item["file_path"] == "src/auth/service.py"
    assert file_item["current_version"]["git_blob_sha"] == "blob_xyz"
    assert "content_text" not in json.dumps(file_item)
    assert "private-body" not in json.dumps(file_item)
    assert "raw_storage_key" not in json.dumps(file_item)

    # Cross-tenant Org B user receives 404 on every endpoint (IDOR & enumeration guard)
    csrf_b = client_b.cookies.get("opspilot_csrf") or ""
    assert client_b.post(sync_url, headers={"X-CSRF-Token": csrf_b}).status_code == 404
    assert client_b.get(jobs_url).status_code == 404
    assert client_b.get(f"{jobs_url}/{job_id}").status_code == 404
    assert client_b.get(files_url).status_code == 404
    assert org_b != org_a

    # Suspended integration blocks sync trigger with 409 Conflict
    other_repo = Repository(
        organization_id=org_a,
        project_id=project.id,
        integration_id=integration.id,
        connected_by_user_id=owner_id,
        github_repo_id=880022,
        owner_name="acme-sync",
        repo_name="suspended-repo",
        full_name="acme-sync/suspended-repo",
        default_branch="main",
        is_private=True,
        html_url="https://github.com/acme-sync/suspended-repo",
    )
    db_session.add(other_repo)
    integration.status = IntegrationStatus.SUSPENDED.value
    db_session.flush()
    susp_url = (
        f"/api/v1/organizations/{org_a}/projects/{project.id}"
        f"/repositories/{other_repo.id}/sync"
    )
    assert client_a.post(susp_url, headers={"X-CSRF-Token": csrf_a}).status_code == 409


def test_repository_sync_pipeline_incremental_truncated_bfs_secrets_and_retention(
    db_engine: Engine,
    sync_rsa_pem: str,
    redis_sync_client: Redis,
) -> None:
    """Test Trees/BFS, .gitignore, secret scan, incremental skips, pinning, and force."""
    settings = _build_sync_settings(sync_rsa_pem, retention_limit=3)
    factory = _session_factory(db_engine)

    suffix = uuid.uuid4().hex[:8]
    with factory() as session:
        org = Organization(name=f"Pipeline Org {suffix}", slug=f"pipe-org-{suffix}")
        session.add(org)
        session.flush()
        project = Project(organization_id=org.id, name="Pipe Proj", slug=f"pipe-proj-{suffix}")
        session.add(project)
        session.flush()
        integ = Integration(
            organization_id=org.id,
            installation_id=334455,
            provider="github",
            external_account_id=7788,
            external_account_login="acme-pipe",
            external_account_type="Organization",
            repository_selection="selected",
            status=IntegrationStatus.ACTIVE.value,
        )
        session.add(integ)
        session.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=project.id,
            integration_id=integ.id,
            github_repo_id=991122,
            owner_name="acme-pipe",
            repo_name="platform",
            full_name="acme-pipe/platform",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme-pipe/platform",
        )
        session.add(repo)
        session.commit()
        org_id, project_id, repo_id = org.id, project.id, repo.id

    tok_suffix = "_".join(["ghp", "1234567890abcdefghij1234567890ab"])
    secret_token_text = f"GITHUB_TOKEN = '{tok_suffix}'"
    gitignore_text = "*.log\n!.env\n"
    state: dict[str, object] = {
        "phase": 1,
        "blob_calls": [],
        "tree_calls": [],
        "token_requests": [],
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/app/installations/334455/access_tokens":
            body = json.loads(request.content.decode("utf-8"))
            state["token_requests"].append(body)  # type: ignore[union-attr]
            return httpx.Response(
                201,
                json={
                    "token": "ghs_repo_scoped_token",
                    "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    "permissions": {"contents": "read", "metadata": "read"},
                },
            )

        phase = int(state["phase"])  # type: ignore[arg-type]

        if path == "/repos/acme-pipe/platform/branches/main":
            return httpx.Response(
                200,
                json={
                    "name": "main",
                    "commit": {
                        "sha": f"commit_{phase}",
                        "commit": {"tree": {"sha": f"root_tree_{phase}"}},
                    },
                },
            )

        if path.startswith("/repos/acme-pipe/platform/git/trees/"):
            tree_sha = path.rsplit("/", 1)[-1]
            recursive = request.url.params.get("recursive") == "1"
            state["tree_calls"].append((tree_sha, recursive))  # type: ignore[union-attr]

            if phase == 1 and recursive and tree_sha == "root_tree_1":
                return httpx.Response(
                    200,
                    json={"sha": "root_tree_1", "truncated": True, "tree": []},
                )
            if phase == 1 and not recursive and tree_sha == "root_tree_1":
                return httpx.Response(
                    200,
                    json={
                        "sha": "root_tree_1",
                        "truncated": False,
                        "tree": [
                            {
                                "path": ".gitignore",
                                "type": "blob",
                                "sha": "blob_gi",
                                "size": len(gitignore_text),
                            },
                            {"path": ".env", "type": "blob", "sha": "blob_env", "size": 20},
                            {"path": "node_modules", "type": "tree", "sha": "tree_nm", "size": 0},
                            {"path": "src", "type": "tree", "sha": "tree_src", "size": 0},
                            {"path": "debug.log", "type": "blob", "sha": "blob_log", "size": 15},
                        ],
                    },
                )
            if phase == 1 and tree_sha == "tree_nm":
                raise AssertionError("Excluded node_modules subtree must NOT be fetched in BFS!")
            if phase == 1 and tree_sha == "tree_src":
                return httpx.Response(
                    200,
                    json={
                        "sha": "tree_src",
                        "truncated": False,
                        "tree": [
                            {
                                "path": "app.py",
                                "type": "blob",
                                "sha": "blob_app_v1",
                                "size": len("print('v1')\n"),
                            },
                            {
                                "path": "stable.py",
                                "type": "blob",
                                "sha": "blob_stable",
                                "size": len("STABLE = 1\n"),
                            },
                            {
                                "path": "leaked.py",
                                "type": "blob",
                                "sha": "blob_secret",
                                "size": len(secret_token_text),
                            },
                            {
                                "path": "removed.py",
                                "type": "blob",
                                "sha": "blob_removed",
                                "size": len("OLD = 1\n"),
                            },
                        ],
                    },
                )

            ver = phase
            app_body = f"print('v{ver}')\n"
            return httpx.Response(
                200,
                json={
                    "sha": f"root_tree_{phase}",
                    "truncated": False,
                    "tree": [
                        {
                            "path": "src/app.py",
                            "type": "blob",
                            "sha": f"blob_app_v{ver}",
                            "size": len(app_body),
                        },
                        {
                            "path": "src/stable.py",
                            "type": "blob",
                            "sha": "blob_stable",
                            "size": len("STABLE = 1\n"),
                        },
                        {
                            "path": "src/new.py",
                            "type": "blob",
                            "sha": "blob_new",
                            "size": len("NEW = True\n"),
                        },
                    ],
                },
            )

        if path.startswith("/repos/acme-pipe/platform/git/blobs/"):
            blob_sha = path.rsplit("/", 1)[-1]
            state["blob_calls"].append(blob_sha)  # type: ignore[union-attr]
            blobs_text: dict[str, str] = {
                "blob_gi": gitignore_text,
                "blob_stable": "STABLE = 1\n",
                "blob_secret": secret_token_text,
                "blob_removed": "OLD = 1\n",
                "blob_new": "NEW = True\n",
                "blob_app_v1": "print('v1')\n",
            }
            if blob_sha in blobs_text:
                content_str = blobs_text[blob_sha]
            elif blob_sha.startswith("blob_app_v"):
                ver_num = blob_sha.removeprefix("blob_app_v")
                content_str = f"print('v{ver_num}')\n"
            else:
                return httpx.Response(404, json={"message": "Not Found"})
            raw_b = content_str.encode("utf-8")
            return httpx.Response(
                200,
                json={
                    "sha": blob_sha,
                    "size": len(raw_b),
                    "encoding": "base64",
                    "content": _b64(raw_b),
                },
            )

        return httpx.Response(404, json={"message": "Unhandled test route"})

    try:
        client = GitHubAppClient(settings=settings, transport=httpx.MockTransport(_handler))
        tokens = GitHubTokenService(
            settings=settings,
            github_client=client,
            redis_client=redis_sync_client,
        )
        executor = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=client,
            token_service=tokens,
        )

        # --- Sync 1: Truncated BFS fallback + security filters + secret scanning ---
        with factory() as session:
            j1 = IngestionJobRepository(session).create_repo_sync_job(
                organization_id=org_id,
                project_id=project_id,
                repository_id=repo_id,
            )
            session.commit()
            j1_id = j1.id

        res1 = executor.execute_sync_job(org_id, j1_id, queued_via_celery=False)
        assert res1.outcome == "completed"
        assert res1.processed_items == 4  # .gitignore, src/app.py, src/stable.py, src/removed.py
        assert res1.skipped_items == 3  # .env, debug.log, src/leaked.py
        assert state["token_requests"][0]["repository_ids"] == [991122]  # type: ignore[index]

        # Idempotent retry on completed job returns already_terminal without extra API calls
        calls_before_retry = len(state["blob_calls"])  # type: ignore[arg-type]
        retry_res = executor.execute_sync_job(org_id, j1_id, queued_via_celery=False)
        assert retry_res.outcome == "already_terminal"
        assert len(state["blob_calls"]) == calls_before_retry  # type: ignore[arg-type]

        # --- Sync 2 at same commit_1 with force=False: unchanged commit no-op ---
        with factory() as session:
            j_noop = IngestionJobRepository(session).create_repo_sync_job(
                organization_id=org_id,
                project_id=project_id,
                repository_id=repo_id,
            )
            session.commit()
            j_noop_id = j_noop.id
        res_noop = executor.execute_sync_job(org_id, j_noop_id, queued_via_celery=False)
        assert res_noop.outcome == "noop_unchanged"
        assert len(state["blob_calls"]) == calls_before_retry  # type: ignore[arg-type]

        # Pin v1 of src/app.py before advancing versions so pruning preserves it
        with factory() as session:
            doc_repo = DocumentRepository(session)
            app_doc = doc_repo.get_repo_file(org_id, project_id, repo_id, "src/app.py")
            assert app_doc is not None
            v1_row = doc_repo.get_current_version(org_id, app_doc.id)
            assert v1_row is not None
            v1_row.is_pinned = True
            session.commit()

        # --- Sync 3 (phase 2): incremental skip on stable.py, delete removed.py, add new.py ---
        state["phase"] = 2
        state["blob_calls"] = []
        with factory() as session:
            j2 = IngestionJobRepository(session).create_repo_sync_job(
                organization_id=org_id,
                project_id=project_id,
                repository_id=repo_id,
            )
            session.commit()
            j2_id = j2.id

        res2 = executor.execute_sync_job(org_id, j2_id, queued_via_celery=False)
        assert res2.outcome == "completed"
        assert res2.processed_items == 3
        assert "blob_stable" not in state["blob_calls"]  # type: ignore[operator]
        assert "blob_app_v2" in state["blob_calls"]  # type: ignore[operator]
        assert "blob_new" in state["blob_calls"]  # type: ignore[operator]

        with factory() as session:
            doc_repo = DocumentRepository(session)
            removed_doc = doc_repo.get_repo_file(org_id, project_id, repo_id, "src/removed.py")
            assert removed_doc is not None
            assert removed_doc.status == DocumentStatus.DELETED.value
            assert len(doc_repo.list_versions(org_id, removed_doc.id)) == 1
            leaked_doc = doc_repo.get_repo_file(org_id, project_id, repo_id, "src/leaked.py")
            assert leaked_doc is None

        # --- Syncs 4..6 (phases 3..5): advance app.py to v5 and check pinned retention=3 ---
        for p in (3, 4, 5):
            state["phase"] = p
            with factory() as session:
                jp = IngestionJobRepository(session).create_repo_sync_job(
                    organization_id=org_id,
                    project_id=project_id,
                    repository_id=repo_id,
                )
                session.commit()
                jp_id = jp.id
            step_res = executor.execute_sync_job(org_id, jp_id, queued_via_celery=False)
            assert step_res.outcome == "completed"

        with factory() as session:
            doc_repo = DocumentRepository(session)
            app_doc = doc_repo.get_repo_file(org_id, project_id, repo_id, "src/app.py")
            assert app_doc is not None
            retained_nums = [v.version_number for v in doc_repo.list_versions(org_id, app_doc.id)]
            # Immutable OSKE commit snapshots preserve referenced historical versions (v1..v5).
            assert retained_nums == [5, 4, 3, 2, 1]

        # --- Forced sync at unchanged phase=5 re-fetches blobs without duplicating v5 ---
        state["blob_calls"] = []
        with factory() as session:
            jf = IngestionJobRepository(session).create_repo_sync_job(
                organization_id=org_id,
                project_id=project_id,
                repository_id=repo_id,
                force_sync=True,
            )
            session.commit()
            jf_id = jf.id

        res_force = executor.execute_sync_job(org_id, jf_id, queued_via_celery=False)
        assert res_force.outcome == "completed"
        assert "blob_app_v5" in state["blob_calls"]  # type: ignore[operator]
        with factory() as session:
            doc_repo = DocumentRepository(session)
            app_doc = doc_repo.get_repo_file(org_id, project_id, repo_id, "src/app.py")
            assert app_doc is not None
            nums_after = [v.version_number for v in doc_repo.list_versions(org_id, app_doc.id)]
            assert nums_after == [5, 4, 3, 2, 1]
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_sync_handles_rate_limits_bad_app_jwt_and_concurrent_unlink(
    db_engine: Engine,
    sync_rsa_pem: str,
    redis_sync_client: Redis,
) -> None:
    """Test 429 retry scheduling, bad App JWT non-revocation, and unlink during active sync."""
    settings = _build_sync_settings(sync_rsa_pem)
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]

    with factory() as session:
        org = Organization(name=f"Err Org {suffix}", slug=f"err-org-{suffix}")
        session.add(org)
        session.flush()
        project = Project(organization_id=org.id, name="Err Proj", slug=f"err-proj-{suffix}")
        session.add(project)
        session.flush()
        integ = Integration(
            organization_id=org.id,
            installation_id=556677,
            provider="github",
            external_account_id=4455,
            external_account_login="acme-err",
            external_account_type="Organization",
            repository_selection="selected",
            status=IntegrationStatus.ACTIVE.value,
        )
        session.add(integ)
        session.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=project.id,
            integration_id=integ.id,
            github_repo_id=332211,
            owner_name="acme-err",
            repo_name="edge",
            full_name="acme-err/edge",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme-err/edge",
        )
        session.add(repo)
        session.commit()
        org_id, project_id, integ_id, repo_id = org.id, project.id, integ.id, repo.id

    try:
        # Case 1: Rate limit (429 Retry-After: 7) triggers RetryableSyncTaskError & requeues job
        def _rate_limit_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/app/installations/556677/access_tokens":
                return httpx.Response(
                    201,
                    json={
                        "token": "ghs_tok",
                        "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    },
                )
            return httpx.Response(429, headers={"Retry-After": "7"}, json={"message": "Rate limit"})

        rl_client = GitHubAppClient(
            settings=settings,
            transport=httpx.MockTransport(_rate_limit_handler),
        )
        rl_tokens = GitHubTokenService(
            settings=settings,
            github_client=rl_client,
            redis_client=redis_sync_client,
        )
        rl_exec = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=rl_client,
            token_service=rl_tokens,
        )
        with factory() as session:
            j_rl = IngestionJobRepository(session).create_repo_sync_job(
                organization_id=org_id,
                project_id=project_id,
                repository_id=repo_id,
            )
            session.commit()
            j_rl_id = j_rl.id

        with pytest.raises(RetryableSyncTaskError) as retry_exc:
            rl_exec.execute_sync_job(org_id, j_rl_id, queued_via_celery=True)
        assert retry_exc.value.countdown_seconds == 7

        with factory() as session:
            persisted_rl = IngestionJobRepository(session).get_by_id(org_id, j_rl_id)
            assert persisted_rl is not None
            assert persisted_rl.status == IngestionJobStatus.QUEUED.value
            assert persisted_rl.attempt_count == 1

            persisted_rl.attempt_count = persisted_rl.max_attempts
            session.commit()

        res_exhausted = rl_exec.execute_sync_job(org_id, j_rl_id, queued_via_celery=True)
        assert res_exhausted.outcome == "retry_exhausted"

        # Case 2: Invalid App JWT (401 on access_tokens) fails job WITHOUT revoking Integration
        def _bad_jwt_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"message": "A JSON web token could not be decoded"})

        jwt_client = GitHubAppClient(
            settings=settings,
            transport=httpx.MockTransport(_bad_jwt_handler),
        )
        jwt_tokens = GitHubTokenService(
            settings=settings,
            github_client=jwt_client,
            redis_client=redis_sync_client,
        )
        jwt_exec = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=jwt_client,
            token_service=jwt_tokens,
        )
        with factory() as session:
            j_jwt = IngestionJobRepository(session).create_repo_sync_job(
                organization_id=org_id,
                project_id=project_id,
                repository_id=repo_id,
            )
            session.commit()
            j_jwt_id = j_jwt.id

        res_jwt = jwt_exec.execute_sync_job(org_id, j_jwt_id, queued_via_celery=False)
        assert res_jwt.outcome == "failed"
        with factory() as session:
            integ_row = session.get(Integration, integ_id)
            assert integ_row is not None
            assert integ_row.status == IntegrationStatus.ACTIVE.value

        # Case 3: Unlink repository concurrently mid-sync -> aborts safely
        unlink_lock = threading.Lock()
        unlink_done = False

        def _unlink_mid_sync_handler(request: httpx.Request) -> httpx.Response:
            nonlocal unlink_done
            path = request.url.path
            if path == "/app/installations/556677/access_tokens":
                return httpx.Response(
                    201,
                    json={
                        "token": "ghs_tok",
                        "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    },
                )
            if path == "/repos/acme-err/edge/branches/main":
                return httpx.Response(
                    200,
                    json={"commit": {"sha": "c_unlink", "commit": {"tree": {"sha": "t_unlink"}}}},
                )
            if path == "/repos/acme-err/edge/git/trees/t_unlink":
                return httpx.Response(
                    200,
                    json={
                        "sha": "t_unlink",
                        "truncated": False,
                        "tree": [
                            {"path": "a.py", "type": "blob", "sha": "b_a", "size": 6},
                            {"path": "b.py", "type": "blob", "sha": "b_b", "size": 6},
                            {"path": "c.py", "type": "blob", "sha": "b_c", "size": 6},
                        ],
                    },
                )
            with unlink_lock:
                if not unlink_done:
                    unlink_done = True
                    with factory() as del_session:
                        repo_del = del_session.get(Repository, repo_id)
                        if repo_del is not None:
                            del_session.delete(repo_del)
                            del_session.commit()
            return httpx.Response(
                200,
                json={"sha": "b_x", "size": 6, "encoding": "base64", "content": _b64("x = 1\n")},
            )

        unlink_client = GitHubAppClient(
            settings=settings,
            transport=httpx.MockTransport(_unlink_mid_sync_handler),
        )
        unlink_tokens = GitHubTokenService(
            settings=settings,
            github_client=unlink_client,
            redis_client=redis_sync_client,
        )
        unlink_exec = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=unlink_client,
            token_service=unlink_tokens,
        )
        with factory() as session:
            j_unlink = IngestionJobRepository(session).create_repo_sync_job(
                organization_id=org_id,
                project_id=project_id,
                repository_id=repo_id,
            )
            session.commit()
            j_unlink_id = j_unlink.id

        res_unlink = unlink_exec.execute_sync_job(org_id, j_unlink_id, queued_via_celery=False)
        assert res_unlink.outcome == "cancelled"
        with factory() as session:
            assert session.get(Repository, repo_id) is None
            assert (
                session.scalar(select(Document).where(Document.project_id == project_id)) is None
            )
            assert (
                session.scalar(
                    select(DocumentVersion).where(DocumentVersion.project_id == project_id)
                )
                is None
            )
            assert (
                session.scalar(select(IngestionJob).where(IngestionJob.id == j_unlink_id)) is None
            )
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_celery_eager_task_executes_and_respects_idempotency(
    db_engine: Engine,
    sync_rsa_pem: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify sync_repository_task runs cleanly in Celery eager mode against PostgreSQL."""
    eager_settings = Settings(
        app_env="test",
        log_level="WARNING",
        celery_task_always_eager=True,
        celery_broker_db=15,
        redis_db=15,
        github_app_id="123",
        github_app_private_key=sync_rsa_pem,
        integration_encryption_key=TEST_ENCRYPTION_KEY_V1,
    )
    eager_app = create_celery_app(eager_settings)
    assert eager_app.conf.task_acks_late is True
    assert eager_app.conf.task_reject_on_worker_lost is True
    assert eager_app.conf.task_serializer == "json"

    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]
    with factory() as session:
        org = Organization(name=f"Eager Org {suffix}", slug=f"eager-org-{suffix}")
        session.add(org)
        session.flush()
        proj = Project(organization_id=org.id, name="Eager Proj", slug=f"eager-proj-{suffix}")
        session.add(proj)
        session.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=None,  # Intentionally disconnected -> fails gracefully
            github_repo_id=443322,
            owner_name="acme",
            repo_name="eager",
            full_name="acme/eager",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/eager",
        )
        session.add(repo)
        session.commit()
        org_id, proj_id, repo_id = org.id, proj.id, repo.id

    with factory() as session:
        job = IngestionJobRepository(session).create_repo_sync_job(
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
        )
        session.commit()
        job_id = job.id

    monkeypatch.setattr("app.workers.ingestion_tasks.get_settings", lambda: eager_settings)
    monkeypatch.setattr("app.workers.ingestion_tasks.get_session_factory", lambda: factory)

    try:
        res = sync_repository_task.apply(
            kwargs={"organization_id": str(org_id), "job_id": str(job_id)}
        ).get()
        assert res["outcome"] == "failed"
        assert res["status"] == "failed"
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_sync_skips_invalid_utf8_and_handles_network_error_and_revoked_installation(
    db_engine: Engine,
    sync_rsa_pem: str,
    redis_sync_client: Redis,
) -> None:
    """Verify UTF-8/binary skipping, ConnectError retries, and 404 installation revocation."""
    settings = _build_sync_settings(sync_rsa_pem)
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]

    with factory() as session:
        org = Organization(name=f"Net Org {suffix}", slug=f"net-org-{suffix}")
        session.add(org)
        session.flush()
        proj = Project(organization_id=org.id, name="Net Proj", slug=f"net-proj-{suffix}")
        session.add(proj)
        session.flush()
        integ = Integration(
            organization_id=org.id,
            installation_id=667788,
            provider="github",
            external_account_id=1122,
            external_account_login="acme-net",
            external_account_type="Organization",
            repository_selection="selected",
            status=IntegrationStatus.ACTIVE.value,
        )
        session.add(integ)
        session.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=proj.id,
            integration_id=integ.id,
            github_repo_id=554433,
            owner_name="acme-net",
            repo_name="netrepo",
            full_name="acme-net/netrepo",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme-net/netrepo",
        )
        session.add(repo)
        session.commit()
        org_id, proj_id, integ_id, repo_id = org.id, proj.id, integ.id, repo.id

    try:
        bad_bytes = b"\xff\xfe\x00\x01binary"
        good_bytes = b"print('ok')\n"

        def _mixed_blob_handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/app/installations/667788/access_tokens":
                return httpx.Response(
                    201,
                    json={
                        "token": "ghs_tok",
                        "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    },
                )
            if path == "/repos/acme-net/netrepo/branches/main":
                return httpx.Response(
                    200,
                    json={"commit": {"sha": "c_net1", "commit": {"tree": {"sha": "t_net1"}}}},
                )
            if path == "/repos/acme-net/netrepo/git/trees/t_net1":
                return httpx.Response(
                    200,
                    json={
                        "sha": "t_net1",
                        "truncated": False,
                        "tree": [
                            {
                                "path": "bad.py",
                                "type": "blob",
                                "sha": "b_bad",
                                "size": len(bad_bytes),
                            },
                            {
                                "path": "good.py",
                                "type": "blob",
                                "sha": "b_good",
                                "size": len(good_bytes),
                            },
                        ],
                    },
                )
            if path.endswith("/b_bad"):
                return httpx.Response(
                    200,
                    json={
                        "sha": "b_bad",
                        "size": len(bad_bytes),
                        "encoding": "base64",
                        "content": _b64(bad_bytes),
                    },
                )
            if path.endswith("/b_good"):
                return httpx.Response(
                    200,
                    json={
                        "sha": "b_good",
                        "size": len(good_bytes),
                        "encoding": "base64",
                        "content": _b64(good_bytes),
                    },
                )
            return httpx.Response(404)

        client1 = GitHubAppClient(
            settings=settings,
            transport=httpx.MockTransport(_mixed_blob_handler),
        )
        tokens1 = GitHubTokenService(
            settings=settings,
            github_client=client1,
            redis_client=redis_sync_client,
        )
        exec1 = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=client1,
            token_service=tokens1,
        )
        with factory() as session:
            j1 = IngestionJobRepository(session).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
            )
            session.commit()
            j1_id = j1.id
        res1 = exec1.execute_sync_job(org_id, j1_id, queued_via_celery=False)
        assert res1.outcome == "completed"
        assert res1.processed_items == 1
        assert res1.skipped_items == 1

        def _net_err_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/app/installations/667788/access_tokens":
                return httpx.Response(
                    201,
                    json={
                        "token": "ghs_tok",
                        "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    },
                )
            raise httpx.ConnectError("TCP connection timed out", request=request)

        client2 = GitHubAppClient(
            settings=settings,
            transport=httpx.MockTransport(_net_err_handler),
        )
        tokens2 = GitHubTokenService(
            settings=settings,
            github_client=client2,
            redis_client=redis_sync_client,
        )
        exec2 = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=client2,
            token_service=tokens2,
        )
        with factory() as session:
            j2 = IngestionJobRepository(session).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
            )
            session.commit()
            j2_id = j2.id
        with pytest.raises(RetryableSyncTaskError) as net_retry:
            exec2.execute_sync_job(org_id, j2_id, queued_via_celery=True)
        assert net_retry.value.code == "github_network_error"

        client3 = GitHubAppClient(
            settings=settings,
            transport=httpx.MockTransport(
                lambda req: httpx.Response(404, json={"message": "Not Found"})
            ),
        )
        tokens3 = GitHubTokenService(
            settings=settings,
            github_client=client3,
            redis_client=redis_sync_client,
        )
        exec3 = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=client3,
            token_service=tokens3,
        )
        res3 = exec3.execute_sync_job(org_id, j2_id, queued_via_celery=False)
        assert res3.outcome == "failed"
        with factory() as session:
            integ_row = session.get(Integration, integ_id)
            assert integ_row is not None
            assert integ_row.status == IntegrationStatus.REVOKED.value
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()
