"""Opt-in live GitHub controlled execution harness targeting a disposable repository only.

This suite NEVER runs in default CI. Execution requires BOTH:
1. ``OPSPILOT_RUN_LIVE_GITHUB_TESTS=1``
2. ``OPSPILOT_LIVE_GITHUB_TEST_REPO=<owner>/<disposable-repo>`` (never ``hmmmmubashir/OpsPilot``)
3. ``OPSPILOT_LIVE_GITHUB_INSTALLATION_ID=<integer-installation-id>``
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.integrations.github import (
    GITHUB_READ_ONLY_PERMISSIONS,
    GitHubAppClient,
    GitHubInstallationMetadata,
    GitHubInsufficientPermissionsError,
    GitHubRepositoryMetadata,
)
from app.models.approval import ProposalActionType, ProposalStatus
from app.models.document import Document
from app.models.execution import ExecutionStage, ExecutionStatus
from app.models.integration import Integration, IntegrationProvider, IntegrationStatus
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshot, RepositorySnapshotFile, RepositorySnapshotStatus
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
from app.services.approval_service import ApprovalService
from app.services.execution_service import ActionExecutionService
from app.services.github_token_service import GitHubTokenService
from app.services.repository_sync_service import RepositorySyncExecutor, RepositorySyncService
from app.workers.ingestion_tasks import execute_action_task

LIVE_ENV_FLAG = "OPSPILOT_RUN_LIVE_GITHUB_TESTS"
LIVE_REPO_ENV = "OPSPILOT_LIVE_GITHUB_TEST_REPO"
LIVE_INSTALLATION_ID_ENV = "OPSPILOT_LIVE_GITHUB_INSTALLATION_ID"

PROTECTED_REPOSITORIES: frozenset[str] = frozenset({"hmmmmubashir/opspilot"})
_OWNER_SEGMENT_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class LiveGitHubHarnessSafetyError(ValueError):
    """Raised whenever live GitHub target safety preconditions fail."""


def parse_and_validate_disposable_repo_slug(raw_slug: str | None) -> tuple[str, str]:
    """Validate an explicit ``owner/repository`` slug and reject protected targets."""
    if raw_slug is None or not raw_slug.strip():
        raise LiveGitHubHarnessSafetyError(
            f"{LIVE_REPO_ENV} must be explicitly set to '<owner>/<repository>'."
        )

    cleaned = raw_slug.strip()
    if any(ch.isspace() for ch in cleaned) or "\\" in cleaned or "://" in cleaned:
        raise LiveGitHubHarnessSafetyError(
            f"Malformed {LIVE_REPO_ENV} value {raw_slug!r}; expected '<owner>/<repository>'."
        )

    parts = cleaned.split("/")
    if len(parts) != 2:
        raise LiveGitHubHarnessSafetyError(
            f"Malformed {LIVE_REPO_ENV} value {raw_slug!r}; expected '<owner>/<repository>'."
        )

    owner, repo = parts
    canonical_repo = repo[:-4] if repo.lower().endswith(".git") else repo
    if (
        not _OWNER_SEGMENT_RE.fullmatch(owner)
        or not _REPO_SEGMENT_RE.fullmatch(canonical_repo)
        or canonical_repo in {".", ".."}
        or ".." in canonical_repo
    ):
        raise LiveGitHubHarnessSafetyError(
            f"Malformed {LIVE_REPO_ENV} repository slug {raw_slug!r}."
        )

    normalized_full = f"{owner}/{canonical_repo}".lower()
    if normalized_full in PROTECTED_REPOSITORIES:
        raise LiveGitHubHarnessSafetyError(
            f"Refusing to run live GitHub write tests against protected repository "
            f"'{owner}/{canonical_repo}'."
        )

    return owner, canonical_repo


def assert_live_tests_explicitly_enabled(
    env: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Require explicit opt-in env flag and validated disposable repository slug."""
    source = os.environ if env is None else env
    if source.get(LIVE_ENV_FLAG) != "1":
        raise LiveGitHubHarnessSafetyError(
            f"Live GitHub execution tests are disabled unless {LIVE_ENV_FLAG}=1 is set."
        )
    return parse_and_validate_disposable_repo_slug(source.get(LIVE_REPO_ENV))


