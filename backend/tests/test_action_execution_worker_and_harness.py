"""Regression tests for execute_action_task lifecycle and live GitHub harness safety."""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from celery.exceptions import Retry, SoftTimeLimitExceeded
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from redis.exceptions import RedisError
from sqlalchemy import Engine, delete
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.integrations.github import (
    GitHubAppClient,
    GitHubInsufficientPermissionsError,
    GitHubRepositoryNotAccessibleError,
)
from app.models.approval import ProposalActionType
from app.models.execution import ExecutionStage, ExecutionStatus
from app.models.integration import Integration, IntegrationProvider, IntegrationStatus
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository, RepositoryIndexStatus
from app.models.user import User
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.oske_repository import OSKERepository
from app.schemas.approval import (
    ActionProposalCreateRequest,
    ActionProposalDecisionRequest,
    ActionProposalExecuteRequest,
    ActionProposalSubmitRequest,
    ProposedFileOperation,
)
from app.services.action_executor import ActionExecutionResult, RetryableExecutionTaskError
from app.services.approval_service import (
    ApprovalConflictError,
    ApprovalService,
    ApprovalValidationError,
)
from app.services.execution_service import (
    ActionExecutionService,
    build_deterministic_proposal_branch_name,
)
from app.services.github_token_service import GitHubTokenService
from app.workers import ingestion_tasks
from tests import test_github_execution_live as live_harness


def _generate_test_rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


def _build_worker_settings(*, private_key_pem: str = "", **overrides: Any) -> Settings:
    params: dict[str, Any] = {
        "app_env": "test",
        "log_level": "WARNING",
        "redis_host": "127.0.0.1",
        "redis_port": 6379,
        "redis_db": 4,
        "celery_broker_db": 9,
        "celery_task_always_eager": True,
        "auth_jwt_secret_key": "test-jwt-secret-key-at-least-32-characters-long-12345",
        "auth_csrf_secret_key": "test-csrf-secret-key-different-from-jwt-secret-67890",
        "integration_encryption_key": "v1:MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
        "github_app_id": "12345",
        "github_app_slug": "opspilot-worker-test",
        "github_app_client_id": "Iv1.workertest",
        "github_app_client_secret": "worker-test-secret",
        "github_app_private_key": private_key_pem,
    }
    params.update(overrides)
    return Settings(**params)


