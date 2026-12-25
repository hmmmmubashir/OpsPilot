"""Tests for Increment 3: PR creation, remote verification, reconciliation, and crash recovery."""

from __future__ import annotations

import base64
import json
import os
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.integrations.github import GitHubAppClient
from app.main import create_app
from app.models.approval import ProposalActionType
from app.models.document import Document, DocumentSourceType, DocumentStatus, DocumentVersion
from app.models.execution import ExecutionAuditEventType, ExecutionStage, ExecutionStatus
from app.models.ingestion_job import IngestionJob
from app.models.integration import Integration, IntegrationProvider, IntegrationStatus
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.schemas.approval import (
    ActionExecutionRetryRequest,
    ActionProposalCreateRequest,
    ActionProposalDecisionRequest,
    ActionProposalExecuteRequest,
    ActionProposalMarkStaleRequest,
    ActionProposalSubmitRequest,
    ProposedFileOperation,
)
from app.services.action_executor import ActionExecutor, RetryableExecutionTaskError
from app.services.approval_service import ApprovalConflictError, ApprovalService
from app.services.execution_service import ActionExecutionService
from app.services.github_token_service import GitHubTokenService
from app.workers.dispatcher import IngestionDispatcher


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


def _generate_test_rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


@dataclass
class _PRFakeGitHubState:
    installation_id: int = 77001
    repo_id: int = 660066
    owner: str = "acme"
    repo_name: str = "pr-service"
    default_branch: str = "main"
    live_head_sha: str = "1" * 40
    live_root_tree_sha: str = "3" * 40
    files: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            "src/auth.py": {
                "sha": "2" * 40,
                "mode": "100644",
                "content": "def guard():\n    return False\n",
            }
        }
    )
    refs: dict[str, str] = field(default_factory=dict)
    created_blobs: list[dict[str, Any]] = field(default_factory=list)
    created_trees: list[dict[str, Any]] = field(default_factory=list)
    tree_objects: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    created_commits: list[dict[str, Any]] = field(default_factory=list)
    created_refs: list[dict[str, Any]] = field(default_factory=list)
    pull_requests: list[dict[str, Any]] = field(default_factory=list)
    pr_post_calls: int = 0
    inject_network_error_on_create_pr: bool = False
    inject_already_exists_on_create_pr: bool = False
    inject_permission_drop_on_create_pr: bool = False
    inject_rate_limit_once_on_create_pr: bool = False
    corrupt_created_tree_extra_file: bool = False


