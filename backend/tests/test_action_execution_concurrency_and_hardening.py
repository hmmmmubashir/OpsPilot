"""PostgreSQL barrier concurrency and crash-recovery hardening tests for ActionExecutor."""

from __future__ import annotations

import base64
import json
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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
from app.models.approval import ProposalActionType, ProposalStatus
from app.models.document import Document, DocumentSourceType, DocumentStatus, DocumentVersion
from app.models.execution import (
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
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.integration_repository import IntegrationRepository
from app.repositories.oske_repository import OSKERepository, SnapshotManifestEntryInput
from app.repositories.repository_repository import RepositoryRepository
from app.schemas.approval import (
    ActionExecutionRetryRequest,
    ActionProposalCreateRequest,
    ActionProposalDecisionRequest,
    ActionProposalExecuteRequest,
    ActionProposalSubmitRequest,
    ProposedFileOperation,
)
from app.services.action_executor import (
    ActionExecutor,
    ExecutionPreflightError,
    RetryableExecutionTaskError,
    _ExecutionPlan,
)
from app.services.approval_service import ApprovalService
from app.services.execution_service import ActionExecutionService
from app.services.github_token_service import GitHubTokenService
from app.workers.ingestion_tasks import _record_task_failure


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
class _HardeningGitHubState:
    installation_id: int = 88112
    repo_id: int = 771122
    owner: str = "acme"
    repo_name: str = "hardening-svc"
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


def _build_transport(state: _HardeningGitHubState) -> httpx.MockTransport:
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
                    "token": "ghs_hardening_test",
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
    state: _HardeningGitHubState,
    *,
    claim_running: bool = False,
    attempt_count: int = 1,
    max_attempts: int = 3,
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
    owner = _reg(f"hard-owner-{suffix}@acme.dev")
    admin = _reg(f"hard-admin-{suffix}@acme.dev")
    client.close()

    org_id = uuid.UUID(owner["organizations"][0]["organization_id"])
    owner_id = uuid.UUID(owner["id"])
    admin_id = uuid.UUID(admin["id"])

    with factory() as db:
        db.add(
            Membership(organization_id=org_id, user_id=admin_id, role=MembershipRole.ADMIN.value)
        )
        proj = Project(organization_id=org_id, name=f"Harden {suffix}", slug=f"harden-{suffix}")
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
                title=f"Harden guard ({suffix})",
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
                    "head_branch": f"fix/harden-{suffix}",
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
                comment="Approved for hardened execution tests",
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
        job.max_attempts = max_attempts
        if claim_running:
            execution.status = ExecutionStatus.RUNNING.value
            execution.current_stage = ExecutionStage.PREFLIGHT.value
            ExecutionRepository(db).append_audit_event(
                execution=execution,
                event_type=ExecutionAuditEventType.EXECUTION_STARTED,
                actor_user_id=None,
                previous_status=ExecutionStatus.QUEUED,
                new_status=ExecutionStatus.RUNNING,
                previous_stage=ExecutionStage.QUEUED,
                new_stage=ExecutionStage.PREFLIGHT,
                metadata={"job_id": str(job.id)},
            )
            now = datetime.now(UTC)
            job.status = IngestionJobStatus.RUNNING.value
            job.started_at = now
            job.last_heartbeat_at = now
            job.attempt_count = attempt_count
        db.commit()
        return {
            "org_id": org_id,
            "project_id": proj.id,
            "repository_id": repo.id,
            "approver_id": admin_id,
            "proposal_id": proposal.id,
            "execution_id": execution.id,
            "job_id": job.id,
            "approved_sha256": proposal.approved_payload_sha256,
            "github_branch_name": execution.github_branch_name,
        }


def _load_plan(factory: sessionmaker[Session], ctx: dict[str, Any]) -> _ExecutionPlan:
    with factory() as db:
        repo = RepositoryRepository(db).get_by_project_and_id(
            ctx["org_id"], ctx["project_id"], ctx["repository_id"]
        )
        prop = ApprovalRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["proposal_id"]
        )
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        job = IngestionJobRepository(db).get_by_id(ctx["org_id"], ctx["job_id"])
        assert repo and prop and ex and job
        integration = IntegrationRepository(db).get_by_org_and_id(
            ctx["org_id"],
            repo.integration_id,  # type: ignore[arg-type]
        )
        assert integration is not None
        snap_tree_sha: str | None = None
        if prop.source_snapshot_id is not None:
            snap = OSKERepository(db).get_snapshot_by_id(
                ctx["org_id"], ctx["project_id"], repo.id, prop.source_snapshot_id
            )
            if snap is not None:
                snap_tree_sha = snap.tree_sha
        raw_payload = prop.payload_json or {}
        ops = [
            ProposedFileOperation.model_validate(item)
            for item in raw_payload.get("file_operations", [])
        ]
        pr_raw = raw_payload.get("pull_request")
        pr_spec = dict(pr_raw) if isinstance(pr_raw, dict) else None
        ev_refs = [
            dict(item)
            for item in raw_payload.get("evidence_references", [])
            if isinstance(item, dict)
        ]
        return _ExecutionPlan(
            organization_id=ctx["org_id"],
            project_id=ctx["project_id"],
            repository_id=repo.id,
            proposal_id=prop.id,
            execution_id=ex.id,
            job_id=job.id,
            integration_id=integration.id,
            installation_id=integration.installation_id,
            github_repository_id=repo.github_repo_id,
            owner_name=repo.owner_name,
            repo_name=repo.repo_name,
            default_branch=repo.default_branch,
            target_branch=ex.target_branch,
            base_commit_sha=ex.base_commit_sha,
            snapshot_tree_sha=snap_tree_sha,
            github_branch_name=ex.github_branch_name,
            approved_payload_sha256=ex.approved_payload_sha256,
            title=prop.title,
            description=prop.description,
            source_investigation_id=prop.source_investigation_id,
            file_operations=ops,
            pull_request_spec=pr_spec,
            evidence_refs=ev_refs,
            current_stage=ExecutionStage(ex.current_stage),
            resulting_tree_sha=ex.resulting_tree_sha,
            resulting_commit_sha=ex.resulting_commit_sha,
            created_pull_request_number=ex.created_pull_request_number,
        )