def verify_live_disposable_repository(
    *,
    github_client: GitHubAppClient,
    installation_id: int,
    expected_owner: str,
    expected_repo: str,
) -> tuple[GitHubInstallationMetadata, GitHubRepositoryMetadata]:
    """Verify exact installation permissions and remote repository identity without inferring."""
    parse_and_validate_disposable_repo_slug(f"{expected_owner}/{expected_repo}")
    if installation_id <= 0:
        raise LiveGitHubHarnessSafetyError("installation_id must be a positive integer.")

    installation_meta = github_client.get_installation(installation_id)
    if (
        installation_meta.permissions.get("contents") != "write"
        or installation_meta.permissions.get("pull_requests") != "write"
    ):
        raise GitHubInsufficientPermissionsError(
            "GitHub App installation lacks 'contents: write' and 'pull_requests: write' "
            "for live execution validation."
        )

    read_token = github_client.mint_installation_token(
        installation_id,
        permissions=dict(GITHUB_READ_ONLY_PERMISSIONS),
    )
    repo_meta = github_client.get_repository(
        read_token.token,
        owner=expected_owner,
        repo=expected_repo,
    )

    canonical_full = repo_meta.full_name.strip().lower()
    if canonical_full in PROTECTED_REPOSITORIES:
        raise LiveGitHubHarnessSafetyError(
            f"GitHub resolved repository to protected target '{repo_meta.full_name}'."
        )

    expected_full = f"{expected_owner}/{expected_repo}".lower()
    if (
        canonical_full != expected_full
        or repo_meta.owner_name.lower() != expected_owner.lower()
        or repo_meta.repo_name.lower() != expected_repo.lower()
    ):
        raise LiveGitHubHarnessSafetyError(
            f"GitHub repository identity mismatch: expected '{expected_owner}/{expected_repo}', "
            f"got '{repo_meta.full_name}'."
        )

    accessible_meta = github_client.get_installation_repository(
        read_token.token,
        github_repo_id=repo_meta.github_repo_id,
    )
    if accessible_meta.github_repo_id != repo_meta.github_repo_id:
        raise LiveGitHubHarnessSafetyError(
            "Installation repository enumeration returned a mismatched repository ID."
        )

    return installation_meta, repo_meta


class _NoOpCelery:
    """Stub Celery dispatcher for inline sync/execution harness calls."""

    def send_task(self, *_args: object, **_kwargs: object) -> object:
        class _Dummy:
            id = str(uuid.uuid4())

        return _Dummy()