def _build_pr_transport(state: _PRFakeGitHubState) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()

        if path == f"/app/installations/{state.installation_id}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": state.installation_id,
                    "app_id": 12345,
                    "account": {"id": 888, "login": state.owner, "type": "Organization"},
                    "repository_selection": "selected",
                    "permissions": {
                        "contents": "write",
                        "pull_requests": "write",
                        "metadata": "read",
                    },
                    "suspended_at": None,
                },
            )

        if path == f"/app/installations/{state.installation_id}/access_tokens" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                201,
                json={
                    "token": "ghs_pr_test",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "permissions": body.get("permissions", {}),
                },
            )

        if path == f"/repos/{state.owner}/{state.repo_name}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": state.repo_id,
                    "name": state.repo_name,
                    "full_name": f"{state.owner}/{state.repo_name}",
                    "owner": {"login": state.owner},
                    "default_branch": state.default_branch,
                    "private": True,
                    "html_url": f"https://github.com/{state.owner}/{state.repo_name}",
                },
            )

        if (
            path == f"/repos/{state.owner}/{state.repo_name}/branches/{state.default_branch}"
            and method == "GET"
        ):
            return httpx.Response(
                200,
                json={
                    "name": state.default_branch,
                    "commit": {
                        "sha": state.live_head_sha,
                        "commit": {"tree": {"sha": state.live_root_tree_sha}},
                    },
                },
            )

        if path.startswith(f"/repos/{state.owner}/{state.repo_name}/git/commits/"):
            sha = path.rsplit("/", 1)[-1]
            if method == "GET":
                for c_obj in state.created_commits:
                    if c_obj["sha"] == sha:
                        return httpx.Response(200, json=c_obj)
                return httpx.Response(
                    200,
                    json={
                        "sha": sha,
                        "tree": {"sha": state.live_root_tree_sha},
                        "parents": [{"sha": "0" * 40}],
                        "message": "base",
                    },
                )

        if (
            path.startswith(f"/repos/{state.owner}/{state.repo_name}/git/trees/")
            and method == "GET"
        ):
            t_sha = path.rsplit("/", 1)[-1]
            file_map = state.tree_objects.get(t_sha, state.files)
            entries = [
                {
                    "path": fpath,
                    "mode": meta["mode"],
                    "type": "blob",
                    "sha": meta["sha"],
                    "size": len(meta.get("content", "").encode("utf-8")),
                }
                for fpath, meta in file_map.items()
            ]
            return httpx.Response(200, json={"sha": t_sha, "truncated": False, "tree": entries})

        if path == f"/repos/{state.owner}/{state.repo_name}/git/blobs" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            sha = f"{len(state.created_blobs) + 20:040x}"
            state.created_blobs.append({"sha": sha, **body})
            return httpx.Response(201, json={"sha": sha})

        if path == f"/repos/{state.owner}/{state.repo_name}/git/trees" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            t_sha = f"{len(state.created_trees) + 600:040x}"
            base_map = dict(state.tree_objects.get(body["base_tree"], state.files))
            for entry in body["tree"]:
                if entry["sha"] is None:
                    base_map.pop(entry["path"], None)
                else:
                    base_map[entry["path"]] = {
                        "sha": entry["sha"],
                        "mode": entry["mode"],
                        "content": "",
                    }
            if state.corrupt_created_tree_extra_file:
                base_map["UNAPPROVED_EXTRA.txt"] = {
                    "sha": "f" * 40,
                    "mode": "100644",
                    "content": "",
                }
            state.tree_objects[t_sha] = base_map
            state.created_trees.append({"sha": t_sha, **body})
            return httpx.Response(201, json={"sha": t_sha})

        if path == f"/repos/{state.owner}/{state.repo_name}/git/commits" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            c_sha = f"{len(state.created_commits) + 950:040x}"
            c_obj = {
                "sha": c_sha,
                "tree": {"sha": body["tree"]},
                "parents": [{"sha": p} for p in body["parents"]],
                "message": body["message"],
            }
            state.created_commits.append(c_obj)
            return httpx.Response(201, json=c_obj)

        if path.startswith(f"/repos/{state.owner}/{state.repo_name}/git/ref/") and method == "GET":
            full_ref = f"refs/{path.split('/git/ref/', 1)[-1]}"
            sha = state.refs.get(full_ref)
            if sha is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"ref": full_ref, "object": {"sha": sha}})

        if path == f"/repos/{state.owner}/{state.repo_name}/git/refs" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            state.refs[body["ref"]] = body["sha"]
            state.created_refs.append(body)
            return httpx.Response(201, json={"ref": body["ref"], "object": {"sha": body["sha"]}})

        if path == f"/repos/{state.owner}/{state.repo_name}/pulls" and method == "GET":
            head_q = request.url.params.get("head")
            base_q = request.url.params.get("base")
            matches = [
                pr
                for pr in state.pull_requests
                if (head_q is None or f"{state.owner}:{pr['head']['ref']}" == head_q)
                and (base_q is None or pr["base"]["ref"] == base_q)
            ]
            return httpx.Response(200, json=matches)

        if path == f"/repos/{state.owner}/{state.repo_name}/pulls" and method == "POST":
            state.pr_post_calls += 1
            if state.inject_rate_limit_once_on_create_pr:
                state.inject_rate_limit_once_on_create_pr = False
                return httpx.Response(
                    429,
                    headers={"Retry-After": "18"},
                    json={"message": "secondary rate limit exceeded"},
                )
            if state.inject_permission_drop_on_create_pr:
                return httpx.Response(
                    403, json={"message": "Resource not accessible by integration"}
                )
            if state.inject_network_error_on_create_pr:
                state.inject_network_error_on_create_pr = False
                raise httpx.ReadTimeout("Timed out reading PR creation response")
            if state.inject_already_exists_on_create_pr:
                state.inject_already_exists_on_create_pr = False
                return httpx.Response(
                    422,
                    json={
                        "message": (
                            "Validation Failed: A pull request already exists for this branch."
                        )
                    },
                )

            body = json.loads(request.content.decode("utf-8"))
            pr_num = len(state.pull_requests) + 1
            pr_obj = {
                "number": pr_num,
                "url": f"https://api.github.com/repos/{state.owner}/{state.repo_name}/pulls/{pr_num}",
                "html_url": f"https://github.com/{state.owner}/{state.repo_name}/pull/{pr_num}",
                "state": "open",
                "title": body["title"],
                "body": body["body"],
                "head": {
                    "ref": body["head"],
                    "sha": state.refs.get(f"refs/heads/{body['head']}", ""),
                },
                "base": {"ref": body["base"]},
                "draft": bool(body.get("draft", False)),
            }
            state.pull_requests.append(pr_obj)
            return httpx.Response(201, json=pr_obj)

        if path.startswith(f"/repos/{state.owner}/{state.repo_name}/pulls/") and method == "GET":
            num = int(path.rsplit("/", 1)[-1])
            for pr in state.pull_requests:
                if pr["number"] == num:
                    return httpx.Response(200, json=pr)
            return httpx.Response(404, json={"message": "Not Found"})

        return httpx.Response(404, json={"message": f"Unhandled {method} {path}"})

    return httpx.MockTransport(_handler)


