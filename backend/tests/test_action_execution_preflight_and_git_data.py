"""Tests for Increment 2: permission scoping, live GitHub preflight, Git Data commits & branches."""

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
from redis import Redis
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.db.session import get_db
from app.integrations.github import (
    GITHUB_EXECUTION_WRITE_PERMISSIONS,
    GITHUB_READ_ONLY_PERMISSIONS,
    GitHubAppClient,
)
from app.main import create_app
from app.models.approval import ActionProposal, ProposalActionType, ProposalStatus
from app.models.document import Document, DocumentSourceType, DocumentStatus, DocumentVersion
from app.models.execution import ExecutionStage, ExecutionStatus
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
    ActionProposalCreateRequest,
    ActionProposalDecisionRequest,
    ActionProposalExecuteRequest,
    ActionProposalSubmitRequest,
    ProposedFileOperation,
)
from app.services.action_executor import ActionExecutor, ExecutionPreflightError, apply_unified_diff
from app.services.approval_service import ApprovalService
from app.services.execution_service import (
    ActionExecutionService,
    build_deterministic_proposal_branch_name,
)
from app.services.github_token_service import GitHubTokenService


def _session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class _DummyAsyncResult:
    def __init__(self, task_id: str) -> None:
        self.id = task_id


class _FakeCeleryClient:
    def send_task(self, name: str, **kwargs: object) -> _DummyAsyncResult:
        _ = name, kwargs
        return _DummyAsyncResult(str(uuid.uuid4()))


def _generate_test_rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem_bytes = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return pem_bytes.decode("utf-8")


@dataclass
class _FakeGitHubState:
    installation_id: int = 99001
    installation_status: int = 200
    installation_suspended_at: str | None = None
    installation_permissions: dict[str, str] = field(
        default_factory=lambda: {"contents": "write", "pull_requests": "write", "metadata": "read"}
    )
    token_permissions_override: dict[str, str] | None = None
    repo_id: int = 550055
    owner: str = "acme"
    repo_name: str = "app-service"
    default_branch: str = "main"
    live_head_sha: str = "1" * 40
    live_root_tree_sha: str = "3" * 40
    commit_tree_sha_override: str | None = None
    tree_truncated: bool = False
    files: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            "src/auth.py": {
                "sha": "2" * 40,
                "mode": "100644",
                "content": "def verify():\n    return False\n",
            },
            "scripts/deploy.sh": {
                "sha": "5" * 40,
                "mode": "100755",
                "content": "#!/bin/sh\necho old\n",
            },
            "legacy/obsolete.py": {
                "sha": "6" * 40,
                "mode": "100644",
                "content": "# legacy\n",
            },
        }
    )
    refs: dict[str, str] = field(default_factory=dict)
    created_blobs: list[dict[str, Any]] = field(default_factory=list)
    created_trees: list[dict[str, Any]] = field(default_factory=list)
    tree_objects: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    created_commits: list[dict[str, Any]] = field(default_factory=list)
    created_refs: list[dict[str, Any]] = field(default_factory=list)
    pull_requests: list[dict[str, Any]] = field(default_factory=list)
    write_requests: list[tuple[str, str]] = field(default_factory=list)
    token_mint_requests: list[dict[str, Any]] = field(default_factory=list)
    fail_next_get_repo_401: bool = False