def sync_and_verify_disposable_snapshot(
    *,
    session_factory: sessionmaker[Session],
    settings: Settings,
    github_client: GitHubAppClient,
    token_service: GitHubTokenService,
    organization: Organization,
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    installation_id: int,
    owner: str,
    repo_name: str,
    default_branch: str,
    proposed_create_paths: list[str] | None = None,
    force: bool = True,
) -> tuple[RepositorySnapshot, dict[str, str]]:
    """Run RepositorySyncExecutor ingestion and verify snapshot completeness and provenance."""
    with session_factory() as db:
        sync_svc = RepositorySyncService(
            db=db,
            settings=settings,
            github_client=github_client,
            token_service=token_service,
            celery_client=_NoOpCelery(),  # type: ignore[arg-type]
        )
        sync_job = sync_svc.trigger_repository_sync(
            organization,
            project_id,
            repository_id,
            actor_user_id=actor_user_id,
            force=force,
        )
        sync_job_id = sync_job.id

    executor = RepositorySyncExecutor(
        session_factory=session_factory,
        settings=settings,
        github_client=github_client,
        token_service=token_service,
    )
    sync_result = executor.execute_sync_job(
        organization.id,
        sync_job_id,
        queued_via_celery=False,
    )
    if (
        sync_result.outcome not in {"completed", "noop_unchanged"}
        or sync_result.snapshot_id is None
        or sync_result.snapshot_status != RepositorySnapshotStatus.COMPLETE.value
    ):
        raise LiveGitHubHarnessSafetyError(
            "Repository synchronization did not produce a COMPLETE snapshot "
            f"(outcome={sync_result.outcome}, snapshot_status={sync_result.snapshot_status})."
        )

    read_token = github_client.mint_installation_token(
        installation_id,
        permissions=dict(GITHUB_READ_ONLY_PERMISSIONS),
    )
    remote_head = github_client.get_branch_head(
        read_token.token,
        owner=owner,
        repo=repo_name,
        branch=default_branch,
    )
    remote_commit = github_client.get_git_commit(
        read_token.token,
        owner=owner,
        repo=repo_name,
        commit_sha=remote_head.commit_sha,
    )

    with session_factory() as db:
        snapshot = OSKERepository(db).get_snapshot_by_id(
            organization.id,
            project_id,
            repository_id,
            sync_result.snapshot_id,
        )
        if snapshot is None or snapshot.status != RepositorySnapshotStatus.COMPLETE.value:
            raise LiveGitHubHarnessSafetyError(
                "Persisted snapshot is missing or incomplete after synchronization."
            )
        if (
            snapshot.branch_name != default_branch
            or snapshot.commit_sha.lower() != remote_head.commit_sha.lower()
            or snapshot.tree_sha.lower() != remote_head.tree_sha.lower()
            or remote_commit.tree_sha.lower() != remote_head.tree_sha.lower()
        ):
            raise LiveGitHubHarnessSafetyError(
                "Synced snapshot commit/tree/branch provenance does not match authoritative "
                "remote HEAD."
            )

        manifest_rows = db.execute(
            select(RepositorySnapshotFile, Document.file_path)
            .join(
                Document,
                (Document.organization_id == RepositorySnapshotFile.organization_id)
                & (Document.project_id == RepositorySnapshotFile.project_id)
                & (Document.repository_id == RepositorySnapshotFile.repository_id)
                & (Document.id == RepositorySnapshotFile.document_id),
            )
            .where(
                RepositorySnapshotFile.organization_id == organization.id,
                RepositorySnapshotFile.project_id == project_id,
                RepositorySnapshotFile.repository_id == repository_id,
                RepositorySnapshotFile.snapshot_id == snapshot.id,
            )
        ).all()
        if len(manifest_rows) != snapshot.expected_file_count:
            raise LiveGitHubHarnessSafetyError(
                f"Snapshot manifest file count ({len(manifest_rows)}) disagreed with "
                f"expected_file_count ({snapshot.expected_file_count})."
            )
        manifest_map: dict[str, str] = {}
        for snap_file, doc_path in manifest_rows:
            if not snap_file.git_blob_sha:
                raise LiveGitHubHarnessSafetyError(
                    f"Manifest entry '{snap_file.file_path}' is missing git_blob_sha."
                )
            manifest_map[doc_path] = snap_file.git_blob_sha

    if proposed_create_paths:
        for candidate in proposed_create_paths:
            if candidate in manifest_map:
                raise LiveGitHubHarnessSafetyError(
                    f"Proposed CREATE_FILE path '{candidate}' already exists in repository "
                    "baseline."
                )
            remote_existing = github_client.get_path_content_at_ref(
                read_token.token,
                owner=owner,
                repo=repo_name,
                path=candidate,
                ref=snapshot.commit_sha,
            )
            if remote_existing is not None:
                raise LiveGitHubHarnessSafetyError(
                    f"Proposed CREATE_FILE path '{candidate}' exists remotely at "
                    f"{snapshot.commit_sha[:12]}."
                )

    return snapshot, manifest_map


pytestmark = pytest.mark.skipif(
    os.getenv(LIVE_ENV_FLAG) != "1",
    reason=(
        "Opt-in live GitHub execution validation disabled in default CI "
        f"(set {LIVE_ENV_FLAG}=1 and {LIVE_REPO_ENV}=<owner>/<disposable-repo> to run)."
    ),
)