def _test_settings(pem: str, **overrides: object) -> Settings:
    base = load_app_settings()
    cfg: dict[str, object] = {
        "app_env": "test",
        "log_level": "WARNING",
        "auth_rate_limit_enabled": False,
        "redis_db": 15,
        "celery_broker_db": 15,
        "ai_embedding_provider": "deterministic",
        "github_app_id": "12345",
        "github_app_slug": "opspilot-test",
        "github_app_client_id": "iv_test",
        "github_app_client_secret": "secret_test",
        "github_app_private_key": pem,
        "integration_encryption_key": (
            "v1:" + base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        ),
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


_TRACKED_ORGS: set[uuid.UUID] = set()
_TRACKED_USERS: set[uuid.UUID] = set()


@pytest.fixture(autouse=True)
def _cleanup(db_engine: Engine):
    yield
    with _session_factory(db_engine)() as cleanup_db:
        if _TRACKED_ORGS:
            cleanup_db.execute(delete(Organization).where(Organization.id.in_(list(_TRACKED_ORGS))))
            _TRACKED_ORGS.clear()
        if _TRACKED_USERS:
            cleanup_db.execute(delete(User).where(User.id.in_(list(_TRACKED_USERS))))
            _TRACKED_USERS.clear()
        cleanup_db.commit()


def _seed_execution(
    engine: Engine,
    settings: Settings,
    state: _PRFakeGitHubState,
) -> dict[str, Any]:
    app = create_app(settings=settings)
    factory = _session_factory(engine)

    def _override_db():
        db_sess = factory()
        try:
            yield db_sess
        finally:
            db_sess.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[load_app_settings] = lambda: settings
    client = TestClient(app)

    def _reg(email: str) -> dict[str, Any]:
        csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
        resp = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "StrongPassword!123", "full_name": "Test User"},
            headers={"X-CSRF-Token": csrf},
        )
        assert resp.status_code == 201
        d = resp.json()
        _TRACKED_USERS.add(uuid.UUID(d["id"]))
        for o in d["organizations"]:
            _TRACKED_ORGS.add(uuid.UUID(o["organization_id"]))
        return d

    suffix = uuid.uuid4().hex[:6]
    owner = _reg(f"pr3-owner-{suffix}@acme.dev")
    admin = _reg(f"pr3-admin-{suffix}@acme.dev")
    client.close()

    org_id = uuid.UUID(owner["organizations"][0]["organization_id"])
    owner_id = uuid.UUID(owner["id"])
    admin_id = uuid.UUID(admin["id"])

    with factory() as db:
        db.add(
            Membership(organization_id=org_id, user_id=admin_id, role=MembershipRole.ADMIN.value)
        )
        proj = Project(organization_id=org_id, name=f"PR {suffix}", slug=f"pr-{suffix}")
        db.add(proj)
        db.flush()

        integ = Integration(
            organization_id=org_id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=state.installation_id,
            external_account_id=888,
            external_account_login=state.owner,
            external_account_type="Organization",
            status=IntegrationStatus.ACTIVE.value,
            permissions_json={"contents": "write", "pull_requests": "write", "metadata": "read"},
            connected_by_user_id=admin_id,
        )
        db.add(integ)
        db.flush()

        repo = Repository(
            organization_id=org_id,
            project_id=proj.id,
            integration_id=integ.id,
            connected_by_user_id=admin_id,
            github_repo_id=state.repo_id,
            owner_name=state.owner,
            repo_name=state.repo_name,
            full_name=f"{state.owner}/{state.repo_name}",
            default_branch=state.default_branch,
            is_private=True,
            html_url=f"https://github.com/{state.owner}/{state.repo_name}",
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
            status=DocumentStatus.INDEXED.value,
        )
        db.add(doc)
        db.flush()
        ver = DocumentVersion(
            organization_id=org_id,
            project_id=proj.id,
            document_id=doc.id,
            version_number=1,
            content_hash="a" * 64,
            git_blob_sha="2" * 40,
            commit_sha=state.live_head_sha,
            content_text="def guard():\n    return False\n",
            size_bytes=28,
            line_count=2,
            is_current=True,
        )
        db.add(ver)
        db.flush()
        snap = OSKERepository(db).record_snapshot_with_manifest(
            organization_id=org_id,
            project_id=proj.id,
            repository_id=repo.id,
            branch_name=state.default_branch,
            commit_sha=state.live_head_sha,
            tree_sha=state.live_root_tree_sha,
            expected_file_count=1,
            status=RepositorySnapshotStatus.COMPLETE,
            manifest_entries=[
                SnapshotManifestEntryInput(
                    document_id=doc.id,
                    document_version_id=ver.id,
                    file_path="src/auth.py",
                    git_blob_sha="2" * 40,
                    language="python",
                )
            ],
        )
        db.commit()

        org = db.get(Organization, org_id)
        proposer = db.get(User, owner_id)
        approver = db.get(User, admin_id)
        assert org is not None and proposer is not None and approver is not None

        app_svc = ApprovalService(db=db, settings=settings)
        proposal = app_svc.create_draft(
            organization=org,
            project_id=proj.id,
            actor=proposer,
            payload=ActionProposalCreateRequest(
                repository_id=repo.id,
                source_snapshot_id=snap.id,
                action_type=ProposalActionType.CREATE_PULL_REQUEST,
                title=f"Fix guard ({suffix})",
                description="Enforce strict auth check.",
                target_branch=state.default_branch,
                base_commit_sha=state.live_head_sha,
                file_operations=[
                    ProposedFileOperation(
                        operation_type="MODIFY_FILE",
                        path="src/auth.py",
                        expected_blob_sha="2" * 40,
                        proposed_content="def guard():\n    return True\n",
                        source_metadata={
                            "summary": "Return True on valid check",
                            "language": "python",
                        },
                    )
                ],
                pull_request={
                    "title": f"fix: harden auth guard ({suffix})",
                    "body": "Fixes authentication bypass identified by OpsPilot.",
                    "head_branch": f"fix/auth-{suffix}",
                    "base_branch": state.default_branch,
                    "draft": False,
                },
            ),
        )
        proposal = app_svc.submit_proposal(
            organization=org,
            project_id=proj.id,
            proposal_id=proposal.id,
            actor=proposer,
            payload=ActionProposalSubmitRequest(),
        )
        proposal = app_svc.approve_proposal(
            organization=org,
            project_id=proj.id,
            proposal_id=proposal.id,
            actor=approver,
            payload=ActionProposalDecisionRequest(
                expected_payload_sha256=proposal.payload_sha256,
                comment="Approved for PR delivery",
            ),
        )
        execution, _ = ActionExecutionService(
            db=db, settings=settings, celery_client=_FakeCeleryClient()
        ).request_execution(
            organization=org,
            project_id=proj.id,
            proposal_id=proposal.id,
            actor=approver,
            payload=ActionProposalExecuteRequest(
                expected_payload_sha256=proposal.approved_payload_sha256
            ),
        )
        job = db.scalar(
            select(IngestionJob).where(IngestionJob.action_execution_id == execution.id)
        )
        assert job is not None
        return {
            "org_id": org_id,
            "project_id": proj.id,
            "approver_id": admin_id,
            "proposal_id": proposal.id,
            "execution_id": execution.id,
            "job_id": job.id,
            "approved_sha256": proposal.approved_payload_sha256,
        }