def test_execute_action_task_success_uses_app_redis_db_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task initializes Redis from host/port/redis_db (not broker DB) and closes Redis cleanly."""
    settings = _build_worker_settings(redis_host="redis.local", redis_port=6388, redis_db=6)
    fake_session_factory = MagicMock()
    redis_ctor_kwargs: list[dict[str, Any]] = []
    redis_instance = MagicMock()
    captured_executor_kwargs: dict[str, Any] = {}
    org_id = uuid.uuid4()
    job_id = uuid.uuid4()
    exec_id = uuid.uuid4()

    def _fake_redis(**kwargs: Any) -> MagicMock:
        redis_ctor_kwargs.append(kwargs)
        return redis_instance

    class _FakeExecutor:
        def __init__(self, **kwargs: Any) -> None:
            captured_executor_kwargs.update(kwargs)

        def execute_action_job(
            self,
            organization_id: uuid.UUID,
            target_job_id: uuid.UUID,
            **_kw: Any,
        ) -> ActionExecutionResult:
            assert organization_id == org_id
            assert target_job_id == job_id
            return ActionExecutionResult(
                outcome="succeeded",
                job_id=target_job_id,
                execution_id=exec_id,
                status=ExecutionStatus.SUCCEEDED.value,
                error_code=None,
            )

    monkeypatch.setattr(ingestion_tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(ingestion_tasks, "get_session_factory", lambda: fake_session_factory)
    monkeypatch.setattr(ingestion_tasks, "Redis", _fake_redis)
    monkeypatch.setattr(ingestion_tasks, "ActionExecutor", _FakeExecutor)

    assert not hasattr(GitHubAppClient, "close")

    result = ingestion_tasks.execute_action_task.apply(
        kwargs={"organization_id": str(org_id), "job_id": str(job_id)}
    ).get()

    assert result == {
        "outcome": "succeeded",
        "job_id": str(job_id),
        "execution_id": str(exec_id),
        "status": ExecutionStatus.SUCCEEDED.value,
        "error_code": None,
    }
    assert redis_ctor_kwargs == [
        {
            "host": "redis.local",
            "port": 6388,
            "db": 6,
            "decode_responses": False,
            "socket_connect_timeout": 2,
            "socket_timeout": 2,
        }
    ]
    assert redis_ctor_kwargs[0]["db"] != settings.celery_broker_db
    assert isinstance(captured_executor_kwargs["github_client"], GitHubAppClient)
    assert captured_executor_kwargs["token_service"]._redis is redis_instance
    redis_instance.close.assert_called_once()


def test_execute_action_task_retryable_error_triggers_celery_retry_and_closes_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RetryableExecutionTaskError routes to Celery self.retry with countdown and closes Redis."""
    settings = _build_worker_settings()
    redis_instance = MagicMock()
    retry_calls: list[tuple[Exception, int | None]] = []

    class _RetryingExecutor:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def execute_action_job(self, *_args: Any, **_kwargs: Any) -> ActionExecutionResult:
            raise RetryableExecutionTaskError("GitHub rate limited", delay_seconds=42)

    def _fake_retry(
        *,
        exc: Exception,
        countdown: int | None = None,
    ) -> Retry:
        retry_calls.append((exc, countdown))
        raise Retry(exc=exc, when=countdown)

    monkeypatch.setattr(ingestion_tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(ingestion_tasks, "get_session_factory", MagicMock)
    monkeypatch.setattr(ingestion_tasks, "Redis", lambda **_kw: redis_instance)
    monkeypatch.setattr(ingestion_tasks, "ActionExecutor", _RetryingExecutor)
    monkeypatch.setattr(ingestion_tasks.execute_action_task, "retry", _fake_retry)

    with pytest.raises(Retry):
        ingestion_tasks.execute_action_task.run(
            organization_id=str(uuid.uuid4()),
            job_id=str(uuid.uuid4()),
        )

    assert len(retry_calls) == 1
    assert isinstance(retry_calls[0][0], RetryableExecutionTaskError)
    assert retry_calls[0][1] == 42
    redis_instance.close.assert_called_once()


@pytest.mark.parametrize(
    ("raised_exc", "expected_code"),
    [
        (RuntimeError("unexpected executor crash"), "unexpected_worker_error"),
        (SoftTimeLimitExceeded(), "task_time_limit_exceeded"),
    ],
)
def test_execute_action_task_failures_record_state_and_close_redis(
    monkeypatch: pytest.MonkeyPatch,
    raised_exc: Exception,
    expected_code: str,
) -> None:
    """Unexpected crashes & soft time limits record DB failure and always close Redis."""
    settings = _build_worker_settings()
    fake_session_factory = MagicMock()
    redis_instance = MagicMock()
    recorded_failures: list[dict[str, Any]] = []
    org_id = uuid.uuid4()
    job_id = uuid.uuid4()

    class _FailingExecutor:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def execute_action_job(self, *_args: Any, **_kwargs: Any) -> ActionExecutionResult:
            raise raised_exc

    def _capture_failure(session_factory: Any, **kwargs: Any) -> None:
        recorded_failures.append({"session_factory": session_factory, **kwargs})

    monkeypatch.setattr(ingestion_tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(ingestion_tasks, "get_session_factory", lambda: fake_session_factory)
    monkeypatch.setattr(ingestion_tasks, "Redis", lambda **_kw: redis_instance)
    monkeypatch.setattr(ingestion_tasks, "ActionExecutor", _FailingExecutor)
    monkeypatch.setattr(ingestion_tasks, "_record_task_failure", _capture_failure)

    with pytest.raises(type(raised_exc)):
        ingestion_tasks.execute_action_task.run(
            organization_id=str(org_id),
            job_id=str(job_id),
        )

    assert len(recorded_failures) == 1
    assert recorded_failures[0]["session_factory"] is fake_session_factory
    assert recorded_failures[0]["organization_id"] == org_id
    assert recorded_failures[0]["job_id"] == job_id
    assert recorded_failures[0]["error_code"] == expected_code
    redis_instance.close.assert_called_once()


def test_execute_action_task_redis_init_failure_records_failure_without_cleanup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If Redis initialization raises, failure is recorded safely with zero cleanup crash."""
    settings = _build_worker_settings()
    fake_session_factory = MagicMock()
    recorded_failures: list[dict[str, Any]] = []
    org_id = uuid.uuid4()
    job_id = uuid.uuid4()

    def _broken_redis(**_kwargs: Any) -> Any:
        raise RedisError("Connection refused during init")

    def _capture_failure(session_factory: Any, **kwargs: Any) -> None:
        recorded_failures.append({"session_factory": session_factory, **kwargs})

    monkeypatch.setattr(ingestion_tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(ingestion_tasks, "get_session_factory", lambda: fake_session_factory)
    monkeypatch.setattr(ingestion_tasks, "Redis", _broken_redis)
    monkeypatch.setattr(ingestion_tasks, "_record_task_failure", _capture_failure)

    with pytest.raises(RedisError, match="Connection refused during init"):
        ingestion_tasks.execute_action_task.run(
            organization_id=str(org_id),
            job_id=str(job_id),
        )

    assert len(recorded_failures) == 1
    assert recorded_failures[0]["organization_id"] == org_id
    assert recorded_failures[0]["job_id"] == job_id
    assert recorded_failures[0]["error_code"] == "unexpected_worker_error"


def test_execute_action_task_eager_end_to_end_with_mocked_github_transport(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end eager execute_action_task succeeds cleanly using PostgreSQL + MockTransport."""
    priv_pem = _generate_test_rsa_pem()
    settings = _build_worker_settings(private_key_pem=priv_pem, redis_db=15)
    session_factory = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    owner = "sandbox-org"
    repo_name = "sandbox-repo"
    default_branch = "main"
    base_commit_sha = "a" * 40
    base_tree_sha = "b" * 40
    new_blob_sha = "c" * 40
    new_tree_sha = "d" * 40
    new_commit_sha = "e" * 40
    repo_id_gh = 777001
    installation_id = 888001

    refs: dict[str, str] = {}
    pull_requests: list[dict[str, Any]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()

        if path == f"/app/installations/{installation_id}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": installation_id,
                    "app_id": 12345,
                    "account": {"id": 99, "login": owner, "type": "Organization"},
                    "repository_selection": "selected",
                    "permissions": {
                        "contents": "write",
                        "pull_requests": "write",
                        "metadata": "read",
                    },
                    "suspended_at": None,
                },
            )
        if path == f"/app/installations/{installation_id}/access_tokens" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                201,
                json={
                    "token": "ghs_worker_e2e",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "permissions": body.get("permissions", {}),
                },
            )
        if path == f"/repos/{owner}/{repo_name}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": repo_id_gh,
                    "name": repo_name,
                    "full_name": f"{owner}/{repo_name}",
                    "owner": {"login": owner},
                    "default_branch": default_branch,
                    "private": True,
                    "html_url": f"https://github.com/{owner}/{repo_name}",
                },
            )
        if path == f"/repos/{owner}/{repo_name}/branches/{default_branch}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "name": default_branch,
                    "commit": {
                        "sha": base_commit_sha,
                        "commit": {"tree": {"sha": base_tree_sha}},
                    },
                },
            )
        if path == f"/repos/{owner}/{repo_name}/git/commits/{base_commit_sha}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "sha": base_commit_sha,
                    "tree": {"sha": base_tree_sha},
                    "parents": [],
                    "message": "base commit",
                },
            )
        if path == f"/repos/{owner}/{repo_name}/git/trees/{base_tree_sha}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "sha": base_tree_sha,
                    "truncated": False,
                    "tree": [
                        {
                            "path": "README.md",
                            "mode": "100644",
                            "type": "blob",
                            "sha": "1" * 40,
                            "size": 12,
                        }
                    ],
                },
            )
        if path == f"/repos/{owner}/{repo_name}/git/blobs" and method == "POST":
            return httpx.Response(201, json={"sha": new_blob_sha})
        if path == f"/repos/{owner}/{repo_name}/git/trees" and method == "POST":
            return httpx.Response(201, json={"sha": new_tree_sha})
        if path == f"/repos/{owner}/{repo_name}/git/commits" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                201,
                json={
                    "sha": new_commit_sha,
                    "tree": {"sha": new_tree_sha},
                    "parents": [{"sha": p} for p in body["parents"]],
                    "message": body["message"],
                },
            )
        if path.startswith(f"/repos/{owner}/{repo_name}/git/ref/heads/") and method == "GET":
            ref_name = "refs/" + path.split("/git/ref/", 1)[1]
            sha = refs.get(ref_name)
            if sha is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"ref": ref_name, "object": {"sha": sha}})
        if path == f"/repos/{owner}/{repo_name}/git/refs" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            refs[body["ref"]] = body["sha"]
            return httpx.Response(201, json={"ref": body["ref"], "object": {"sha": body["sha"]}})
        if path == f"/repos/{owner}/{repo_name}/pulls" and method == "GET":
            return httpx.Response(200, json=pull_requests)
        if path == f"/repos/{owner}/{repo_name}/pulls" and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            pr_obj = {
                "number": 7,
                "url": f"https://api.github.com/repos/{owner}/{repo_name}/pulls/7",
                "html_url": f"https://github.com/{owner}/{repo_name}/pull/7",
                "state": "open",
                "title": body["title"],
                "body": body["body"],
                "head": {"ref": body["head"], "sha": refs[f"refs/heads/{body['head']}"]},
                "base": {"ref": body["base"]},
                "draft": bool(body.get("draft", False)),
            }
            pull_requests.append(pr_obj)
            return httpx.Response(201, json=pr_obj)
        if path == f"/repos/{owner}/{repo_name}/pulls/7" and method == "GET":
            return httpx.Response(200, json=pull_requests[0])
        if path == f"/repos/{owner}/{repo_name}/git/commits/{new_commit_sha}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "sha": new_commit_sha,
                    "tree": {"sha": new_tree_sha},
                    "parents": [{"sha": base_commit_sha}],
                    "message": "new commit",
                },
            )
        if path == f"/repos/{owner}/{repo_name}/git/trees/{new_tree_sha}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "sha": new_tree_sha,
                    "truncated": False,
                    "tree": [
                        {
                            "path": "README.md",
                            "mode": "100644",
                            "type": "blob",
                            "sha": "1" * 40,
                            "size": 12,
                        },
                        {
                            "path": "docs/added_note.md",
                            "mode": "100644",
                            "type": "blob",
                            "sha": new_blob_sha,
                            "size": 18,
                        },
                    ],
                },
            )
        return httpx.Response(404, json={"message": f"Unhandled mock route: {method} {path}"})

    transport = httpx.MockTransport(_mock_handler)
    mock_redis = MagicMock()

    monkeypatch.setattr(ingestion_tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(ingestion_tasks, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(ingestion_tasks, "Redis", lambda **_kw: mock_redis)
    monkeypatch.setattr(
        ingestion_tasks,
        "GitHubAppClient",
        lambda settings: GitHubAppClient(settings=settings, transport=transport),
    )

    class _NoOpCelery:
        def send_task(self, *_a: Any, **_kw: Any) -> Any:
            return MagicMock(id=str(uuid.uuid4()))

    suffix = uuid.uuid4().hex[:8]
    with session_factory() as db:
        author = User(
            email=f"author-{suffix}@opspilot.example",
            password_hash="!",
            full_name="Author",
            is_active=True,
        )
        reviewer = User(
            email=f"reviewer-{suffix}@opspilot.example",
            password_hash="!",
            full_name="Reviewer",
            is_active=True,
        )
        org = Organization(name=f"Worker Org {suffix}", slug=f"worker-org-{suffix}")
        db.add_all([author, reviewer, org])
        db.flush()
        db.add_all(
            [
                Membership(
                    organization_id=org.id,
                    user_id=author.id,
                    role=MembershipRole.MEMBER.value,
                ),
                Membership(
                    organization_id=org.id,
                    user_id=reviewer.id,
                    role=MembershipRole.OWNER.value,
                ),
            ]
        )
        project = Project(
            organization_id=org.id,
            name="Worker E2E Project",
            slug=f"worker-proj-{suffix}",
        )
        db.add(project)
        db.flush()
        integration = Integration(
            organization_id=org.id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=installation_id,
            external_account_id=99,
            external_account_login=owner,
            external_account_type="Organization",
            repository_selection="selected",
            permissions_json={"contents": "write", "pull_requests": "write", "metadata": "read"},
            status=IntegrationStatus.ACTIVE.value,
            connected_by_user_id=reviewer.id,
            last_validated_at=datetime.now(UTC),
        )
        db.add(integration)
        db.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=project.id,
            integration_id=integration.id,
            connected_by_user_id=reviewer.id,
            github_repo_id=repo_id_gh,
            owner_name=owner,
            repo_name=repo_name,
            full_name=f"{owner}/{repo_name}",
            default_branch=default_branch,
            is_private=True,
            html_url=f"https://github.com/{owner}/{repo_name}",
            index_status=RepositoryIndexStatus.READY.value,
        )
        db.add(repo)
        db.flush()
        snap = OSKERepository(db).record_snapshot_with_manifest(
            organization_id=org.id,
            project_id=project.id,
            repository_id=repo.id,
            commit_sha=base_commit_sha,
            tree_sha=base_tree_sha,
            branch_name=default_branch,
            status=RepositorySnapshotStatus.COMPLETE,
            expected_file_count=0,
            manifest_entries=[],
        )
        db.commit()

        approval_svc = ApprovalService(db=db, settings=settings)
        proposal = approval_svc.create_draft(
            organization=org,
            project_id=project.id,
            actor=author,
            payload=ActionProposalCreateRequest(
                repository_id=repo.id,
                source_snapshot_id=snap.id,
                action_type=ProposalActionType.CREATE_FILE,
                title="Add sandbox note",
                description="Worker E2E mocked validation.",
                target_branch=default_branch,
                base_commit_sha=base_commit_sha,
                file_operations=[
                    ProposedFileOperation(
                        path="docs/added_note.md",
                        operation_type="CREATE_FILE",
                        proposed_content="# Added Note\nOK\n",
                    )
                ],
            ),
        )
        submitted = approval_svc.submit_proposal(
            organization=org,
            project_id=project.id,
            proposal_id=proposal.id,
            actor=author,
            payload=ActionProposalSubmitRequest(),
        )
        approved = approval_svc.approve_proposal(
            organization=org,
            project_id=project.id,
            proposal_id=proposal.id,
            actor=reviewer,
            payload=ActionProposalDecisionRequest(
                expected_payload_sha256=submitted.payload_sha256,
                comment="Looks safe",
            ),
        )

        exec_svc = ActionExecutionService(
            db=db,
            settings=settings,
            celery_client=_NoOpCelery(),  # type: ignore[arg-type]
        )
        execution, _ = exec_svc.request_execution(
            organization=org,
            project_id=project.id,
            proposal_id=proposal.id,
            actor=reviewer,
            payload=ActionProposalExecuteRequest(
                expected_payload_sha256=approved.approved_payload_sha256,
            ),
        )
        job = IngestionJobRepository(db).get_active_action_execute_job(org.id, execution.id)
        assert job is not None
        org_id, project_id, proposal_id, job_id = org.id, project.id, proposal.id, job.id
        expected_branch = build_deterministic_proposal_branch_name(
            settings, proposal.id, approved.approved_payload_sha256 or ""
        )

    try:
        out = ingestion_tasks.execute_action_task.apply(
            kwargs={"organization_id": str(org_id), "job_id": str(job_id)}
        ).get()
        assert out["outcome"] == "succeeded"
        assert out["status"] == ExecutionStatus.SUCCEEDED.value
        assert refs == {f"refs/heads/{expected_branch}": new_commit_sha}
        mock_redis.close.assert_called_once()

        with session_factory() as verify_db:
            finished = ExecutionRepository(verify_db).get_by_proposal_id(
                org_id, project_id, proposal_id
            )
            assert finished is not None
            assert finished.status == ExecutionStatus.SUCCEEDED.value
            assert finished.current_stage == ExecutionStage.COMPLETED.value
            assert finished.created_pull_request_number == 7
    finally:
        with session_factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_live_github_harness_is_skipped_without_opt_in() -> None:
    """Live GitHub tests remain disabled unless OPSPILOT_RUN_LIVE_GITHUB_TESTS=1."""
    assert os.getenv(live_harness.LIVE_ENV_FLAG) != "1"
    with pytest.raises(live_harness.LiveGitHubHarnessSafetyError, match="disabled"):
        live_harness.assert_live_tests_explicitly_enabled({})
    with pytest.raises(live_harness.LiveGitHubHarnessSafetyError, match="disabled"):
        live_harness.assert_live_tests_explicitly_enabled(
            {
                live_harness.LIVE_ENV_FLAG: "0",
                live_harness.LIVE_REPO_ENV: "acme/disposable-repo",
            }
        )


@pytest.mark.parametrize(
    "bad_slug",
    [
        None,
        "",
        "   ",
        "hmmmmubashir/OpsPilot",
        "Hmmmmubashir/opspilot",
        "hmmmmubashir/OpsPilot.git",
        "OpsPilot",
        "owner/",
        "/repo",
        "acme/repo/extra",
        "https://github.com/acme/sandbox",
        "acme/../sandbox",
        "acme/.",
        "acme/bad repo",
    ],
)
def test_live_github_harness_rejects_protected_missing_and_malformed_repos(
    bad_slug: str | None,
) -> None:
    """Protected target hmmmmubashir/OpsPilot and invalid/missing slugs fail closed."""
    with pytest.raises(live_harness.LiveGitHubHarnessSafetyError):
        live_harness.parse_and_validate_disposable_repo_slug(bad_slug)

    env = {live_harness.LIVE_ENV_FLAG: "1"}
    if bad_slug is not None:
        env[live_harness.LIVE_REPO_ENV] = bad_slug
    with pytest.raises(live_harness.LiveGitHubHarnessSafetyError):
        live_harness.assert_live_tests_explicitly_enabled(env)


def test_live_github_harness_verifies_exact_repo_without_inferring_or_creating() -> None:
    """Verification uses exact GitHub API identity, never creates repos or falls back."""
    priv_pem = _generate_test_rsa_pem()
    settings = _build_worker_settings(private_key_pem=priv_pem)
    installation_id = 4455
    scenario = "valid"
    write_requests: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()
        if method == "POST" and "/access_tokens" not in path:
            write_requests.append((method, path))

        if path == f"/app/installations/{installation_id}" and method == "GET":
            perms = (
                {"contents": "read", "metadata": "read"}
                if scenario == "readonly"
                else {"contents": "write", "pull_requests": "write", "metadata": "read"}
            )
            return httpx.Response(
                200,
                json={
                    "id": installation_id,
                    "app_id": 12345,
                    "account": {"id": 10, "login": "sandbox-owner", "type": "User"},
                    "repository_selection": "selected",
                    "permissions": perms,
                    "suspended_at": None,
                },
            )
        if path == f"/app/installations/{installation_id}/access_tokens" and method == "POST":
            return httpx.Response(
                201,
                json={
                    "token": "ghs_verify_tok",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "permissions": {"contents": "read", "metadata": "read"},
                },
            )
        if path == "/repos/sandbox-owner/sandbox-repo" and method == "GET":
            if scenario == "missing":
                return httpx.Response(404, json={"message": "Not Found"})
            if scenario == "redirect_protected":
                return httpx.Response(
                    200,
                    json={
                        "id": 999,
                        "name": "OpsPilot",
                        "full_name": "hmmmmubashir/OpsPilot",
                        "owner": {"login": "hmmmmubashir"},
                        "default_branch": "master",
                        "private": False,
                        "html_url": "https://github.com/hmmmmubashir/OpsPilot",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": 31337,
                    "name": "sandbox-repo",
                    "full_name": "sandbox-owner/sandbox-repo",
                    "owner": {"login": "sandbox-owner"},
                    "default_branch": "main",
                    "private": True,
                    "html_url": "https://github.com/sandbox-owner/sandbox-repo",
                },
            )
        if path == "/installation/repositories" and method == "GET":
            repos = (
                [
                    {
                        "id": 99999,
                        "name": "unrelated-other-repo",
                        "full_name": "sandbox-owner/unrelated-other-repo",
                        "owner": {"login": "sandbox-owner"},
                        "default_branch": "main",
                        "private": True,
                        "html_url": "https://github.com/sandbox-owner/unrelated-other-repo",
                    }
                ]
                if scenario == "missing"
                else [
                    {
                        "id": 31337,
                        "name": "sandbox-repo",
                        "full_name": "sandbox-owner/sandbox-repo",
                        "owner": {"login": "sandbox-owner"},
                        "default_branch": "main",
                        "private": True,
                        "html_url": "https://github.com/sandbox-owner/sandbox-repo",
                    }
                ]
            )
            return httpx.Response(200, json={"total_count": len(repos), "repositories": repos})
        return httpx.Response(404, json={"message": f"Unexpected request {method} {path}"})

    client = GitHubAppClient(settings=settings, transport=httpx.MockTransport(_handler))

    scenario = "valid"
    inst_meta, repo_meta = live_harness.verify_live_disposable_repository(
        github_client=client,
        installation_id=installation_id,
        expected_owner="sandbox-owner",
        expected_repo="sandbox-repo",
    )
    assert inst_meta.installation_id == installation_id
    assert repo_meta.full_name == "sandbox-owner/sandbox-repo"
    assert write_requests == []

    scenario = "readonly"
    with pytest.raises(GitHubInsufficientPermissionsError):
        live_harness.verify_live_disposable_repository(
            github_client=client,
            installation_id=installation_id,
            expected_owner="sandbox-owner",
            expected_repo="sandbox-repo",
        )

    scenario = "missing"
    with pytest.raises(GitHubRepositoryNotAccessibleError):
        live_harness.verify_live_disposable_repository(
            github_client=client,
            installation_id=installation_id,
            expected_owner="sandbox-owner",
            expected_repo="sandbox-repo",
        )
    assert write_requests == []

    scenario = "redirect_protected"
    with pytest.raises(live_harness.LiveGitHubHarnessSafetyError, match="protected target"):
        live_harness.verify_live_disposable_repository(
            github_client=client,
            installation_id=installation_id,
            expected_owner="sandbox-owner",
            expected_repo="sandbox-repo",
        )


def test_live_harness_genuine_sync_manifest_deletions_overwrites_incomplete_and_provenance(
    db_engine: Engine,
) -> None:
    """Verify genuine sync produces real manifests, detects deletions, and blocks bad baselines."""
    import base64

    from sqlalchemy import select

    from app.models.document import Document, DocumentStatus, DocumentVersion
    from app.models.oske import RepositorySnapshotFile

    priv_pem = _generate_test_rsa_pem()
    settings = _build_worker_settings(private_key_pem=priv_pem, redis_db=15)
    session_factory = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    owner = "sandbox-org"
    repo_name = "disposable-app"
    default_branch = "main"
    installation_id = 771122
    repo_id_gh = 661122

    # Mocked repository revision state mutated cleanly across phases.
    state: dict[str, Any] = {
        "commit_sha": "1" * 40,
        "tree_sha": "2" * 40,
        "remote_commit_tree_override": None,
        "truncated_tree": False,
        "fail_blob_sha": None,
        "extra_remote_paths": set(),
        "files": {
            "README.md": {
                "sha": "a" * 40,
                "text": "# Disposable App\nInitial baseline.\n",
            },
            "src/app.py": {
                "sha": "b" * 40,
                "text": "def run() -> int:\n    return 1\n",
            },
            "docs/notes.md": {
                "sha": "c" * 40,
                "text": "# Notes\nInitial notes.\n",
            },
        },
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()

        if path == f"/app/installations/{installation_id}/access_tokens" and method == "POST":
            return httpx.Response(
                201,
                json={
                    "token": "ghs_sync_harness",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "permissions": {"contents": "read", "metadata": "read"},
                },
            )
        if path == f"/repos/{owner}/{repo_name}/branches/{default_branch}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "name": default_branch,
                    "commit": {
                        "sha": state["commit_sha"],
                        "commit": {"tree": {"sha": state["tree_sha"]}},
                    },
                },
            )
        if path.startswith(f"/repos/{owner}/{repo_name}/git/commits/") and method == "GET":
            sha = path.rsplit("/", 1)[-1]
            tree_sha = state["remote_commit_tree_override"] or state["tree_sha"]
            return httpx.Response(
                200,
                json={
                    "sha": sha,
                    "tree": {"sha": tree_sha},
                    "parents": [],
                    "message": "mock commit",
                },
            )
        if path.startswith(f"/repos/{owner}/{repo_name}/git/trees/") and method == "GET":
            files_map: dict[str, dict[str, str]] = state["files"]
            entries = [
                {
                    "path": fpath,
                    "mode": "100644",
                    "type": "blob",
                    "sha": meta["sha"],
                    "size": len(meta["text"].encode("utf-8")),
                }
                for fpath, meta in sorted(files_map.items())
            ]
            return httpx.Response(
                200,
                json={
                    "sha": state["tree_sha"],
                    "truncated": state["truncated_tree"],
                    "tree": entries,
                },
            )
        if path.startswith(f"/repos/{owner}/{repo_name}/git/blobs/") and method == "GET":
            blob_sha = path.rsplit("/", 1)[-1]
            if state["fail_blob_sha"] == blob_sha:
                return httpx.Response(422, json={"message": "Corrupted blob payload"})
            for meta in state["files"].values():
                if meta["sha"] == blob_sha:
                    raw = meta["text"].encode("utf-8")
                    return httpx.Response(
                        200,
                        json={
                            "sha": blob_sha,
                            "size": len(raw),
                            "encoding": "base64",
                            "content": base64.b64encode(raw).decode("ascii"),
                        },
                    )
            return httpx.Response(404, json={"message": "Blob not found"})
        if path.startswith(f"/repos/{owner}/{repo_name}/contents/") and method == "GET":
            rel_path = path.split(f"/repos/{owner}/{repo_name}/contents/", 1)[1]
            meta = state["files"].get(rel_path)
            if meta is not None:
                return httpx.Response(
                    200,
                    json={
                        "type": "file",
                        "path": rel_path,
                        "sha": meta["sha"],
                        "size": len(meta["text"].encode("utf-8")),
                    },
                )
            if rel_path in state["extra_remote_paths"]:
                return httpx.Response(
                    200,
                    json={"type": "file", "path": rel_path, "sha": "f" * 40, "size": 10},
                )
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(404, json={"message": f"Unhandled mock route {method} {path}"})

    gh_client = GitHubAppClient(settings=settings, transport=httpx.MockTransport(_handler))
    token_svc = GitHubTokenService(settings=settings, github_client=gh_client, redis_client=None)

    suffix = uuid.uuid4().hex[:8]
    with session_factory() as db:
        author = User(
            email=f"snap-author-{suffix}@opspilot.example",
            password_hash="!",
            full_name="Snap Author",
            is_active=True,
        )
        org = Organization(name=f"Snap Org {suffix}", slug=f"snap-org-{suffix}")
        db.add_all([author, org])
        db.flush()
        db.add(
            Membership(
                organization_id=org.id,
                user_id=author.id,
                role=MembershipRole.OWNER.value,
            )
        )
        project = Project(organization_id=org.id, name="Snap Proj", slug=f"snap-proj-{suffix}")
        db.add(project)
        db.flush()
        integ = Integration(
            organization_id=org.id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=installation_id,
            external_account_id=101,
            external_account_login=owner,
            external_account_type="Organization",
            repository_selection="selected",
            permissions_json={"contents": "write", "pull_requests": "write", "metadata": "read"},
            status=IntegrationStatus.ACTIVE.value,
            connected_by_user_id=author.id,
            last_validated_at=datetime.now(UTC),
        )
        db.add(integ)
        db.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=project.id,
            integration_id=integ.id,
            connected_by_user_id=author.id,
            github_repo_id=repo_id_gh,
            owner_name=owner,
            repo_name=repo_name,
            full_name=f"{owner}/{repo_name}",
            default_branch=default_branch,
            is_private=True,
            html_url=f"https://github.com/{owner}/{repo_name}",
            index_status=RepositoryIndexStatus.PENDING.value,
        )
        db.add(repo)
        db.commit()
        org_obj = org
        author_obj = author
        org_id, project_id, repo_id = org.id, project.id, repo.id

    try:
        # 1. Complete repository sync builds genuine manifest matching remote commit/tree/blobs.
        snap1, manifest1 = live_harness.sync_and_verify_disposable_snapshot(
            session_factory=session_factory,
            settings=settings,
            github_client=gh_client,
            token_service=token_svc,
            organization=org_obj,
            project_id=project_id,
            repository_id=repo_id,
            actor_user_id=author_obj.id,
            installation_id=installation_id,
            owner=owner,
            repo_name=repo_name,
            default_branch=default_branch,
            proposed_create_paths=["docs/brand_new.md"],
            force=True,
        )
        assert snap1.status == RepositorySnapshotStatus.COMPLETE.value
        assert snap1.branch_name == default_branch
        assert snap1.commit_sha == "1" * 40
        assert snap1.tree_sha == "2" * 40
        assert manifest1 == {
            "README.md": "a" * 40,
            "src/app.py": "b" * 40,
            "docs/notes.md": "c" * 40,
        }

        # 2. Proposed CREATE_FILE cannot overwrite an existing synced file OR remote file.
        with pytest.raises(live_harness.LiveGitHubHarnessSafetyError, match="already exists"):
            live_harness.sync_and_verify_disposable_snapshot(
                session_factory=session_factory,
                settings=settings,
                github_client=gh_client,
                token_service=token_svc,
                organization=org_obj,
                project_id=project_id,
                repository_id=repo_id,
                actor_user_id=author_obj.id,
                installation_id=installation_id,
                owner=owner,
                repo_name=repo_name,
                default_branch=default_branch,
                proposed_create_paths=["src/app.py"],
                force=False,
            )
        state["extra_remote_paths"].add("unindexed.bin")
        with pytest.raises(live_harness.LiveGitHubHarnessSafetyError, match="exists remotely"):
            live_harness.sync_and_verify_disposable_snapshot(
                session_factory=session_factory,
                settings=settings,
                github_client=gh_client,
                token_service=token_svc,
                organization=org_obj,
                project_id=project_id,
                repository_id=repo_id,
                actor_user_id=author_obj.id,
                installation_id=installation_id,
                owner=owner,
                repo_name=repo_name,
                default_branch=default_branch,
                proposed_create_paths=["unindexed.bin"],
                force=False,
            )
        state["extra_remote_paths"].clear()

        with session_factory() as db:
            approval_svc = ApprovalService(db=db, settings=settings)
            with pytest.raises(ApprovalValidationError, match="already exists"):
                approval_svc.create_draft(
                    organization=org_obj,
                    project_id=project_id,
                    actor=author_obj,
                    payload=ActionProposalCreateRequest(
                        repository_id=repo_id,
                        source_snapshot_id=snap1.id,
                        action_type=ProposalActionType.CREATE_FILE,
                        title="Overwrite existing file check",
                        description="Must reject overwrite via CREATE_FILE.",
                        target_branch=default_branch,
                        base_commit_sha=snap1.commit_sha,
                        file_operations=[
                            ProposedFileOperation(
                                path="src/app.py",
                                operation_type="CREATE_FILE",
                                proposed_content="# overwrite\n",
                            )
                        ],
                    ),
                )

        # 3. Deleted remote file marks Document DELETED and disappears from subsequent snapshot.
        del state["files"]["docs/notes.md"]
        state["commit_sha"] = "3" * 40
        state["tree_sha"] = "4" * 40

        snap2, manifest2 = live_harness.sync_and_verify_disposable_snapshot(
            session_factory=session_factory,
            settings=settings,
            github_client=gh_client,
            token_service=token_svc,
            organization=org_obj,
            project_id=project_id,
            repository_id=repo_id,
            actor_user_id=author_obj.id,
            installation_id=installation_id,
            owner=owner,
            repo_name=repo_name,
            default_branch=default_branch,
            proposed_create_paths=["docs/notes.md"],
            force=False,
        )
        assert snap2.commit_sha == "3" * 40
        assert snap2.tree_sha == "4" * 40
        assert manifest2 == {"README.md": "a" * 40, "src/app.py": "b" * 40}

        with session_factory() as db:
            deleted_doc = db.scalar(
                select(Document).where(
                    Document.organization_id == org_id,
                    Document.repository_id == repo_id,
                    Document.file_path == "docs/notes.md",
                )
            )
            assert deleted_doc is not None
            assert deleted_doc.status == DocumentStatus.DELETED.value

            # Cannot DELETE/MODIFY deleted file against snap2, and snap1's blobs match Version rows.
            approval_svc = ApprovalService(db=db, settings=settings)
            with pytest.raises(ApprovalValidationError, match="was not found"):
                approval_svc.create_draft(
                    organization=org_obj,
                    project_id=project_id,
                    actor=author_obj,
                    payload=ActionProposalCreateRequest(
                        repository_id=repo_id,
                        source_snapshot_id=snap2.id,
                        action_type=ProposalActionType.DELETE_FILE,
                        title="Delete already-removed file",
                        description="Must reject missing path.",
                        target_branch=default_branch,
                        base_commit_sha=snap2.commit_sha,
                        file_operations=[
                            ProposedFileOperation(
                                path="docs/notes.md",
                                operation_type="DELETE_FILE",
                                expected_blob_sha="c" * 40,
                            )
                        ],
                    ),
                )
            ver_sha = db.scalar(
                select(DocumentVersion.git_blob_sha)
                .join(
                    RepositorySnapshotFile,
                    (RepositorySnapshotFile.organization_id == DocumentVersion.organization_id)
                    & (RepositorySnapshotFile.document_version_id == DocumentVersion.id),
                )
                .where(
                    RepositorySnapshotFile.snapshot_id == snap2.id,
                    RepositorySnapshotFile.file_path == "src/app.py",
                )
            )
            assert ver_sha == "b" * 40

        # 4. Authoritative provenance mismatch between synced snapshot and remote commit is blocked.
        state["remote_commit_tree_override"] = "9" * 40
        with pytest.raises(live_harness.LiveGitHubHarnessSafetyError, match="provenance"):
            live_harness.sync_and_verify_disposable_snapshot(
                session_factory=session_factory,
                settings=settings,
                github_client=gh_client,
                token_service=token_svc,
                organization=org_obj,
                project_id=project_id,
                repository_id=repo_id,
                actor_user_id=author_obj.id,
                installation_id=installation_id,
                owner=owner,
                repo_name=repo_name,
                default_branch=default_branch,
                force=True,
            )
        state["remote_commit_tree_override"] = None

        # 5. Incomplete/truncated tree failure produces INCOMPLETE snapshot and blocks proposals.
        state["commit_sha"] = "5" * 40
        state["tree_sha"] = "6" * 40
        state["files"]["src/new_fail.py"] = {"sha": "d" * 40, "text": "x = 1\n"}
        state["fail_blob_sha"] = "d" * 40
        with pytest.raises(live_harness.LiveGitHubHarnessSafetyError, match="COMPLETE snapshot"):
            live_harness.sync_and_verify_disposable_snapshot(
                session_factory=session_factory,
                settings=settings,
                github_client=gh_client,
                token_service=token_svc,
                organization=org_obj,
                project_id=project_id,
                repository_id=repo_id,
                actor_user_id=author_obj.id,
                installation_id=installation_id,
                owner=owner,
                repo_name=repo_name,
                default_branch=default_branch,
                force=False,
            )

        with session_factory() as db:
            incomplete_snap = OSKERepository(db).get_latest_snapshot(
                org_id,
                project_id,
                repo_id,
                branch_name=default_branch,
            )
            assert incomplete_snap is not None
            assert incomplete_snap.status == RepositorySnapshotStatus.INCOMPLETE.value

            approval_svc = ApprovalService(db=db, settings=settings)
            # Both the INCOMPLETE snapshot itself AND older COMPLETE snap2 are rejected.
            with pytest.raises(ApprovalConflictError, match="incomplete"):
                approval_svc.create_draft(
                    organization=org_obj,
                    project_id=project_id,
                    actor=author_obj,
                    payload=ActionProposalCreateRequest(
                        repository_id=repo_id,
                        source_snapshot_id=incomplete_snap.id,
                        action_type=ProposalActionType.CREATE_FILE,
                        title="Incomplete snapshot check",
                        description="Must reject incomplete snapshot.",
                        target_branch=default_branch,
                        base_commit_sha=incomplete_snap.commit_sha,
                        file_operations=[
                            ProposedFileOperation(
                                path="docs/safe_new.md",
                                operation_type="CREATE_FILE",
                                proposed_content="# test\n",
                            )
                        ],
                    ),
                )
            with pytest.raises(ApprovalConflictError, match="incomplete"):
                approval_svc.create_draft(
                    organization=org_obj,
                    project_id=project_id,
                    actor=author_obj,
                    payload=ActionProposalCreateRequest(
                        repository_id=repo_id,
                        source_snapshot_id=snap2.id,
                        action_type=ProposalActionType.CREATE_FILE,
                        title="Older complete blocked by newer incomplete",
                        description="Must fail closed when newer snapshot is incomplete.",
                        target_branch=default_branch,
                        base_commit_sha=snap2.commit_sha,
                        file_operations=[
                            ProposedFileOperation(
                                path="docs/safe_new.md",
                                operation_type="CREATE_FILE",
                                proposed_content="# test\n",
                            )
                        ],
                    ),
                )

            # Truncated recursive tree without subtrees recorded safely as empty cannot serve as
            # valid write baseline when marked incomplete.
            truncated_snap = OSKERepository(db).record_snapshot_with_manifest(
                organization_id=org_id,
                project_id=project_id,
                repository_id=repo_id,
                branch_name=default_branch,
                commit_sha="7" * 40,
                tree_sha="8" * 40,
                status=RepositorySnapshotStatus.INCOMPLETE,
                expected_file_count=1,
                manifest_entries=[],
            )
            db.commit()
            with pytest.raises(ApprovalConflictError, match="incomplete"):
                approval_svc.create_draft(
                    organization=org_obj,
                    project_id=project_id,
                    actor=author_obj,
                    payload=ActionProposalCreateRequest(
                        repository_id=repo_id,
                        source_snapshot_id=truncated_snap.id,
                        action_type=ProposalActionType.CREATE_FILE,
                        title="Truncated incomplete snapshot check",
                        description="Must reject truncated incomplete snapshot.",
                        target_branch=default_branch,
                        base_commit_sha=truncated_snap.commit_sha,
                        file_operations=[
                            ProposedFileOperation(
                                path="docs/safe_new.md",
                                operation_type="CREATE_FILE",
                                proposed_content="# test\n",
                            )
                        ],
                    ),
                )
    finally:
        with session_factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()