def _build_fake_github_transport(state: _FakeGitHubState) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()
        if method in {"POST", "PATCH", "PUT", "DELETE"} and "/access_tokens" not in path:
            state.write_requests.append((method, path))

        if path == f"/app/installations/{state.installation_id}" and method == "GET":
            if state.installation_status != 200:
                return httpx.Response(state.installation_status, json={"message": "Not Found"})
            return httpx.Response(
                200,
                json={
                    "id": state.installation_id,
                    "app_id": 12345,
                    "account": {"id": 888, "login": state.owner, "type": "Organization"},
                    "repository_selection": "selected",
                    "permissions": state.installation_permissions,
                    "suspended_at": state.installation_suspended_at,
                },
            )

        if path == f"/app/installations/{state.installation_id}/access_tokens" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            state.token_mint_requests.append(body)
            granted_perms = (
                state.token_permissions_override
                if state.token_permissions_override is not None
                else body.get("permissions", {})
            )
            return httpx.Response(
                201,
                json={
                    "token": f"ghs_test_{len(state.token_mint_requests)}",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "permissions": granted_perms,
                },
            )

        if path == f"/repos/{state.owner}/{state.repo_name}" and method == "GET":
            if state.fail_next_get_repo_401:
                state.fail_next_get_repo_401 = False
                return httpx.Response(401, json={"message": "Bad credentials"})
            return httpx.Response(
                200,
                json={
                    "id": state.repo_id,
                    "name": state.repo_name,
                    "full_name": f"{state.owner}/{state.repo_name}",
                    "owner": {"login": state.owner},
                    "default_branch": state.default_branch,
                    "private": True,
                    "description": "Test repo",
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
            commit_sha = path.rsplit("/", 1)[-1]
            if method == "GET":
                for created in state.created_commits:
                    if created["sha"] == commit_sha:
                        return httpx.Response(200, json=created)
                t_sha = state.commit_tree_sha_override or state.live_root_tree_sha
                return httpx.Response(
                    200,
                    json={
                        "sha": commit_sha,
                        "tree": {"sha": t_sha},
                        "parents": [{"sha": "0" * 40}],
                        "message": "base commit",
                    },
                )

        if (
            path.startswith(f"/repos/{state.owner}/{state.repo_name}/git/trees/")
            and method == "GET"
        ):
            tree_sha = path.rsplit("/", 1)[-1]
            tree_files = state.tree_objects.get(tree_sha, state.files)
            entries = []
            for idx, (fpath, meta) in enumerate(tree_files.items()):
                if state.tree_truncated and idx > 0:
                    continue
                entries.append(
                    {
                        "path": fpath,
                        "mode": meta["mode"],
                        "type": "blob",
                        "sha": meta["sha"],
                        "size": len(meta.get("content", "").encode("utf-8")),
                    }
                )
            return httpx.Response(
                200,
                json={
                    "sha": tree_sha,
                    "truncated": state.tree_truncated,
                    "tree": entries,
                },
            )

        if path.startswith(f"/repos/{state.owner}/{state.repo_name}/contents/") and method == "GET":
            rel_path = path.split("/contents/", 1)[-1]
            ref_param = request.url.params.get("ref", "")
            file_map = state.files
            for c_obj in state.created_commits:
                if c_obj["sha"] == ref_param:
                    file_map = state.tree_objects.get(c_obj["tree"]["sha"], state.files)
                    break
            meta = file_map.get(rel_path)
            if meta is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "path": rel_path,
                    "sha": meta["sha"],
                    "size": len(meta.get("content", "").encode("utf-8")),
                },
            )

        if (
            path.startswith(f"/repos/{state.owner}/{state.repo_name}/git/blobs/")
            and method == "GET"
        ):
            blob_sha = path.rsplit("/", 1)[-1]
            for meta in state.files.values():
                if meta["sha"] == blob_sha:
                    raw = meta["content"].encode("utf-8")
                    return httpx.Response(
                        200,
                        json={
                            "sha": blob_sha,
                            "size": len(raw),
                            "encoding": "base64",
                            "content": base64.b64encode(raw).decode("ascii"),
                        },
                    )
            return httpx.Response(404, json={"message": "Not Found"})

        if path == f"/repos/{state.owner}/{state.repo_name}/git/blobs" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            new_sha = f"{len(state.created_blobs) + 10:040x}"
            state.created_blobs.append({"sha": new_sha, **body})
            return httpx.Response(201, json={"sha": new_sha})

        if path == f"/repos/{state.owner}/{state.repo_name}/git/trees" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            new_tree_sha = f"{len(state.created_trees) + 500:040x}"
            base_files = dict(state.tree_objects.get(body["base_tree"], state.files))
            for entry in body["tree"]:
                if entry["sha"] is None:
                    base_files.pop(entry["path"], None)
                else:
                    base_files[entry["path"]] = {
                        "sha": entry["sha"],
                        "mode": entry["mode"],
                        "content": "",
                    }
            state.tree_objects[new_tree_sha] = base_files
            state.created_trees.append({"sha": new_tree_sha, **body})
            return httpx.Response(201, json={"sha": new_tree_sha})

        if path == f"/repos/{state.owner}/{state.repo_name}/git/commits" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            new_commit_sha = f"{len(state.created_commits) + 900:040x}"
            commit_obj = {
                "sha": new_commit_sha,
                "tree": {"sha": body["tree"]},
                "parents": [{"sha": p} for p in body["parents"]],
                "message": body["message"],
            }
            state.created_commits.append(commit_obj)
            return httpx.Response(201, json=commit_obj)

        if path.startswith(f"/repos/{state.owner}/{state.repo_name}/git/ref/") and method == "GET":
            ref_tail = path.split("/git/ref/", 1)[-1]
            full_ref = f"refs/{ref_tail}"
            sha = state.refs.get(full_ref)
            if sha is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"ref": full_ref, "object": {"sha": sha}})

        if path == f"/repos/{state.owner}/{state.repo_name}/git/refs" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            full_ref = body["ref"]
            if full_ref in state.refs:
                return httpx.Response(422, json={"message": "Reference already exists"})
            state.refs[full_ref] = body["sha"]
            state.created_refs.append(body)
            return httpx.Response(201, json={"ref": full_ref, "object": {"sha": body["sha"]}})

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
            body = json.loads(request.content.decode("utf-8"))
            head_ref = body["head"]
            head_sha = state.refs.get(f"refs/heads/{head_ref}", "")
            pr_num = len(state.pull_requests) + 1
            pr_obj = {
                "number": pr_num,
                "url": f"https://api.github.com/repos/{state.owner}/{state.repo_name}/pulls/{pr_num}",
                "html_url": f"https://github.com/{state.owner}/{state.repo_name}/pull/{pr_num}",
                "state": "open",
                "title": body["title"],
                "body": body["body"],
                "head": {"ref": head_ref, "sha": head_sha},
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

        return httpx.Response(404, json={"message": f"Unhandled mock route {method} {path}"})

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


def _setup_users_and_exec(
    engine: Engine,
    settings: Settings,
    fake_state: _FakeGitHubState,
    file_operations: list[ProposedFileOperation],
) -> dict[str, Any]:
    from fastapi.testclient import TestClient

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
        r = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "StrongPassword!123", "full_name": "Test User"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r.status_code == 201
        d = r.json()
        _TRACKED_USERS.add(uuid.UUID(d["id"]))
        for o in d["organizations"]:
            _TRACKED_ORGS.add(uuid.UUID(o["organization_id"]))
        return d

    suffix = uuid.uuid4().hex[:6]
    owner = _reg(f"gh2-owner-{suffix}@acme.dev")
    admin = _reg(f"gh2-admin-{suffix}@acme.dev")
    client.close()

    org_id = uuid.UUID(owner["organizations"][0]["organization_id"])
    owner_id = uuid.UUID(owner["id"])
    admin_id = uuid.UUID(admin["id"])

    with factory() as db:
        db.add(
            Membership(organization_id=org_id, user_id=admin_id, role=MembershipRole.ADMIN.value)
        )
        proj = Project(organization_id=org_id, name=f"P {suffix}", slug=f"p-{suffix}")
        db.add(proj)
        db.flush()

        integ = Integration(
            organization_id=org_id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=fake_state.installation_id,
            external_account_id=888,
            external_account_login=fake_state.owner,
            external_account_type="Organization",
            status=IntegrationStatus.ACTIVE.value,
            permissions_json=fake_state.installation_permissions,
            connected_by_user_id=admin_id,
        )
        db.add(integ)
        db.flush()

        repo = Repository(
            organization_id=org_id,
            project_id=proj.id,
            integration_id=integ.id,
            connected_by_user_id=admin_id,
            github_repo_id=fake_state.repo_id,
            owner_name=fake_state.owner,
            repo_name=fake_state.repo_name,
            full_name=f"{fake_state.owner}/{fake_state.repo_name}",
            default_branch=fake_state.default_branch,
            is_private=True,
            html_url=f"https://github.com/{fake_state.owner}/{fake_state.repo_name}",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()

        manifest_entries: list[SnapshotManifestEntryInput] = []
        for fpath, meta in fake_state.files.items():
            doc = Document(
                organization_id=org_id,
                project_id=proj.id,
                repository_id=repo.id,
                source_type=DocumentSourceType.REPO_FILE.value,
                title=fpath,
                file_path=fpath,
                mime_type="text/plain",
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
                git_blob_sha=meta["sha"],
                commit_sha=fake_state.live_head_sha,
                content_text=meta["content"],
                size_bytes=len(meta["content"]),
                line_count=meta["content"].count("\n") or 1,
                is_current=True,
            )
            db.add(ver)
            db.flush()
            manifest_entries.append(
                SnapshotManifestEntryInput(
                    document_id=doc.id,
                    document_version_id=ver.id,
                    file_path=fpath,
                    git_blob_sha=meta["sha"],
                    language="python",
                )
            )

        snapshot = OSKERepository(db).record_snapshot_with_manifest(
            organization_id=org_id,
            project_id=proj.id,
            repository_id=repo.id,
            branch_name=fake_state.default_branch,
            commit_sha=fake_state.live_head_sha,
            tree_sha=fake_state.live_root_tree_sha,
            expected_file_count=len(manifest_entries),
            status=RepositorySnapshotStatus.COMPLETE,
            manifest_entries=manifest_entries,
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
                source_snapshot_id=snapshot.id,
                action_type=ProposalActionType.CREATE_PULL_REQUEST,
                title="Apply verified code changes",
                description="Apply approved multi-file changes.",
                target_branch=fake_state.default_branch,
                base_commit_sha=fake_state.live_head_sha,
                file_operations=file_operations,
                pull_request={
                    "title": "fix: verified change",
                    "body": "Verified PR body.",
                    "head_branch": f"fix/{suffix}",
                    "base_branch": fake_state.default_branch,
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
                comment="LGTM",
            ),
        )
        execution, _ = ActionExecutionService(
            db=db,
            settings=settings,
            celery_client=_FakeCeleryClient(),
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
            "integration_id": integ.id,
            "proposal_id": proposal.id,
            "execution_id": execution.id,
            "job_id": job.id,
            "approved_sha256": proposal.approved_payload_sha256,
        }


def test_github_token_permission_scoping_keeps_read_only_cache_isolated() -> None:
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    redis = Redis(host=settings.redis_host, port=settings.redis_port, db=15, decode_responses=False)
    redis.flushdb()
    fake_state = _FakeGitHubState()
    transport = _build_fake_github_transport(fake_state)
    gh_client = GitHubAppClient(settings=settings, transport=transport)
    token_svc = GitHubTokenService(settings=settings, github_client=gh_client, redis_client=redis)

    org_id = uuid.uuid4()
    integ_id = uuid.uuid4()

    # Read-only default call requests read scopes and populates Redis cache.
    ro_tok = token_svc.get_installation_token(
        organization_id=org_id,
        integration_id=integ_id,
        installation_id=fake_state.installation_id,
    )
    assert ro_tok.permissions == GITHUB_READ_ONLY_PERMISSIONS
    assert fake_state.token_mint_requests[-1]["permissions"] == GITHUB_READ_ONLY_PERMISSIONS

    # Write execution token bypasses cache, scopes repository_ids, and leaves RO cache intact.
    rw_tok = token_svc.get_installation_token(
        organization_id=org_id,
        integration_id=integ_id,
        installation_id=fake_state.installation_id,
        repository_ids=[fake_state.repo_id],
        permissions=dict(GITHUB_EXECUTION_WRITE_PERMISSIONS),
    )
    assert rw_tok.permissions == GITHUB_EXECUTION_WRITE_PERMISSIONS
    assert fake_state.token_mint_requests[-1]["repository_ids"] == [fake_state.repo_id]
    assert fake_state.token_mint_requests[-1]["permissions"] == GITHUB_EXECUTION_WRITE_PERMISSIONS

    # Subsequent read-only call still receives cached read-only token (zero cache pollution).
    ro_tok2 = token_svc.get_installation_token(
        organization_id=org_id,
        integration_id=integ_id,
        installation_id=fake_state.installation_id,
    )
    assert ro_tok2.token == ro_tok.token
    assert ro_tok2.permissions == GITHUB_READ_ONLY_PERMISSIONS
    assert len(fake_state.token_mint_requests) == 2


def test_executor_creates_verified_commit_and_branch_for_create_modify_delete(
    db_engine: Engine,
) -> None:
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    fake_state = _FakeGitHubState()
    ops = [
        ProposedFileOperation(
            operation_type="CREATE_FILE",
            path="docs/runbook.md",
            proposed_content="# Runbook\nVerified.\n",
        ),
        ProposedFileOperation(
            operation_type="MODIFY_FILE",
            path="src/auth.py",
            expected_blob_sha="2" * 40,
            proposed_content="def verify():\n    return True\n",
        ),
        ProposedFileOperation(
            operation_type="MODIFY_FILE",
            path="scripts/deploy.sh",
            expected_blob_sha="5" * 40,
            unified_diff="@@ -1,2 +1,2 @@\n #!/bin/sh\n-echo old\n+echo verified\n",
        ),
        ProposedFileOperation(
            operation_type="DELETE_FILE",
            path="legacy/obsolete.py",
            expected_blob_sha="6" * 40,
        ),
    ]
    ctx = _setup_users_and_exec(db_engine, settings, fake_state, ops)

    # Also test 401 mid-execution automatic single token refresh!
    fake_state.fail_next_get_repo_401 = True

    gh_client = GitHubAppClient(
        settings=settings, transport=_build_fake_github_transport(fake_state)
    )
    token_svc = GitHubTokenService(settings=settings, github_client=gh_client, redis_client=None)
    executor = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh_client,
        token_service=token_svc,
    )

    result = executor.execute_action_job(ctx["org_id"], ctx["job_id"])
    assert result.outcome == "succeeded"
    assert result.status == ExecutionStatus.SUCCEEDED.value

    # Verify blobs: 3 created (CREATE_FILE + 2 MODIFY_FILE), none for DELETE_FILE.
    assert len(fake_state.created_blobs) == 3
    decoded_blobs = [
        base64.b64decode(item["content"]).decode("utf-8") for item in fake_state.created_blobs
    ]
    assert "#!/bin/sh\necho verified\n" in decoded_blobs
    assert "# Runbook\nVerified.\n" in decoded_blobs
    assert "def verify():\n    return True\n" in decoded_blobs

    # Verify tree entries preserve mode 100755 for deploy.sh and pass sha: None for DELETE_FILE!
    assert len(fake_state.created_trees) == 1
    tree_entries = {e["path"]: e for e in fake_state.created_trees[0]["tree"]}
    assert tree_entries["scripts/deploy.sh"]["mode"] == "100755"
    assert tree_entries["legacy/obsolete.py"]["sha"] is None
    assert "Proposal-ID:" in fake_state.created_commits[0]["message"]
    assert f"Approved-SHA256: {ctx['approved_sha256']}" in fake_state.created_commits[0]["message"]

    # Verify branch created via POST /git/refs, NEVER equal to default_branch!
    assert len(fake_state.created_refs) == 1
    expected_branch = build_deterministic_proposal_branch_name(
        settings, ctx["proposal_id"], ctx["approved_sha256"]
    )
    assert fake_state.created_refs[0]["ref"] == f"refs/heads/{expected_branch}"
    assert ("POST", f"/repos/{fake_state.owner}/{fake_state.repo_name}/git/refs") in (
        fake_state.write_requests
    )
    assert all("PATCH" not in m for m, _ in fake_state.write_requests)

    # Verify PostgreSQL recorded resulting tree SHA, commit SHA, and stage BRANCH_CREATED.
    with _session_factory(db_engine)() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        assert ex is not None
        assert ex.current_stage == ExecutionStage.COMPLETED.value
        assert ex.resulting_tree_sha == fake_state.created_trees[0]["sha"]
        assert ex.resulting_commit_sha == fake_state.created_commits[0]["sha"]
        assert ex.created_pull_request_number == 1


@pytest.mark.parametrize(
    ("mutator", "expected_code", "expect_proposal_stale"),
    [
        (
            lambda s: s.__setattr__(
                "installation_permissions", {"contents": "read", "metadata": "read"}
            ),
            "github_insufficient_permissions",
            False,
        ),
        (
            lambda s: s.__setattr__(
                "token_permissions_override", {"contents": "write", "pull_requests": "read"}
            ),
            "github_insufficient_permissions",
            False,
        ),
        (
            lambda s: s.__setattr__("installation_suspended_at", "2026-01-01T00:00:00Z"),
            "github_installation_suspended",
            False,
        ),
        (
            lambda s: s.__setattr__("installation_status", 404),
            "github_installation_revoked",
            False,
        ),
        (
            lambda s: s.__setattr__("repo_id", 999999999),
            "github_repository_id_mismatch",
            False,
        ),
        (
            lambda s: s.__setattr__("live_head_sha", "f" * 40),
            "remote_branch_moved",
            True,
        ),
        (
            lambda s: s.__setattr__("commit_tree_sha_override", "e" * 40),
            "remote_tree_mismatch",
            True,
        ),
        (
            lambda s: s.files.__setitem__(
                "src/auth.py",
                {"sha": "c" * 40, "mode": "100644", "content": "drifted\n"},
            ),
            "remote_blob_sha_mismatch",
            True,
        ),
        (
            lambda s: s.files.pop("src/auth.py"),
            "remote_file_missing",
            True,
        ),
        (
            lambda s: s.files.__setitem__(
                "docs/new.md",
                {"sha": "d" * 40, "mode": "100644", "content": "exists\n"},
            ),
            "remote_file_already_exists",
            True,
        ),
    ],
)
def test_preflight_failures_perform_zero_remote_writes_and_fail_closed(
    db_engine: Engine,
    mutator,
    expected_code: str,
    expect_proposal_stale: bool,
) -> None:
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    fake_state = _FakeGitHubState()
    ops = [
        ProposedFileOperation(
            operation_type="CREATE_FILE",
            path="docs/new.md",
            proposed_content="# New\n",
        ),
        ProposedFileOperation(
            operation_type="MODIFY_FILE",
            path="src/auth.py",
            expected_blob_sha="2" * 40,
            proposed_content="def verify():\n    return True\n",
        ),
    ]
    ctx = _setup_users_and_exec(db_engine, settings, fake_state, ops)
    mutator(fake_state)

    gh_client = GitHubAppClient(
        settings=settings, transport=_build_fake_github_transport(fake_state)
    )
    token_svc = GitHubTokenService(settings=settings, github_client=gh_client, redis_client=None)
    result = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh_client,
        token_service=token_svc,
    ).execute_action_job(ctx["org_id"], ctx["job_id"])

    assert result.status == ExecutionStatus.FAILED.value
    assert result.error_code == expected_code
    assert fake_state.write_requests == []
    assert fake_state.created_blobs == []
    assert fake_state.created_refs == []

    with _session_factory(db_engine)() as db:
        prop = db.get(ActionProposal, ctx["proposal_id"])
        assert prop is not None
        if expect_proposal_stale:
            assert prop.status == ProposalStatus.STALE.value
        else:
            assert prop.status == ProposalStatus.APPROVED.value