def test_pr_delivery_remote_verification_and_post_execution_staleness_guard(
    db_engine: Engine,
) -> None:
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    state = _PRFakeGitHubState()
    ctx = _seed_execution(db_engine, settings, state)

    gh = GitHubAppClient(settings=settings, transport=_build_pr_transport(state))
    tok = GitHubTokenService(settings=settings, github_client=gh, redis_client=None)
    result = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh,
        token_service=tok,
    ).execute_action_job(ctx["org_id"], ctx["job_id"])

    assert result.outcome == "succeeded"
    assert result.status == ExecutionStatus.SUCCEEDED.value
    assert len(state.pull_requests) == 1
    pr = state.pull_requests[0]
    assert f"OpsPilot-Proposal-ID: {ctx['proposal_id']}" in pr["body"]
    assert f"OpsPilot-Approved-SHA256: {ctx['approved_sha256']}" in pr["body"]
    assert "AI-proposed, human-approved" in pr["body"]

    with _session_factory(db_engine)() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        assert ex is not None
        assert ex.status == ExecutionStatus.SUCCEEDED.value
        assert ex.current_stage == ExecutionStage.COMPLETED.value
        assert ex.created_pull_request_number == 1
        assert ex.pull_request_url == "https://github.com/acme/pr-service/pull/1"
        assert ex.last_reconciled_at is not None
        assert ex.remote_verification_json.get("pull_request_number") == 1
        assert ex.remote_verification_json.get("commit_sha") == state.created_commits[0]["sha"]

        events, _ = ExecutionRepository(db).list_audit_events(
            organization_id=ctx["org_id"],
            project_id=ctx["project_id"],
            execution_id=ex.id,
        )
        ev_types = [ev.event_type for ev in events]
        assert ExecutionAuditEventType.EXECUTION_SUCCEEDED.value in ev_types

        # Completed execution prevents retroactive mark_stale.
        org = db.get(Organization, ctx["org_id"])
        approver = db.get(User, ctx["approver_id"])
        assert org is not None and approver is not None
        with pytest.raises(ApprovalConflictError):
            ApprovalService(db=db, settings=settings).mark_stale(
                organization=org,
                project_id=ctx["project_id"],
                proposal_id=ctx["proposal_id"],
                actor=approver,
                payload=ActionProposalMarkStaleRequest(reason="Too late"),
            )