def test_concurrency_stage_advance_vs_retry_scheduling_has_no_deadlock_or_lost_state(
    db_engine: Engine,
) -> None:
    """Scenario 1: Barrier collision between stage advance and retry scheduling."""
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    state = _HardeningGitHubState()
    ctx = _seed_execution(db_engine, settings, state, claim_running=True, attempt_count=1)
    factory = _session_factory(db_engine)
    gh = GitHubAppClient(settings=settings, transport=_build_transport(state))
    tok = GitHubTokenService(settings=settings, github_client=gh, redis_client=None)
    executor = ActionExecutor(
        session_factory=factory,
        settings=settings,
        github_client=gh,
        token_service=tok,
    )
    plan = _load_plan(factory, ctx)

    barrier = threading.Barrier(2)
    orig_lock = executor._lock_execution_aggregate

    def _contended_lock(db_sess: Session, *, plan: Any) -> Any:
        barrier.wait(timeout=10)
        return orig_lock(db_sess, plan=plan)

    executor._lock_execution_aggregate = _contended_lock  # type: ignore[method-assign]

    errors: list[BaseException] = []
    outcomes: dict[str, Any] = {}

    def _run_stage() -> None:
        try:
            executor._record_stage_advance(
                plan=plan,
                new_stage=ExecutionStage.BRANCH_OBJECTS_CREATED,
                resulting_tree_sha="a" * 40,
                resulting_commit_sha="b" * 40,
                metadata={"commit_sha": "b" * 40},
            )
            outcomes["stage"] = "ok"
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def _run_retry() -> None:
        try:
            res = executor._schedule_or_fail_retry(
                plan=plan,
                error=ExecutionPreflightError(
                    "github_network_error", "Transient timeout", retryable=True
                ),
            )
            outcomes["retry"] = res.outcome
        except RetryableExecutionTaskError:
            outcomes["retry"] = "scheduled_retry"
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=_run_stage)
    t2 = threading.Thread(target=_run_retry)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert not errors, f"Unexpected deadlock or exception: {errors}"
    assert outcomes["stage"] == "ok"
    assert outcomes["retry"] in {"scheduled_retry", "already_requeued"}

    with factory() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        job = IngestionJobRepository(db).get_by_id(ctx["org_id"], ctx["job_id"])
        assert ex is not None and job is not None
        assert ex.status == ExecutionStatus.RUNNING.value
        assert ex.current_stage == ExecutionStage.BRANCH_OBJECTS_CREATED.value
        assert ex.resulting_commit_sha == "b" * 40
        assert job.status == IngestionJobStatus.QUEUED.value


