"""Tests for durable ActionExecution records, PostgreSQL triggers, RBAC, and concurrency."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import anyio
import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine, delete, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_celery_client
from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.main import create_app
from app.mcp.servers.stdio_server import create_opspilot_mcp_server
from app.models.approval import (
    ActionProposal,
    ProposalActionType,
    ProposalStatus,
)
from app.models.document import Document, DocumentSourceType, DocumentStatus, DocumentVersion
from app.models.execution import (
    ActionExecution,
    ActionExecutionAuditEvent,
    ExecutionAuditEventType,
    ExecutionStage,
    ExecutionStatus,
)
from app.models.ingestion_job import IngestionJob, IngestionJobStatus
from app.models.integration import Integration, IntegrationProvider, IntegrationStatus
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.schemas.approval import (
    ActionProposalDecisionRequest,
    ActionProposalExecuteRequest,
    ActionProposalMarkStaleRequest,
    ActionProposalSubmitRequest,
)
from app.services.action_executor import ActionExecutor
from app.services.approval_service import ApprovalConflictError, ApprovalService
from app.services.execution_service import (
    ActionExecutionService,
    ExecutionConflictError,
    ExecutionNotFoundError,
    build_deterministic_proposal_branch_name,
)


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class _DummyAsyncResult:
    def __init__(self, task_id: str) -> None:
        self.id = task_id


class _FakeCeleryClient:
    def __init__(self) -> None:
        self.sent_tasks: list[tuple[str, dict[str, object]]] = []

    def send_task(
        self,
        name: str,
        *,
        kwargs: dict[str, object] | None = None,
        task_id: str | None = None,
        **_extra: object,
    ) -> _DummyAsyncResult:
        self.sent_tasks.append((name, dict(kwargs or {})))
        return _DummyAsyncResult(task_id or str(uuid.uuid4()))


def _test_settings(**overrides: object) -> Settings:
    base = load_app_settings()
    cfg: dict[str, object] = {
        "app_env": "test",
        "log_level": "WARNING",
        "auth_rate_limit_enabled": False,
        "redis_db": 15,
        "celery_broker_db": 15,
        "ai_embedding_provider": "deterministic",
        "approval_rate_limit": 50,
        "approval_rate_limit_window_seconds": 60,
        "execution_rate_limit": 20,
        "execution_rate_limit_window_seconds": 60,
        "execution_max_attempts": 3,
        "execution_branch_prefix": "opspilot/proposal",
        "postgres_host": base.postgres_host,
        "postgres_port": base.postgres_port,
        "postgres_user": base.postgres_user,
        "postgres_password": base.postgres_password,
        "postgres_db": base.postgres_db,
        "postgres_test_db": base.postgres_test_db,
        "redis_host": base.redis_host,
        "redis_port": base.redis_port,
        "auth_jwt_secret_key": base.auth_jwt_secret_key,
        "auth_csrf_secret_key": base.auth_csrf_secret_key,
    }
    cfg.update(overrides)
    return Settings(**cfg)


def _make_client(
    engine: Engine,
    settings: Settings,
    *,
    celery_client: _FakeCeleryClient | None = None,
) -> TestClient:
    app = create_app(settings=settings)
    factory = _session_factory(engine)
    fake_celery = celery_client or _FakeCeleryClient()

    def _override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[load_app_settings] = lambda: settings
    app.dependency_overrides[get_celery_client] = lambda: fake_celery
    return TestClient(app)


_TRACKED_ORGS: set[uuid.UUID] = set()
_TRACKED_USERS: set[uuid.UUID] = set()


@pytest.fixture(autouse=True)
def _cleanup_committed_test_rows(db_engine: Engine):
    yield
    with _session_factory(db_engine)() as cleanup_db:
        if _TRACKED_ORGS:
            cleanup_db.execute(delete(Organization).where(Organization.id.in_(list(_TRACKED_ORGS))))
            _TRACKED_ORGS.clear()
        if _TRACKED_USERS:
            cleanup_db.execute(delete(User).where(User.id.in_(list(_TRACKED_USERS))))
            _TRACKED_USERS.clear()
        cleanup_db.commit()


def _register_user(
    client: TestClient,
    *,
    email: str,
    full_name: str = "Test User",
) -> dict[str, object]:
    csrf_resp = client.get("/api/v1/auth/csrf")
    assert csrf_resp.status_code == 200
    csrf_token = csrf_resp.json()["csrf_token"]
    resp = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword!123", "full_name": full_name},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    _TRACKED_USERS.add(uuid.UUID(data["id"]))
    for org_entry in data.get("organizations", []):
        _TRACKED_ORGS.add(uuid.UUID(org_entry["organization_id"]))
    return data


def _login_user(client: TestClient, *, email: str) -> None:
    csrf_token = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword!123"},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert resp.status_code == 200, resp.text


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get("opspilot_csrf")
    if not token:
        token = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    return {"X-CSRF-Token": token}


def _add_member(
    engine: Engine,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    role: MembershipRole,
) -> None:
    with _session_factory(engine)() as db:
        db.add(
            Membership(
                organization_id=org_id,
                user_id=user_id,
                role=role.value,
            )
        )
        db.commit()


def _seed_approved_proposal_fixture(
    engine: Engine,
    settings: Settings,
    *,
    org_id: uuid.UUID,
    proposer_id: uuid.UUID,
    approver_id: uuid.UUID,
    suffix: str,
    integration_status: IntegrationStatus = IntegrationStatus.ACTIVE,
) -> dict[str, object]:
    commit_sha = "1" * 40
    blob_sha = "2" * 40
    tree_sha = "3" * 40
    with _session_factory(engine)() as db:
        proj = Project(
            organization_id=org_id,
            name=f"Exec Proj {suffix}",
            slug=f"exec-proj-{suffix}",
        )
        db.add(proj)
        db.flush()

        integration = Integration(
            organization_id=org_id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=abs(hash(f"inst-{suffix}")) % 1_000_000 + 1000,
            external_account_id=abs(hash(f"acct-{suffix}")) % 1_000_000 + 5000,
            external_account_login="acme",
            external_account_type="Organization",
            status=integration_status.value,
            permissions_json={"contents": "write", "pull_requests": "write", "metadata": "read"},
            connected_by_user_id=approver_id,
        )
        db.add(integration)
        db.flush()

        repo = Repository(
            organization_id=org_id,
            project_id=proj.id,
            integration_id=integration.id,
            connected_by_user_id=approver_id,
            github_repo_id=abs(hash(f"repo-{suffix}")) % 1_000_000_000 + 20_000,
            owner_name="acme",
            repo_name=f"repo-{suffix}",
            full_name=f"acme/repo-{suffix}",
            default_branch="main",
            is_private=True,
            html_url=f"https://github.com/acme/repo-{suffix}",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()

        doc = Document(
            organization_id=org_id,
            project_id=proj.id,
            repository_id=repo.id,
            source_type=DocumentSourceType.REPO_FILE.value,
            title="auth.py",
            file_path="src/auth.py",
            mime_type="text/x-python",
            language="python",
            raw_file_sha256=None,
            status=DocumentStatus.INDEXED.value,
        )
        db.add(doc)
        db.flush()

        ver = DocumentVersion(
            organization_id=org_id,
            project_id=proj.id,
            document_id=doc.id,
            version_number=1,
            content_hash="4" * 64,
            git_blob_sha=blob_sha,
            commit_sha=commit_sha,
            content_text="def check_auth():\n    return False\n",
            size_bytes=34,
            line_count=2,
            is_current=True,
        )
        db.add(ver)
        db.flush()

        snapshot = OSKERepository(db).record_snapshot_with_manifest(
            organization_id=org_id,
            project_id=proj.id,
            repository_id=repo.id,
            branch_name="main",
            commit_sha=commit_sha,
            tree_sha=tree_sha,
            expected_file_count=1,
            status=RepositorySnapshotStatus.COMPLETE,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=doc.id,
                    document_version_id=ver.id,
                    file_path="src/auth.py",
                    git_blob_sha=blob_sha,
                    language="python",
                )
            ],
        )
        db.commit()

        client = _make_client(engine, settings)
        proposer = db.get(User, proposer_id)
        approver = db.get(User, approver_id)
        org = db.get(Organization, org_id)
        assert proposer is not None and approver is not None and org is not None

        from app.schemas.approval import ActionProposalCreateRequest, ProposedFileOperation

        approval_svc = ApprovalService(db=db, settings=settings)
        proposal = approval_svc.create_draft(
            organization=org,
            project_id=proj.id,
            actor=proposer,
            payload=ActionProposalCreateRequest(
                repository_id=repo.id,
                source_snapshot_id=snapshot.id,
                action_type=ProposalActionType.CREATE_PULL_REQUEST,
                title=f"Fix auth guard {suffix}",
                description="Enforce strict token expiration check.",
                target_branch="main",
                base_commit_sha=commit_sha,
                file_operations=[
                    ProposedFileOperation(
                        operation_type="MODIFY_FILE",
                        path="src/auth.py",
                        expected_blob_sha=blob_sha,
                        proposed_content="def check_auth():\n    return True\n",
                        source_metadata={
                            "summary": "Validate expiration before granting session access.",
                            "language": "python",
                        },
                    )
                ],
                pull_request={
                    "title": f"fix: harden check_auth ({suffix})",
                    "body": "Approved remediation PR body.",
                    "head_branch": f"fix/auth-guard-{suffix}",
                    "base_branch": "main",
                    "draft": False,
                },
            ),
        )
        proposal = approval_svc.submit_proposal(
            organization=org,
            project_id=proj.id,
            proposal_id=proposal.id,
            actor=proposer,
            payload=ActionProposalSubmitRequest(),
        )
        proposal = approval_svc.approve_proposal(
            organization=org,
            project_id=proj.id,
            proposal_id=proposal.id,
            actor=approver,
            payload=ActionProposalDecisionRequest(
                expected_payload_sha256=proposal.payload_sha256,
                comment="Reviewed and approved.",
            ),
        )
        client.close()
        return {
            "project_id": proj.id,
            "integration_id": integration.id,
            "repository_id": repo.id,
            "github_repo_id": repo.github_repo_id,
            "snapshot_id": snapshot.id,
            "proposal_id": proposal.id,
            "approved_sha256": proposal.approved_payload_sha256,
            "commit_sha": commit_sha,
            "blob_sha": blob_sha,
        }


def test_execution_postgresql_triggers_and_audit_immutability(db_engine: Engine) -> None:
    settings = _test_settings()
    setup_client = _make_client(db_engine, settings)
    owner = _register_user(setup_client, email=f"exec-trig-owner-{uuid.uuid4().hex[:6]}@acme.dev")
    admin = _register_user(setup_client, email=f"exec-trig-admin-{uuid.uuid4().hex[:6]}@acme.dev")
    setup_client.close()

    org_id = uuid.UUID(owner["organizations"][0]["organization_id"])
    owner_id = uuid.UUID(owner["id"])
    admin_id = uuid.UUID(admin["id"])
    _add_member(db_engine, org_id=org_id, user_id=admin_id, role=MembershipRole.ADMIN)

    seeded = _seed_approved_proposal_fixture(
        db_engine,
        settings,
        org_id=org_id,
        proposer_id=owner_id,
        approver_id=admin_id,
        suffix=uuid.uuid4().hex[:6],
    )
    proj_id = seeded["project_id"]
    repo_id = seeded["repository_id"]
    prop_id = seeded["proposal_id"]
    sha = str(seeded["approved_sha256"])

    # 1. Execution cannot start in RUNNING state.
    with _session_factory(db_engine)() as db:
        bad_exec = ActionExecution(
            organization_id=org_id,
            project_id=proj_id,
            proposal_id=prop_id,
            repository_id=repo_id,
            requested_by_user_id=admin_id,
            approved_payload_sha256=sha,
            idempotency_key="bad-start",
            status=ExecutionStatus.RUNNING.value,
            current_stage=ExecutionStage.PREFLIGHT.value,
            github_repository_id=int(seeded["github_repo_id"]),
            github_branch_name="opspilot/proposal-test",
            target_branch="main",
            base_commit_sha=str(seeded["commit_sha"]),
        )
        db.add(bad_exec)
        with pytest.raises(DBAPIError):
            db.flush()
        db.rollback()

    # 2. Execution INSERT without audit event fails deferred commit verification.
    with _session_factory(db_engine)() as db:
        un_audited = ActionExecution(
            organization_id=org_id,
            project_id=proj_id,
            proposal_id=prop_id,
            repository_id=repo_id,
            requested_by_user_id=admin_id,
            approved_payload_sha256=sha,
            idempotency_key="no-audit",
            status=ExecutionStatus.QUEUED.value,
            current_stage=ExecutionStage.QUEUED.value,
            github_repository_id=int(seeded["github_repo_id"]),
            github_branch_name="opspilot/proposal-test",
            target_branch="main",
            base_commit_sha=str(seeded["commit_sha"]),
        )
        db.add(un_audited)
        db.flush()
        with pytest.raises(DBAPIError):
            db.commit()
        db.rollback()

    # 3. Valid creation via ActionExecutionService, then check trigger protections.
    fake_celery = _FakeCeleryClient()
    with _session_factory(db_engine)() as db:
        org = db.get(Organization, org_id)
        admin_user = db.get(User, admin_id)
        assert org is not None and admin_user is not None
        exec_svc = ActionExecutionService(db=db, settings=settings, celery_client=fake_celery)
        execution, replayed = exec_svc.request_execution(
            organization=org,
            project_id=proj_id,
            proposal_id=prop_id,
            actor=admin_user,
            payload=ActionProposalExecuteRequest(expected_payload_sha256=sha),
        )
        assert replayed is False
        assert execution.status == ExecutionStatus.QUEUED.value
        assert len(fake_celery.sent_tasks) == 1
        assert fake_celery.sent_tasks[0][0] == "app.workers.ingestion_tasks.execute_action_task"

    # 4. Duplicate ActionExecution per proposal blocked by DB unique constraint.
    with _session_factory(db_engine)() as db:
        dup = ActionExecution(
            organization_id=org_id,
            project_id=proj_id,
            proposal_id=prop_id,
            repository_id=repo_id,
            requested_by_user_id=admin_id,
            approved_payload_sha256=sha,
            idempotency_key="dup-key",
            status=ExecutionStatus.QUEUED.value,
            current_stage=ExecutionStage.QUEUED.value,
            github_repository_id=int(seeded["github_repo_id"]),
            github_branch_name="opspilot/proposal-dup",
            target_branch="main",
            base_commit_sha=str(seeded["commit_sha"]),
        )
        db.add(dup)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    # 5. Audit events are append-only (UPDATE & DELETE blocked by trigger).
    with _session_factory(db_engine)() as db:
        ev = db.scalar(
            select(ActionExecutionAuditEvent).where(
                ActionExecutionAuditEvent.execution_id == execution.id
            )
        )
        assert ev is not None
        with pytest.raises(DBAPIError):
            db.execute(
                update(ActionExecutionAuditEvent)
                .where(ActionExecutionAuditEvent.id == ev.id)
                .values(event_type="EXECUTION_CANCELLED")
            )
        db.rollback()
        with pytest.raises(DBAPIError):
            db.execute(
                delete(ActionExecutionAuditEvent).where(ActionExecutionAuditEvent.id == ev.id)
            )
        db.rollback()

        # 6. Immutable approved hash cannot be altered.
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "UPDATE action_executions SET approved_payload_sha256 = :new_sha "
                    "WHERE id = :eid"
                ),
                {"new_sha": "f" * 64, "eid": execution.id},
            )
        db.rollback()


def test_execution_rbac_separation_of_duties_csrf_mcp_and_cross_tenant(
    db_engine: Engine,
) -> None:
    settings = _test_settings(execution_rate_limit=2)
    Redis(host=settings.redis_host, port=settings.redis_port, db=15).flushdb()

    fake_celery = _FakeCeleryClient()
    owner_client = _make_client(db_engine, settings, celery_client=fake_celery)
    admin_client = _make_client(db_engine, settings, celery_client=fake_celery)
    member_client = _make_client(db_engine, settings, celery_client=fake_celery)
    viewer_client = _make_client(db_engine, settings, celery_client=fake_celery)
    outsider_client = _make_client(db_engine, settings, celery_client=fake_celery)

    owner_email = f"exec-rbac-owner-{uuid.uuid4().hex[:6]}@acme.dev"
    admin_email = f"exec-rbac-admin-{uuid.uuid4().hex[:6]}@acme.dev"
    member_email = f"exec-rbac-member-{uuid.uuid4().hex[:6]}@acme.dev"
    viewer_email = f"exec-rbac-viewer-{uuid.uuid4().hex[:6]}@acme.dev"
    outsider_email = f"exec-rbac-outsider-{uuid.uuid4().hex[:6]}@other.dev"

    owner = _register_user(owner_client, email=owner_email)
    admin = _register_user(admin_client, email=admin_email)
    member = _register_user(member_client, email=member_email)
    viewer = _register_user(viewer_client, email=viewer_email)
    _register_user(outsider_client, email=outsider_email)

    org_id = uuid.UUID(owner["organizations"][0]["organization_id"])
    owner_id = uuid.UUID(owner["id"])
    admin_id = uuid.UUID(admin["id"])
    member_id = uuid.UUID(member["id"])
    viewer_id = uuid.UUID(viewer["id"])

    _add_member(db_engine, org_id=org_id, user_id=admin_id, role=MembershipRole.ADMIN)
    _add_member(db_engine, org_id=org_id, user_id=member_id, role=MembershipRole.MEMBER)
    _add_member(db_engine, org_id=org_id, user_id=viewer_id, role=MembershipRole.VIEWER)

    seeded = _seed_approved_proposal_fixture(
        db_engine,
        settings,
        org_id=org_id,
        proposer_id=owner_id,
        approver_id=admin_id,
        suffix=uuid.uuid4().hex[:6],
    )
    proj_id = seeded["project_id"]
    prop_id = seeded["proposal_id"]
    sha = str(seeded["approved_sha256"])

    exec_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals/{prop_id}/execute"
    status_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals/{prop_id}/execution"

    # 1. Missing CSRF fails with 403.
    no_csrf = admin_client.post(exec_url, json={"expected_payload_sha256": sha})
    assert no_csrf.status_code == 403

    # 2. MCP bearer token without session cookie cannot invoke execution (401).
    anon_client = _make_client(db_engine, settings, celery_client=fake_celery)
    csrf_only = _csrf_headers(anon_client)
    mcp_resp = anon_client.post(
        exec_url,
        json={"expected_payload_sha256": sha},
        headers={**csrf_only, "Authorization": "Bearer opmcp_fake_token_12345"},
    )
    assert mcp_resp.status_code == 401
    anon_client.close()

    # 3. Verify MCP server remains strictly read-only (zero execution/write tools).
    async def _list_mcp_tool_names() -> list[str]:
        mcp_server = create_opspilot_mcp_server(
            session_factory=_session_factory(db_engine),
            settings=settings,
            token_supplier=lambda: "opmcp_fake_token_12345",
        )
        tools = await mcp_server.list_tools()
        return [tool.name for tool in tools]

    tool_names = anyio.run(_list_mcp_tool_names)
    assert tool_names
    assert not any(
        "execute" in name or "approve" in name or "branch" in name for name in tool_names
    )

    # 4. Member and Viewer get 403 Forbidden on execute.
    assert (
        member_client.post(
            exec_url,
            json={"expected_payload_sha256": sha},
            headers=_csrf_headers(member_client),
        ).status_code
        == 403
    )
    assert (
        viewer_client.post(
            exec_url,
            json={"expected_payload_sha256": sha},
            headers=_csrf_headers(viewer_client),
        ).status_code
        == 403
    )

    # 5. Cross-tenant outsider gets 404 Not Found.
    assert (
        outsider_client.post(
            exec_url,
            json={"expected_payload_sha256": sha},
            headers=_csrf_headers(outsider_client),
        ).status_code
        == 404
    )

    # 6. Separation of duties: original proposer (even as OWNER) cannot execute own proposal.
    self_exec = owner_client.post(
        exec_url,
        json={"expected_payload_sha256": sha},
        headers=_csrf_headers(owner_client),
    )
    assert self_exec.status_code == 403

    # 7. Hash mismatch returns 409 Conflict.
    bad_hash = admin_client.post(
        exec_url,
        json={"expected_payload_sha256": "0" * 64},
        headers=_csrf_headers(admin_client),
    )
    assert bad_hash.status_code == 409

    # 8. Admin (independent reviewer) queues execution -> 202 Accepted.
    queued = admin_client.post(
        exec_url,
        json={"expected_payload_sha256": sha},
        headers=_csrf_headers(admin_client),
    )
    assert queued.status_code == 202, queued.text
    body = queued.json()
    assert body["status"] == "QUEUED"
    assert body["current_stage"] == "QUEUED"
    expected_branch = build_deterministic_proposal_branch_name(settings, prop_id, sha)
    assert body["github_branch_name"] == expected_branch
    assert body["github_branch_name"] != "main"
    assert len(fake_celery.sent_tasks) == 1

    # 9. Viewer may read GET /execution, GET /execution/audit-events, and proposal detail.
    v_exec = viewer_client.get(status_url)
    assert v_exec.status_code == 200
    assert v_exec.json()["status"] == "QUEUED"
    v_audit = viewer_client.get(f"{status_url}/audit-events")
    assert v_audit.status_code == 200
    assert v_audit.json()["total"] == 1
    assert v_audit.json()["items"][0]["event_type"] == "EXECUTION_REQUESTED"

    # Proposal list and detail reflect real execution_status="QUEUED".
    detail = viewer_client.get(
        f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals/{prop_id}"
    )
    assert detail.status_code == 200
    assert detail.json()["execution_status"] == "QUEUED"
    assert detail.json()["execution"]["id"] == body["id"]

    # 10. Rate limit triggers 429 Too Many Requests when threshold exceeded (limit=2).
    Redis(host=settings.redis_host, port=settings.redis_port, db=15).flushdb()
    limited_settings = _test_settings(auth_rate_limit_enabled=True, execution_rate_limit=2)
    limited_client = _make_client(db_engine, limited_settings, celery_client=fake_celery)
    with limited_client:
        limited_client.cookies.update(admin_client.cookies)
        csrf_hdr = _csrf_headers(admin_client)
        first = limited_client.post(
            exec_url,
            json={"expected_payload_sha256": sha},
            headers=csrf_hdr,
        )
        assert first.status_code == 200  # idempotent replay!
        second = limited_client.post(
            exec_url,
            json={"expected_payload_sha256": sha},
            headers=csrf_hdr,
        )
        assert second.status_code == 200
        # Still only 1 Celery job created overall across replays!
        with _session_factory(db_engine)() as db:
            job_count = len(
                list(
                    db.scalars(
                        select(IngestionJob).where(
                            IngestionJob.action_execution_id == uuid.UUID(body["id"])
                        )
                    ).all()
                )
            )
            assert job_count == 1
        third = limited_client.post(
            exec_url,
            json={"expected_payload_sha256": sha},
            headers=csrf_hdr,
        )
        assert third.status_code == 429


def test_execution_blocks_non_approved_tampered_or_disconnected_states(db_engine: Engine) -> None:
    settings = _test_settings()
    setup_client = _make_client(db_engine, settings)
    owner = _register_user(setup_client, email=f"exec-state-owner-{uuid.uuid4().hex[:6]}@acme.dev")
    admin = _register_user(setup_client, email=f"exec-state-admin-{uuid.uuid4().hex[:6]}@acme.dev")
    org_id = uuid.UUID(owner["organizations"][0]["organization_id"])
    owner_id = uuid.UUID(owner["id"])
    admin_id = uuid.UUID(admin["id"])
    _add_member(db_engine, org_id=org_id, user_id=admin_id, role=MembershipRole.ADMIN)

    # Disconnected/suspended integration blocks execution.
    seeded_suspended = _seed_approved_proposal_fixture(
        db_engine,
        settings,
        org_id=org_id,
        proposer_id=owner_id,
        approver_id=admin_id,
        suffix=f"susp-{uuid.uuid4().hex[:6]}",
        integration_status=IntegrationStatus.SUSPENDED,
    )
    # Inactive/non-approved proposal (mark STALE first).
    seeded_stale = _seed_approved_proposal_fixture(
        db_engine,
        settings,
        org_id=org_id,
        proposer_id=owner_id,
        approver_id=admin_id,
        suffix=f"stale-{uuid.uuid4().hex[:6]}",
    )
    setup_client.close()

    with _session_factory(db_engine)() as db:
        org = db.get(Organization, org_id)
        admin_user = db.get(User, admin_id)
        assert org is not None and admin_user is not None

        exec_svc = ActionExecutionService(
            db=db, settings=settings, celery_client=_FakeCeleryClient()
        )
        with pytest.raises(ExecutionConflictError, match="inactive, suspended, or revoked"):
            exec_svc.request_execution(
                organization=org,
                project_id=seeded_suspended["project_id"],
                proposal_id=seeded_suspended["proposal_id"],
                actor=admin_user,
                payload=ActionProposalExecuteRequest(
                    expected_payload_sha256=str(seeded_suspended["approved_sha256"])
                ),
            )

        ApprovalService(db=db, settings=settings).mark_stale(
            organization=org,
            project_id=seeded_stale["project_id"],
            proposal_id=seeded_stale["proposal_id"],
            actor=admin_user,
            payload=ActionProposalMarkStaleRequest(reason="Upstream changed"),
        )
        with pytest.raises(ExecutionConflictError, match="Only APPROVED"):
            exec_svc.request_execution(
                organization=org,
                project_id=seeded_stale["project_id"],
                proposal_id=seeded_stale["proposal_id"],
                actor=admin_user,
                payload=ActionProposalExecuteRequest(
                    expected_payload_sha256=str(seeded_stale["approved_sha256"])
                ),
            )


def test_execution_cancel_stale_recovery_and_retry_stage_preservation(
    db_engine: Engine,
) -> None:
    settings = _test_settings(execution_max_attempts=2)
    setup_client = _make_client(db_engine, settings)
    owner = _register_user(setup_client, email=f"exec-rec-owner-{uuid.uuid4().hex[:6]}@acme.dev")
    admin = _register_user(setup_client, email=f"exec-rec-admin-{uuid.uuid4().hex[:6]}@acme.dev")
    setup_client.close()

    org_id = uuid.UUID(owner["organizations"][0]["organization_id"])
    owner_id = uuid.UUID(owner["id"])
    admin_id = uuid.UUID(admin["id"])
    _add_member(db_engine, org_id=org_id, user_id=admin_id, role=MembershipRole.ADMIN)

    # Case A: Cancel at QUEUED stops worker safely and blocks retry.
    seeded_a = _seed_approved_proposal_fixture(
        db_engine,
        settings,
        org_id=org_id,
        proposer_id=owner_id,
        approver_id=admin_id,
        suffix=f"can-{uuid.uuid4().hex[:6]}",
    )
    admin_client = _make_client(db_engine, settings, celery_client=_FakeCeleryClient())
    _login_user(admin_client, email=admin["email"])
    sha_a = str(seeded_a["approved_sha256"])
    base_a = (
        f"/api/v1/organizations/{org_id}/projects/{seeded_a['project_id']}"
        f"/proposals/{seeded_a['proposal_id']}"
    )
    q_resp = admin_client.post(
        f"{base_a}/execute",
        json={"expected_payload_sha256": sha_a},
        headers=_csrf_headers(admin_client),
    )
    assert q_resp.status_code == 202
    exec_a_id = uuid.UUID(q_resp.json()["id"])

    c_resp = admin_client.post(
        f"{base_a}/execution/cancel",
        json={"reason": "Stop before worker runs"},
        headers=_csrf_headers(admin_client),
    )
    assert c_resp.status_code == 200
    assert c_resp.json()["status"] == "CANCELLED"
    assert c_resp.json()["cancellation_reason"] == "Stop before worker runs"

    # Worker claiming job after cancellation sees CANCELLED and terminates job cleanly.
    with _session_factory(db_engine)() as db:
        job_a = db.scalar(select(IngestionJob).where(IngestionJob.action_execution_id == exec_a_id))
        assert job_a is not None
        assert job_a.status == IngestionJobStatus.CANCELLED.value

    result_a = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
    ).execute_action_job(org_id, job_a.id)
    assert result_a.outcome == "cancelled"

    # Cannot retry CANCELLED execution.
    r_cancel = admin_client.post(
        f"{base_a}/execution/retry",
        json={"expected_payload_sha256": sha_a},
        headers=_csrf_headers(admin_client),
    )
    assert r_cancel.status_code == 409

    # Case B: Stale recovery after BRANCH_CREATED -> NEEDS_RECONCILIATION, retry preserves stage!
    seeded_b = _seed_approved_proposal_fixture(
        db_engine,
        settings,
        org_id=org_id,
        proposer_id=owner_id,
        approver_id=admin_id,
        suffix=f"rec-{uuid.uuid4().hex[:6]}",
    )
    sha_b = str(seeded_b["approved_sha256"])
    base_b = (
        f"/api/v1/organizations/{org_id}/projects/{seeded_b['project_id']}"
        f"/proposals/{seeded_b['proposal_id']}"
    )
    q_b = admin_client.post(
        f"{base_b}/execute",
        json={"expected_payload_sha256": sha_b},
        headers=_csrf_headers(admin_client),
    )
    assert q_b.status_code == 202
    exec_b_id = uuid.UUID(q_b.json()["id"])

    with _session_factory(db_engine)() as db:
        exec_repo = ExecutionRepository(db)
        ex = exec_repo.get_by_id(org_id, seeded_b["project_id"], exec_b_id, for_update=True)
        assert ex is not None
        ex.status = ExecutionStatus.RUNNING.value
        ex.current_stage = ExecutionStage.BRANCH_CREATED.value
        ex.attempt_count = 2
        ex.resulting_tree_sha = "7" * 40
        ex.resulting_commit_sha = "8" * 40
        exec_repo.append_audit_event(
            execution=ex,
            event_type=ExecutionAuditEventType.STAGE_ADVANCED,
            actor_user_id=None,
            previous_status=ExecutionStatus.QUEUED,
            new_status=ExecutionStatus.RUNNING,
            previous_stage=ExecutionStage.QUEUED,
            new_stage=ExecutionStage.BRANCH_CREATED,
        )
        job_b = db.scalar(select(IngestionJob).where(IngestionJob.action_execution_id == exec_b_id))
        assert job_b is not None
        stale_ts = datetime.now(UTC) - timedelta(minutes=15)
        job_b.status = IngestionJobStatus.RUNNING.value
        job_b.attempt_count = 2
        job_b.max_attempts = 2
        job_b.started_at = stale_ts
        job_b.last_heartbeat_at = stale_ts
        db.commit()

        # Cancel blocked at RUNNING / BRANCH_CREATED!
        can_run = admin_client.post(
            f"{base_b}/execution/cancel",
            json={},
            headers=_csrf_headers(admin_client),
        )
        assert can_run.status_code == 409

        # Stale worker recovery exhausts budget and marks NEEDS_RECONCILIATION (NOT FAILED!).
        requeued, failed = IngestionJobRepository(db).recover_stale_running_jobs(
            stale_timeout_seconds=300
        )
        db.commit()
        assert failed >= 1
        db.expire_all()
        ex_after = exec_repo.get_by_id(org_id, seeded_b["project_id"], exec_b_id)
        assert ex_after is not None
        assert ex_after.status == ExecutionStatus.NEEDS_RECONCILIATION.value
        assert ex_after.current_stage == ExecutionStage.BRANCH_CREATED.value

    # Retry transitions NEEDS_RECONCILIATION -> QUEUED while preserving BRANCH_CREATED & SHAs!
    retry_resp = admin_client.post(
        f"{base_b}/execution/retry",
        json={"expected_payload_sha256": sha_b},
        headers=_csrf_headers(admin_client),
    )
    assert retry_resp.status_code == 202, retry_resp.text
    retry_body = retry_resp.json()
    assert retry_body["status"] == "QUEUED"
    assert retry_body["current_stage"] == "BRANCH_CREATED"
    assert retry_body["resulting_commit_sha"] == "8" * 40
    admin_client.close()


def test_postgres_concurrency_execute_vs_cancel_and_mark_stale(db_engine: Engine) -> None:
    settings = _test_settings()
    setup_client = _make_client(db_engine, settings)
    owner = _register_user(setup_client, email=f"exec-conc-owner-{uuid.uuid4().hex[:6]}@acme.dev")
    admin1 = _register_user(setup_client, email=f"exec-conc-a1-{uuid.uuid4().hex[:6]}@acme.dev")
    admin2 = _register_user(setup_client, email=f"exec-conc-a2-{uuid.uuid4().hex[:6]}@acme.dev")
    setup_client.close()

    org_id = uuid.UUID(owner["organizations"][0]["organization_id"])
    owner_id = uuid.UUID(owner["id"])
    a1_id = uuid.UUID(admin1["id"])
    a2_id = uuid.UUID(admin2["id"])
    _add_member(db_engine, org_id=org_id, user_id=a1_id, role=MembershipRole.ADMIN)
    _add_member(db_engine, org_id=org_id, user_id=a2_id, role=MembershipRole.ADMIN)

    # Scenario 1: Concurrent execute vs execute from two admins -> single execution & job.
    seeded1 = _seed_approved_proposal_fixture(
        db_engine,
        settings,
        org_id=org_id,
        proposer_id=owner_id,
        approver_id=a1_id,
        suffix=f"ee-{uuid.uuid4().hex[:6]}",
    )

    def _call_exec(actor_id: uuid.UUID, seeded: dict[str, object]) -> tuple[uuid.UUID, bool]:
        with _session_factory(db_engine)() as db:
            org = db.get(Organization, org_id)
            actor = db.get(User, actor_id)
            assert org is not None and actor is not None
            svc = ActionExecutionService(
                db=db, settings=settings, celery_client=_FakeCeleryClient()
            )
            ex, replayed = svc.request_execution(
                organization=org,
                project_id=seeded["project_id"],
                proposal_id=seeded["proposal_id"],
                actor=actor,
                payload=ActionProposalExecuteRequest(
                    expected_payload_sha256=str(seeded["approved_sha256"])
                ),
            )
            return ex.id, replayed

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_call_exec, a1_id, seeded1)
        f2 = pool.submit(_call_exec, a2_id, seeded1)
        res1 = f1.result()
        res2 = f2.result()

    assert res1[0] == res2[0]
    assert sorted([res1[1], res2[1]]) == [False, True]
    with _session_factory(db_engine)() as db:
        exec_count = len(
            list(
                db.scalars(
                    select(ActionExecution).where(
                        ActionExecution.proposal_id == seeded1["proposal_id"]
                    )
                ).all()
            )
        )
        assert exec_count == 1

    # Scenario 2: Concurrent execute vs ApprovalService.mark_stale -> strictly serialized.
    seeded2 = _seed_approved_proposal_fixture(
        db_engine,
        settings,
        org_id=org_id,
        proposer_id=owner_id,
        approver_id=a1_id,
        suffix=f"ms-{uuid.uuid4().hex[:6]}",
    )

    def _run_stale() -> str:
        with _session_factory(db_engine)() as db:
            org = db.get(Organization, org_id)
            actor = db.get(User, a2_id)
            assert org is not None and actor is not None
            try:
                ApprovalService(db=db, settings=settings).mark_stale(
                    organization=org,
                    project_id=seeded2["project_id"],
                    proposal_id=seeded2["proposal_id"],
                    actor=actor,
                    payload=ActionProposalMarkStaleRequest(reason="Concurrent drift invalidation"),
                )
                return "marked_stale"
            except ApprovalConflictError:
                return "blocked_by_execution"

    def _run_exec() -> str:
        try:
            _call_exec(a1_id, seeded2)
            return "executed"
        except ExecutionConflictError:
            return "blocked_by_stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        fs = pool.submit(_run_stale)
        fe = pool.submit(_run_exec)
        stale_outcome = fs.result()
        exec_outcome = fe.result()

    assert {stale_outcome, exec_outcome} in (
        {"marked_stale", "blocked_by_stale"},
        {"blocked_by_execution", "executed"},
    )
    with _session_factory(db_engine)() as db:
        prop = db.get(ActionProposal, seeded2["proposal_id"])
        ex = ExecutionRepository(db).get_by_proposal_id(
            org_id, seeded2["project_id"], seeded2["proposal_id"]
        )
        assert prop is not None
        if stale_outcome == "marked_stale":
            assert prop.status == ProposalStatus.STALE.value
            assert ex is None
        else:
            assert prop.status == ProposalStatus.APPROVED.value
            assert ex is not None and ex.status == ExecutionStatus.QUEUED.value

    # Scenario 3: Concurrent /execute vs /execution/cancel -> serialized consistency.
    from app.schemas.approval import ActionExecutionCancelRequest

    seeded3 = _seed_approved_proposal_fixture(
        db_engine,
        settings,
        org_id=org_id,
        proposer_id=owner_id,
        approver_id=a1_id,
        suffix=f"ec-{uuid.uuid4().hex[:6]}",
    )

    def _run_cancel3() -> str:
        with _session_factory(db_engine)() as db:
            org = db.get(Organization, org_id)
            actor = db.get(User, a2_id)
            assert org is not None and actor is not None
            try:
                ActionExecutionService(
                    db=db, settings=settings, celery_client=_FakeCeleryClient()
                ).cancel_execution(
                    organization=org,
                    project_id=seeded3["project_id"],
                    proposal_id=seeded3["proposal_id"],
                    actor=actor,
                    payload=ActionExecutionCancelRequest(reason="Race abort"),
                )
                return "cancelled"
            except ExecutionNotFoundError:
                return "not_yet_created"

    with ThreadPoolExecutor(max_workers=2) as pool:
        fe3 = pool.submit(_call_exec, a1_id, seeded3)
        fc3 = pool.submit(_run_cancel3)
        _ = fe3.result()
        cancel_outcome = fc3.result()

    assert cancel_outcome in {"cancelled", "not_yet_created"}
    with _session_factory(db_engine)() as db:
        ex3 = ExecutionRepository(db).get_by_proposal_id(
            org_id, seeded3["project_id"], seeded3["proposal_id"]
        )
        assert ex3 is not None
        if cancel_outcome == "cancelled":
            assert ex3.status == ExecutionStatus.CANCELLED.value
            job3 = db.scalar(select(IngestionJob).where(IngestionJob.action_execution_id == ex3.id))
            assert job3 is not None and job3.status == IngestionJobStatus.CANCELLED.value
        else:
            assert ex3.status == ExecutionStatus.QUEUED.value