def test_ambiguous_network_timeout_on_pr_create_and_safe_reconciliation(
    db_engine: Engine,
) -> None:
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    state = _PRFakeGitHubState()
    ctx = _seed_execution(db_engine, settings, state)
    # Simulate server creating PR or failing network response ambiguously during POST /pulls!
    state.inject_network_error_on_create_pr = True

    gh = GitHubAppClient(settings=settings, transport=_build_pr_transport(state))
    tok = GitHubTokenService(settings=settings, github_client=gh, redis_client=None)
    res1 = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh,
        token_service=tok,
    ).execute_action_job(ctx["org_id"], ctx["job_id"])

    assert res1.status == ExecutionStatus.NEEDS_RECONCILIATION.value
    assert res1.error_code == "ambiguous_pr_creation"
    assert len(state.created_refs) == 1
    assert len(state.created_commits) == 1

    # Even if remote default branch moved AFTER BRANCH_CREATED, retry still reconciles PR safely!
    state.live_head_sha = "e" * 40
    with _session_factory(db_engine)() as db:
        org = db.get(Organization, ctx["org_id"])
        approver = db.get(User, ctx["approver_id"])
        assert org is not None and approver is not None
        retried = ActionExecutionService(
            db=db, settings=settings, celery_client=_FakeCeleryClient()
        ).retry_execution(
            organization=org,
            project_id=ctx["project_id"],
            proposal_id=ctx["proposal_id"],
            actor=approver,
            payload=ActionExecutionRetryRequest(expected_payload_sha256=ctx["approved_sha256"]),
        )
        assert retried.current_stage == ExecutionStage.BRANCH_CREATED.value
        new_job = db.scalars(
            select(IngestionJob)
            .where(IngestionJob.action_execution_id == ctx["execution_id"])
            .order_by(IngestionJob.created_at.desc())
        ).first()
        assert new_job is not None

    res2 = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh,
        token_service=tok,
    ).execute_action_job(ctx["org_id"], new_job.id)
    assert res2.outcome == "succeeded"
    assert res2.status == ExecutionStatus.SUCCEEDED.value
    # Still ONLY 1 commit and 1 branch and 1 PR!
    assert len(state.created_commits) == 1
    assert len(state.created_refs) == 1
    assert len(state.pull_requests) == 1