def test_concurrency_stage_advance_vs_worker_failure_preserves_consistency(
    db_engine: Engine,
) -> None:
    """Scenario 2: Stage advance vs _handle_execution_failure in both lock-acquisition orders."""
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    state = _HardeningGitHubState()
    factory = _session_factory(db_engine)
    gh = GitHubAppClient(settings=settings, transport=_build_transport(state))
    tok = GitHubTokenService(settings=settings, github_client=gh, redis_client=None)

    # Part A: Stage advance wins lock -> BRANCH_CREATED -> failure marks NEEDS_RECONCILIATION.
    ctx_a = _seed_execution(db_engine, settings, state, claim_running=True, attempt_count=1)
    exec_a = ActionExecutor(
        session_factory=factory, settings=settings, github_client=gh, token_service=tok
    )
    plan_a = _load_plan(factory, ctx_a)

    stage_locked = threading.Event()
    release_stage = threading.Event()
    orig_lock_a = exec_a._lock_execution_aggregate

    def _controlled_lock_a(db_sess: Session, *, plan: Any) -> Any:
        res = orig_lock_a(db_sess, plan=plan)
        if not stage_locked.is_set():
            stage_locked.set()
            assert release_stage.wait(timeout=10)
        return res

    exec_a._lock_execution_aggregate = _controlled_lock_a  # type: ignore[method-assign]
    failure_result_holder: dict[str, Any] = {}
    stage_errors: list[BaseException] = []

    def _stage_thread() -> None:
        try:
            exec_a._record_stage_advance(
                plan=plan_a,
                new_stage=ExecutionStage.BRANCH_CREATED,
                resulting_tree_sha="c" * 40,
                resulting_commit_sha="d" * 40,
            )
        except BaseException as exc:  # noqa: BLE001
            stage_errors.append(exc)

    def _fail_thread() -> None:
        assert stage_locked.wait(timeout=10)
        # Release stage thread briefly after fail thread reaches PostgreSQL lock wait.
        timer = threading.Timer(0.15, release_stage.set)
        timer.start()
        try:
            failure_result_holder["res"] = exec_a._handle_execution_failure(
                plan=plan_a,
                error=ExecutionPreflightError("worker_abort", "Worker aborted mid-stage."),
            )
        finally:
            timer.join(timeout=2)

    t1 = threading.Thread(target=_stage_thread)
    t2 = threading.Thread(target=_fail_thread)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert not stage_errors
    assert failure_result_holder["res"].status == ExecutionStatus.NEEDS_RECONCILIATION.value
    with factory() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx_a["org_id"], ctx_a["project_id"], ctx_a["execution_id"]
        )
        job = IngestionJobRepository(db).get_by_id(ctx_a["org_id"], ctx_a["job_id"])
        assert ex is not None and job is not None
        assert ex.current_stage == ExecutionStage.BRANCH_CREATED.value
        assert ex.status == ExecutionStatus.NEEDS_RECONCILIATION.value
        assert job.status == IngestionJobStatus.FAILED.value

    # Part B: Failure handler wins lock -> FAILED -> stage advance blocks and aborts cleanly.
    ctx_b = _seed_execution(db_engine, settings, state, claim_running=True, attempt_count=1)
    exec_b = ActionExecutor(
        session_factory=factory, settings=settings, github_client=gh, token_service=tok
    )
    plan_b = _load_plan(factory, ctx_b)

    fail_locked = threading.Event()
    release_fail = threading.Event()
    orig_lock_b = exec_b._lock_execution_aggregate

    def _controlled_lock_b(db_sess: Session, *, plan: Any) -> Any:
        res = orig_lock_b(db_sess, plan=plan)
        if not fail_locked.is_set():
            fail_locked.set()
            assert release_fail.wait(timeout=10)
        return res

    exec_b._lock_execution_aggregate = _controlled_lock_b  # type: ignore[method-assign]
    b_stage_exc: list[BaseException] = []

    def _fail_first() -> None:
        exec_b._handle_execution_failure(
            plan=plan_b,
            error=ExecutionPreflightError("worker_abort", "Aborted during preflight."),
        )

    def _stage_second() -> None:
        assert fail_locked.wait(timeout=10)
        timer = threading.Timer(0.15, release_fail.set)
        timer.start()
        try:
            exec_b._record_stage_advance(
                plan=plan_b,
                new_stage=ExecutionStage.BRANCH_OBJECTS_CREATED,
                resulting_tree_sha="e" * 40,
                resulting_commit_sha="f" * 40,
            )
        except BaseException as exc:  # noqa: BLE001
            b_stage_exc.append(exc)
        finally:
            timer.join(timeout=2)

    tb1 = threading.Thread(target=_fail_first)
    tb2 = threading.Thread(target=_stage_second)
    tb1.start()
    tb2.start()
    tb1.join(timeout=15)
    tb2.join(timeout=15)

    assert len(b_stage_exc) == 1
    assert isinstance(b_stage_exc[0], ExecutionPreflightError)
    assert b_stage_exc[0].code == "execution_state_changed_concurrently"
    with factory() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx_b["org_id"], ctx_b["project_id"], ctx_b["execution_id"]
        )
        job = IngestionJobRepository(db).get_by_id(ctx_b["org_id"], ctx_b["job_id"])
        assert ex is not None and job is not None
        assert ex.status == ExecutionStatus.FAILED.value
        assert ex.current_stage == ExecutionStage.PREFLIGHT.value
        assert job.status == IngestionJobStatus.FAILED.value


