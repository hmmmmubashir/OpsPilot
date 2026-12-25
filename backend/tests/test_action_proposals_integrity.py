"""PostgreSQL model integrity, canonical payload hashing, validation, and trigger tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.models.approval import (
    ActionProposal,
    ProposalActionType,
    ProposalAuditEvent,
    ProposalAuditEventType,
    ProposalStatus,
)
from app.models.investigation import Investigation
from app.models.membership import Membership, MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshot, RepositorySnapshotStatus
from app.models.project import Project
from app.models.repository import Repository
from app.models.user import User
from app.schemas.approval import (
    EvidenceReferenceSnapshot,
    FileOperationSourceMetadata,
    ProposedFileOperation,
    PullRequestProposalSpec,
)
from app.services.proposal_integrity import (
    PAYLOAD_SCHEMA_VERSION,
    ProposalValidationError,
    compute_canonical_payload_and_hash,
    validate_and_normalize_proposal_payload,
    verify_proposal_payload_integrity,
)


def _seed_tenant_repo_and_snapshot(
    db_session: Session,
    *,
    suffix: str,
) -> tuple[Organization, User, Project, Repository, RepositorySnapshot, Investigation]:
    org = Organization(name=f"Org {suffix}", slug=f"org-{suffix}")
    user = User(
        email=f"user-{suffix}@example.com",
        password_hash="argon2-test-hash",
        full_name=f"User {suffix}",
    )
    db_session.add_all([org, user])
    db_session.flush()

    membership = Membership(
        organization_id=org.id,
        user_id=user.id,
        role=MembershipRole.OWNER.value,
    )
    project = Project(
        organization_id=org.id,
        name=f"Project {suffix}",
        slug=f"proj-{suffix}",
    )
    db_session.add_all([membership, project])
    db_session.flush()

    repo = Repository(
        organization_id=org.id,
        project_id=project.id,
        github_repo_id=abs(hash(suffix)) % 10_000_000 + 1000,
        owner_name="acme",
        repo_name=f"repo-{suffix}",
        full_name=f"acme/repo-{suffix}",
        default_branch="main",
        is_private=True,
        html_url=f"https://github.com/acme/repo-{suffix}",
    )
    db_session.add(repo)
    db_session.flush()

    snapshot = RepositorySnapshot(
        organization_id=org.id,
        project_id=project.id,
        repository_id=repo.id,
        branch_name="main",
        commit_sha="a" * 40,
        tree_sha="b" * 40,
        status=RepositorySnapshotStatus.COMPLETE.value,
        file_count=1,
        expected_file_count=1,
    )
    investigation = Investigation(
        organization_id=org.id,
        project_id=project.id,
        repository_id=repo.id,
        snapshot_id=None,
        created_by_user_id=user.id,
        question="Why is auth token validation rejecting valid issuer?",
    )
    db_session.add_all([snapshot, investigation])
    db_session.flush()
    return org, user, project, repo, snapshot, investigation


def test_canonical_payload_determinism_normalization_and_tamper_detection(
    db_session: Session,
) -> None:
    org, user, project, repo, snapshot, investigation = _seed_tenant_repo_and_snapshot(
        db_session,
        suffix=uuid.uuid4().hex[:8],
    )
    f1 = uuid.uuid4()
    f2 = uuid.uuid4()
    ev1 = EvidenceReferenceSnapshot(
        evidence_id=uuid.uuid4(),
        evidence_ref="E1",
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        repository_id=repo.id,
        repository_snapshot_id=snapshot.id,
        file_path="src/auth.py",
        start_line=10,
        end_line=22,
        commit_sha="a" * 40,
        git_blob_sha="c" * 40,
    )
    ev2 = EvidenceReferenceSnapshot(
        evidence_id=uuid.uuid4(),
        evidence_ref="E2",
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        repository_id=repo.id,
        repository_snapshot_id=snapshot.id,
        file_path="src/config.py",
        start_line=1,
        end_line=12,
        commit_sha="a" * 40,
        git_blob_sha="d" * 40,
    )

    op_b = ProposedFileOperation(
        path="src/zeta.py",
        operation_type="CREATE_FILE",
        proposed_content="print('hello')\r\n",
        source_metadata=FileOperationSourceMetadata(
            summary="Add helper",
            language="python",
            evidence_refs=["e2", "e1"],
        ),
    )
    op_a = ProposedFileOperation(
        path="src/alpha.py",
        operation_type="MODIFY_FILE",
        expected_blob_sha="E" * 40,
        proposed_content="def fix():\n    return 'Cafe\u0301'\n",
        unified_diff="--- a/src/alpha.py\r\n+++ b/src/alpha.py\r\n",
    )

    stored_1, canon_1, hash_1 = compute_canonical_payload_and_hash(
        organization_id=org.id,
        project_id=project.id,
        repository_id=repo.id,
        action_type=ProposalActionType.CREATE_PULL_REQUEST,
        target_branch="fix/auth-bug",
        base_commit_sha="A" * 40,
        source_snapshot_id=snapshot.id,
        source_investigation_id=investigation.id,
        finding_ids=[f2, f1],
        evidence_references=[ev2, ev1],
        file_operations=[op_b, op_a],
        pull_request=PullRequestProposalSpec(
            title="Fix auth issuer validation",
            body="Applies deterministic issuer normalization.\r\n",
            head_branch="fix/auth-bug",
            base_branch="main",
            draft=True,
        ),
    )
    # Reversed ordering and CRLF/NFD equivalents must yield identical hash & snapshot bytes.
    _, canon_2, hash_2 = compute_canonical_payload_and_hash(
        organization_id=org.id,
        project_id=project.id,
        repository_id=repo.id,
        action_type=ProposalActionType.CREATE_PULL_REQUEST,
        target_branch="fix/auth-bug",
        base_commit_sha="a" * 40,
        source_snapshot_id=snapshot.id,
        source_investigation_id=investigation.id,
        finding_ids=[f1, f2],
        evidence_references=[ev1, ev2],
        file_operations=[
            ProposedFileOperation(
                path="src/alpha.py",
                operation_type="MODIFY_FILE",
                expected_blob_sha="e" * 40,
                proposed_content="def fix():\r\n    return 'Caf\u00e9'\r\n",
                unified_diff="--- a/src/alpha.py\n+++ b/src/alpha.py\n",
            ),
            ProposedFileOperation(
                path="src/zeta.py",
                operation_type="CREATE_FILE",
                proposed_content="print('hello')\n",
                source_metadata=FileOperationSourceMetadata(
                    summary="Add helper",
                    language="python",
                    evidence_refs=["E1", "E2"],
                ),
            ),
        ],
        pull_request=PullRequestProposalSpec(
            title="Fix auth issuer validation",
            body="Applies deterministic issuer normalization.\n",
            head_branch="fix/auth-bug",
            base_branch="main",
            draft=True,
        ),
    )

    assert canon_1 == canon_2
    assert hash_1 == hash_2
    assert '"status"' not in canon_1

    proposal = ActionProposal(
        organization_id=org.id,
        project_id=project.id,
        repository_id=repo.id,
        requested_by_user_id=user.id,
        source_investigation_id=investigation.id,
        source_snapshot_id=snapshot.id,
        action_type=ProposalActionType.CREATE_PULL_REQUEST.value,
        title="Fix auth issuer validation",
        description="Proposal description",
        target_branch="fix/auth-bug",
        base_commit_sha="a" * 40,
        payload_schema_version=PAYLOAD_SCHEMA_VERSION,
        payload_json=stored_1,
        canonical_payload_snapshot=canon_1,
        payload_sha256=hash_1,
        status=ProposalStatus.PENDING_APPROVAL.value,
        submitted_at=datetime.now(UTC),
    )
    assert verify_proposal_payload_integrity(proposal).valid is True

    # Mutating mutable status/timestamps leaves integrity valid; changing target_branch fails.
    proposal.status = ProposalStatus.APPROVED.value
    proposal.approved_payload_sha256 = hash_1
    assert verify_proposal_payload_integrity(proposal).valid is True

    proposal.target_branch = "other/branch"
    tampered = verify_proposal_payload_integrity(proposal)
    assert tampered.valid is False
    assert "mismatch" in (tampered.reason or "").lower()


def test_path_secret_float_duplicate_and_size_validation() -> None:
    settings = Settings(
        approval_max_files_per_proposal=2,
        approval_max_file_bytes=2048,
        approval_max_total_bytes=4096,
        approval_max_diff_bytes=2048,
        approval_max_description_chars=200,
    )

    for bad_path in (
        "/etc/passwd",
        "../secret.py",
        "src/../../escape.py",
        "src\\windows\\file.py",
        "C:/repo/file.py",
        ".git/config",
        ".github/workflows/ci.yml",
        ".env",
        ".env.production",
        "certs/server.pem",
        "package-lock.json",
        "bin/app.dll",
        "unknown.custombin",
    ):
        with pytest.raises(ProposalValidationError):
            validate_and_normalize_proposal_payload(
                action_type=ProposalActionType.CREATE_FILE,
                title="Test bad path",
                description="Safe description",
                target_branch="fix/test",
                base_commit_sha="a" * 40,
                file_operations=[
                    ProposedFileOperation(
                        path=bad_path,
                        operation_type="CREATE_FILE",
                        proposed_content="print('x')\n",
                    )
                ],
                pull_request=None,
                settings=settings,
            )

    # Duplicate conflicting paths rejected
    with pytest.raises(ProposalValidationError, match="duplicate"):
        validate_and_normalize_proposal_payload(
            action_type=ProposalActionType.CREATE_PULL_REQUEST,
            title="Duplicate paths",
            description="Duplicate path check",
            target_branch="main",
            base_commit_sha="a" * 40,
            file_operations=[
                ProposedFileOperation(
                    path="src/app.py",
                    operation_type="CREATE_FILE",
                    proposed_content="x = 1\n",
                ),
                ProposedFileOperation(
                    path="src/app.py",
                    operation_type="DELETE_FILE",
                    expected_blob_sha="b" * 40,
                ),
            ],
            pull_request=PullRequestProposalSpec(
                title="PR title",
                body="PR body",
                head_branch="fix/dup",
                base_branch="main",
            ),
            settings=settings,
        )

    # Secret detection inside proposed content without echoing secret
    fake_secret = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----"
    with pytest.raises(ProposalValidationError) as secret_exc:
        validate_and_normalize_proposal_payload(
            action_type=ProposalActionType.CREATE_FILE,
            title="Secret file",
            description="Contains credential",
            target_branch="fix/secret",
            base_commit_sha="a" * 40,
            file_operations=[
                ProposedFileOperation(
                    path="src/creds.py",
                    operation_type="CREATE_FILE",
                    proposed_content=f"KEY = '''{fake_secret}'''\n",
                )
            ],
            pull_request=None,
            settings=settings,
        )
    assert "private_key_block" in str(secret_exc.value)
    assert "MIIEowIBAAKCAQEA" not in str(secret_exc.value)

    # File count, file byte, and description length limits
    with pytest.raises(ProposalValidationError, match="maximum file limit"):
        validate_and_normalize_proposal_payload(
            action_type=ProposalActionType.CREATE_FILE,
            title="Too many files",
            description="Desc",
            target_branch="fix/limit",
            base_commit_sha="a" * 40,
            file_operations=[
                ProposedFileOperation(
                    path="a.py", operation_type="CREATE_FILE", proposed_content="x=1"
                ),
                ProposedFileOperation(
                    path="b.py", operation_type="CREATE_FILE", proposed_content="x=2"
                ),
                ProposedFileOperation(
                    path="c.py", operation_type="CREATE_FILE", proposed_content="x=3"
                ),
            ],
            pull_request=None,
            settings=settings,
        )

    with pytest.raises(ProposalValidationError, match="maximum file size"):
        validate_and_normalize_proposal_payload(
            action_type=ProposalActionType.CREATE_FILE,
            title="Huge file",
            description="Desc",
            target_branch="fix/huge",
            base_commit_sha="a" * 40,
            file_operations=[
                ProposedFileOperation(
                    path="big.py",
                    operation_type="CREATE_FILE",
                    proposed_content="a" * 2049,
                )
            ],
            pull_request=None,
            settings=settings,
        )

    # Typed Pydantic schema prohibits untyped float ambiguity
    with pytest.raises(ValidationError):
        ProposedFileOperation.model_validate(
            {
                "path": "src/a.py",
                "operation_type": "CREATE_FILE",
                "proposed_content": "x = 1",
                "source_metadata": {"summary": 1.25},
            }
        )


def test_postgresql_composite_fks_and_append_only_triggers(db_session: Session) -> None:
    org_a, user_a, proj_a, repo_a, snap_a, inv_a = _seed_tenant_repo_and_snapshot(
        db_session,
        suffix="alpha1",
    )
    org_b, user_b, proj_b, repo_b, snap_b, inv_b = _seed_tenant_repo_and_snapshot(
        db_session,
        suffix="beta1",
    )

    stored, canon, digest = compute_canonical_payload_and_hash(
        organization_id=org_a.id,
        project_id=proj_a.id,
        repository_id=repo_a.id,
        action_type=ProposalActionType.CREATE_FILE,
        target_branch="fix/test",
        base_commit_sha="a" * 40,
        source_snapshot_id=snap_a.id,
        source_investigation_id=inv_a.id,
        finding_ids=[],
        evidence_references=[],
        file_operations=[
            ProposedFileOperation(
                path="src/fix.py",
                operation_type="CREATE_FILE",
                proposed_content="print('ok')\n",
            )
        ],
        pull_request=None,
    )

    # Cross-tenant / cross-project / non-member requester composite FKs fail at PostgreSQL level.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                ActionProposal(
                    organization_id=org_a.id,
                    project_id=proj_a.id,
                    repository_id=repo_b.id,  # belongs to org_b/proj_b!
                    requested_by_user_id=user_a.id,
                    action_type=ProposalActionType.CREATE_FILE.value,
                    title="Cross-tenant repo",
                    description="Should fail FK",
                    target_branch="main",
                    base_commit_sha="a" * 40,
                    payload_schema_version=PAYLOAD_SCHEMA_VERSION,
                    payload_json=stored,
                    payload_sha256=digest,
                )
            )
            db_session.flush()

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                ActionProposal(
                    organization_id=org_a.id,
                    project_id=proj_a.id,
                    repository_id=repo_a.id,
                    requested_by_user_id=user_b.id,  # user_b not member of org_a!
                    action_type=ProposalActionType.CREATE_FILE.value,
                    title="Non-member requester",
                    description="Should fail membership FK",
                    target_branch="main",
                    base_commit_sha="a" * 40,
                    payload_schema_version=PAYLOAD_SCHEMA_VERSION,
                    payload_json=stored,
                    payload_sha256=digest,
                )
            )
            db_session.flush()

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                ActionProposal(
                    organization_id=org_a.id,
                    project_id=proj_a.id,
                    repository_id=repo_a.id,
                    requested_by_user_id=user_a.id,
                    source_investigation_id=inv_b.id,  # investigation from proj_b!
                    action_type=ProposalActionType.CREATE_FILE.value,
                    title="Cross-tenant investigation",
                    description="Should fail investigation FK",
                    target_branch="main",
                    base_commit_sha="a" * 40,
                    payload_schema_version=PAYLOAD_SCHEMA_VERSION,
                    payload_json=stored,
                    payload_sha256=digest,
                )
            )
            db_session.flush()

    # Persist valid DRAFT proposal + CREATED audit event, then transition to PENDING_APPROVAL
    proposal = ActionProposal(
        organization_id=org_a.id,
        project_id=proj_a.id,
        repository_id=repo_a.id,
        requested_by_user_id=user_a.id,
        source_investigation_id=inv_a.id,
        source_snapshot_id=snap_a.id,
        action_type=ProposalActionType.CREATE_FILE.value,
        title="Valid proposal",
        description="Safe fix",
        target_branch="main",
        base_commit_sha="a" * 40,
        payload_schema_version=PAYLOAD_SCHEMA_VERSION,
        payload_json=stored,
        payload_sha256=digest,
        status=ProposalStatus.DRAFT.value,
    )
    db_session.add(proposal)
    db_session.flush()

    created_event = ProposalAuditEvent(
        organization_id=org_a.id,
        project_id=proj_a.id,
        proposal_id=proposal.id,
        sequence_no=1,
        event_type=ProposalAuditEventType.CREATED.value,
        actor_user_id=user_a.id,
        previous_status=None,
        new_status=ProposalStatus.DRAFT.value,
        payload_sha256=digest,
        decision_metadata_json={"source": "test"},
    )
    db_session.add(created_event)
    db_session.flush()

    db_session.execute(
        update(ActionProposal)
        .where(ActionProposal.id == proposal.id)
        .values(
            canonical_payload_snapshot=canon,
            status=ProposalStatus.PENDING_APPROVAL.value,
            submitted_at=datetime.now(UTC),
        )
    )
    db_session.flush()

    audit_event = ProposalAuditEvent(
        organization_id=org_a.id,
        project_id=proj_a.id,
        proposal_id=proposal.id,
        sequence_no=2,
        event_type=ProposalAuditEventType.SUBMITTED.value,
        actor_user_id=user_a.id,
        previous_status=ProposalStatus.DRAFT.value,
        new_status=ProposalStatus.PENDING_APPROVAL.value,
        payload_sha256=digest,
        decision_metadata_json={"source": "test"},
    )
    db_session.add(audit_event)
    db_session.flush()

    # PostgreSQL trigger rejects UPDATE and DELETE on proposal_audit_events
    with pytest.raises(Exception, match="append-only"):
        with db_session.begin_nested():
            db_session.execute(
                update(ProposalAuditEvent)
                .where(ProposalAuditEvent.id == audit_event.id)
                .values(new_status=ProposalStatus.APPROVED.value)
            )

    with pytest.raises(Exception, match="append-only"):
        with db_session.begin_nested():
            db_session.execute(
                delete(ProposalAuditEvent).where(ProposalAuditEvent.id == audit_event.id)
            )

    # PostgreSQL trigger rejects direct DELETE on action_proposals & immutable payload UPDATE
    with pytest.raises(Exception, match="cannot be deleted directly"):
        with db_session.begin_nested():
            db_session.execute(delete(ActionProposal).where(ActionProposal.id == proposal.id))

    with pytest.raises(Exception, match="immutable"):
        with db_session.begin_nested():
            db_session.execute(
                update(ActionProposal)
                .where(ActionProposal.id == proposal.id)
                .values(target_branch="hijacked/branch")
            )

    # Parent Project deletion cascade STILL completes cleanly!
    proposal_id = proposal.id
    db_session.expunge_all()
    db_session.execute(text("DELETE FROM projects WHERE id = :pid"), {"pid": proj_a.id})
    db_session.flush()
    assert db_session.get(ActionProposal, proposal_id) is None


def test_postgresql_state_transition_audit_and_identity_triggers(db_engine) -> None:
    """Verify PostgreSQL triggers enforce DAG transitions, metadata, and commit audits."""
    factory = sessionmaker(
        bind=db_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    suffix = uuid.uuid4().hex[:8]
    created_org_id: uuid.UUID | None = None
    created_user_ids: list[uuid.UUID] = []

    try:
        with factory() as db:
            org = Organization(name=f"Trig Org {suffix}", slug=f"trig-org-{suffix}")
            requester = User(
                email=f"trig-req-{suffix}@example.com",
                password_hash="argon2-test-hash",
                full_name="Trigger Requester",
            )
            reviewer = User(
                email=f"trig-rev-{suffix}@example.com",
                password_hash="argon2-test-hash",
                full_name="Trigger Reviewer",
            )
            db.add_all([org, requester, reviewer])
            db.flush()
            created_org_id = org.id
            created_user_ids = [requester.id, reviewer.id]

            db.add_all(
                [
                    Membership(
                        organization_id=org.id,
                        user_id=requester.id,
                        role=MembershipRole.MEMBER.value,
                    ),
                    Membership(
                        organization_id=org.id,
                        user_id=reviewer.id,
                        role=MembershipRole.ADMIN.value,
                    ),
                ]
            )
            proj = Project(
                organization_id=org.id, name=f"Trig Proj {suffix}", slug=f"trig-proj-{suffix}"
            )
            db.add(proj)
            db.flush()
            repo = Repository(
                organization_id=org.id,
                project_id=proj.id,
                github_repo_id=abs(hash(f"trig-{suffix}")) % 10_000_000 + 2000,
                owner_name="acme",
                repo_name=f"trig-repo-{suffix}",
                full_name=f"acme/trig-repo-{suffix}",
                default_branch="main",
                is_private=True,
                html_url=f"https://github.com/acme/trig-repo-{suffix}",
            )
            db.add(repo)
            db.flush()
            snapshot = RepositorySnapshot(
                organization_id=org.id,
                project_id=proj.id,
                repository_id=repo.id,
                branch_name="main",
                commit_sha="a" * 40,
                tree_sha="b" * 40,
                status=RepositorySnapshotStatus.COMPLETE.value,
                file_count=0,
                expected_file_count=0,
            )
            db.add(snapshot)
            db.flush()

            ops = [
                ProposedFileOperation(
                    path="src/new.py",
                    operation_type="CREATE_FILE",
                    proposed_content="VALUE = 1\n",
                )
            ]
            stored, canon, digest = compute_canonical_payload_and_hash(
                organization_id=org.id,
                project_id=proj.id,
                repository_id=repo.id,
                action_type=ProposalActionType.CREATE_FILE,
                target_branch="main",
                base_commit_sha="a" * 40,
                source_snapshot_id=snapshot.id,
                source_investigation_id=None,
                finding_ids=[],
                evidence_references=[],
                file_operations=ops,
                pull_request=None,
            )
            org_id, proj_id, repo_id, snap_id = org.id, proj.id, repo.id, snapshot.id
            req_id, rev_id = requester.id, reviewer.id
            db.commit()

        # 1. Deferred constraint trigger MUST abort COMMIT if DRAFT lacks a CREATED audit event
        unaudited_id = uuid.uuid4()
        with pytest.raises(Exception, match="missing CREATED audit event"):
            with factory() as db:
                db.add(
                    ActionProposal(
                        id=unaudited_id,
                        organization_id=org_id,
                        project_id=proj_id,
                        repository_id=repo_id,
                        requested_by_user_id=req_id,
                        source_snapshot_id=snap_id,
                        action_type=ProposalActionType.CREATE_FILE.value,
                        title="Unaudited insert",
                        description="Should roll back on commit",
                        target_branch="main",
                        base_commit_sha="a" * 40,
                        payload_schema_version=PAYLOAD_SCHEMA_VERSION,
                        payload_json=stored,
                        payload_sha256=digest,
                        status=ProposalStatus.DRAFT.value,
                    )
                )
                db.commit()

        with factory() as db:
            assert db.get(ActionProposal, unaudited_id) is None

        # 2. Direct INSERT in non-DRAFT status is rejected immediately
        with pytest.raises(Exception, match="must be inserted in DRAFT state"):
            with factory() as db:
                db.add(
                    ActionProposal(
                        organization_id=org_id,
                        project_id=proj_id,
                        repository_id=repo_id,
                        requested_by_user_id=req_id,
                        source_snapshot_id=snap_id,
                        action_type=ProposalActionType.CREATE_FILE.value,
                        title="Direct approved insert",
                        description="Must fail",
                        target_branch="main",
                        base_commit_sha="a" * 40,
                        payload_schema_version=PAYLOAD_SCHEMA_VERSION,
                        payload_json=stored,
                        canonical_payload_snapshot=canon,
                        payload_sha256=digest,
                        status=ProposalStatus.APPROVED.value,
                        submitted_at=datetime.now(UTC),
                        reviewed_by_user_id=rev_id,
                        reviewed_at=datetime.now(UTC),
                        approved_payload_sha256=digest,
                    )
                )
                db.flush()

        # 3. Create valid DRAFT + CREATED audit event and commit
        with factory() as db:
            p = ActionProposal(
                organization_id=org_id,
                project_id=proj_id,
                repository_id=repo_id,
                requested_by_user_id=req_id,
                source_snapshot_id=snap_id,
                action_type=ProposalActionType.CREATE_FILE.value,
                title="Trigger test proposal",
                description="Lifecycle trigger test",
                target_branch="main",
                base_commit_sha="a" * 40,
                payload_schema_version=PAYLOAD_SCHEMA_VERSION,
                payload_json=stored,
                payload_sha256=digest,
                status=ProposalStatus.DRAFT.value,
            )
            db.add(p)
            db.flush()
            db.add(
                ProposalAuditEvent(
                    organization_id=org_id,
                    project_id=proj_id,
                    proposal_id=p.id,
                    sequence_no=1,
                    event_type=ProposalAuditEventType.CREATED.value,
                    actor_user_id=req_id,
                    previous_status=None,
                    new_status=ProposalStatus.DRAFT.value,
                    payload_sha256=digest,
                    decision_metadata_json={"source": "test"},
                )
            )
            db.commit()
            prop_id = p.id

        # 4. Invalid status transition DRAFT -> APPROVED is rejected
        with pytest.raises(Exception, match="Invalid action_proposals status transition"):
            with factory() as db:
                db.execute(
                    update(ActionProposal)
                    .where(ActionProposal.id == prop_id)
                    .values(
                        status=ProposalStatus.APPROVED.value,
                        reviewed_by_user_id=rev_id,
                        reviewed_at=datetime.now(UTC),
                        approved_payload_sha256=digest,
                    )
                )
                db.flush()

        # 5. Modifying requested_by_user_id while membership exists is rejected (even in DRAFT)
        with pytest.raises(Exception, match="requested_by_user_id is immutable"):
            with factory() as db:
                db.execute(
                    update(ActionProposal)
                    .where(ActionProposal.id == prop_id)
                    .values(requested_by_user_id=rev_id)
                )
                db.flush()

        # 6. Transition DRAFT -> PENDING_APPROVAL WITHOUT audit event is aborted at COMMIT
        with pytest.raises(Exception, match="lacks matching SUBMITTED audit event"):
            with factory() as db:
                db.execute(
                    update(ActionProposal)
                    .where(ActionProposal.id == prop_id)
                    .values(
                        canonical_payload_snapshot=canon,
                        status=ProposalStatus.PENDING_APPROVAL.value,
                        submitted_at=datetime.now(UTC),
                    )
                )
                db.commit()

        # Verify status remained DRAFT after rollback
        with factory() as db:
            row = db.get(ActionProposal, prop_id)
            assert row is not None
            assert row.status == ProposalStatus.DRAFT.value

        # 7. Valid DRAFT -> PENDING_APPROVAL WITH SUBMITTED audit event commits cleanly
        with factory() as db:
            db.execute(
                update(ActionProposal)
                .where(ActionProposal.id == prop_id)
                .values(
                    canonical_payload_snapshot=canon,
                    status=ProposalStatus.PENDING_APPROVAL.value,
                    submitted_at=datetime.now(UTC),
                )
            )
            db.add(
                ProposalAuditEvent(
                    organization_id=org_id,
                    project_id=proj_id,
                    proposal_id=prop_id,
                    sequence_no=2,
                    event_type=ProposalAuditEventType.SUBMITTED.value,
                    actor_user_id=req_id,
                    previous_status=ProposalStatus.DRAFT.value,
                    new_status=ProposalStatus.PENDING_APPROVAL.value,
                    payload_sha256=digest,
                    decision_metadata_json={},
                )
            )
            db.commit()

        # 8. Self-approval at SQL layer is rejected; missing reviewer metadata is rejected
        with pytest.raises(Exception, match="Self-approval"):
            with factory() as db:
                db.execute(
                    update(ActionProposal)
                    .where(ActionProposal.id == prop_id)
                    .values(
                        status=ProposalStatus.APPROVED.value,
                        reviewed_by_user_id=req_id,
                        reviewed_at=datetime.now(UTC),
                        approved_payload_sha256=digest,
                    )
                )
                db.flush()

        with pytest.raises(
            Exception, match="reviewed_by_user_id|check_constraint|ck_action_proposals"
        ):
            with factory() as db:
                db.execute(
                    update(ActionProposal)
                    .where(ActionProposal.id == prop_id)
                    .values(
                        status=ProposalStatus.APPROVED.value,
                        reviewed_by_user_id=None,
                        reviewed_at=datetime.now(UTC),
                        approved_payload_sha256=digest,
                    )
                )
                db.flush()

        # 9. Valid PENDING_APPROVAL -> APPROVED with audit event commits cleanly
        with factory() as db:
            db.execute(
                update(ActionProposal)
                .where(ActionProposal.id == prop_id)
                .values(
                    status=ProposalStatus.APPROVED.value,
                    reviewed_by_user_id=rev_id,
                    reviewed_at=datetime.now(UTC),
                    approved_payload_sha256=digest,
                )
            )
            db.add(
                ProposalAuditEvent(
                    organization_id=org_id,
                    project_id=proj_id,
                    proposal_id=prop_id,
                    sequence_no=3,
                    event_type=ProposalAuditEventType.APPROVED.value,
                    actor_user_id=rev_id,
                    previous_status=ProposalStatus.PENDING_APPROVAL.value,
                    new_status=ProposalStatus.APPROVED.value,
                    payload_sha256=digest,
                    decision_metadata_json={},
                )
            )
            db.commit()

        # 10. Terminal transition APPROVED -> REJECTED is rejected
        with pytest.raises(Exception, match="Invalid action_proposals status transition"):
            with factory() as db:
                db.execute(
                    update(ActionProposal)
                    .where(ActionProposal.id == prop_id)
                    .values(
                        status=ProposalStatus.REJECTED.value,
                        approved_payload_sha256=None,
                    )
                )
                db.flush()

        # 11. Deleting requester's Membership cascades requested_by_user_id -> NULL cleanly
        with factory() as db:
            db.execute(
                delete(Membership).where(
                    Membership.organization_id == org_id,
                    Membership.user_id == req_id,
                )
            )
            db.commit()
        with factory() as db:
            row = db.get(ActionProposal, prop_id)
            assert row is not None
            assert row.requested_by_user_id is None

        # 12. Deleting Organization cascades ActionProposals, Snapshots, and AuditEvents cleanly
        with factory() as db:
            db.execute(delete(Organization).where(Organization.id == org_id))
            db.commit()
            created_org_id = None
        with factory() as db:
            assert db.get(ActionProposal, prop_id) is None
            assert (
                db.scalars(
                    select(ProposalAuditEvent).where(ProposalAuditEvent.proposal_id == prop_id)
                ).all()
                == []
            )
    finally:
        with factory() as cleanup_db:
            if created_org_id is not None:
                cleanup_db.execute(delete(Organization).where(Organization.id == created_org_id))
            if created_user_ids:
                cleanup_db.execute(delete(User).where(User.id.in_(created_user_ids)))
            cleanup_db.commit()