def test_deterministic_branch_collision_with_different_commit_triggers_needs_reconciliation(
    db_engine: Engine,
) -> None:
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    fake_state = _FakeGitHubState()
    ops = [
        ProposedFileOperation(
            operation_type="MODIFY_FILE",
            path="src/auth.py",
            expected_blob_sha="2" * 40,
            proposed_content="def verify():\n    return True\n",
        )
    ]
    ctx = _setup_users_and_exec(db_engine, settings, fake_state, ops)
    branch_name = build_deterministic_proposal_branch_name(
        settings, ctx["proposal_id"], ctx["approved_sha256"]
    )
    # Pre-seed branch ref pointing to a DIFFERENT commit SHA -> must NEVER overwrite!
    fake_state.refs[f"refs/heads/{branch_name}"] = "a" * 40

    gh_client = GitHubAppClient(
        settings=settings, transport=_build_fake_github_transport(fake_state)
    )
    token_svc = GitHubTokenService(settings=settings, github_client=gh_client, redis_client=None)
    result = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh_client,
        token_service=token_svc,
    ).execute_action_job(ctx["org_id"], ctx["job_id"])

    assert result.status == ExecutionStatus.NEEDS_RECONCILIATION.value
    assert result.error_code == "branch_collision"
    assert fake_state.refs[f"refs/heads/{branch_name}"] == "a" * 40