def test_concurrency_retry_scheduling_vs_stale_recovery_canonical_order(
    db_engine: Engine,
) -> None:
    """Scenario 3: Stale recovery holding lock before retry scheduling prevents double-requeue."""
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    state = _HardeningGitHubState()
    ctx = _seed_execution(
        db_engine, settings, state, claim_running=True, attempt_count=1, max_attempts=3
    )
    factory = _session_factory(db_engine)
    stale_now = datetime.now(UTC) + timedelta(minutes=20)
    gh = GitHubAppClient(settings=settings, transport=_build_transport(state))
    tok = GitHubTokenService(settings=settings, github_client=gh, redis_client=None)
    executor = ActionExecutor(
        session_factory=factory, settings=settings, github_client=gh, token_service=tok
    )

    plan = _load_plan(factory, ctx)

    recovery_locked = threading.Event()
    release_recovery = threading.Event()
    recovery_counts: dict[str, tuple[int, int]] = {}
    retry_outcome: dict[str, str] = {}
    retry_errors: list[BaseException] = []

    def _stale_recovery_worker() -> None:
        with factory() as db:
            jobs_repo = IngestionJobRepository(db)
            orig_helper = jobs_repo._lock_action_execution_aggregate_skip_locked

            def _wrapped_lock(**kwargs: Any) -> Any:
                res = orig_helper(**kwargs)
                recovery_locked.set()
                assert release_recovery.wait(timeout=10)
                return res

            jobs_repo._lock_action_execution_aggregate_skip_locked = _wrapped_lock  # type: ignore[method-assign]
            requeued, failed = jobs_repo.recover_stale_running_jobs(
                now=stale_now, stale_timeout_seconds=300
            )
            db.commit()
            recovery_counts["res"] = (requeued, failed)

    def _retry_worker() -> None:
        assert recovery_locked.wait(timeout=10)
        timer = threading.Timer(0.15, release_recovery.set)
        timer.start()
        try:
            res = executor._schedule_or_fail_retry(
                plan=plan,
                error=ExecutionPreflightError(
                    "github_network_error", "Transient error", retryable=True
                ),
            )
            retry_outcome["outcome"] = res.outcome
        except BaseException as exc:  # noqa: BLE001
            retry_errors.append(exc)
        finally:
            timer.join(timeout=2)

    t_rec = threading.Thread(target=_stale_recovery_worker)
    t_ret = threading.Thread(target=_retry_worker)
    t_rec.start()
    t_ret.start()
    t_rec.join(timeout=15)
    t_ret.join(timeout=15)

    assert not retry_errors
    assert recovery_counts["res"] == (1, 0)
    assert retry_outcome["outcome"] == "already_requeued"

    with factory() as db:
        job = IngestionJobRepository(db).get_by_id(ctx["org_id"], ctx["job_id"])
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        assert job is not None and ex is not None
        assert job.status == IngestionJobStatus.QUEUED.value
        assert job.error_code == "stale_job_recovered"
        assert ex.status == ExecutionStatus.RUNNING.value


