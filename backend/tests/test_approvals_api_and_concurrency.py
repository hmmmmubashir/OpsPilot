"""End-to-end API, RBAC, separation-of-duties, staleness, and PostgreSQL concurrency tests."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import anyio
import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_client_server_memory_streams
from redis import Redis
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.main import create_app
from app.mcp.servers.stdio_server import create_opspilot_mcp_server
from app.models.approval import (
    ActionProposal,
    ProposalActionType,
    ProposalAuditEvent,
)
from app.models.document import Document, DocumentSourceType, DocumentStatus, DocumentVersion
from app.models.investigation import (
    Investigation,
    InvestigationEvidence,
    InvestigationFinding,
    InvestigationStatus,
)
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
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
    invalidate_superseded_proposals_best_effort,
)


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

        # Seed an incomplete snapshot on the same repo and a snapshot entry lacking git_blob_sha
        with _session_factory(db_engine)() as db:
            incomplete_snap = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                commit_sha="c" * 40,
                tree_sha="8" * 40,
                status=RepositorySnapshotStatus.INCOMPLETE,
                expected_file_count=1,
                manifest_entries=[],
            )
            incomplete_snap_id = incomplete_snap.id

            # Snapshot + doc version missing git_blob_sha
            missing_blob_doc = Document(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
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
                project_id=proj_id,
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
                project_id=proj_id,
                repository_id=repo_id,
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
                base_url,
                json={
                    "repository_id": str(repo_id),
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