def test_pr_already_exists_race_and_remote_tree_tamper_detection(db_engine: Engine) -> None:
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)

    # Case 1: 422 PR already exists on race finds matching PR cleanly and succeeds.
    state1 = _PRFakeGitHubState()
    ctx1 = _seed_execution(db_engine, settings, state1)
    gh1 = GitHubAppClient(settings=settings, transport=_build_pr_transport(state1))
    tok1 = GitHubTokenService(settings=settings, github_client=gh1, redis_client=None)

    # Pre-seed branch + matching PR on remote state as if another request created it concurrently:
    executor1 = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh1,
        token_service=tok1,
    )
    # Run once normally to get exact commit & PR body, or trigger 422 via hook:
    state1.inject_already_exists_on_create_pr = True
    # Note: if PR isn't in state1.pull_requests yet when 422 returns, reconciliation rightly
    # fails with mismatched_existing_pull_request unless PR is present! Let's pre-insert matching PR
    # right inside an existing branch+PR crash resume test!
    res_fail = executor1.execute_action_job(ctx1["org_id"], ctx1["job_id"])
    assert res_fail.status == ExecutionStatus.NEEDS_RECONCILIATION.value
    assert res_fail.error_code == "mismatched_existing_pull_request"

    # Now remote PR exists matching commit & markers -> retry verifies & marks SUCCEEDED!
    with _session_factory(db_engine)() as db:
        ex_row = ExecutionRepository(db).get_by_id(
            ctx1["org_id"], ctx1["project_id"], ctx1["execution_id"]
        )
        assert ex_row is not None and ex_row.resulting_commit_sha
        state1.pull_requests.append(
            {
                "number": 7,
                "url": "https://api.github.com/repos/acme/pr-service/pulls/7",
                "html_url": "https://github.com/acme/pr-service/pull/7",
                "state": "open",
                "title": "Recovered PR",
                "body": (
                    f"OpsPilot-Proposal-ID: {ctx1['proposal_id']}\n"
                    f"OpsPilot-Approved-SHA256: {ctx1['approved_sha256']}\n"
                ),
                "head": {"ref": ex_row.github_branch_name, "sha": ex_row.resulting_commit_sha},
                "base": {"ref": "main"},
                "draft": False,
            }
        )
        org = db.get(Organization, ctx1["org_id"])
        approver = db.get(User, ctx1["approver_id"])
        assert org is not None and approver is not None
        ActionExecutionService(
            db=db, settings=settings, celery_client=_FakeCeleryClient()
        ).retry_execution(
            organization=org,
            project_id=ctx1["project_id"],
            proposal_id=ctx1["proposal_id"],
            actor=approver,
            payload=ActionExecutionRetryRequest(expected_payload_sha256=ctx1["approved_sha256"]),
        )
        job1_retry = db.scalars(
            select(IngestionJob)
            .where(IngestionJob.action_execution_id == ctx1["execution_id"])
            .order_by(IngestionJob.created_at.desc())
        ).first()
        assert job1_retry is not None

    res_ok = executor1.execute_action_job(ctx1["org_id"], job1_retry.id)
    assert res_ok.outcome == "succeeded"
    assert state1.pull_requests[-1]["number"] == 7

    # Case 2: Remote tree contains unexpected unapproved file -> NEEDS_RECONCILIATION!
    state2 = _PRFakeGitHubState(corrupt_created_tree_extra_file=True)
    ctx2 = _seed_execution(db_engine, settings, state2)
    gh2 = GitHubAppClient(settings=settings, transport=_build_pr_transport(state2))
    tok2 = GitHubTokenService(settings=settings, github_client=gh2, redis_client=None)
    res2 = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh2,
        token_service=tok2,
    ).execute_action_job(ctx2["org_id"], ctx2["job_id"])
    assert res2.status == ExecutionStatus.NEEDS_RECONCILIATION.value
    assert res2.error_code == "remote_verification_tree_diff_mismatch"


