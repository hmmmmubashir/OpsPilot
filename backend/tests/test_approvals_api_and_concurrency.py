"""End-to-end API, RBAC, separation-of-duties, staleness, and PostgreSQL concurrency tests."""

from __future__ import annotations

import base64
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from mcp.shared.memory import create_client_server_memory_streams
from redis import Redis
from sqlalchemy import Engine, delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.integrations.github import GitHubAppClient
from app.main import create_app
from app.mcp.servers.stdio_server import create_opspilot_mcp_server
from app.models.approval import (
    ActionProposal,
    ProposalActionType,
    ProposalAuditEvent,
)
from app.models.document import Document, DocumentSourceType, DocumentStatus, DocumentVersion
from app.models.ingestion_job import IngestionJob, IngestionJobStatus, IngestionJobType
from app.models.integration import Integration, IntegrationProvider, IntegrationStatus
from app.models.investigation import (
    Investigation,
    InvestigationEvidence,
    InvestigationFinding,
    InvestigationStatus,
)
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshot, RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.schemas.approval import (
    ActionProposalCancelRequest,
    ActionProposalCreateRequest,
    ActionProposalDecisionRequest,
    ActionProposalSubmitRequest,
    ProposedFileOperation,
)
from app.services.approval_service import (
    ApprovalConflictError,
    ApprovalService,
    ApprovalSyncInProgressError,
    invalidate_superseded_proposals_best_effort,
)
from app.services.document_service import DocumentConflictError, DocumentService
from app.services.github_token_service import GitHubTokenService
from app.services.repository_sync_service import (
    RepositorySyncExecutor,
    RepositorySyncService,
    SyncConflictError,
)
from app.storage import LocalBlobStorage
from app.workers.dispatcher import IngestionDispatcher


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _test_settings(**overrides: object) -> Settings:
    base = load_app_settings()
    cfg: dict[str, object] = {
        "app_env": "test",
        "log_level": "WARNING",
        "auth_rate_limit_enabled": False,
        "redis_db": 15,
        "celery_broker_db": 15,
        "ai_embedding_provider": "deterministic",
        "approval_rate_limit": 30,
        "approval_rate_limit_window_seconds": 60,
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


def _make_client(engine: Engine, settings: Settings) -> TestClient:
    app = create_app(settings=settings)
    factory = _session_factory(engine)

    def _override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[load_app_settings] = lambda: settings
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


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get("opspilot_csrf")
    if not token:
        token = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    return {"X-CSRF-Token": token}


def _seed_project_repo_snapshot_and_investigation(
    engine: Engine,
    *,
    org_id: uuid.UUID,
    owner_id: uuid.UUID,
    suffix: str,
    commit_sha: str | None = None,
    blob_sha: str | None = None,
) -> dict[str, uuid.UUID | str]:
    factory = _session_factory(engine)
    c_sha = commit_sha or ("a" * 40)
    b_sha = blob_sha or ("b" * 40)
    with factory() as db:
        proj = Project(
            organization_id=org_id,
            name=f"Proj {suffix}",
            slug=f"proj-{suffix}",
        )
        db.add(proj)
        db.flush()

        repo = Repository(
            organization_id=org_id,
            project_id=proj.id,
            connected_by_user_id=owner_id,
            github_repo_id=abs(hash(f"repo-{suffix}")) % 1_000_000_000 + 10_000,
            owner_name="acme",
            repo_name=f"service-{suffix}",
            full_name=f"acme/service-{suffix}",
            default_branch="main",
            is_private=True,
            html_url=f"https://github.com/acme/service-{suffix}",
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
            file_path="src/existing.py",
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
            content_hash="2" * 64,
            git_blob_sha=b_sha,
            commit_sha=c_sha,
            content_text="def verify_token():\n    return True\n",
            size_bytes=35,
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
            commit_sha=c_sha,
            tree_sha="9" * 40,
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=1,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=doc.id,
                    document_version_id=ver.id,
                    file_path="src/existing.py",
                    git_blob_sha=b_sha,
                    language="python",
                )
            ],
        )

        inv = Investigation(
            organization_id=org_id,
            project_id=proj.id,
            repository_id=repo.id,
            snapshot_id=snapshot.id,
            resolved_snapshot_id=snapshot.id,
            resolved_commit_sha=c_sha,
            created_by_user_id=owner_id,
            question="Why does verify_token allow expired audience?",
            status=InvestigationStatus.COMPLETED.value,
        )
        db.add(inv)
        db.flush()

        ev = InvestigationEvidence(
            organization_id=org_id,
            project_id=proj.id,
            investigation_id=inv.id,
            evidence_ref="E1",
            document_id=doc.id,
            document_version_id=ver.id,
            repository_id=repo.id,
            repository_snapshot_id=snapshot.id,
            file_path="src/existing.py",
            source_type=DocumentSourceType.REPO_FILE.value,
            language="python",
            start_line=1,
            end_line=2,
            commit_sha=c_sha,
            git_blob_sha=b_sha,
            excerpt="def verify_token():\n    return True",
        )
        finding = InvestigationFinding(
            organization_id=org_id,
            project_id=proj.id,
            investigation_id=inv.id,
            finding_order=0,
            title="Missing audience validation",
            finding_type="verified_finding",
            support_status="supported",
            severity="high",
            confidence_score=0.92,
            statement="verify_token returns True without validating aud claim.",
            citations_json=[{"evidence_ref": "E1", "file_path": "src/existing.py"}],
        )
        db.add_all([ev, finding])
        db.commit()

        return {
            "project_id": proj.id,
            "repo_id": repo.id,
            "snapshot_id": snapshot.id,
            "doc_id": doc.id,
            "version_id": ver.id,
            "investigation_id": inv.id,
            "evidence_id": ev.id,
            "finding_id": finding.id,
            "commit_sha": c_sha,
            "blob_sha": b_sha,
        }