def test_truncated_tree_fallback_and_unified_diff_mismatch(db_engine: Engine) -> None:
    # 1. Verify unified_diff rejects context mismatch cleanly without guessing lines.
    with pytest.raises(ExecutionPreflightError) as exc_info:
        apply_unified_diff(
            "#!/bin/sh\necho something_else\n",
            "@@ -1,2 +1,2 @@\n #!/bin/sh\n-echo old\n+echo new\n",
        )
    assert exc_info.value.code == "unified_diff_context_mismatch"
    assert exc_info.value.mark_proposal_stale is True

    # 2. Verify truncated git tree falls back to Contents API for CREATE + MODIFY + DELETE.
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    fake_state = _FakeGitHubState(tree_truncated=True)
    ops = [
        ProposedFileOperation(
            operation_type="CREATE_FILE",
            path="docs/truncated_ok.md",
            proposed_content="# Ok\n",
        ),
        ProposedFileOperation(
            operation_type="DELETE_FILE",
            path="legacy/obsolete.py",
            expected_blob_sha="6" * 40,
        ),
    ]
    ctx = _setup_users_and_exec(db_engine, settings, fake_state, ops)
    gh_client = GitHubAppClient(
        settings=settings, transport=_build_fake_github_transport(fake_state)
    )
    token_svc = GitHubTokenService(settings=settings, github_client=gh_client, redis_client=None)
    result = ActionExecutor(
        session_factory=_session_factory(db_engine),
        settings=settings,
        github_client=gh_client,
        token_service=token_svc,
    ).execute_action_job(ctx["org_id"], ctx["job_id"])
    assert result.outcome == "succeeded"
    assert len(fake_state.created_refs) == 1
    assert len(fake_state.pull_requests) == 1