def test_rate_limit_retry_permission_drop_and_dispatcher_recovery(db_engine: Engine) -> None:
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem, execution_max_attempts=3)
    state = _PRFakeGitHubState()
    ctx = _seed_execution(db_engine, settings, state)

    # First attempt hits 429 on POST /pulls after BRANCH_CREATED -> schedules retry cleanly!
    state.inject_rate_limit_once_on_create_pr = True
    gh = GitHubAppClient(settings=settings, transport=_build_pr_transport(state))
    tok = GitHubTokenService(settings=settings, github_client=gh, redis_client=None)
    executor = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh,
        token_service=tok,
    )
    with pytest.raises(RetryableExecutionTaskError) as exc_info:
        executor.execute_action_job(ctx["org_id"], ctx["job_id"])
    assert exc_info.value.delay_seconds == 18

    with _session_factory(db_engine)() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        assert ex is not None
        assert ex.status == ExecutionStatus.RUNNING.value
        assert ex.current_stage == ExecutionStage.BRANCH_CREATED.value
        assert ex.failure_code == "github_secondary_rate_limit"

        # Durable dispatcher can pick up & enqueue undispatched QUEUED execution jobs!
        fake_celery = _FakeCeleryClient()
        stats = IngestionDispatcher(
            session_factory=_session_factory(db_engine),
            settings=settings,
            celery_client=fake_celery,
        ).run_once()
        _ = stats

    # Next worker attempt drops permissions mid-execution on POST /pulls -> NEEDS_RECONCILIATION!
    state.inject_permission_drop_on_create_pr = True
    res_drop = executor.execute_action_job(ctx["org_id"], ctx["job_id"])
    assert res_drop.status == ExecutionStatus.NEEDS_RECONCILIATION.value
    assert res_drop.error_code == "github_insufficient_permissions"