def test_concurrency_retry_exhaustion_with_concurrent_stage_advance_reconciles(
    db_engine: Engine,
) -> None:
    """Scenario 4: Exhaustion waiting on lock sees new stage and marks NEEDS_RECONCILIATION."""
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    state = _HardeningGitHubState()
    ctx = _seed_execution(
        db_engine, settings, state, claim_running=True, attempt_count=3, max_attempts=3
    )
    factory = _session_factory(db_engine)
    gh = GitHubAppClient(settings=settings, transport=_build_transport(state))
    tok = GitHubTokenService(settings=settings, github_client=gh, redis_client=None)
    executor = ActionExecutor(
        session_factory=factory, settings=settings, github_client=gh, token_service=tok
    )

    plan = _load_plan(factory, ctx)

    stage_locked = threading.Event()
    release_stage = threading.Event()
    orig_lock = executor._lock_execution_aggregate

    def _controlled_lock(db_sess: Session, *, plan: Any) -> Any:
        res = orig_lock(db_sess, plan=plan)
        if not stage_locked.is_set():
            stage_locked.set()
            assert release_stage.wait(timeout=10)
        return res

    executor._lock_execution_aggregate = _controlled_lock  # type: ignore[method-assign]
    exhaustion_res: dict[str, Any] = {}
    stage_errors: list[BaseException] = []

    def _advance() -> None:
        try:
            executor._record_stage_advance(
                plan=plan,
                new_stage=ExecutionStage.BRANCH_OBJECTS_CREATED,
                resulting_tree_sha="1" * 40,
                resulting_commit_sha="2" * 40,
            )
        except BaseException as exc:  # noqa: BLE001
            stage_errors.append(exc)

    def _exhaust() -> None:
        assert stage_locked.wait(timeout=10)
        timer = threading.Timer(0.15, release_stage.set)
        timer.start()
        try:
            exhaustion_res["res"] = executor._schedule_or_fail_retry(
                plan=plan,
                error=ExecutionPreflightError(
                    "github_network_error", "Transient timeout on attempt 3", retryable=True
                ),
            )
        finally:
            timer.join(timeout=2)

    t1 = threading.Thread(target=_advance)
    t2 = threading.Thread(target=_exhaust)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert not stage_errors
    assert exhaustion_res["res"].outcome == "needs_reconciliation"
    assert exhaustion_res["res"].status == ExecutionStatus.NEEDS_RECONCILIATION.value
    with factory() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        job = IngestionJobRepository(db).get_by_id(ctx["org_id"], ctx["job_id"])
        assert ex is not None and job is not None
        assert ex.status == ExecutionStatus.NEEDS_RECONCILIATION.value
        assert ex.current_stage == ExecutionStage.BRANCH_OBJECTS_CREATED.value
        assert job.status == IngestionJobStatus.FAILED.value