def test_proposal_lifecycle_draft_edit_submit_approve_audit_and_immutability(
    db_engine: Engine,
) -> None:
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)
    member_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client, member_client:
        owner_reg = _register_user(
            owner_client, email=f"owner-{suffix}@example.com", full_name="Owner"
        )
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])

        admin_reg = _register_user(
            admin_client, email=f"admin-{suffix}@example.com", full_name="Admin"
        )
        member_reg = _register_user(
            member_client, email=f"member-{suffix}@example.com", full_name="Member"
        )

        # Add Admin and Member to Org
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": member_reg["email"], "role": "member"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )

        seeded = _seed_project_repo_snapshot_and_investigation(
            db_engine,
            org_id=org_id,
            owner_id=owner_id,
            suffix=suffix,
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        inv_id = seeded["investigation_id"]
        ev_id = seeded["evidence_id"]
        finding_id = seeded["finding_id"]
        base_sha = seeded["commit_sha"]
        blob_sha = seeded["blob_sha"]

        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        # 1. Member creates DRAFT anchored to snapshot + investigation evidence
        create_resp = member_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_investigation_id": str(inv_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "MODIFY_FILE",
                "title": "Enforce JWT audience validation",
                "description": "Initial draft",
                "target_branch": "main",
                "base_commit_sha": base_sha,
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": blob_sha,
                        "proposed_content": (
                            "def verify_token(aud):\n    return aud == 'opspilot'\n"
                        ),
                        "unified_diff": "--- a/src/existing.py\n+++ b/src/existing.py\n",
                        "source_metadata": {
                            "summary": "Check audience claim",
                            "language": "python",
                            "finding_ref": str(finding_id),
                            "evidence_refs": ["E1"],
                        },
                    }
                ],
                "finding_ids": [str(finding_id)],
                "evidence_ids": [str(ev_id)],
            },
            headers=_csrf_headers(member_client),
        )
        assert create_resp.status_code == 201, create_resp.text
        draft_data = create_resp.json()
        prop_id = draft_data["id"]
        assert draft_data["status"] == "DRAFT"
        assert draft_data["canonical_payload_snapshot"] is None
        assert draft_data["integrity_verified"] is True
        assert draft_data["execution_status"] == "NOT_EXECUTED"
        assert len(draft_data["evidence_references"]) == 1
        assert draft_data["evidence_references"][0]["file_path"] == "src/existing.py"

        # Cannot approve a DRAFT proposal directly
        bad_approve = admin_client.post(
            f"{base_url}/{prop_id}/approve",
            json={"expected_payload_sha256": draft_data["payload_sha256"]},
            headers=_csrf_headers(admin_client),
        )
        assert bad_approve.status_code == 409

        # 2. Member edits DRAFT before submission (changes description + content -> new hash)
        patch_resp = member_client.patch(
            f"{base_url}/{prop_id}",
            json={
                "description": "Updated draft verifying issuer and audience.",
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": blob_sha,
                        "proposed_content": (
                            "def verify_token(iss, aud):\n"
                            "    return iss == 'opspilot' and aud == 'opspilot'\n"
                        ),
                    }
                ],
            },
            headers=_csrf_headers(member_client),
        )
        assert patch_resp.status_code == 200, patch_resp.text
        updated_draft = patch_resp.json()
        assert updated_draft["payload_sha256"] != draft_data["payload_sha256"]

        # 3. Member submits DRAFT -> PENDING_APPROVAL
        submit_resp = member_client.post(
            f"{base_url}/{prop_id}/submit",
            json={"ttl_hours": 48},
            headers=_csrf_headers(member_client),
        )
        assert submit_resp.status_code == 200, submit_resp.text
        submitted = submit_resp.json()
        submitted_hash = submitted["payload_sha256"]
        assert submitted["status"] == "PENDING_APPROVAL"
        assert submitted["canonical_payload_snapshot"] is not None
        assert submitted["expires_at"] is not None

        # Editing after submission is forbidden with 409 Conflict
        edit_after_submit = member_client.patch(
            f"{base_url}/{prop_id}",
            json={"title": "Attempt tamper after submit"},
            headers=_csrf_headers(member_client),
        )
        assert edit_after_submit.status_code == 409

        # Stale/mismatched payload hash rejected on approve
        wrong_hash_resp = admin_client.post(
            f"{base_url}/{prop_id}/approve",
            json={"expected_payload_sha256": draft_data["payload_sha256"], "comment": "stale hash"},
            headers=_csrf_headers(admin_client),
        )
        assert wrong_hash_resp.status_code == 409

        # 4. Admin approves bound to exact submitted hash
        approve_resp = admin_client.post(
            f"{base_url}/{prop_id}/approve",
            json={
                "expected_payload_sha256": submitted_hash,
                "comment": "Verified diff against E1.",
            },
            headers=_csrf_headers(admin_client),
        )
        assert approve_resp.status_code == 200, approve_resp.text
        approved = approve_resp.json()
        assert approved["status"] == "APPROVED"
        assert approved["approved_payload_sha256"] == submitted_hash
        assert approved["execution_status"] == "NOT_EXECUTED"
        assert approved["decision_comment"] == "Verified diff against E1."

        # Cannot reject, cancel, or re-submit after APPROVED
        assert (
            admin_client.post(
                f"{base_url}/{prop_id}/reject",
                json={"expected_payload_sha256": submitted_hash, "comment": "Too late"},
                headers=_csrf_headers(admin_client),
            ).status_code
            == 409
        )
        assert (
            owner_client.post(
                f"{base_url}/{prop_id}/cancel",
                json={"reason": "Too late"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 409
        )

        # 5. Audit history reflects exact sequence CREATED -> SUBMITTED -> APPROVED
        audit_resp = member_client.get(f"{base_url}/{prop_id}/audit-events")
        assert audit_resp.status_code == 200
        events = audit_resp.json()["items"]
        assert [e["event_type"] for e in events] == ["CREATED", "SUBMITTED", "APPROVED"]
        assert [e["sequence_no"] for e in events] == [1, 2, 3]
        assert events[-1]["decision_metadata_json"]["approved_payload_sha256"] == submitted_hash


def test_separation_of_duties_rbac_idor_csrf_rate_limit_and_mcp_restriction(
    db_engine: Engine,
) -> None:
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)
    member_client = _make_client(engine=db_engine, settings=settings)
    viewer_client = _make_client(engine=db_engine, settings=settings)
    outsider_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client, member_client, viewer_client, outsider_client:
        owner_reg = _register_user(owner_client, email=f"own-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])

        admin_reg = _register_user(admin_client, email=f"adm-{suffix}@example.com")
        member_reg = _register_user(member_client, email=f"mem-{suffix}@example.com")
        viewer_reg = _register_user(viewer_client, email=f"viw-{suffix}@example.com")
        _register_user(outsider_client, email=f"out-{suffix}@example.com")

        for u_email, role in (
            (admin_reg["email"], "admin"),
            (member_reg["email"], "member"),
            (viewer_reg["email"], "viewer"),
        ):
            assert (
                owner_client.post(
                    f"/api/v1/organizations/{org_id}/members",
                    json={"email": u_email, "role": role},
                    headers=_csrf_headers(owner_client),
                ).status_code
                == 201
            )

        seeded = _seed_project_repo_snapshot_and_investigation(
            db_engine,
            org_id=org_id,
            owner_id=owner_id,
            suffix=suffix,
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        # Owner creates and submits own proposal
        p_owner = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "CREATE_FILE",
                "title": "Owner created fix",
                "description": "Tests self-approval ban",
                "target_branch": "main",
                "base_commit_sha": "a" * 40,
                "file_operations": [
                    {
                        "path": "src/new_helper.py",
                        "operation_type": "CREATE_FILE",
                        "proposed_content": "VALUE = 1\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        ).json()
        owner_prop_id = p_owner["id"]
        sub_owner = owner_client.post(
            f"{base_url}/{owner_prop_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        ).json()
        owner_hash = sub_owner["payload_sha256"]

        # Self-approval MUST fail even for Organization OWNER
        self_approve = owner_client.post(
            f"{base_url}/{owner_prop_id}/approve",
            json={"expected_payload_sha256": owner_hash},
            headers=_csrf_headers(owner_client),
        )
        assert self_approve.status_code == 403
        assert "self-approval" in self_approve.json()["detail"].lower()

        # Member cannot approve, cannot reject, cannot cancel owner's proposal
        assert (
            member_client.post(
                f"{base_url}/{owner_prop_id}/approve",
                json={"expected_payload_sha256": owner_hash},
                headers=_csrf_headers(member_client),
            ).status_code
            == 403
        )
        assert (
            member_client.post(
                f"{base_url}/{owner_prop_id}/reject",
                json={"expected_payload_sha256": owner_hash},
                headers=_csrf_headers(member_client),
            ).status_code
            == 403
        )
        assert (
            member_client.post(
                f"{base_url}/{owner_prop_id}/cancel",
                json={"reason": "Not mine"},
                headers=_csrf_headers(member_client),
            ).status_code
            == 403
        )

        # Viewer can list and inspect, but gets 403 on all mutating endpoints
        assert viewer_client.get(f"/api/v1/organizations/{org_id}/proposals").status_code == 200
        assert viewer_client.get(f"{base_url}/{owner_prop_id}").status_code == 200
        assert viewer_client.get(f"{base_url}/{owner_prop_id}/audit-events").status_code == 200
        assert (
            viewer_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_id),
                    "action_type": "CREATE_FILE",
                    "title": "Viewer forbidden",
                    "description": "Viewer cannot propose",
                    "target_branch": "main",
                    "base_commit_sha": "a" * 40,
                    "file_operations": [
                        {
                            "path": "src/v.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "pass\n",
                        }
                    ],
                },
                headers=_csrf_headers(viewer_client),
            ).status_code
            == 403
        )

        # Missing CSRF header rejected
        assert (
            admin_client.post(
                f"{base_url}/{owner_prop_id}/approve",
                json={"expected_payload_sha256": owner_hash},
            ).status_code
            == 403
        )

        # Cross-tenant outsider gets 404 (not 403)
        assert outsider_client.get(f"/api/v1/organizations/{org_id}/proposals").status_code == 404
        assert outsider_client.get(f"{base_url}/{owner_prop_id}").status_code == 404
        assert (
            outsider_client.post(
                f"{base_url}/{owner_prop_id}/approve",
                json={"expected_payload_sha256": owner_hash},
                headers=_csrf_headers(outsider_client),
            ).status_code
            == 404
        )

        # Revoke Admin membership -> Admin immediately blocked from approving
        assert (
            owner_client.delete(
                f"/api/v1/organizations/{org_id}/members/{admin_reg['id']}",
                headers=_csrf_headers(owner_client),
            ).status_code
            == 204
        )
        assert (
            admin_client.post(
                f"{base_url}/{owner_prop_id}/approve",
                json={"expected_payload_sha256": owner_hash},
                headers=_csrf_headers(admin_client),
            ).status_code
            == 404
        )

        # MCP Token Boundary:
        # 1) Mint a personal MCP token and verify REST approval routes reject it with 401
        tok_resp = owner_client.post(
            f"/api/v1/organizations/{org_id}/projects/{proj_id}/mcp-tokens",
            json={"name": "Read-only client"},
            headers=_csrf_headers(owner_client),
        )
        assert tok_resp.status_code == 201
        raw_mcp_token = tok_resp.json()["token"]
        anon_client = _make_client(engine=db_engine, settings=settings)
        with anon_client:
            assert (
                anon_client.get(
                    f"/api/v1/organizations/{org_id}/proposals",
                    headers={"Authorization": f"Bearer {raw_mcp_token}"},
                ).status_code
                == 401
            )
            csrf = _csrf_headers(anon_client)
            assert (
                anon_client.post(
                    f"{base_url}/{owner_prop_id}/approve",
                    json={"expected_payload_sha256": owner_hash},
                    headers={"Authorization": f"Bearer {raw_mcp_token}", **csrf},
                ).status_code
                == 401
            )
            anon_client.cookies.set("opspilot_access_token", raw_mcp_token)
            assert anon_client.get(f"/api/v1/organizations/{org_id}/proposals").status_code == 401

        # 2) Verify STDIO MCP Server exposes ZERO proposal creation/approval tools
        async def _list_mcp_tools() -> list[str]:
            server = create_opspilot_mcp_server(
                session_factory=_session_factory(db_engine),
                settings=settings,
                token_supplier=lambda: raw_mcp_token,
            )
            async with create_client_server_memory_streams() as (read_stream, write_stream):
                # Just inspect tool manager registered names cleanly via lowlevel list
                _ = read_stream, write_stream
                tools = await server.list_tools()
                return [tool.name for tool in tools]

        tool_names = anyio.run(_list_mcp_tools)
        assert all("approve" not in name and "proposal" not in name for name in tool_names)

        # Redis rate limiting check for proposal mutations
        Redis(host=settings.redis_host, port=settings.redis_port, db=15).flushdb()
        limited_settings = _test_settings(auth_rate_limit_enabled=True, approval_rate_limit=2)
        limited_client = _make_client(engine=db_engine, settings=limited_settings)
        with limited_client:
            # Copy auth & csrf cookies from member_client
            limited_client.cookies.update(member_client.cookies)
            csrf = _csrf_headers(member_client)
            draft_body = {
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "CREATE_FILE",
                "title": "Rate limit check",
                "description": "Checks rate limit",
                "target_branch": "main",
                "base_commit_sha": "a" * 40,
                "file_operations": [
                    {
                        "path": "src/rl1.py",
                        "operation_type": "CREATE_FILE",
                        "proposed_content": "x=1\n",
                    }
                ],
            }
            assert limited_client.post(base_url, json=draft_body, headers=csrf).status_code == 201
            draft_body["file_operations"][0]["path"] = "src/rl2.py"
            assert limited_client.post(base_url, json=draft_body, headers=csrf).status_code == 201
            draft_body["file_operations"][0]["path"] = "src/rl3.py"
            assert limited_client.post(base_url, json=draft_body, headers=csrf).status_code == 429


def test_snapshot_baseline_validation_expiration_and_staleness(
    db_engine: Engine,
) -> None:
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client:
        owner_reg = _register_user(owner_client, email=f"o2-{suffix}@example.com")
        admin_reg = _register_user(admin_client, email=f"a2-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])

        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )

        seeded = _seed_project_repo_snapshot_and_investigation(
            db_engine,
            org_id=org_id,
            owner_id=owner_id,
            suffix=suffix,
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        base_sha = seeded["commit_sha"]
        blob_sha = seeded["blob_sha"]
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        # 1. CREATE_FILE targeting existing snapshot file -> 422
        dup_create = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "CREATE_FILE",
                "title": "Existing file conflict",
                "description": "Should fail snapshot check",
                "target_branch": "main",
                "base_commit_sha": base_sha,
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "CREATE_FILE",
                        "proposed_content": "x = 2\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert dup_create.status_code == 422

        # 2. MODIFY_FILE with wrong expected_blob_sha -> 409
        bad_blob = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "MODIFY_FILE",
                "title": "Mismatched blob SHA",
                "description": "Should fail blob SHA check",
                "target_branch": "main",
                "base_commit_sha": base_sha,
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": "f" * 40,
                        "proposed_content": "x = 3\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert bad_blob.status_code == 409

        # 3. Valid proposal submitted, then TTL expires -> EXPIRED transition on approve -> 409
        p_exp = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "MODIFY_FILE",
                "title": "Expiring proposal",
                "description": "Will expire",
                "target_branch": "main",
                "base_commit_sha": base_sha,
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": blob_sha,
                        "proposed_content": "x = 4\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        ).json()
        sub_exp = owner_client.post(
            f"{base_url}/{p_exp['id']}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        ).json()

        with _session_factory(db_engine)() as db:
            row = db.get(ActionProposal, uuid.UUID(p_exp["id"]))
            assert row is not None
            row.expires_at = datetime.now(UTC) - timedelta(minutes=5)
            db.commit()

        exp_resp = admin_client.post(
            f"{base_url}/{p_exp['id']}/approve",
            json={"expected_payload_sha256": sub_exp["payload_sha256"]},
            headers=_csrf_headers(admin_client),
        )
        assert exp_resp.status_code == 409
        assert "expired" in exp_resp.json()["detail"].lower()
        assert owner_client.get(f"{base_url}/{p_exp['id']}").json()["status"] == "EXPIRED"

        # 4. Newer COMPLETE snapshot alters target file blob SHA -> STALE detection
        p_stale = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "MODIFY_FILE",
                "title": "Staleness check proposal",
                "description": "Superseded by newer commit",
                "target_branch": "main",
                "base_commit_sha": base_sha,
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": blob_sha,
                        "proposed_content": "x = 5\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        ).json()
        sub_stale = owner_client.post(
            f"{base_url}/{p_stale['id']}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        ).json()

        # Second proposal submitted before newer sync commit to verify sync invalidation helper
        p_hook = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "MODIFY_FILE",
                "title": "Sync invalidation test",
                "description": "Tests invalidation helper",
                "target_branch": "main",
                "base_commit_sha": base_sha,
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": blob_sha,
                        "proposed_content": "x = 6\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        ).json()
        owner_client.post(
            f"{base_url}/{p_hook['id']}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )

        # Simulate newer sync commit updating src/existing.py blob SHA
        new_commit = "d" * 40
        new_blob = "e" * 40
        with _session_factory(db_engine)() as db:
            ver1_row = db.get(DocumentVersion, seeded["version_id"])
            assert ver1_row is not None
            ver1_row.is_current = False
            db.flush()
            ver2 = DocumentVersion(
                organization_id=org_id,
                project_id=proj_id,
                document_id=seeded["doc_id"],
                version_number=2,
                content_hash="3" * 64,
                git_blob_sha=new_blob,
                commit_sha=new_commit,
                content_text="def verify_token():\n    return False\n",
                size_bytes=36,
                line_count=2,
                is_current=True,
            )
            db.add(ver2)
            db.flush()
            OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                branch_name="main",
                commit_sha=new_commit,
                tree_sha="7" * 40,
                status=RepositorySnapshotStatus.COMPLETE,
                expected_file_count=1,
                manifest_entries=[
                    SnapshotManifestEntryInput(
                        document_id=seeded["doc_id"],
                        document_version_id=ver2.id,
                        file_path="src/existing.py",
                        git_blob_sha=new_blob,
                        language="python",
                    )
                ],
            )
            db.commit()

        stale_attempt = admin_client.post(
            f"{base_url}/{p_stale['id']}/approve",
            json={"expected_payload_sha256": sub_stale["payload_sha256"]},
            headers=_csrf_headers(admin_client),
        )
        assert stale_attempt.status_code == 409
        assert "stale" in stale_attempt.json()["detail"].lower()
        assert owner_client.get(f"{base_url}/{p_stale['id']}").json()["status"] == "STALE"

        # Verify sync hook invalidate_superseded_proposals_best_effort invalidates p_hook
        invalidated_count = invalidate_superseded_proposals_best_effort(
            _session_factory(db_engine),
            settings=settings,
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
            default_branch="main",
            commit_sha=new_commit,
        )
        assert invalidated_count == 1
        assert owner_client.get(f"{base_url}/{p_hook['id']}").json()["status"] == "STALE"


def test_postgresql_concurrent_decisions_and_idempotency(db_engine: Engine) -> None:
    settings = _test_settings()
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]

    # Seed Org, Owner, Admin1, Admin2, Project, Repo directly cleanly for multithreaded DB locks
    with factory() as db:
        org = Organization(name=f"Conc Org {suffix}", slug=f"conc-org-{suffix}")
        requester = User(
            email=f"req-{suffix}@example.com",
            password_hash="hash",
            full_name="Requester",
        )
        admin1 = User(
            email=f"adm1-{suffix}@example.com",
            password_hash="hash",
            full_name="Admin One",
        )
        admin2 = User(
            email=f"adm2-{suffix}@example.com",
            password_hash="hash",
            full_name="Admin Two",
        )
        db.add_all([org, requester, admin1, admin2])
        db.flush()
        db.add_all(
            [
                Membership(
                    organization_id=org.id, user_id=requester.id, role=MembershipRole.MEMBER.value
                ),
                Membership(
                    organization_id=org.id, user_id=admin1.id, role=MembershipRole.ADMIN.value
                ),
                Membership(
                    organization_id=org.id, user_id=admin2.id, role=MembershipRole.OWNER.value
                ),
            ]
        )
        proj = Project(organization_id=org.id, name="Conc Proj", slug=f"conc-proj-{suffix}")
        db.add(proj)
        db.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=proj.id,
            github_repo_id=abs(hash(f"conc-{suffix}")) % 1_000_000_000 + 50_000,
            owner_name="acme",
            repo_name="conc-repo",
            full_name="acme/conc-repo",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/conc-repo",
        )
        db.add(repo)
        db.flush()
        snapshot = OSKERepository(db).record_snapshot_with_manifest(
            organization_id=org.id,
            project_id=proj.id,
            repository_id=repo.id,
            branch_name="main",
            commit_sha="a" * 40,
            tree_sha="9" * 40,
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=0,
            manifest_entries=[],
        )
        db.commit()
        org_id = org.id
        proj_id = proj.id
        repo_id = repo.id
        snap_id = snapshot.id
        req_id = requester.id
        adm1_id = admin1.id
        adm2_id = admin2.id
        _TRACKED_ORGS.add(org_id)
        _TRACKED_USERS.update({req_id, adm1_id, adm2_id})

    def _new_draft_and_submit(title: str) -> ActionProposal:
        with factory() as db:
            org_row = db.get(Organization, org_id)
            req_row = db.get(User, req_id)
            assert org_row and req_row
            svc = ApprovalService(db=db, settings=settings)
            p = svc.create_draft(
                organization=org_row,
                project_id=proj_id,
                actor=req_row,
                payload=ActionProposalCreateRequest(
                    repository_id=repo_id,
                    source_snapshot_id=snap_id,
                    action_type=ProposalActionType.CREATE_FILE,
                    title=title,
                    description="Concurrency test",
                    target_branch="main",
                    base_commit_sha="a" * 40,
                    file_operations=[
                        ProposedFileOperation(
                            path="src/fix.py",
                            operation_type="CREATE_FILE",
                            proposed_content="ok = True\n",
                        )
                    ],
                ),
            )
            return svc.submit_proposal(
                organization=org_row,
                project_id=proj_id,
                proposal_id=p.id,
                actor=req_row,
                payload=ActionProposalSubmitRequest(),
            )

    # Scenario A: Two simultaneous approvals by two distinct admins -> 1 succeeds, 1 conflicts
    p_a = _new_draft_and_submit("Race Approve vs Approve")

    def _approve_as(
        user_id: uuid.UUID, prop_id: uuid.UUID, sha: str, idem: str | None = None
    ) -> str:
        with factory() as db:
            org_row = db.get(Organization, org_id)
            user_row = db.get(User, user_id)
            assert org_row and user_row
            svc = ApprovalService(db=db, settings=settings)
            try:
                res = svc.approve_proposal(
                    organization=org_row,
                    project_id=proj_id,
                    proposal_id=prop_id,
                    actor=user_row,
                    payload=ActionProposalDecisionRequest(expected_payload_sha256=sha),
                    idempotency_key=idem,
                )
                return f"ok:{res.status}"
            except ApprovalConflictError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_approve_as, adm1_id, p_a.id, p_a.payload_sha256)
        f2 = pool.submit(_approve_as, adm2_id, p_a.id, p_a.payload_sha256)
        outcomes_a = sorted([f1.result(), f2.result()])

    assert outcomes_a == ["conflict", "ok:APPROVED"]
    with factory() as db:
        ev_types = [
            row.event_type
            for row in db.scalars(
                select(ProposalAuditEvent)
                .where(ProposalAuditEvent.proposal_id == p_a.id)
                .order_by(ProposalAuditEvent.sequence_no)
            ).all()
        ]
        assert ev_types == ["CREATED", "SUBMITTED", "APPROVED"]

    # Scenario B: Simultaneous approval vs rejection -> 1 succeeds, 1 conflicts
    p_b = _new_draft_and_submit("Race Approve vs Reject")

    def _reject_as(user_id: uuid.UUID, prop_id: uuid.UUID, sha: str) -> str:
        with factory() as db:
            org_row = db.get(Organization, org_id)
            user_row = db.get(User, user_id)
            assert org_row and user_row
            svc = ApprovalService(db=db, settings=settings)
            try:
                res = svc.reject_proposal(
                    organization=org_row,
                    project_id=proj_id,
                    proposal_id=prop_id,
                    actor=user_row,
                    payload=ActionProposalDecisionRequest(
                        expected_payload_sha256=sha,
                        comment="No",
                    ),
                )
                return f"ok:{res.status}"
            except ApprovalConflictError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        r1 = pool.submit(_approve_as, adm1_id, p_b.id, p_b.payload_sha256)
        r2 = pool.submit(_reject_as, adm2_id, p_b.id, p_b.payload_sha256)
        outcomes_b = sorted([r1.result(), r2.result()])

    assert "conflict" in outcomes_b
    assert len([x for x in outcomes_b if x.startswith("ok:")]) == 1

    # Scenario C: Simultaneous approval vs cancellation -> 1 succeeds, 1 conflicts
    p_c = _new_draft_and_submit("Race Approve vs Cancel")

    def _cancel_as(user_id: uuid.UUID, prop_id: uuid.UUID) -> str:
        with factory() as db:
            org_row = db.get(Organization, org_id)
            user_row = db.get(User, user_id)
            assert org_row and user_row
            svc = ApprovalService(db=db, settings=settings)
            try:
                res = svc.cancel_proposal(
                    organization=org_row,
                    project_id=proj_id,
                    proposal_id=prop_id,
                    actor=user_row,
                    payload=ActionProposalCancelRequest(reason="Retracted"),
                )
                return f"ok:{res.status}"
            except ApprovalConflictError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        c1 = pool.submit(_approve_as, adm1_id, p_c.id, p_c.payload_sha256)
        c2 = pool.submit(_cancel_as, req_id, p_c.id)
        outcomes_c = sorted([c1.result(), c2.result()])

    assert "conflict" in outcomes_c
    assert len([x for x in outcomes_c if x.startswith("ok:")]) == 1

    # Scenario D: Duplicate idempotent approval by same reviewer & key + concurrent draft submission
    with factory() as db:
        org_row = db.get(Organization, org_id)
        req_row = db.get(User, req_id)
        assert org_row and req_row
        draft = ApprovalService(db=db, settings=settings).create_draft(
            organization=org_row,
            project_id=proj_id,
            actor=req_row,
            payload=ActionProposalCreateRequest(
                repository_id=repo_id,
                source_snapshot_id=snap_id,
                action_type=ProposalActionType.CREATE_FILE,
                title="Concurrent submit race",
                description="Race test",
                target_branch="main",
                base_commit_sha="a" * 40,
                file_operations=[
                    ProposedFileOperation(
                        path="src/submit_race.py",
                        operation_type="CREATE_FILE",
                        proposed_content="ok = 1\n",
                    )
                ],
            ),
        )

    def _submit_no_key() -> str:
        with factory() as db:
            org_row = db.get(Organization, org_id)
            req_row = db.get(User, req_id)
            assert org_row and req_row
            svc = ApprovalService(db=db, settings=settings)
            try:
                res = svc.submit_proposal(
                    organization=org_row,
                    project_id=proj_id,
                    proposal_id=draft.id,
                    actor=req_row,
                    payload=ActionProposalSubmitRequest(),
                )
                return f"ok:{res.status}"
            except ApprovalConflictError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        s1 = pool.submit(_submit_no_key)
        s2 = pool.submit(_submit_no_key)
        assert sorted([s1.result(), s2.result()]) == ["conflict", "ok:PENDING_APPROVAL"]

    # Duplicate idempotent approval with same key succeeds twice with single audit event
    assert _approve_as(adm1_id, draft.id, draft.payload_sha256, idem="key-123") == "ok:APPROVED"
    assert _approve_as(adm1_id, draft.id, draft.payload_sha256, idem="key-123") == "ok:APPROVED"

    # Reusing key-123 with a DIFFERENT comment conflicts
    with factory() as db:
        org_row = db.get(Organization, org_id)
        adm1_row = db.get(User, adm1_id)
        assert org_row and adm1_row
        with pytest.raises(ApprovalConflictError):
            ApprovalService(db=db, settings=settings).approve_proposal(
                organization=org_row,
                project_id=proj_id,
                proposal_id=draft.id,
                actor=adm1_row,
                payload=ActionProposalDecisionRequest(
                    expected_payload_sha256=draft.payload_sha256,
                    comment="Changed comment",
                ),
                idempotency_key="key-123",
            )


def test_required_snapshot_branch_scope_and_replay_hardening(db_engine: Engine) -> None:
    """Verify strict snapshot baselines, default-branch scope, and terminal replay safety."""
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client:
        owner_reg = _register_user(owner_client, email=f"snap-own-{suffix}@example.com")
        admin_reg = _register_user(admin_client, email=f"snap-adm-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])

        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )

        seeded = _seed_project_repo_snapshot_and_investigation(
            db_engine,
            org_id=org_id,
            owner_id=owner_id,
            suffix=f"main-{suffix}",
        )
        other_seeded = _seed_project_repo_snapshot_and_investigation(
            db_engine,
            org_id=org_id,
            owner_id=owner_id,
            suffix=f"other-{suffix}",
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        base_sha = seeded["commit_sha"]
        blob_sha = seeded["blob_sha"]
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        # Seed an older incomplete snapshot on repo_id and a missing-blob snapshot on other_seeded
        with _session_factory(db_engine)() as db:
            base_snap_row = db.get(RepositorySnapshot, snap_id)
            assert base_snap_row is not None
            incomplete_snap = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                branch_name="main",
                commit_sha="c" * 40,
                tree_sha="8" * 40,
                status=RepositorySnapshotStatus.INCOMPLETE,
                expected_file_count=1,
                manifest_entries=[],
            )
            incomplete_snap.created_at = base_snap_row.created_at - timedelta(minutes=5)
            incomplete_snap_id = incomplete_snap.id

            # Snapshot + doc version missing git_blob_sha (kept separate from repo_id)
            missing_blob_doc = Document(
                organization_id=org_id,
                project_id=other_seeded["project_id"],
                repository_id=other_seeded["repo_id"],
                source_type=DocumentSourceType.REPO_FILE.value,
                title="nobob.py",
                file_path="src/noblob.py",
                mime_type="text/x-python",
                language="python",
                raw_file_sha256=None,
                status=DocumentStatus.INDEXED.value,
            )
            db.add(missing_blob_doc)
            db.flush()
            missing_blob_ver = DocumentVersion(
                organization_id=org_id,
                project_id=other_seeded["project_id"],
                document_id=missing_blob_doc.id,
                version_number=1,
                content_hash="4" * 64,
                git_blob_sha=None,
                commit_sha="d" * 40,
                content_text="x = 1\n",
                size_bytes=6,
                line_count=1,
                is_current=True,
            )
            db.add(missing_blob_ver)
            db.flush()
            noblob_snap = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=other_seeded["project_id"],
                repository_id=other_seeded["repo_id"],
                branch_name="main",
                commit_sha="d" * 40,
                tree_sha="5" * 40,
                status=RepositorySnapshotStatus.COMPLETE,
                expected_file_count=1,
                manifest_entries=[
                    SnapshotManifestEntryInput(
                        document_id=missing_blob_doc.id,
                        document_version_id=missing_blob_ver.id,
                        file_path="src/noblob.py",
                        git_blob_sha=None,
                        language="python",
                    )
                ],
            )
            noblob_snap_id = noblob_snap.id
            db.commit()

        # 1. Missing or explicit null source_snapshot_id -> 422
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "action_type": "CREATE_FILE",
                    "title": "Missing snapshot",
                    "description": "Must fail 422",
                    "target_branch": "main",
                    "base_commit_sha": base_sha,
                    "file_operations": [
                        {
                            "path": "src/a.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "a = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )

        # 2. Incomplete snapshot -> 409; cross-project snapshot -> 404; commit mismatch -> 422
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(incomplete_snap_id),
                    "action_type": "CREATE_FILE",
                    "title": "Incomplete snap",
                    "description": "Reject incomplete",
                    "target_branch": "main",
                    "base_commit_sha": "c" * 40,
                    "file_operations": [
                        {
                            "path": "src/a.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "a = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 409
        )
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(other_seeded["snapshot_id"]),
                    "action_type": "CREATE_FILE",
                    "title": "Cross-project snap",
                    "description": "Reject cross-project",
                    "target_branch": "main",
                    "base_commit_sha": other_seeded["commit_sha"],
                    "file_operations": [
                        {
                            "path": "src/a.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "a = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 404
        )
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_id),
                    "action_type": "CREATE_FILE",
                    "title": "Commit mismatch",
                    "description": "Reject mismatch",
                    "target_branch": "main",
                    "base_commit_sha": "e" * 40,
                    "file_operations": [
                        {
                            "path": "src/a.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "a = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )

        # 3. Missing manifest file for DELETE_FILE -> 422; missing git_blob_sha -> 422
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_id),
                    "action_type": "DELETE_FILE",
                    "title": "Missing target path",
                    "description": "File absent in manifest",
                    "target_branch": "main",
                    "base_commit_sha": base_sha,
                    "file_operations": [
                        {
                            "path": "src/does_not_exist.py",
                            "operation_type": "DELETE_FILE",
                            "expected_blob_sha": blob_sha,
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/projects/{other_seeded['project_id']}/proposals",
                json={
                    "repository_id": str(other_seeded["repo_id"]),
                    "source_snapshot_id": str(noblob_snap_id),
                    "action_type": "MODIFY_FILE",
                    "title": "Missing git_blob_sha",
                    "description": "Reject missing manifest blob SHA",
                    "target_branch": "main",
                    "base_commit_sha": "d" * 40,
                    "file_operations": [
                        {
                            "path": "src/noblob.py",
                            "operation_type": "MODIFY_FILE",
                            "expected_blob_sha": "f" * 40,
                            "proposed_content": "x = 2\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )

        # 4. Branch scope enforcement: non-default branch rejected, invalid PR branches rejected
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_id),
                    "action_type": "CREATE_FILE",
                    "title": "Non-default branch",
                    "description": "Milestone 1 restricts to default branch",
                    "target_branch": "feature/unsupported",
                    "base_commit_sha": base_sha,
                    "file_operations": [
                        {
                            "path": "src/a.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "a = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_id),
                    "action_type": "CREATE_PULL_REQUEST",
                    "title": "Mismatched PR base",
                    "description": "PR base must match target_branch",
                    "target_branch": "main",
                    "base_commit_sha": base_sha,
                    "file_operations": [
                        {
                            "path": "src/existing.py",
                            "operation_type": "MODIFY_FILE",
                            "expected_blob_sha": blob_sha,
                            "proposed_content": "def verify_token():\n    return False\n",
                        }
                    ],
                    "pull_request": {
                        "title": "PR fix",
                        "body": "Body",
                        "head_branch": "fix/auth",
                        "base_branch": "develop",
                        "draft": True,
                    },
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_id),
                    "action_type": "CREATE_PULL_REQUEST",
                    "title": "Same head and base PR",
                    "description": "head_branch == base_branch forbidden",
                    "target_branch": "main",
                    "base_commit_sha": base_sha,
                    "file_operations": [
                        {
                            "path": "src/existing.py",
                            "operation_type": "MODIFY_FILE",
                            "expected_blob_sha": blob_sha,
                            "proposed_content": "def verify_token():\n    return False\n",
                        }
                    ],
                    "pull_request": {
                        "title": "PR fix",
                        "body": "Body",
                        "head_branch": "main",
                        "base_branch": "main",
                        "draft": True,
                    },
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )

        # Valid default-branch CREATE_PULL_REQUEST works + PATCH source_snapshot_id=null rejected
        pr_resp = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "CREATE_PULL_REQUEST",
                "title": "Valid default-branch PR",
                "description": "Fixes verify_token",
                "target_branch": "main",
                "base_commit_sha": base_sha,
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": blob_sha,
                        "proposed_content": "def verify_token():\n    return False\n",
                    }
                ],
                "pull_request": {
                    "title": "PR fix",
                    "body": "Fix verify_token",
                    "head_branch": "fix/auth",
                    "base_branch": "main",
                    "draft": True,
                },
            },
            headers=_csrf_headers(owner_client),
        )
        assert pr_resp.status_code == 201, pr_resp.text
        pr_id = pr_resp.json()["id"]

        assert (
            owner_client.patch(
                f"{base_url}/{pr_id}",
                json={"source_snapshot_id": None},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )

        # 5. Authoritative re-validation on submit & terminal idempotency replay safety
        submit_headers = {**_csrf_headers(owner_client), "Idempotency-Key": f"sub-{suffix}"}
        sub1 = owner_client.post(f"{base_url}/{pr_id}/submit", json={}, headers=submit_headers)
        assert sub1.status_code == 200
        sub1_replay = owner_client.post(
            f"{base_url}/{pr_id}/submit", json={}, headers=submit_headers
        )
        assert sub1_replay.status_code == 200
        assert sub1_replay.json()["payload_sha256"] == sub1.json()["payload_sha256"]

        # Cancel proposal, then replay submit idempotency key -> MUST return 409 Conflict
        assert (
            owner_client.post(
                f"{base_url}/{pr_id}/cancel",
                json={"reason": "Withdrawn"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 200
        )
        assert (
            owner_client.post(
                f"{base_url}/{pr_id}/submit", json={}, headers=submit_headers
            ).status_code
            == 409
        )

        # 6. Authoritative validation at submit fails if snapshot becomes incomplete before submit
        draft2 = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "DELETE_FILE",
                "title": "Delete existing file",
                "description": "Tests submit-time baseline re-check",
                "target_branch": "main",
                "base_commit_sha": base_sha,
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "DELETE_FILE",
                        "expected_blob_sha": blob_sha,
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        ).json()
        with _session_factory(db_engine)() as db:
            snap_row = OSKERepository(db).get_snapshot_by_id(org_id, proj_id, repo_id, snap_id)
            assert snap_row is not None
            snap_row.status = RepositorySnapshotStatus.INCOMPLETE.value
            db.commit()
        assert (
            owner_client.post(
                f"{base_url}/{draft2['id']}/submit",
                json={},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 409
        )
        with _session_factory(db_engine)() as db:
            snap_row = OSKERepository(db).get_snapshot_by_id(org_id, proj_id, repo_id, snap_id)
            assert snap_row is not None
            snap_row.status = RepositorySnapshotStatus.COMPLETE.value
            db.commit()

        sub2 = owner_client.post(
            f"{base_url}/{draft2['id']}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert sub2.status_code == 200

        # 7. Repository default_branch change makes PENDING_APPROVAL proposal fail closed -> STALE
        with _session_factory(db_engine)() as db:
            repo_row = db.get(Repository, repo_id)
            assert repo_row is not None
            repo_row.default_branch = "trunk"
            db.commit()

        branch_stale_resp = admin_client.post(
            f"{base_url}/{draft2['id']}/approve",
            json={"expected_payload_sha256": sub2.json()["payload_sha256"]},
            headers=_csrf_headers(admin_client),
        )
        assert branch_stale_resp.status_code == 409
        assert "default branch" in branch_stale_resp.json()["detail"].lower()
        assert owner_client.get(f"{base_url}/{draft2['id']}").json()["status"] == "STALE"


def test_snapshot_branch_provenance_and_sync_isolation(db_engine: Engine) -> None:
    """Verify sync captures exact fetched branch under drift & rejects invalid branch."""
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]
    pk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = pk.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    settings = _test_settings(
        github_app_id="999222",
        github_app_slug="opspilot-prov-test",
        github_app_client_id="Iv1.provtest",
        github_app_client_secret="prov-secret",
        github_app_private_key=priv_pem,
        integration_encryption_key="v1:"
        + base64.urlsafe_b64encode(b"opspilot-prov-test-key-32-bytes!").decode("ascii"),
    )
    Redis(
        host=settings.redis_host, port=settings.redis_port, db=15, decode_responses=True
    ).flushdb()

    owner_client = _make_client(engine=db_engine, settings=settings)
    with owner_client:
        owner_reg = _register_user(owner_client, email=f"prov-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])

        with factory() as db:
            proj = Project(organization_id=org_id, name=f"Prov {suffix}", slug=f"prov-{suffix}")
            db.add(proj)
            db.flush()
            integ = Integration(
                organization_id=org_id,
                provider=IntegrationProvider.GITHUB.value,
                installation_id=880000 + abs(hash(suffix)) % 90000,
                external_account_id=990000,
                external_account_login="acme",
                external_account_type="Organization",
                repository_selection="all",
                status=IntegrationStatus.ACTIVE.value,
            )
            db.add(integ)
            db.flush()
            repo = Repository(
                organization_id=org_id,
                project_id=proj.id,
                integration_id=integ.id,
                connected_by_user_id=owner_id,
                github_repo_id=abs(hash(f"prov-{suffix}")) % 1_000_000_000 + 20_000,
                owner_name="acme",
                repo_name=f"prov-repo-{suffix}",
                full_name=f"acme/prov-repo-{suffix}",
                default_branch="main",
                is_private=True,
                html_url=f"https://github.com/acme/prov-repo-{suffix}",
                index_status=RepositoryIndexStatus.PENDING.value,
            )
            db.add(repo)
            db.flush()

            # Legacy snapshot with unknown branch provenance (branch_name=None)
            legacy_doc = Document(
                organization_id=org_id,
                project_id=proj.id,
                repository_id=repo.id,
                source_type=DocumentSourceType.REPO_FILE.value,
                title="app.py",
                file_path="src/app.py",
                mime_type="text/x-python",
                language="python",
                raw_file_sha256=None,
                status=DocumentStatus.INDEXED.value,
            )
            db.add(legacy_doc)
            db.flush()
            legacy_ver = DocumentVersion(
                organization_id=org_id,
                project_id=proj.id,
                document_id=legacy_doc.id,
                version_number=1,
                content_hash="1" * 64,
                git_blob_sha="b1" + "0" * 38,
                commit_sha="1" * 40,
                content_text="def ok():\n    return 1\n",
                size_bytes=22,
                line_count=2,
                is_current=True,
            )
            db.add(legacy_ver)
            db.flush()
            legacy_snap = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj.id,
                repository_id=repo.id,
                branch_name=None,
                commit_sha="1" * 40,
                tree_sha="2" * 40,
                status=RepositorySnapshotStatus.COMPLETE,
                expected_file_count=1,
                manifest_entries=[
                    SnapshotManifestEntryInput(
                        document_id=legacy_doc.id,
                        document_version_id=legacy_ver.id,
                        file_path="src/app.py",
                        git_blob_sha="b1" + "0" * 38,
                        language="python",
                    )
                ],
            )
            # Also seed an unrelated 'develop' branch snapshot
            dev_snap = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj.id,
                repository_id=repo.id,
                branch_name="develop",
                commit_sha="3" * 40,
                tree_sha="4" * 40,
                status=RepositorySnapshotStatus.COMPLETE,
                expected_file_count=1,
                manifest_entries=[
                    SnapshotManifestEntryInput(
                        document_id=legacy_doc.id,
                        document_version_id=legacy_ver.id,
                        file_path="src/app.py",
                        git_blob_sha="b1" + "0" * 38,
                        language="python",
                    )
                ],
            )
            db.commit()
            proj_id, repo_id = proj.id, repo.id
            legacy_snap_id, dev_snap_id = legacy_snap.id, dev_snap.id

        # 1. Unknown-branch legacy snapshot & wrong-branch snapshot rejected; retrieval works
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(legacy_snap_id),
                    "action_type": "CREATE_FILE",
                    "title": "Reject legacy unknown branch",
                    "description": "Legacy snapshots cannot anchor proposals",
                    "target_branch": "main",
                    "base_commit_sha": "1" * 40,
                    "file_operations": [
                        {
                            "path": "src/new.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "x = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(dev_snap_id),
                    "action_type": "CREATE_FILE",
                    "title": "Reject develop snapshot on main",
                    "description": "Cross-branch baseline forbidden",
                    "target_branch": "main",
                    "base_commit_sha": "3" * 40,
                    "file_operations": [
                        {
                            "path": "src/new.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "x = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )
        with factory() as db:
            # Existing historical retrieval without branch filter continues working
            assert (
                OSKERepository(db).get_latest_snapshot(
                    org_id,
                    proj_id,
                    repo_id,
                    branch_name=None,
                    status=RepositorySnapshotStatus.COMPLETE,
                )
                is not None
            )

        # 2. Run RepositorySyncExecutor on main (same commit as legacy!) & verify branch
        blob_text = "def ok():\n    return 1\n"
        blob_sha = "b1" + "0" * 38
        flip_default_branch_mid_sync = {"enabled": False}

        def _handler(req: httpx.Request) -> httpx.Response:
            path = req.url.path
            if path.endswith("/access_tokens"):
                return httpx.Response(
                    201,
                    json={"token": "ghs_prov_sync_tok", "expires_at": "2099-01-01T00:00:00Z"},
                )
            if path.endswith("/branches/main"):
                return httpx.Response(
                    200,
                    json={"commit": {"sha": "1" * 40, "commit": {"tree": {"sha": "2" * 40}}}},
                )
            if path.endswith("/branches/develop"):
                return httpx.Response(
                    200,
                    json={"commit": {"sha": "3" * 40, "commit": {"tree": {"sha": "4" * 40}}}},
                )
            if "/git/trees/" in path:
                tree_sha = path.rsplit("/", 1)[-1]
                if flip_default_branch_mid_sync["enabled"]:
                    # Mutate repo.default_branch while sync is actively running!
                    with factory() as db2:
                        row = db2.get(Repository, repo_id)
                        assert row is not None
                        row.default_branch = "trunk"
                        db2.commit()
                return httpx.Response(
                    200,
                    json={
                        "sha": tree_sha,
                        "truncated": False,
                        "tree": [
                            {
                                "path": "src/app.py",
                                "type": "blob",
                                "sha": blob_sha,
                                "size": len(blob_text.encode("utf-8")),
                            }
                        ],
                    },
                )
            if "/git/blobs/" in path:
                return httpx.Response(
                    200,
                    json={
                        "sha": blob_sha,
                        "encoding": "base64",
                        "size": len(blob_text.encode("utf-8")),
                        "content": base64.b64encode(blob_text.encode("utf-8")).decode("ascii"),
                    },
                )
            return httpx.Response(404, json={"message": "Not Found"})

        transport = httpx.MockTransport(_handler)
        gh_client = GitHubAppClient(settings=settings, transport=transport)
        token_svc = GitHubTokenService(
            settings=settings,
            github_client=gh_client,
            redis_client=Redis(
                host=settings.redis_host, port=settings.redis_port, db=15, decode_responses=True
            ),
        )

        # Create job 1 on main (same commit/tree as legacy snapshot!)
        with factory() as db:
            job1 = IngestionJobRepository(db).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                idempotency_key=f"prov1-{suffix}",
            )
            db.commit()
            job1_id = job1.id

        res1 = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=gh_client,
            token_service=token_svc,
        ).execute_sync_job(org_id, job1_id, queued_via_celery=False)
        assert res1.outcome == IngestionJobStatus.COMPLETED.value
        assert res1.snapshot_id is not None
        assert res1.snapshot_id != legacy_snap_id

        with factory() as db:
            main_snap = OSKERepository(db).get_snapshot_by_id(
                org_id, proj_id, repo_id, res1.snapshot_id
            )
            legacy_after = OSKERepository(db).get_snapshot_by_id(
                org_id, proj_id, repo_id, legacy_snap_id
            )
            assert main_snap is not None and main_snap.branch_name == "main"
            assert legacy_after is not None and legacy_after.branch_name is None

        # Verify snapshots API exposes branch_name cleanly
        snaps_resp = owner_client.get(
            f"/api/v1/organizations/{org_id}/projects/{proj_id}/repositories/{repo_id}/code-structure/snapshots"
        )
        assert snaps_resp.status_code == 200
        branch_values = {item["id"]: item["branch_name"] for item in snaps_resp.json()["items"]}
        assert branch_values[str(res1.snapshot_id)] == "main"
        assert branch_values[str(legacy_snap_id)] is None
        assert branch_values[str(dev_snap_id)] == "develop"

        # 3. Mid-sync default branch change: force sync preserves 'main' when repo flips to 'trunk'
        flip_default_branch_mid_sync["enabled"] = True
        with factory() as db:
            job2 = IngestionJobRepository(db).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                idempotency_key=f"prov2-{suffix}",
                force_sync=True,
            )
            db.commit()
            job2_id = job2.id

        res2 = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=gh_client,
            token_service=token_svc,
        ).execute_sync_job(org_id, job2_id, queued_via_celery=False)
        assert res2.outcome == IngestionJobStatus.COMPLETED.value
        with factory() as db:
            snap2 = OSKERepository(db).get_snapshot_by_id(
                org_id, proj_id, repo_id, res2.snapshot_id
            )
            assert snap2 is not None and snap2.branch_name == "main"
            # Attempting to create a proposal targeting 'trunk' using the 'main' snapshot fails 422
            repo_after = db.get(Repository, repo_id)
            assert repo_after is not None and repo_after.default_branch == "trunk"

        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(res2.snapshot_id),
                    "action_type": "CREATE_FILE",
                    "title": "Post-drift mismatch",
                    "description": "Default branch changed after snapshot",
                    "target_branch": "trunk",
                    "base_commit_sha": "1" * 40,
                    "file_operations": [
                        {
                            "path": "src/new.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "x = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )


def test_latest_snapshot_enforcement_and_concurrent_sync_serialization(db_engine: Engine) -> None:
    """Enforce latest COMPLETE snapshot per branch at submission and serialize with repo sync."""
    settings = _test_settings()
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)

    with owner_client:
        owner_reg = _register_user(owner_client, email=f"latest-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        seeded = _seed_project_repo_snapshot_and_investigation(
            db_engine, org_id=org_id, owner_id=owner_id, suffix=suffix
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap1_id = seeded["snapshot_id"]
        doc_id = seeded["doc_id"]
        ver1_id = seeded["version_id"]
        blob1 = seeded["blob_sha"]
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        # 1. Draft created while S1 is latest succeeds
        draft_s1 = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap1_id),
                "action_type": "MODIFY_FILE",
                "title": "Draft on S1",
                "description": "Created before S2",
                "target_branch": "main",
                "base_commit_sha": seeded["commit_sha"],
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": blob1,
                        "proposed_content": "def verify_token():\n    return False\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert draft_s1.status_code == 201
        draft_s1_id = draft_s1.json()["id"]

        # 2. Newer COMPLETE snapshot S_dev arrives on 'develop' -> MUST NOT affect 'main' latest!
        with factory() as db:
            snap_dev = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                branch_name="develop",
                commit_sha="b1" + "1" * 38,
                tree_sha="b2" + "1" * 38,
                status=RepositorySnapshotStatus.COMPLETE,
                expected_file_count=1,
                manifest_entries=[
                    SnapshotManifestEntryInput(
                        document_id=doc_id,
                        document_version_id=ver1_id,
                        file_path="src/existing.py",
                        git_blob_sha=blob1,
                        language="python",
                    )
                ],
            )
            snap_dev_id = snap_dev.id
            db.commit()

        # Proposing using S_dev for 'main' rejected 422 (wrong branch not substituted)
        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_dev_id),
                    "action_type": "CREATE_FILE",
                    "title": "Wrong branch snap",
                    "description": "Should fail 422",
                    "target_branch": "main",
                    "base_commit_sha": "b1" + "1" * 38,
                    "file_operations": [
                        {
                            "path": "src/x.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "x=1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 422
        )

        # Meanwhile draft_s1 on 'main' is STILL CURRENT & eligible while S_dev is on another branch
        detail_before_s2 = owner_client.get(f"{base_url}/{draft_s1_id}").json()
        assert detail_before_s2["snapshot_freshness"] == "CURRENT"
        assert detail_before_s2["baseline_eligible"] is True
        assert detail_before_s2["source_snapshot_branch"] == "main"

        # 3. Newer COMPLETE snapshot S2 on 'main' -> draft_s1 OUTDATED & submit returns 409!
        c2 = "c2" + "0" * 38
        b2 = "d2" + "0" * 38
        with factory() as db:
            db.execute(
                update(DocumentVersion)
                .where(
                    DocumentVersion.document_id == doc_id,
                    DocumentVersion.is_current.is_(True),
                )
                .values(is_current=False)
            )
            db.flush()
            ver2 = DocumentVersion(
                organization_id=org_id,
                project_id=proj_id,
                document_id=doc_id,
                version_number=2,
                content_hash="9" * 64,
                git_blob_sha=b2,
                commit_sha=c2,
                content_text="def verify_token():\n    return 'v2'\n",
                size_bytes=37,
                line_count=2,
                is_current=True,
            )
            db.add(ver2)
            db.flush()
            snap2 = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                branch_name="main",
                commit_sha=c2,
                tree_sha="e2" + "0" * 38,
                status=RepositorySnapshotStatus.COMPLETE,
                expected_file_count=1,
                manifest_entries=[
                    SnapshotManifestEntryInput(
                        document_id=doc_id,
                        document_version_id=ver2.id,
                        file_path="src/existing.py",
                        git_blob_sha=b2,
                        language="python",
                    )
                ],
            )
            snap2_id = snap2.id
            db.commit()

        # Draft detail exposes OUTDATED & ineligible baseline
        detail_after_s2 = owner_client.get(f"{base_url}/{draft_s1_id}").json()
        assert detail_after_s2["snapshot_freshness"] == "OUTDATED"
        assert detail_after_s2["baseline_eligible"] is False
        assert detail_after_s2["latest_branch_snapshot_id"] == str(snap2_id)

        # Submitting older draft S1 fails 409; creating new draft against S1 fails 409
        sub_old = owner_client.post(
            f"{base_url}/{draft_s1_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert sub_old.status_code == 409
        assert "outdated" in sub_old.json()["detail"].lower()

        assert (
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap1_id),
                    "action_type": "CREATE_FILE",
                    "title": "New draft on S1 when S2 exists",
                    "description": "Must fail 409",
                    "target_branch": "main",
                    "base_commit_sha": seeded["commit_sha"],
                    "file_operations": [
                        {
                            "path": "src/new2.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "y=1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).status_code
            == 409
        )

        # Creating and submitting against S2 succeeds
        draft_s2 = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap2_id),
                "action_type": "MODIFY_FILE",
                "title": "Draft on latest S2",
                "description": "Valid against S2",
                "target_branch": "main",
                "base_commit_sha": c2,
                "file_operations": [
                    {
                        "path": "src/existing.py",
                        "operation_type": "MODIFY_FILE",
                        "expected_blob_sha": b2,
                        "proposed_content": "def verify_token():\n    return 'fixed'\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert draft_s2.status_code == 201
        draft_s2_id = uuid.UUID(draft_s2.json()["id"])

        # 4. Concurrency race: Repository sync finalizer FOR UPDATE vs submit_proposal
        c3 = "c3" + "0" * 38
        b3 = "d3" + "0" * 38
        barrier = threading.Barrier(2)

        def _sync_step5() -> None:
            with factory() as db:
                barrier.wait(timeout=10)
                repo_row = db.scalar(
                    select(Repository)
                    .where(
                        Repository.organization_id == org_id,
                        Repository.project_id == proj_id,
                        Repository.id == repo_id,
                    )
                    .with_for_update()
                )
                assert repo_row is not None
                db.execute(
                    update(DocumentVersion)
                    .where(
                        DocumentVersion.document_id == doc_id,
                        DocumentVersion.is_current.is_(True),
                    )
                    .values(is_current=False)
                )
                db.flush()
                ver3 = DocumentVersion(
                    organization_id=org_id,
                    project_id=proj_id,
                    document_id=doc_id,
                    version_number=3,
                    content_hash="8" * 64,
                    git_blob_sha=b3,
                    commit_sha=c3,
                    content_text="def verify_token():\n    return 'v3'\n",
                    size_bytes=37,
                    line_count=2,
                    is_current=True,
                )
                db.add(ver3)
                db.flush()
                OSKERepository(db).record_snapshot_with_manifest(
                    organization_id=org_id,
                    project_id=proj_id,
                    repository_id=repo_id,
                    branch_name="main",
                    commit_sha=c3,
                    tree_sha="e3" + "0" * 38,
                    status=RepositorySnapshotStatus.COMPLETE,
                    expected_file_count=1,
                    manifest_entries=[
                        SnapshotManifestEntryInput(
                            document_id=doc_id,
                            document_version_id=ver3.id,
                            file_path="src/existing.py",
                            git_blob_sha=b3,
                            language="python",
                        )
                    ],
                )
                db.commit()
            invalidate_superseded_proposals_best_effort(
                factory,
                settings=settings,
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                default_branch="main",
                commit_sha=c3,
            )

        def _race_submit() -> str:
            with factory() as db:
                org_row = db.get(Organization, org_id)
                user_row = db.get(User, owner_id)
                assert org_row and user_row
                barrier.wait(timeout=10)
                try:
                    submitted = ApprovalService(db=db, settings=settings).submit_proposal(
                        organization=org_row,
                        project_id=proj_id,
                        proposal_id=draft_s2_id,
                        actor=user_row,
                        payload=ActionProposalSubmitRequest(),
                    )
                    return f"submitted:{submitted.status}"
                except ApprovalConflictError:
                    return "rejected:outdated"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_sync = pool.submit(_sync_step5)
            f_sub = pool.submit(_race_submit)
            f_sync.result()
            race_outcome = f_sub.result()

        # Either S3 won lock first (submit rejected 409) OR submit won -> sync marked STALE!
        with factory() as db:
            final_prop = db.get(ActionProposal, draft_s2_id)
            assert final_prop is not None
            if race_outcome == "rejected:outdated":
                assert final_prop.status == "DRAFT"
            else:
                assert race_outcome == "submitted:PENDING_APPROVAL"
                assert final_prop.status == "STALE"


def test_staleness_detection_branch_provenance_and_matrix(db_engine: Engine) -> None:
    """Exercise all staleness edge cases directly against PostgreSQL snapshots."""
    settings = _test_settings()
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client:
        owner_reg = _register_user(owner_client, email=f"stale-own-{suffix}@example.com")
        admin_reg = _register_user(admin_client, email=f"stale-adm-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )

        seeded = _seed_project_repo_snapshot_and_investigation(
            db_engine, org_id=org_id, owner_id=owner_id, suffix=suffix
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap1_id = seeded["snapshot_id"]
        doc_id = seeded["doc_id"]
        ver1_id = seeded["version_id"]
        c1 = seeded["commit_sha"]
        b1 = seeded["blob_sha"]
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        def _submit_prop(title: str, ops: list[dict[str, object]]) -> dict[str, object]:
            cr = owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap1_id),
                    "action_type": ops[0]["operation_type"],
                    "title": title,
                    "description": "Staleness test matrix",
                    "target_branch": "main",
                    "base_commit_sha": c1,
                    "file_operations": ops,
                },
                headers=_csrf_headers(owner_client),
            )
            assert cr.status_code == 201, cr.text
            sub = owner_client.post(
                f"{base_url}/{cr.json()['id']}/submit",
                json={},
                headers=_csrf_headers(owner_client),
            )
            assert sub.status_code == 200, sub.text
            return sub.json()

        # Submit 4 proposals while S1 is latest:
        # (A) MODIFY existing.py (to test created_at <= submitted_at bypass removal)
        p_pre_submit = _submit_prop(
            "Pre-submit timestamp drift",
            [
                {
                    "path": "src/existing.py",
                    "operation_type": "MODIFY_FILE",
                    "expected_blob_sha": b1,
                    "proposed_content": "def verify_token():\n    return False\n",
                }
            ],
        )
        # (B) DELETE existing.py
        p_deleted = _submit_prop(
            "Delete file later deleted",
            [
                {
                    "path": "src/existing.py",
                    "operation_type": "DELETE_FILE",
                    "expected_blob_sha": b1,
                }
            ],
        )
        # (C) CREATE src/new_target.py
        p_create_collides = _submit_prop(
            "Create file created later",
            [
                {
                    "path": "src/new_target.py",
                    "operation_type": "CREATE_FILE",
                    "proposed_content": "NEW = 1\n",
                }
            ],
        )
        # (D) CREATE src/untouched.py (unrelated files changing should NOT mark stale!)
        p_unrelated_safe = _submit_prop(
            "Create unrelated path",
            [
                {
                    "path": "src/untouched.py",
                    "operation_type": "CREATE_FILE",
                    "proposed_content": "SAFE = True\n",
                }
            ],
        )

        # Case 1: Unrelated file changed in S2 (existing.py kept; new_target absent)
        with factory() as db:
            unrel_doc = Document(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                source_type=DocumentSourceType.REPO_FILE.value,
                title="unrelated.py",
                file_path="src/unrelated.py",
                mime_type="text/x-python",
                language="python",
                raw_file_sha256=None,
                status=DocumentStatus.INDEXED.value,
            )
            db.add(unrel_doc)
            db.flush()
            unrel_ver = DocumentVersion(
                organization_id=org_id,
                project_id=proj_id,
                document_id=unrel_doc.id,
                version_number=1,
                content_hash="7" * 64,
                git_blob_sha="f1" + "0" * 38,
                commit_sha="c2" + "1" * 38,
                content_text="U = 1\n",
                size_bytes=6,
                line_count=1,
                is_current=True,
            )
            db.add(unrel_ver)
            db.flush()
            snap_unrel = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                branch_name="main",
                commit_sha="c2" + "1" * 38,
                tree_sha="t2" + "1" * 38,
                status=RepositorySnapshotStatus.COMPLETE,
                expected_file_count=2,
                manifest_entries=[
                    SnapshotManifestEntryInput(
                        document_id=doc_id,
                        document_version_id=ver1_id,
                        file_path="src/existing.py",
                        git_blob_sha=b1,
                        language="python",
                    ),
                    SnapshotManifestEntryInput(
                        document_id=unrel_doc.id,
                        document_version_id=unrel_ver.id,
                        file_path="src/unrelated.py",
                        git_blob_sha="f1" + "0" * 38,
                        language="python",
                    ),
                ],
            )
            snap_unrel_id = snap_unrel.id
            db.commit()

        # p_unrelated_safe reports OUTDATED freshness yet baseline_eligible=True and approves!
        unrel_detail = owner_client.get(f"{base_url}/{p_unrelated_safe['id']}").json()
        assert unrel_detail["snapshot_freshness"] == "OUTDATED"
        assert unrel_detail["baseline_eligible"] is True
        assert (
            admin_client.post(
                f"{base_url}/{p_unrelated_safe['id']}/approve",
                json={"expected_payload_sha256": p_unrelated_safe["payload_sha256"]},
                headers=_csrf_headers(admin_client),
            ).status_code
            == 200
        )

        # Case 2: Relevant file changed in S3 with created_at <= submitted_at (still STALE!)
        with factory() as db:
            db.execute(
                update(DocumentVersion)
                .where(
                    DocumentVersion.document_id == doc_id,
                    DocumentVersion.is_current.is_(True),
                )
                .values(is_current=False)
            )
            db.flush()
            ver_mod = DocumentVersion(
                organization_id=org_id,
                project_id=proj_id,
                document_id=doc_id,
                version_number=2,
                content_hash="6" * 64,
                git_blob_sha="e9" + "0" * 38,
                commit_sha="c3" + "1" * 38,
                content_text="def verify_token():\n    return 'changed'\n",
                size_bytes=40,
                line_count=2,
                is_current=True,
            )
            db.add(ver_mod)
            db.flush()
            snap_mod = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                branch_name="main",
                commit_sha="c3" + "1" * 38,
                tree_sha="t3" + "1" * 38,
                status=RepositorySnapshotStatus.COMPLETE,
                expected_file_count=1,
                manifest_entries=[
                    SnapshotManifestEntryInput(
                        document_id=doc_id,
                        document_version_id=ver_mod.id,
                        file_path="src/existing.py",
                        git_blob_sha="e9" + "0" * 38,
                        language="python",
                    )
                ],
            )
            # Make S3 newer than S1/S2 while STILL earlier than p_pre_submit.submitted_at
            # (proves legacy created_at <= submitted_at bypass is gone)
            p_row = db.get(ActionProposal, uuid.UUID(p_pre_submit["id"]))
            s1_ts = db.get(RepositorySnapshot, snap1_id)
            s2_ts = db.get(RepositorySnapshot, snap_unrel_id)
            assert p_row is not None and p_row.submitted_at is not None
            assert s1_ts is not None and s2_ts is not None
            s1_ts.created_at = p_row.submitted_at - timedelta(minutes=10)
            s2_ts.created_at = p_row.submitted_at - timedelta(minutes=8)
            snap_mod.created_at = p_row.submitted_at - timedelta(minutes=5)
            db.commit()

        assert (
            admin_client.post(
                f"{base_url}/{p_pre_submit['id']}/approve",
                json={"expected_payload_sha256": p_pre_submit["payload_sha256"]},
                headers=_csrf_headers(admin_client),
            ).status_code
            == 409
        )
        assert owner_client.get(f"{base_url}/{p_pre_submit['id']}").json()["status"] == "STALE"

        # Case 3 & 4: Target file deleted AND CREATE_FILE path created in S4 -> both STALE
        with factory() as db:
            tgt_doc = Document(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                source_type=DocumentSourceType.REPO_FILE.value,
                title="new_target.py",
                file_path="src/new_target.py",
                mime_type="text/x-python",
                language="python",
                raw_file_sha256=None,
                status=DocumentStatus.INDEXED.value,
            )
            db.add(tgt_doc)
            db.flush()
            tgt_ver = DocumentVersion(
                organization_id=org_id,
                project_id=proj_id,
                document_id=tgt_doc.id,
                version_number=1,
                content_hash="5" * 64,
                git_blob_sha="aa" + "0" * 38,
                commit_sha="c4" + "1" * 38,
                content_text="NEW = 9\n",
                size_bytes=8,
                line_count=1,
                is_current=True,
            )
            db.add(tgt_ver)
            db.flush()
            snap_del_and_create = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                branch_name="main",
                commit_sha="c4" + "1" * 38,
                tree_sha="t4" + "1" * 38,
                status=RepositorySnapshotStatus.COMPLETE,
                expected_file_count=1,
                manifest_entries=[
                    SnapshotManifestEntryInput(
                        document_id=tgt_doc.id,
                        document_version_id=tgt_ver.id,
                        file_path="src/new_target.py",
                        git_blob_sha="aa" + "0" * 38,
                        language="python",
                    )
                ],
            )
            # Ensure snap_del_and_create is strictly newest
            snap_del_and_create.created_at = datetime.now(UTC) + timedelta(seconds=5)
            snap_mod_id = snap_mod.id
            snap_del_create_id = snap_del_and_create.id
            db.commit()

        assert (
            admin_client.post(
                f"{base_url}/{p_deleted['id']}/approve",
                json={"expected_payload_sha256": p_deleted["payload_sha256"]},
                headers=_csrf_headers(admin_client),
            ).status_code
            == 409
        )
        assert owner_client.get(f"{base_url}/{p_deleted['id']}").json()["status"] == "STALE"

        assert (
            admin_client.post(
                f"{base_url}/{p_create_collides['id']}/approve",
                json={"expected_payload_sha256": p_create_collides["payload_sha256"]},
                headers=_csrf_headers(admin_client),
            ).status_code
            == 409
        )
        assert owner_client.get(f"{base_url}/{p_create_collides['id']}").json()["status"] == "STALE"

        # Case 5-7: Fail closed for missing latest, branch mismatch, & commit mismatch
        with factory() as db:
            svc = ApprovalService(db=db, settings=settings)
            org_row = db.get(Organization, org_id)
            assert org_row is not None

            # Use a fresh pending proposal for direct _detect_staleness_reason matrix verification
            p_check = db.get(ActionProposal, uuid.UUID(p_unrelated_safe["id"]))
            assert p_check is not None

            # (a) Missing latest complete snapshot on branch -> fails closed!
            for sid in (snap1_id, snap_unrel_id, snap_mod_id, snap_del_create_id):
                srow = db.get(RepositorySnapshot, sid)
                assert srow is not None
                srow.status = RepositorySnapshotStatus.INCOMPLETE.value
            db.flush()
            reason_missing = svc._detect_staleness_reason(p_check)
            assert reason_missing is not None
            assert (
                "incomplete" in reason_missing.lower()
                or "no verified complete" in reason_missing.lower()
            )

            # Restore S1 complete -> verify missing latest on other branch fails closed
            s1_row = db.get(RepositorySnapshot, snap1_id)
            assert s1_row is not None
            s1_row.status = RepositorySnapshotStatus.COMPLETE.value
            s1_row.branch_name = "develop"
            db.flush()
            reason_branch_mismatch = svc._detect_staleness_reason(p_check)
            assert reason_branch_mismatch is not None and "branch" in reason_branch_mismatch.lower()

            # Restore S1 branch='main', tamper base commit comparison -> fail closed
            s1_row.branch_name = "main"
            s1_row.commit_sha = "f" * 40
            db.flush()
            reason_commit_mismatch = svc._detect_staleness_reason(p_check)
            assert (
                reason_commit_mismatch is not None
                and "commit sha" in reason_commit_mismatch.lower()
            )
            db.rollback()