def test_live_disposable_github_controlled_pr_execution(db_engine: Engine) -> None:
    """Controlled live end-to-end PR validation against an explicitly supplied disposable repo."""
    owner, repo_name = assert_live_tests_explicitly_enabled()
    raw_inst_id = (os.getenv(LIVE_INSTALLATION_ID_ENV) or "").strip()
    if not raw_inst_id.isdigit() or int(raw_inst_id) <= 0:
        raise LiveGitHubHarnessSafetyError(
            f"{LIVE_INSTALLATION_ID_ENV} must be explicitly configured as a positive integer."
        )
    installation_id = int(raw_inst_id)

    settings: Settings = get_settings()
    github_client = GitHubAppClient(settings=settings)
    github_client.ensure_app_configured()

    inst_meta, repo_meta = verify_live_disposable_repository(
        github_client=github_client,
        installation_id=installation_id,
        expected_owner=owner,
        expected_repo=repo_name,
    )

    session_factory = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    suffix = uuid.uuid4().hex[:8]
    with session_factory() as db:
        author = User(
            email=f"live-author-{suffix}@opspilot.example",
            password_hash="!",
            full_name="Live Author",
            is_active=True,
        )
        reviewer = User(
            email=f"live-reviewer-{suffix}@opspilot.example",
            password_hash="!",
            full_name="Live Reviewer",
            is_active=True,
        )
        org = Organization(name=f"Live GH {suffix}", slug=f"live-gh-{suffix}")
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
            name="Live GitHub Sandbox",
            slug=f"live-gh-proj-{suffix}",
        )
        db.add(project)
        db.flush()
        integration = Integration(
            organization_id=org.id,
            provider=IntegrationProvider.GITHUB.value,
            installation_id=installation_id,
            external_account_id=inst_meta.account_id,
            external_account_login=inst_meta.account_login,
            external_account_type=inst_meta.account_type,
            repository_selection=inst_meta.repository_selection,
            permissions_json=inst_meta.permissions,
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
            github_repo_id=repo_meta.github_repo_id,
            owner_name=repo_meta.owner_name,
            repo_name=repo_meta.repo_name,
            full_name=repo_meta.full_name,
            default_branch=repo_meta.default_branch,
            is_private=repo_meta.is_private,
            html_url=repo_meta.html_url,
            index_status=RepositoryIndexStatus.PENDING.value,
        )
        db.add(repo)
        db.commit()
        org_id, project_id, repo_id = org.id, project.id, repo.id
        author_obj, reviewer_obj = author, reviewer

    try:
        token_service = GitHubTokenService(settings=settings, github_client=github_client)
        sandbox_path = f"opspilot_live_validation_{suffix}.md"
        snap, _manifest = sync_and_verify_disposable_snapshot(
            session_factory=session_factory,
            settings=settings,
            github_client=github_client,
            token_service=token_service,
            organization=org,
            project_id=project_id,
            repository_id=repo_id,
            actor_user_id=reviewer_obj.id,
            installation_id=installation_id,
            owner=repo_meta.owner_name,
            repo_name=repo_meta.repo_name,
            default_branch=repo_meta.default_branch,
            proposed_create_paths=[sandbox_path],
            force=True,
        )

        with session_factory() as db:
            approval_svc = ApprovalService(db=db, settings=settings)
            proposal = approval_svc.create_draft(
                organization=org,
                project_id=project_id,
                actor=author_obj,
                payload=ActionProposalCreateRequest(
                    repository_id=repo_id,
                    source_snapshot_id=snap.id,
                    action_type=ProposalActionType.CREATE_FILE,
                    title=f"Live validation smoke file ({suffix})",
                    description="Controlled live GitHub execution validation on disposable repo.",
                    target_branch=repo_meta.default_branch,
                    base_commit_sha=snap.commit_sha,
                    file_operations=[
                        ProposedFileOperation(
                            path=sandbox_path,
                            operation_type="CREATE_FILE",
                            proposed_content=f"# OpsPilot Live Validation\nRun: {suffix}\n",
                        )
                    ],
                ),
            )
            submitted = approval_svc.submit_proposal(
                organization=org,
                project_id=project_id,
                proposal_id=proposal.id,
                actor=author_obj,
                payload=ActionProposalSubmitRequest(),
            )
            assert submitted.status == ProposalStatus.PENDING_APPROVAL.value
            approved = approval_svc.approve_proposal(
                organization=org,
                project_id=project_id,
                proposal_id=proposal.id,
                actor=reviewer_obj,
                payload=ActionProposalDecisionRequest(
                    expected_payload_sha256=submitted.payload_sha256,
                    comment="Approved for disposable live validation",
                ),
            )
            assert approved.status == ProposalStatus.APPROVED.value

            exec_svc = ActionExecutionService(
                db=db,
                settings=settings,
                celery_client=_NoOpCelery(),  # type: ignore[arg-type]
            )
            execution, _ = exec_svc.request_execution(
                organization=org,
                project_id=project_id,
                proposal_id=proposal.id,
                actor=reviewer_obj,
                payload=ActionProposalExecuteRequest(
                    expected_payload_sha256=approved.approved_payload_sha256,
                ),
            )
            active_job = IngestionJobRepository(db).get_active_action_execute_job(
                org_id, execution.id
            )
            assert active_job is not None
            job_id = active_job.id
            proposal_id = proposal.id

        task_out = execute_action_task.apply(
            kwargs={"organization_id": str(org_id), "job_id": str(job_id)}
        ).get()
        assert task_out["status"] == ExecutionStatus.SUCCEEDED.value

        with session_factory() as db:
            final_exec = ExecutionRepository(db).get_by_proposal_id(org_id, project_id, proposal_id)
            assert final_exec is not None
            assert final_exec.status == ExecutionStatus.SUCCEEDED.value
            assert final_exec.current_stage == ExecutionStage.COMPLETED.value
            assert final_exec.created_pull_request_number is not None
            assert final_exec.pull_request_url is not None
    finally:
        with session_factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()