def test_crash_after_remote_branch_creation_before_db_checkpoint_reconciles_and_resumes(
    db_engine: Engine,
) -> None:
    """Scenario 5: Crash after POST /git/refs reconciles and resumes past main drift."""
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    state = _HardeningGitHubState()
    ctx = _seed_execution(db_engine, settings, state, claim_running=False, max_attempts=1)
    factory = _session_factory(db_engine)
    gh = GitHubAppClient(settings=settings, transport=_build_transport(state))
    tok = GitHubTokenService(settings=settings, github_client=gh, redis_client=None)
    executor = ActionExecutor(
        session_factory=factory, settings=settings, github_client=gh, token_service=tok
    )

    orig_stage_advance = executor._record_stage_advance

    def _crash_at_branch_created(**kwargs: Any) -> None:
        if kwargs.get("new_stage") == ExecutionStage.BRANCH_CREATED:
            raise RuntimeError("Simulated SIGKILL right after POST /git/refs")
        orig_stage_advance(**kwargs)

    executor._record_stage_advance = _crash_at_branch_created  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="Simulated SIGKILL"):
        executor.execute_action_job(ctx["org_id"], ctx["job_id"])

    # Branch exists on GitHub, while DB stayed at BRANCH_OBJECTS_CREATED with resulting_commit_sha.
    assert len(state.created_refs) == 1
    assert len(state.created_commits) == 1
    with factory() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        assert ex is not None
        assert ex.current_stage == ExecutionStage.BRANCH_OBJECTS_CREATED.value
        assert ex.resulting_commit_sha == state.created_commits[0]["sha"]

    # Worker crash recorder with exhausted attempts MUST mark NEEDS_RECONCILIATION (not FAILED).
    _record_task_failure(
        factory,
        organization_id=ctx["org_id"],
        job_id=ctx["job_id"],
        error_code="worker_unexpected_error",
        retry_message="retry",
        final_message="Worker crashed after git ref write.",
    )

    with factory() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        job = IngestionJobRepository(db).get_by_id(ctx["org_id"], ctx["job_id"])
        prop = ApprovalRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["proposal_id"]
        )
        assert ex is not None and job is not None and prop is not None
        assert ex.status == ExecutionStatus.NEEDS_RECONCILIATION.value
        assert prop.status == ProposalStatus.APPROVED.value
        assert job.status == IngestionJobStatus.FAILED.value

        # Advance default branch BEFORE resuming to prove get_ref runs prior to base-drift check.
        state.live_head_sha = "7" * 40
        state.live_root_tree_sha = "8" * 40

        org = db.get(Organization, ctx["org_id"])
        approver = db.get(User, ctx["approver_id"])
        assert org is not None and approver is not None
        retried_exec = ActionExecutionService(
            db=db, settings=settings, celery_client=_FakeCeleryClient()
        ).retry_execution(
            organization=org,
            project_id=ctx["project_id"],
            proposal_id=ctx["proposal_id"],
            actor=approver,
            payload=ActionExecutionRetryRequest(expected_payload_sha256=ctx["approved_sha256"]),
        )
        retry_job = db.scalar(
            select(IngestionJob)
            .where(IngestionJob.action_execution_id == retried_exec.id)
            .order_by(IngestionJob.created_at.desc())
        )
        assert retry_job is not None
        retry_job_id = retry_job.id

    clean_executor = ActionExecutor(
        session_factory=factory, settings=settings, github_client=gh, token_service=tok
    )
    resumed = clean_executor.execute_action_job(ctx["org_id"], retry_job_id)
    assert resumed.outcome == "succeeded"
    assert resumed.status == ExecutionStatus.SUCCEEDED.value
    assert len(state.created_commits) == 1
    assert len(state.created_refs) == 1
    assert len(state.pull_requests) == 1

    # Also prove: when remote branch does NOT exist at BRANCH_OBJECTS_CREATED and main moved,
    # resume checks get_ref first, sees absent branch, then rejects main drift -> FAILED + STALE.
    state2 = _HardeningGitHubState()
    ctx2 = _seed_execution(db_engine, settings, state2, claim_running=True, attempt_count=1)
    with factory() as db:
        ex2 = ExecutionRepository(db).get_by_id(
            ctx2["org_id"], ctx2["project_id"], ctx2["execution_id"]
        )
        assert ex2 is not None
        ex2.current_stage = ExecutionStage.BRANCH_OBJECTS_CREATED.value
        ex2.resulting_tree_sha = "3" * 40
        ex2.resulting_commit_sha = "9" * 40
        ExecutionRepository(db).append_audit_event(
            execution=ex2,
            event_type=ExecutionAuditEventType.STAGE_ADVANCED,
            actor_user_id=None,
            previous_status=ExecutionStatus.RUNNING,
            new_status=ExecutionStatus.RUNNING,
            previous_stage=ExecutionStage.PREFLIGHT,
            new_stage=ExecutionStage.BRANCH_OBJECTS_CREATED,
            metadata={},
        )
        db.commit()
    state2.created_commits.append(
        {
            "sha": "9" * 40,
            "tree": {"sha": "3" * 40},
            "parents": [{"sha": state2.live_head_sha}],
            "message": "ok",
        }
    )
    state2.live_head_sha = "f" * 40  # Target branch moved, and branch ref was NEVER created.
    gh2 = GitHubAppClient(settings=settings, transport=_build_transport(state2))
    tok2 = GitHubTokenService(settings=settings, github_client=gh2, redis_client=None)
    exec2 = ActionExecutor(
        session_factory=factory, settings=settings, github_client=gh2, token_service=tok2
    )
    plan2 = _load_plan(factory, ctx2)
    try:
        exec2._resume_from_branch_objects_created(plan2)
        pytest.fail("Expected remote_branch_moved preflight failure")
    except ExecutionPreflightError as exc:
        assert exc.code == "remote_branch_moved"
        assert exc.remote_absent_confirmed is True
        fail_res = exec2._handle_execution_failure(plan=plan2, error=exc)
        assert fail_res.status == ExecutionStatus.FAILED.value
    with factory() as db:
        prop2_after = ApprovalRepository(db).get_by_id(
            ctx2["org_id"], ctx2["project_id"], ctx2["proposal_id"]
        )
        assert prop2_after is not None and prop2_after.status == ProposalStatus.STALE.value