def test_incomplete_newer_snapshot_rejection_and_sync_recovery(db_engine: Engine) -> None:
    """Verify newer INCOMPLETE snapshots fail closed across APIs and sync finalization."""
    factory = _session_factory(db_engine)
    suffix = uuid.uuid4().hex[:8]
    priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = priv_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    settings = _test_settings(
        github_app_id="999333",
        github_app_slug="opspilot-m13-sync",
        github_app_client_id="Iv1.m13sync",
        github_app_client_secret="m13-secret",
        github_app_private_key=priv_pem,
        integration_encryption_key="v1:"
        + base64.urlsafe_b64encode(b"opspilot-m13-sync-key-32-bytes!!").decode("ascii"),
    )
    Redis(
        host=settings.redis_host, port=settings.redis_port, db=15, decode_responses=True
    ).flushdb()

    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client:
        owner_reg = _register_user(owner_client, email=f"m13-own-{suffix}@example.com")
        admin_reg = _register_user(admin_client, email=f"m13-adm-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )

        # Sync 1 COMPLETE, sync 2 INCOMPLETE, sync 3 COMPLETE via RepositorySyncExecutor
        with factory() as db:
            proj = Project(organization_id=org_id, name=f"M13 {suffix}", slug=f"m13-{suffix}")
            db.add(proj)
            db.flush()
            integ = Integration(
                organization_id=org_id,
                provider=IntegrationProvider.GITHUB.value,
                installation_id=770000 + abs(hash(suffix)) % 90000,
                external_account_id=880000,
                external_account_login="acme",
                external_account_type="Organization",
                repository_selection="all",
                status=IntegrationStatus.ACTIVE.value,
            )
            db.add(integ)
            db.flush()
            repo = Repository(
                organization_id=org_id,
                project_id=proj.id,
                integration_id=integ.id,
                connected_by_user_id=owner_id,
                github_repo_id=abs(hash(f"m13-{suffix}")) % 1_000_000_000 + 30_000,
                owner_name="acme",
                repo_name=f"m13-repo-{suffix}",
                full_name=f"acme/m13-repo-{suffix}",
                default_branch="main",
                is_private=True,
                html_url=f"https://github.com/acme/m13-repo-{suffix}",
                index_status=RepositoryIndexStatus.PENDING.value,
            )
            db.add(repo)
            db.commit()
            proj_id, repo_id = proj.id, repo.id

        sync_phase = {"mode": "complete_a"}
        blob_a = "def v1():\n    return 1\n"
        blob_a_sha = "a1" + "0" * 38
        blob_b_sha = "b2" + "0" * 38
        blob_c = "def v3():\n    return 3\n"
        blob_c_sha = "c3" + "0" * 38

        def _gh_handler(req: httpx.Request) -> httpx.Response:
            path = req.url.path
            if path.endswith("/access_tokens"):
                return httpx.Response(
                    201,
                    json={"token": "ghs_m13_sync", "expires_at": "2099-01-01T00:00:00Z"},
                )
            if path.endswith("/branches/main"):
                mode = sync_phase["mode"]
                if mode == "complete_a":
                    return httpx.Response(
                        200,
                        json={
                            "commit": {
                                "sha": "a1" + "1" * 38,
                                "commit": {"tree": {"sha": "t1" + "1" * 38}},
                            }
                        },
                    )
                if mode == "incomplete_b":
                    return httpx.Response(
                        200,
                        json={
                            "commit": {
                                "sha": "b2" + "2" * 38,
                                "commit": {"tree": {"sha": "t2" + "2" * 38}},
                            }
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "commit": {
                            "sha": "c3" + "3" * 38,
                            "commit": {"tree": {"sha": "t3" + "3" * 38}},
                        }
                    },
                )
            if "/git/trees/" in path:
                tree_sha = path.rsplit("/", 1)[-1]
                mode = sync_phase["mode"]
                if mode == "complete_a":
                    entries = [
                        {
                            "path": "src/service.py",
                            "type": "blob",
                            "sha": blob_a_sha,
                            "size": len(blob_a),
                        },
                    ]
                elif mode == "incomplete_b":
                    # Second blob fails download (404), recording INCOMPLETE snapshot on commit b2
                    entries = [
                        {
                            "path": "src/service.py",
                            "type": "blob",
                            "sha": blob_a_sha,
                            "size": len(blob_a),
                        },
                        {"path": "src/broken.py", "type": "blob", "sha": blob_b_sha, "size": 30},
                    ]
                else:
                    entries = [
                        {
                            "path": "src/service.py",
                            "type": "blob",
                            "sha": blob_c_sha,
                            "size": len(blob_c),
                        },
                    ]
                return httpx.Response(
                    200, json={"sha": tree_sha, "truncated": False, "tree": entries}
                )
            if "/git/blobs/" in path:
                if path.endswith(blob_a_sha):
                    return httpx.Response(
                        200,
                        json={
                            "sha": blob_a_sha,
                            "encoding": "base64",
                            "size": len(blob_a),
                            "content": base64.b64encode(blob_a.encode("utf-8")).decode("ascii"),
                        },
                    )
                if path.endswith(blob_c_sha):
                    return httpx.Response(
                        200,
                        json={
                            "sha": blob_c_sha,
                            "encoding": "base64",
                            "size": len(blob_c),
                            "content": base64.b64encode(blob_c.encode("utf-8")).decode("ascii"),
                        },
                    )
                return httpx.Response(404, json={"message": "Blob download failure"})
            return httpx.Response(404, json={"message": "Not Found"})

        gh_client = GitHubAppClient(settings=settings, transport=httpx.MockTransport(_gh_handler))
        token_svc = GitHubTokenService(
            settings=settings,
            github_client=gh_client,
            redis_client=Redis(
                host=settings.redis_host, port=settings.redis_port, db=15, decode_responses=True
            ),
        )
        executor = RepositorySyncExecutor(
            session_factory=factory,
            settings=settings,
            github_client=gh_client,
            token_service=token_svc,
        )

        # 1. Initial sync -> Snapshot A COMPLETE
        with factory() as db:
            j1 = IngestionJobRepository(db).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                idempotency_key=f"m13-s1-{suffix}",
            )
            db.commit()
            j1_id = j1.id
        res1 = executor.execute_sync_job(org_id, j1_id, queued_via_celery=False)
        assert res1.outcome == IngestionJobStatus.COMPLETED.value
        snap_a_id = res1.snapshot_id
        assert snap_a_id is not None

        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        def _create_prop(snap: uuid.UUID, commit: str, path: str = "src/new_helper.py"):
            return owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap),
                    "action_type": "CREATE_FILE",
                    "title": f"Proposal {path}",
                    "description": "Milestone 1.3 freshness test",
                    "target_branch": "main",
                    "base_commit_sha": commit,
                    "file_operations": [
                        {
                            "path": path,
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "def helper():\n    return True\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            )

        # Create draft D1, submitted P1 (pending), and approved A1 anchored to Snapshot A
        d1_resp = _create_prop(snap_a_id, "a1" + "1" * 38, "src/d1.py")
        assert d1_resp.status_code == 201
        d1_id = uuid.UUID(d1_resp.json()["id"])

        p1_resp = _create_prop(snap_a_id, "a1" + "1" * 38, "src/p1.py")
        assert p1_resp.status_code == 201
        p1_id = uuid.UUID(p1_resp.json()["id"])
        assert (
            owner_client.post(
                f"{base_url}/{p1_id}/submit",
                json={},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 200
        )

        a1_resp = _create_prop(snap_a_id, "a1" + "1" * 38, "src/a1.py")
        assert a1_resp.status_code == 201
        a1_id = uuid.UUID(a1_resp.json()["id"])
        a1_sub = owner_client.post(
            f"{base_url}/{a1_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert a1_sub.status_code == 200
        a1_sha = a1_sub.json()["payload_sha256"]
        assert (
            admin_client.post(
                f"{base_url}/{a1_id}/approve",
                json={"expected_payload_sha256": a1_sha, "comment": "Approved on A"},
                headers=_csrf_headers(admin_client),
            ).status_code
            == 200
        )

        # 2. Second sync -> Snapshot B INCOMPLETE (newer!) via real RepositorySyncExecutor
        sync_phase["mode"] = "incomplete_b"
        with factory() as db:
            j2 = IngestionJobRepository(db).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                idempotency_key=f"m13-s2-{suffix}",
                force_sync=True,
            )
            db.commit()
            j2_id = j2.id
        res2 = executor.execute_sync_job(org_id, j2_id, queued_via_celery=False)
        assert res2.outcome == IngestionJobStatus.PARTIAL.value
        assert res2.snapshot_status == RepositorySnapshotStatus.INCOMPLETE.value
        snap_b_id = res2.snapshot_id
        assert snap_b_id is not None and snap_b_id != snap_a_id

        # Latest branch snapshot query returns B (INCOMPLETE), retrieval still finds A
        with factory() as db:
            oske = OSKERepository(db)
            latest_info = oske.get_latest_snapshot_for_branch(org_id, proj_id, repo_id, "main")
            assert latest_info is not None
            assert latest_info.snapshot_id == snap_b_id
            assert latest_info.status == RepositorySnapshotStatus.INCOMPLETE.value
            assert latest_info.commit_sha == "b2" + "2" * 38
            assert (
                oske.get_latest_snapshot(
                    org_id,
                    proj_id,
                    repo_id,
                    branch_name="main",
                    status=RepositorySnapshotStatus.COMPLETE,
                ).id
                == snap_a_id
            )

        # Incomplete sync invalidates both P1 (PENDING_APPROVAL) and A1 (APPROVED) to STALE
        p1_after_b = owner_client.get(f"{base_url}/{p1_id}").json()
        assert p1_after_b["status"] == "STALE"
        assert p1_after_b["snapshot_freshness"] == "INCOMPLETE_NEWER"
        assert p1_after_b["baseline_eligible"] is False
        assert "incomplete" in (p1_after_b["stale_reason"] or "").lower()

        a1_after_b = owner_client.get(f"{base_url}/{a1_id}").json()
        assert a1_after_b["status"] == "STALE"
        assert a1_after_b["approved_payload_sha256"] == a1_sha
        a1_events = owner_client.get(f"{base_url}/{a1_id}/audit-events").json()["items"]
        assert [ev["event_type"] for ev in a1_events] == [
            "CREATED",
            "SUBMITTED",
            "APPROVED",
            "MARKED_STALE",
        ]

        # Draft D1 shows INCOMPLETE_NEWER and cannot be submitted (409); A & B both rejected
        d1_detail = owner_client.get(f"{base_url}/{d1_id}").json()
        assert d1_detail["snapshot_freshness"] == "INCOMPLETE_NEWER"
        assert d1_detail["baseline_eligible"] is False
        assert d1_detail["latest_branch_snapshot_commit_sha"] == "b2" + "2" * 38

        sub_d1 = owner_client.post(
            f"{base_url}/{d1_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert sub_d1.status_code == 409
        assert "incomplete" in sub_d1.json()["detail"].lower()

        new_on_a = _create_prop(snap_a_id, "a1" + "1" * 38, "src/fallback_a.py")
        assert new_on_a.status_code == 409
        assert "older complete snapshots cannot be used" in new_on_a.json()["detail"].lower()
        assert _create_prop(snap_b_id, "b2" + "2" * 38, "src/use_b.py").status_code == 409

        # Re-verify _detect_staleness_reason rejects older Snapshot A while B is INCOMPLETE
        with factory() as db:
            p1_row = db.get(ActionProposal, p1_id)
            assert p1_row is not None
            reason = ApprovalService(db=db, settings=settings)._detect_staleness_reason(p1_row)
            assert reason is not None and "incomplete" in reason.lower()

        # 3. Retry sync succeeds -> Snapshot C COMPLETE -> new proposal against C succeeds
        sync_phase["mode"] = "complete_c"
        with factory() as db:
            j3 = IngestionJobRepository(db).create_repo_sync_job(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                idempotency_key=f"m13-s3-{suffix}",
                force_sync=True,
            )
            db.commit()
            j3_id = j3.id
        res3 = executor.execute_sync_job(org_id, j3_id, queued_via_celery=False)
        assert res3.outcome == IngestionJobStatus.COMPLETED.value
        snap_c_id = res3.snapshot_id
        assert snap_c_id is not None

        prop_c = _create_prop(snap_c_id, "c3" + "3" * 38, "src/on_c.py")
        assert prop_c.status_code == 201
        prop_c_id = prop_c.json()["id"]
        sub_c = owner_client.post(
            f"{base_url}/{prop_c_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert sub_c.status_code == 200
        app_c = admin_client.post(
            f"{base_url}/{prop_c_id}/approve",
            json={"expected_payload_sha256": sub_c.json()["payload_sha256"]},
            headers=_csrf_headers(admin_client),
        )
        assert app_c.status_code == 200
        assert app_c.json()["status"] == "APPROVED"


def test_active_repo_sync_blocking_and_unrelated_job_isolation(db_engine: Engine) -> None:
    """Active REPO_SYNC blocks submit & approve (409 without STALE); unrelated jobs do not."""
    factory = _session_factory(db_engine)
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client:
        owner_reg = _register_user(owner_client, email=f"syncblk-own-{suffix}@example.com")
        admin_reg = _register_user(admin_client, email=f"syncblk-adm-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )

        seeded = _seed_project_repo_snapshot_and_investigation(
            db_engine,
            org_id=org_id,
            owner_id=owner_id,
            suffix=f"syncblk-{suffix}",
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        commit_sha = seeded["commit_sha"]
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        d_resp = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "CREATE_FILE",
                "title": "Draft blocked during sync",
                "description": "Draft",
                "target_branch": "main",
                "base_commit_sha": commit_sha,
                "file_operations": [
                    {
                        "path": "src/sync_d.py",
                        "operation_type": "CREATE_FILE",
                        "proposed_content": "x = 1\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert d_resp.status_code == 201
        d_id = d_resp.json()["id"]

        p_resp = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "CREATE_FILE",
                "title": "Pending blocked during sync",
                "description": "Pending",
                "target_branch": "main",
                "base_commit_sha": commit_sha,
                "file_operations": [
                    {
                        "path": "src/sync_p.py",
                        "operation_type": "CREATE_FILE",
                        "proposed_content": "y = 2\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert p_resp.status_code == 201
        p_id = p_resp.json()["id"]
        p_sub = owner_client.post(
            f"{base_url}/{p_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert p_sub.status_code == 200
        p_sha = p_sub.json()["payload_sha256"]

        # 1. Insert unrelated active KNOWLEDGE_INDEX job -> must NOT block submit or approve
        with factory() as db:
            ki_job = IngestionJob(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                job_type=IngestionJobType.KNOWLEDGE_INDEX.value,
                status=IngestionJobStatus.RUNNING.value,
                idempotency_key=f"ki-{suffix}",
            )
            db.add(ki_job)
            db.commit()

        d_check = owner_client.get(f"{base_url}/{d_id}").json()
        assert d_check["snapshot_freshness"] == "CURRENT"
        assert d_check["baseline_eligible"] is True

        # 2. Insert QUEUED REPO_SYNC job -> submit and approve return 409; proposal stays non-STALE
        with factory() as db:
            sync_job = IngestionJob(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                job_type=IngestionJobType.REPO_SYNC.value,
                status=IngestionJobStatus.QUEUED.value,
                idempotency_key=f"rs-{suffix}",
            )
            db.add(sync_job)
            db.commit()
            sync_job_id = sync_job.id

        for job_status in (IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value):
            with factory() as db:
                row = db.get(IngestionJob, sync_job_id)
                assert row is not None
                row.status = job_status
                db.commit()

            p_detail = owner_client.get(f"{base_url}/{p_id}").json()
            assert p_detail["snapshot_freshness"] == "SYNC_INPROGRESS"
            assert p_detail["baseline_eligible"] is False

            sub_blocked = owner_client.post(
                f"{base_url}/{d_id}/submit",
                json={},
                headers=_csrf_headers(owner_client),
            )
            assert sub_blocked.status_code == 409
            assert "synchronization" in sub_blocked.json()["detail"].lower()
            assert owner_client.get(f"{base_url}/{d_id}").json()["status"] == "DRAFT"

            app_blocked = admin_client.post(
                f"{base_url}/{p_id}/approve",
                json={"expected_payload_sha256": p_sha},
                headers=_csrf_headers(admin_client),
            )
            assert app_blocked.status_code == 409
            assert "synchronization" in app_blocked.json()["detail"].lower()
            # Must NOT mark a valid proposal STALE just because sync was running!
            assert owner_client.get(f"{base_url}/{p_id}").json()["status"] == "PENDING_APPROVAL"

            with factory() as db:
                p_row = db.get(ActionProposal, uuid.UUID(p_id))
                assert p_row is not None
                with pytest.raises(ApprovalSyncInProgressError):
                    ApprovalService(db=db, settings=settings)._detect_staleness_reason(p_row)

            assert (
                invalidate_superseded_proposals_best_effort(
                    factory,
                    settings=settings,
                    organization_id=org_id,
                    project_id=proj_id,
                    repository_id=repo_id,
                    default_branch="main",
                    commit_sha=str(commit_sha),
                )
                == 0
            )
            assert owner_client.get(f"{base_url}/{p_id}").json()["status"] == "PENDING_APPROVAL"

        # 3. Complete REPO_SYNC -> freshness returns CURRENT and submit + approve succeed
        with factory() as db:
            row = db.get(IngestionJob, sync_job_id)
            assert row is not None
            row.status = IngestionJobStatus.COMPLETED.value
            row.completed_at = datetime.now(UTC)
            db.commit()

        d_sub = owner_client.post(
            f"{base_url}/{d_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert d_sub.status_code == 200
        app_ok = admin_client.post(
            f"{base_url}/{p_id}/approve",
            json={"expected_payload_sha256": p_sha, "comment": "Approved after sync"},
            headers=_csrf_headers(admin_client),
        )
        assert app_ok.status_code == 200
        assert app_ok.json()["status"] == "APPROVED"


def test_concurrent_sync_finalization_incomplete_vs_approval(db_engine: Engine) -> None:
    """Serialize REPO_SYNC recording INCOMPLETE snapshot against concurrent proposal approval."""
    factory = _session_factory(db_engine)
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client:
        owner_reg = _register_user(owner_client, email=f"conc13-own-{suffix}@example.com")
        admin_reg = _register_user(admin_client, email=f"conc13-adm-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        admin_id = uuid.UUID(admin_reg["id"])
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )

        seeded = _seed_project_repo_snapshot_and_investigation(
            db_engine,
            org_id=org_id,
            owner_id=owner_id,
            suffix=f"conc13-{suffix}",
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        commit_sha = seeded["commit_sha"]
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        created = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "CREATE_FILE",
                "title": "Race INCOMPLETE vs approve",
                "description": "Concurrent lock serialization",
                "target_branch": "main",
                "base_commit_sha": commit_sha,
                "file_operations": [
                    {
                        "path": "src/race_inc.py",
                        "operation_type": "CREATE_FILE",
                        "proposed_content": "z = 9\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert created.status_code == 201
        prop_id = uuid.UUID(created.json()["id"])
        sub_resp = owner_client.post(
            f"{base_url}/{prop_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert sub_resp.status_code == 200
        payload_sha = sub_resp.json()["payload_sha256"]

        barrier = threading.Barrier(2)

        def _sync_incomplete_finalizer() -> None:
            with factory() as db:
                barrier.wait(timeout=10)
                repo_row = db.scalar(
                    select(Repository)
                    .where(
                        Repository.organization_id == org_id,
                        Repository.project_id == proj_id,
                        Repository.id == repo_id,
                    )
                    .with_for_update()
                )
                assert repo_row is not None
                OSKERepository(db).record_snapshot_with_manifest(
                    organization_id=org_id,
                    project_id=proj_id,
                    repository_id=repo_id,
                    branch_name="main",
                    commit_sha="d4" + "4" * 38,
                    tree_sha="e4" + "4" * 38,
                    status=RepositorySnapshotStatus.INCOMPLETE,
                    expected_file_count=2,
                    manifest_entries=[],
                )
                db.commit()
            invalidate_superseded_proposals_best_effort(
                factory,
                settings=settings,
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                default_branch="main",
                commit_sha="d4" + "4" * 38,
            )

        def _concurrent_approve() -> str:
            with factory() as db:
                org_row = db.get(Organization, org_id)
                adm_row = db.get(User, admin_id)
                assert org_row and adm_row
                barrier.wait(timeout=10)
                try:
                    approved = ApprovalService(db=db, settings=settings).approve_proposal(
                        organization=org_row,
                        project_id=proj_id,
                        proposal_id=prop_id,
                        actor=adm_row,
                        payload=ActionProposalDecisionRequest(expected_payload_sha256=payload_sha),
                    )
                    return f"approved:{approved.status}"
                except ApprovalConflictError:
                    return "rejected:conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_sync_incomplete_finalizer)
            f2 = pool.submit(_concurrent_approve)
            f1.result()
            approve_outcome = f2.result()

        assert approve_outcome in {"approved:APPROVED", "rejected:conflict"}
        final_detail = owner_client.get(f"{base_url}/{prop_id}").json()
        assert final_detail["status"] == "STALE"
        assert "incomplete" in (final_detail["stale_reason"] or "").lower()


class _StubCelery:
    """Minimal in-memory Celery double recording send_task invocations post-commit."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def send_task(
        self,
        name: str,
        *,
        kwargs: dict[str, object] | None = None,
        task_id: str | None = None,
        queue: str | None = None,
    ) -> None:
        self.calls.append(
            {"name": name, "kwargs": kwargs or {}, "task_id": task_id, "queue": queue}
        )


def _seed_active_github_repo(
    db_engine: Engine,
    *,
    org_id: uuid.UUID,
    owner_id: uuid.UUID,
    suffix: str,
) -> dict[str, uuid.UUID | str]:
    """Create a project, active GitHub integration, repo, and COMPLETE main snapshot."""
    factory = _session_factory(db_engine)
    c_sha = "1a" + "0" * 38
    b_sha = "2b" + "0" * 38
    with factory() as db:
        proj = Project(organization_id=org_id, name=f"M14 {suffix}", slug=f"m14-{suffix}")
        db.add(proj)
        db.flush()
        integ = Integration(
            organization_id=org_id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=660000 + abs(hash(suffix)) % 90000,
            external_account_id=770000,
            external_account_login="acme",
            external_account_type="Organization",
            repository_selection="all",
            status=IntegrationStatus.ACTIVE.value,
        )
        db.add(integ)
        db.flush()
        repo = Repository(
            organization_id=org_id,
            project_id=proj.id,
            integration_id=integ.id,
            connected_by_user_id=owner_id,
            github_repo_id=abs(hash(f"m14-{suffix}")) % 1_000_000_000 + 40_000,
            owner_name="acme",
            repo_name=f"m14-repo-{suffix}",
            full_name=f"acme/m14-repo-{suffix}",
            default_branch="main",
            is_private=True,
            html_url=f"https://github.com/acme/m14-repo-{suffix}",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()
        snap = OSKERepository(db).record_snapshot_with_manifest(
            organization_id=org_id,
            project_id=proj.id,
            repository_id=repo.id,
            branch_name="main",
            commit_sha=c_sha,
            tree_sha="3c" + "0" * 38,
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=0,
            manifest_entries=[],
        )
        db.commit()
        return {
            "project_id": proj.id,
            "integration_id": integ.id,
            "repo_id": repo.id,
            "snapshot_id": snap.id,
            "commit_sha": c_sha,
            "blob_sha": b_sha,
        }


def test_concurrent_sync_trigger_vs_proposal_submission(db_engine: Engine) -> None:
    """Submission holding Repository lock forces concurrent sync trigger to wait cleanly."""
    factory = _session_factory(db_engine)
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)

    with owner_client:
        owner_reg = _register_user(owner_client, email=f"m14-sub-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        seeded = _seed_active_github_repo(
            db_engine, org_id=org_id, owner_id=owner_id, suffix=suffix
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        commit_sha = str(seeded["commit_sha"])
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        d1_id = uuid.UUID(
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_id),
                    "action_type": "CREATE_FILE",
                    "title": "M14 concurrent submit",
                    "description": "Locks repo before sync trigger",
                    "target_branch": "main",
                    "base_commit_sha": commit_sha,
                    "file_operations": [
                        {
                            "path": "src/m14_sub.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "a = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).json()["id"]
        )
        d2_id = uuid.UUID(
            owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_id),
                    "action_type": "CREATE_FILE",
                    "title": "M14 post-sync blocked draft",
                    "description": "Blocked once sync job commits",
                    "target_branch": "main",
                    "base_commit_sha": commit_sha,
                    "file_operations": [
                        {
                            "path": "src/m14_sub2.py",
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "b = 2\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            ).json()["id"]
        )

        submit_holding_lock = threading.Event()
        timestamps: dict[str, float] = {}
        stub_celery = _StubCelery()

        def _submit_worker() -> str:
            with factory() as db:
                org_row = db.get(Organization, org_id)
                usr_row = db.get(User, owner_id)
                assert org_row and usr_row
                svc = ApprovalService(db=db, settings=settings)
                orig_check = svc._check_active_repo_sync

                def _paused_check(**kwargs):
                    # Signal trigger thread while holding real PostgreSQL Repository FOR UPDATE.
                    submit_holding_lock.set()
                    time.sleep(0.25)
                    return orig_check(**kwargs)

                svc._check_active_repo_sync = _paused_check  # type: ignore[method-assign]
                res = svc.submit_proposal(
                    organization=org_row,
                    project_id=proj_id,
                    proposal_id=d1_id,
                    actor=usr_row,
                    payload=ActionProposalSubmitRequest(),
                )
                timestamps["submit_committed"] = time.monotonic()
                return res.status

        def _sync_trigger_worker() -> str:
            assert submit_holding_lock.wait(timeout=10)
            with factory() as db:
                org_row = db.get(Organization, org_id)
                assert org_row
                gh = GitHubAppClient(settings=settings)
                tok = GitHubTokenService(
                    settings=settings,
                    github_client=gh,
                    redis_client=Redis(
                        host=settings.redis_host,
                        port=settings.redis_port,
                        db=15,
                        decode_responses=True,
                    ),
                )
                sync_svc = RepositorySyncService(
                    db,
                    settings,
                    gh,
                    tok,
                    celery_client=stub_celery,  # type: ignore[arg-type]
                )
                job = sync_svc.trigger_repository_sync(
                    org_row,
                    proj_id,
                    repo_id,
                    actor_user_id=owner_id,
                )
                timestamps["trigger_committed"] = time.monotonic()
                return job.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_sub = pool.submit(_submit_worker)
            f_trig = pool.submit(_sync_trigger_worker)
            sub_status = f_sub.result()
            trig_status = f_trig.result()

        assert sub_status == "PENDING_APPROVAL"
        assert trig_status == "queued"
        assert timestamps["trigger_committed"] >= timestamps["submit_committed"]
        assert len(stub_celery.calls) == 1
        assert owner_client.get(f"{base_url}/{d1_id}").json()["status"] == "PENDING_APPROVAL"

        # Subsequent submission on d2 sees committed QUEUED job and returns 409 without STALE.
        sub2 = owner_client.post(
            f"{base_url}/{d2_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert sub2.status_code == 409
        assert owner_client.get(f"{base_url}/{d2_id}").json()["status"] == "DRAFT"


def test_concurrent_sync_trigger_vs_proposal_approval(db_engine: Engine) -> None:
    """Serialize approval and sync trigger in both lock-first orders using PostgreSQL."""
    factory = _session_factory(db_engine)
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client:
        owner_reg = _register_user(owner_client, email=f"m14-app-o-{suffix}@example.com")
        admin_reg = _register_user(admin_client, email=f"m14-app-a-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        admin_id = uuid.UUID(admin_reg["id"])
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )
        seeded = _seed_active_github_repo(
            db_engine, org_id=org_id, owner_id=owner_id, suffix=suffix
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        commit_sha = str(seeded["commit_sha"])
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        def _make_pending(path: str) -> tuple[uuid.UUID, str]:
            created = owner_client.post(
                base_url,
                json={
                    "repository_id": str(repo_id),
                    "source_snapshot_id": str(snap_id),
                    "action_type": "CREATE_FILE",
                    "title": f"M14 {path}",
                    "description": "Approval vs trigger serialization",
                    "target_branch": "main",
                    "base_commit_sha": commit_sha,
                    "file_operations": [
                        {
                            "path": path,
                            "operation_type": "CREATE_FILE",
                            "proposed_content": "v = 1\n",
                        }
                    ],
                },
                headers=_csrf_headers(owner_client),
            )
            assert created.status_code == 201
            pid = uuid.UUID(created.json()["id"])
            sub = owner_client.post(
                f"{base_url}/{pid}/submit",
                json={},
                headers=_csrf_headers(owner_client),
            )
            assert sub.status_code == 200
            return pid, sub.json()["payload_sha256"]

        p1_id, p1_sha = _make_pending("src/m14_dir1.py")
        p2_id, p2_sha = _make_pending("src/m14_dir2.py")

        # Direction 1: Approval acquires Repository lock first; sync trigger waits cleanly.
        app_holding = threading.Event()
        dir1_ts: dict[str, float] = {}
        stub_celery = _StubCelery()

        def _dir1_approve() -> str:
            with factory() as db:
                org_row = db.get(Organization, org_id)
                adm_row = db.get(User, admin_id)
                assert org_row and adm_row
                svc = ApprovalService(db=db, settings=settings)
                orig_check = svc._check_active_repo_sync

                def _paused_check(**kwargs):
                    app_holding.set()
                    time.sleep(0.25)
                    return orig_check(**kwargs)

                svc._check_active_repo_sync = _paused_check  # type: ignore[method-assign]
                res = svc.approve_proposal(
                    organization=org_row,
                    project_id=proj_id,
                    proposal_id=p1_id,
                    actor=adm_row,
                    payload=ActionProposalDecisionRequest(expected_payload_sha256=p1_sha),
                )
                dir1_ts["approve_committed"] = time.monotonic()
                return res.status

        def _dir1_trigger() -> uuid.UUID:
            assert app_holding.wait(timeout=10)
            with factory() as db:
                org_row = db.get(Organization, org_id)
                assert org_row
                gh = GitHubAppClient(settings=settings)
                tok = GitHubTokenService(
                    settings=settings,
                    github_client=gh,
                    redis_client=Redis(
                        host=settings.redis_host,
                        port=settings.redis_port,
                        db=15,
                        decode_responses=True,
                    ),
                )
                job = RepositorySyncService(
                    db,
                    settings,
                    gh,
                    tok,
                    celery_client=stub_celery,  # type: ignore[arg-type]
                ).trigger_repository_sync(org_row, proj_id, repo_id, actor_user_id=owner_id)
                dir1_ts["trigger_committed"] = time.monotonic()
                return job.id

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_app = pool.submit(_dir1_approve)
            f_trig = pool.submit(_dir1_trigger)
            assert f_app.result() == "APPROVED"
            job1_id = f_trig.result()

        assert dir1_ts["trigger_committed"] >= dir1_ts["approve_committed"]

        # Clean job1 to completed before testing Direction 2.
        with factory() as db:
            jrow = db.get(IngestionJob, job1_id)
            assert jrow is not None
            jrow.status = IngestionJobStatus.COMPLETED.value
            jrow.completed_at = datetime.now(UTC)
            db.commit()

        # Direction 2: Sync trigger holds Repository lock before commit; approval waits on QUEUED.
        trig_holding = threading.Event()
        dir2_ts: dict[str, float] = {}

        def _dir2_trigger() -> str:
            with factory() as db:
                org_row = db.get(Organization, org_id)
                assert org_row
                gh = GitHubAppClient(settings=settings)
                tok = GitHubTokenService(
                    settings=settings,
                    github_client=gh,
                    redis_client=Redis(
                        host=settings.redis_host,
                        port=settings.redis_port,
                        db=15,
                        decode_responses=True,
                    ),
                )
                sync_svc = RepositorySyncService(
                    db,
                    settings,
                    gh,
                    tok,
                    celery_client=stub_celery,  # type: ignore[arg-type]
                )
                orig_create = sync_svc._jobs.create_repo_sync_job
                orig_commit = db.commit

                def _timed_commit() -> None:
                    orig_commit()
                    if "trigger_committed" not in dir2_ts:
                        dir2_ts["trigger_committed"] = time.monotonic()

                def _paused_create(**kwargs):
                    created_job = orig_create(**kwargs)
                    # Signal approval thread while Repository FOR UPDATE lock is held pre-commit.
                    trig_holding.set()
                    time.sleep(0.25)
                    return created_job

                db.commit = _timed_commit  # type: ignore[method-assign]
                sync_svc._jobs.create_repo_sync_job = _paused_create  # type: ignore[method-assign]
                job = sync_svc.trigger_repository_sync(
                    org_row, proj_id, repo_id, actor_user_id=owner_id
                )
                return job.status

        def _dir2_approve() -> str:
            assert trig_holding.wait(timeout=10)
            with factory() as db:
                org_row = db.get(Organization, org_id)
                adm_row = db.get(User, admin_id)
                assert org_row and adm_row
                try:
                    ApprovalService(db=db, settings=settings).approve_proposal(
                        organization=org_row,
                        project_id=proj_id,
                        proposal_id=p2_id,
                        actor=adm_row,
                        payload=ActionProposalDecisionRequest(expected_payload_sha256=p2_sha),
                    )
                    return "unexpected_approved"
                except ApprovalSyncInProgressError:
                    dir2_ts["approve_rejected"] = time.monotonic()
                    return "rejected:sync_inprogress"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f2_trig = pool.submit(_dir2_trigger)
            f2_app = pool.submit(_dir2_approve)
            assert f2_trig.result() == "queued"
            assert f2_app.result() == "rejected:sync_inprogress"

        assert dir2_ts["approve_rejected"] >= dir2_ts["trigger_committed"]
        # Proposal remains PENDING_APPROVAL (not falsely marked STALE) while sync runs.
        assert owner_client.get(f"{base_url}/{p2_id}").json()["status"] == "PENDING_APPROVAL"


def test_concurrent_sync_trigger_vs_sync_trigger(db_engine: Engine) -> None:
    """Two concurrent sync triggers serialize cleanly: 1 queued job, 1 SyncConflictError."""
    factory = _session_factory(db_engine)
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)

    with owner_client:
        owner_reg = _register_user(owner_client, email=f"m14-dup-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        seeded = _seed_active_github_repo(
            db_engine, org_id=org_id, owner_id=owner_id, suffix=suffix
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]

        barrier = threading.Barrier(2)
        stub_celery = _StubCelery()

        def _fire_trigger() -> str:
            with factory() as db:
                org_row = db.get(Organization, org_id)
                assert org_row
                gh = GitHubAppClient(settings=settings)
                tok = GitHubTokenService(
                    settings=settings,
                    github_client=gh,
                    redis_client=Redis(
                        host=settings.redis_host,
                        port=settings.redis_port,
                        db=15,
                        decode_responses=True,
                    ),
                )
                svc = RepositorySyncService(
                    db,
                    settings,
                    gh,
                    tok,
                    celery_client=stub_celery,  # type: ignore[arg-type]
                )
                barrier.wait(timeout=10)
                try:
                    job = svc.trigger_repository_sync(
                        org_row, proj_id, repo_id, actor_user_id=owner_id
                    )
                    return f"queued:{job.id}"
                except SyncConflictError:
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = [
                f.result() for f in (pool.submit(_fire_trigger), pool.submit(_fire_trigger))
            ]

        assert outcomes.count("conflict") == 1
        assert sum(1 for item in outcomes if item.startswith("queued:")) == 1
        assert len(stub_celery.calls) == 1

        with factory() as db:
            active_jobs = db.scalars(
                select(IngestionJob).where(
                    IngestionJob.organization_id == org_id,
                    IngestionJob.repository_id == repo_id,
                    IngestionJob.job_type == IngestionJobType.REPO_SYNC.value,
                    IngestionJob.status.in_(
                        [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
                    ),
                )
            ).all()
            assert len(active_jobs) == 1


def test_concurrent_manual_retry_vs_approval(db_engine: Engine, tmp_path: Path) -> None:
    """Manual REPO_SYNC retry acquires Repository FOR UPDATE and serializes with approval."""
    factory = _session_factory(db_engine)
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client:
        owner_reg = _register_user(owner_client, email=f"m14-ret-o-{suffix}@example.com")
        admin_reg = _register_user(admin_client, email=f"m14-ret-a-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        admin_id = uuid.UUID(admin_reg["id"])
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )
        seeded = _seed_active_github_repo(
            db_engine, org_id=org_id, owner_id=owner_id, suffix=suffix
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        commit_sha = str(seeded["commit_sha"])
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        created = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "CREATE_FILE",
                "title": "M14 retry vs approval",
                "description": "Manual retry blocks concurrent approval",
                "target_branch": "main",
                "base_commit_sha": commit_sha,
                "file_operations": [
                    {
                        "path": "src/m14_retry.py",
                        "operation_type": "CREATE_FILE",
                        "proposed_content": "r = 1\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert created.status_code == 201
        prop_id = uuid.UUID(created.json()["id"])
        sub = owner_client.post(
            f"{base_url}/{prop_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert sub.status_code == 200
        payload_sha = sub.json()["payload_sha256"]

        with factory() as db:
            failed_job = IngestionJob(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                job_type=IngestionJobType.REPO_SYNC.value,
                status=IngestionJobStatus.FAILED.value,
                attempt_count=1,
                max_attempts=3,
                error_code="transient_error",
                error_message="Initial sync failed",
                idempotency_key=f"m14-ret-{suffix}",
            )
            db.add(failed_job)
            db.commit()
            failed_job_id = failed_job.id

        # Case A: Concurrent double manual retry on the same failed job -> 1 queued, 1 conflict
        barrier = threading.Barrier(2)
        storage = LocalBlobStorage(tmp_path)
        stub_celery = _StubCelery()

        def _fire_retry() -> str:
            with factory() as db:
                org_row = db.get(Organization, org_id)
                assert org_row
                svc = DocumentService(
                    db,
                    settings,
                    storage,
                    celery_client=stub_celery,  # type: ignore[arg-type]
                )
                barrier.wait(timeout=10)
                try:
                    job = svc.retry_project_ingestion_job(
                        org_row,
                        proj_id,
                        failed_job_id,
                        actor_user_id=owner_id,
                    )
                    return f"requeued:{job.status}"
                except DocumentConflictError:
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            retry_outcomes = [
                f.result() for f in (pool.submit(_fire_retry), pool.submit(_fire_retry))
            ]
        assert retry_outcomes.count("requeued:queued") == 1
        assert retry_outcomes.count("conflict") == 1

        # Reset back to FAILED so Case B tests retry holding Repository lock vs approve_proposal.
        with factory() as db:
            jrow = db.get(IngestionJob, failed_job_id)
            assert jrow is not None
            jrow.status = IngestionJobStatus.FAILED.value
            db.commit()

        retry_holding = threading.Event()
        case_b_ts: dict[str, float] = {}

        def _retry_first() -> str:
            with factory() as db:
                org_row = db.get(Organization, org_id)
                assert org_row
                svc = DocumentService(
                    db,
                    settings,
                    storage,
                    celery_client=stub_celery,  # type: ignore[arg-type]
                )
                orig_reset = svc._jobs.reset_job_for_manual_retry
                orig_commit = db.commit

                def _timed_commit() -> None:
                    orig_commit()
                    if "retry_committed" not in case_b_ts:
                        case_b_ts["retry_committed"] = time.monotonic()

                def _paused_reset(o_id, p_id, j_id):
                    res = orig_reset(o_id, p_id, j_id)
                    retry_holding.set()
                    time.sleep(0.25)
                    return res

                db.commit = _timed_commit  # type: ignore[method-assign]
                svc._jobs.reset_job_for_manual_retry = _paused_reset  # type: ignore[method-assign]
                job = svc.retry_project_ingestion_job(
                    org_row, proj_id, failed_job_id, actor_user_id=owner_id
                )
                return job.status

        def _approve_blocked() -> str:
            assert retry_holding.wait(timeout=10)
            with factory() as db:
                org_row = db.get(Organization, org_id)
                adm_row = db.get(User, admin_id)
                assert org_row and adm_row
                try:
                    ApprovalService(db=db, settings=settings).approve_proposal(
                        organization=org_row,
                        project_id=proj_id,
                        proposal_id=prop_id,
                        actor=adm_row,
                        payload=ActionProposalDecisionRequest(expected_payload_sha256=payload_sha),
                    )
                    return "unexpected_approved"
                except ApprovalSyncInProgressError:
                    case_b_ts["approve_rejected"] = time.monotonic()
                    return "rejected:sync_inprogress"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_ret = pool.submit(_retry_first)
            f_app = pool.submit(_approve_blocked)
            assert f_ret.result() == "queued"
            assert f_app.result() == "rejected:sync_inprogress"

        assert case_b_ts["approve_rejected"] >= case_b_ts["retry_committed"]
        assert owner_client.get(f"{base_url}/{prop_id}").json()["status"] == "PENDING_APPROVAL"


def test_sync_worker_step1_step5_recovery_and_approval_no_deadlock(db_engine: Engine) -> None:
    """Verify worker claim, stale recovery, finalization, and approval cause zero deadlocks."""
    factory = _session_factory(db_engine)
    settings = _test_settings()
    suffix = uuid.uuid4().hex[:8]
    owner_client = _make_client(engine=db_engine, settings=settings)
    admin_client = _make_client(engine=db_engine, settings=settings)

    with owner_client, admin_client:
        owner_reg = _register_user(owner_client, email=f"m14-wrk-o-{suffix}@example.com")
        admin_reg = _register_user(admin_client, email=f"m14-wrk-a-{suffix}@example.com")
        org_id = uuid.UUID(owner_reg["organizations"][0]["organization_id"])
        owner_id = uuid.UUID(owner_reg["id"])
        admin_id = uuid.UUID(admin_reg["id"])
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": admin_reg["email"], "role": "admin"},
                headers=_csrf_headers(owner_client),
            ).status_code
            == 201
        )
        seeded = _seed_active_github_repo(
            db_engine, org_id=org_id, owner_id=owner_id, suffix=suffix
        )
        proj_id = seeded["project_id"]
        repo_id = seeded["repo_id"]
        snap_id = seeded["snapshot_id"]
        commit_sha = str(seeded["commit_sha"])
        base_url = f"/api/v1/organizations/{org_id}/projects/{proj_id}/proposals"

        created = owner_client.post(
            base_url,
            json={
                "repository_id": str(repo_id),
                "source_snapshot_id": str(snap_id),
                "action_type": "CREATE_FILE",
                "title": "M14 worker deadlock check",
                "description": "Exhausted stale recovery + approval lock order",
                "target_branch": "main",
                "base_commit_sha": commit_sha,
                "file_operations": [
                    {
                        "path": "src/m14_worker.py",
                        "operation_type": "CREATE_FILE",
                        "proposed_content": "w = 1\n",
                    }
                ],
            },
            headers=_csrf_headers(owner_client),
        )
        assert created.status_code == 201
        prop_id = uuid.UUID(created.json()["id"])
        sub = owner_client.post(
            f"{base_url}/{prop_id}/submit",
            json={},
            headers=_csrf_headers(owner_client),
        )
        assert sub.status_code == 200
        payload_sha = sub.json()["payload_sha256"]

        # Seed a stale RUNNING REPO_SYNC job at attempt_count == max_attempts (exhausted).
        stale_time = datetime.now(UTC) - timedelta(hours=2)
        with factory() as db:
            repo_row = db.get(Repository, repo_id)
            assert repo_row is not None
            repo_row.index_status = RepositoryIndexStatus.INDEXING.value
            stale_job = IngestionJob(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                job_type=IngestionJobType.REPO_SYNC.value,
                status=IngestionJobStatus.RUNNING.value,
                attempt_count=3,
                max_attempts=3,
                started_at=stale_time,
                last_heartbeat_at=stale_time,
                idempotency_key=f"m14-stale-{suffix}",
            )
            db.add(stale_job)
            db.commit()
            stale_job_id = stale_job.id

        # Run IngestionDispatcher recovery concurrently with approval_proposal (no deadlock!).
        barrier = threading.Barrier(2)
        stub_celery = _StubCelery()

        def _run_dispatcher_recovery() -> int:
            dispatcher = IngestionDispatcher(
                session_factory=factory,
                celery_client=stub_celery,  # type: ignore[arg-type]
                settings=settings,
            )
            barrier.wait(timeout=10)
            stats = dispatcher.run_once(now=datetime.now(UTC))
            return stats.failed_exhausted

        def _run_approve_race() -> str:
            with factory() as db:
                org_row = db.get(Organization, org_id)
                adm_row = db.get(User, admin_id)
                assert org_row and adm_row
                barrier.wait(timeout=10)
                try:
                    approved = ApprovalService(db=db, settings=settings).approve_proposal(
                        organization=org_row,
                        project_id=proj_id,
                        proposal_id=prop_id,
                        actor=adm_row,
                        payload=ActionProposalDecisionRequest(expected_payload_sha256=payload_sha),
                    )
                    return approved.status
                except ApprovalSyncInProgressError:
                    return "blocked_sync"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_disp = pool.submit(_run_dispatcher_recovery)
            f_app = pool.submit(_run_approve_race)
            exhausted_count = f_disp.result()
            app_result = f_app.result()

        assert app_result in {"APPROVED", "blocked_sync"}
        # If SKIP LOCKED skipped recovery during concurrent approval, a follow-up tick finishes it.
        if exhausted_count == 0:
            dispatcher2 = IngestionDispatcher(
                session_factory=factory,
                celery_client=stub_celery,  # type: ignore[arg-type]
                settings=settings,
            )
            dispatcher2.run_once(now=datetime.now(UTC))

        with factory() as db:
            final_job = db.get(IngestionJob, stale_job_id)
            final_repo = db.get(Repository, repo_id)
            assert final_job is not None and final_job.status == IngestionJobStatus.FAILED.value
            assert (
                final_repo is not None
                and final_repo.index_status == RepositoryIndexStatus.FAILED.value
            )
            events = db.scalars(
                select(ProposalAuditEvent)
                .where(ProposalAuditEvent.proposal_id == prop_id)
                .order_by(ProposalAuditEvent.sequence_no.asc())
            ).all()
            seq_nos = [e.sequence_no for e in events]
            assert seq_nos == list(range(1, len(events) + 1))