def test_crash_after_remote_pr_creation_before_db_checkpoint_reconciles_without_duplicate_pr(
    db_engine: Engine,
) -> None:
    """Scenario 6: Crash after POST /pulls preserves NEEDS_RECONCILIATION and reuses PR #1."""
    pem = _generate_test_rsa_pem()
    settings = _test_settings(pem)
    state = _HardeningGitHubState()
    ctx = _seed_execution(db_engine, settings, state, claim_running=False, max_attempts=1)
    factory = _session_factory(db_engine)
    gh = GitHubAppClient(settings=settings, transport=_build_transport(state))
    tok = GitHubTokenService(settings=settings, github_client=gh, redis_client=None)
    executor = ActionExecutor(
        session_factory=factory, settings=settings, github_client=gh, token_service=tok
    )

    orig_stage_advance = executor._record_stage_advance

    def _crash_at_pr_created(**kwargs: Any) -> None:
        if kwargs.get("new_stage") == ExecutionStage.PULL_REQUEST_CREATED:
            raise RuntimeError("Simulated SIGKILL right after POST /pulls")
        orig_stage_advance(**kwargs)

    executor._record_stage_advance = _crash_at_pr_created  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="Simulated SIGKILL"):
        executor.execute_action_job(ctx["org_id"], ctx["job_id"])

    assert len(state.pull_requests) == 1
    assert state.pr_post_calls == 1
    with factory() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        assert ex is not None
        assert ex.current_stage == ExecutionStage.BRANCH_CREATED.value
        assert ex.created_pull_request_number is None

    _record_task_failure(
        factory,
        organization_id=ctx["org_id"],
        job_id=ctx["job_id"],
        error_code="worker_unexpected_error",
        retry_message="retry",
        final_message="Worker crashed after PR creation.",
    )

    with factory() as db:
        ex = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        assert ex is not None
        assert ex.status == ExecutionStatus.NEEDS_RECONCILIATION.value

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
        retry_job = db.scalar(
            select(IngestionJob)
            .where(IngestionJob.action_execution_id == retried.id)
            .order_by(IngestionJob.created_at.desc())
        )
        assert retry_job is not None
        retry_job_id = retry_job.id

    clean_executor = ActionExecutor(
        session_factory=factory, settings=settings, github_client=gh, token_service=tok
    )
    resumed = clean_executor.execute_action_job(ctx["org_id"], retry_job_id)
    assert resumed.outcome == "succeeded"
    assert resumed.status == ExecutionStatus.SUCCEEDED.value
    assert len(state.pull_requests) == 1
    assert state.pr_post_calls == 1
    with factory() as db:
        ex_final = ExecutionRepository(db).get_by_id(
            ctx["org_id"], ctx["project_id"], ctx["execution_id"]
        )
        assert ex_final is not None
        assert ex_final.created_pull_request_number == 1
        assert ex_final.current_stage == ExecutionStage.COMPLETED.value
