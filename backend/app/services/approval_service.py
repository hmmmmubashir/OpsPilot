"""Approval governance business workflow, RBAC separation of duties, and state machine."""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.models.approval import (
    TERMINAL_PROPOSAL_STATUSES,
    ActionProposal,
    ProposalActionType,
    ProposalAuditEvent,
    ProposalAuditEventType,
    ProposalStatus,
)
from app.models.document import Document, DocumentVersion
from app.models.execution import ActionExecution, ExecutionStatus
from app.models.ingestion_job import IngestionJob, IngestionJobStatus, IngestionJobType
from app.models.investigation import InvestigationFinding, InvestigationStatus
from app.models.membership import MembershipRole
from app.models.organization import Organization
from app.models.oske import RepositorySnapshot, RepositorySnapshotFile, RepositorySnapshotStatus
from app.models.repository import Repository
from app.models.user import User
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.repositories.investigation_repository import InvestigationRepository
from app.repositories.membership_repository import MembershipRepository
from app.repositories.oske_repository import OSKERepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.repository_repository import RepositoryRepository
from app.schemas.approval import (
    ActionProposalCancelRequest,
    ActionProposalCreateRequest,
    ActionProposalDecisionRequest,
    ActionProposalMarkStaleRequest,
    ActionProposalSubmitRequest,
    ActionProposalUpdateRequest,
    EvidenceReferenceSnapshot,
    ProposedFileOperation,
    PullRequestProposalSpec,
    SnapshotFreshness,
)
from app.services.proposal_integrity import (
    PAYLOAD_SCHEMA_VERSION,
    ProposalValidationError,
    compute_canonical_payload_and_hash,
    validate_and_normalize_proposal_payload,
    validate_branch_name,
    verify_proposal_payload_integrity,
)

logger = logging.getLogger(__name__)


class ApprovalError(Exception):
    """Base error raised by human-in-the-loop approval workflows."""


class ApprovalNotFoundError(ApprovalError):
    """Raised when org/project/repo/snapshot/investigation/proposal is missing or inaccessible."""


class ApprovalForbiddenError(ApprovalError):
    """Raised when role permissions or separation-of-duties invariants forbid an action."""


class ApprovalValidationError(ApprovalError):
    """Raised when proposal paths, secrets, sizes, or baseline references are invalid."""


class ApprovalConflictError(ApprovalError):
    """Raised on invalid state transitions, expiration, staleness, or conflicting races."""


class ApprovalSyncInProgressError(ApprovalConflictError):
    """Raised when an active repository sync blocks proposal submission or approval."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _normalize_idempotency_key(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if len(cleaned) > 128:
        raise ApprovalValidationError("Idempotency-Key must be at most 128 characters.")
    return cleaned


def _compute_request_digest(*parts: str) -> str:
    joined = "|".join(parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _sanitize_decision_comment(comment: str | None) -> str | None:
    if comment is None:
        return None
    cleaned = comment.strip()
    return cleaned if cleaned else None


@dataclass(frozen=True, slots=True)
class ProposalBaselineContext:
    """Server-computed baseline provenance and freshness summary for UI review."""

    source_snapshot_branch: str | None = None
    source_snapshot_status: str | None = None
    latest_branch_snapshot_id: uuid.UUID | None = None
    latest_branch_snapshot_commit_sha: str | None = None
    snapshot_freshness: SnapshotFreshness = "MISSING"
    baseline_eligible: bool = False
    baseline_eligibility_reason: str | None = None


class ApprovalService:
    """Orchestrates ActionProposal drafts, verification, separation of duties, and audit history."""

    def __init__(self, *, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._approvals = ApprovalRepository(db)
        self._projects = ProjectRepository(db)
        self._repositories = RepositoryRepository(db)
        self._oske = OSKERepository(db)
        self._jobs = IngestionJobRepository(db)
        self._investigations = InvestigationRepository(db)
        self._memberships = MembershipRepository(db)

    def _check_active_repo_sync(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
    ) -> None:
        active_sync = self._jobs.get_active_repo_sync_job(
            organization_id,
            repository_id,
            project_id=project_id,
        )
        if active_sync is not None:
            raise ApprovalSyncInProgressError(
                f"Repository synchronization is currently {active_sync.status}; "
                "wait for synchronization to complete before submitting or approving proposals."
            )

    def _require_project_and_repo(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> Repository:
        project = self._projects.get_by_id(
            organization_id=organization_id,
            project_id=project_id,
        )
        if project is None:
            raise ApprovalNotFoundError("Project not found.")

        repo = self._repositories.get_by_project_and_id(
            organization_id,
            project_id,
            repository_id,
            for_update=for_update,
        )
        if repo is None:
            raise ApprovalNotFoundError("Repository not found in this project.")
        return repo

    def _load_snapshot_manifest_versions(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        snapshot_id: uuid.UUID,
        paths: list[str],
    ) -> dict[str, tuple[RepositorySnapshotFile, DocumentVersion]]:
        if not paths:
            return {}
        rows = self._db.execute(
            select(RepositorySnapshotFile, Document, DocumentVersion)
            .join(
                Document,
                (Document.organization_id == RepositorySnapshotFile.organization_id)
                & (Document.project_id == RepositorySnapshotFile.project_id)
                & (Document.repository_id == RepositorySnapshotFile.repository_id)
                & (Document.id == RepositorySnapshotFile.document_id),
            )
            .join(
                DocumentVersion,
                (DocumentVersion.organization_id == RepositorySnapshotFile.organization_id)
                & (DocumentVersion.document_id == RepositorySnapshotFile.document_id)
                & (DocumentVersion.id == RepositorySnapshotFile.document_version_id),
            )
            .where(
                RepositorySnapshotFile.organization_id == organization_id,
                RepositorySnapshotFile.project_id == project_id,
                RepositorySnapshotFile.repository_id == repository_id,
                RepositorySnapshotFile.snapshot_id == snapshot_id,
                RepositorySnapshotFile.file_path.in_(paths),
            )
        ).all()
        return {snap_file.file_path: (snap_file, doc_ver) for snap_file, _, doc_ver in rows}

    def _validate_branch_scope(
        self,
        *,
        repo: Repository,
        action_type: ProposalActionType,
        target_branch: str,
        pull_request: PullRequestProposalSpec | None,
    ) -> str:
        """Restrict Milestone 1 proposals strictly to the repository's verified default branch."""
        try:
            default_branch = validate_branch_name(
                repo.default_branch, field_name="repository.default_branch"
            )
            norm_target = validate_branch_name(target_branch, field_name="target_branch")
        except ProposalValidationError as exc:
            raise ApprovalValidationError(str(exc)) from exc

        if norm_target != default_branch:
            raise ApprovalValidationError(
                f"Milestone 1 restricts proposals to repository default branch '{default_branch}'; "
                f"non-default branch '{norm_target}' is not supported without "
                "branch-specific snapshots."
            )

        if action_type == ProposalActionType.CREATE_PULL_REQUEST:
            if pull_request is None:
                raise ApprovalValidationError(
                    "CREATE_PULL_REQUEST proposals require pull_request metadata."
                )
            if pull_request.base_branch != norm_target:
                raise ApprovalValidationError(
                    f"pull_request.base_branch must equal verified default branch '{norm_target}'."
                )
            if pull_request.head_branch == pull_request.base_branch:
                raise ApprovalValidationError(
                    "pull_request.head_branch and pull_request.base_branch must differ."
                )

        return norm_target

    def _validate_snapshot_and_file_baselines(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        target_branch: str,
        source_snapshot_id: uuid.UUID | None,
        base_commit_sha: str,
        file_operations: list[ProposedFileOperation],
    ) -> RepositorySnapshot:
        if source_snapshot_id is None:
            raise ApprovalValidationError(
                "A verified complete repository snapshot (source_snapshot_id) is required."
            )

        snapshot = self._oske.get_snapshot_by_id(
            organization_id,
            project_id,
            repository_id,
            source_snapshot_id,
        )
        if snapshot is None:
            raise ApprovalNotFoundError("Referenced repository snapshot not found.")
        if snapshot.status != RepositorySnapshotStatus.COMPLETE.value:
            raise ApprovalConflictError(
                "Referenced repository snapshot is incomplete and cannot anchor a proposal."
            )
        if snapshot.branch_name is None:
            raise ApprovalValidationError(
                "Referenced repository snapshot has unknown branch provenance and cannot anchor "
                "a proposal."
            )
        if snapshot.branch_name != target_branch:
            raise ApprovalValidationError(
                f"Referenced snapshot branch '{snapshot.branch_name}' does not match "
                f"proposal target branch '{target_branch}'."
            )
        if snapshot.commit_sha.lower() != base_commit_sha.lower():
            raise ApprovalValidationError(
                "base_commit_sha must match the referenced repository snapshot commit SHA."
            )

        latest_branch = self._oske.get_latest_snapshot_for_branch(
            organization_id,
            project_id,
            repository_id,
            target_branch,
        )
        if latest_branch is None:
            raise ApprovalConflictError(
                f"No repository snapshot exists for branch '{target_branch}'. "
                "Run repository synchronization first."
            )
        if latest_branch.status != RepositorySnapshotStatus.COMPLETE.value:
            raise ApprovalConflictError(
                f"Latest snapshot '{latest_branch.commit_sha}' for branch '{target_branch}' "
                f"is {latest_branch.status.lower()}; older complete snapshots cannot be used. "
                "Retry repository synchronization and regenerate the proposal against a complete "
                "snapshot."
            )
        if latest_branch.snapshot_id != snapshot.id:
            raise ApprovalConflictError(
                f"Selected snapshot '{snapshot.commit_sha}' is outdated for branch "
                f"'{target_branch}'; regenerate the proposal against latest complete snapshot "
                f"'{latest_branch.commit_sha}'."
            )

        target_paths = [op.path for op in file_operations]
        manifest = self._load_snapshot_manifest_versions(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            snapshot_id=snapshot.id,
            paths=target_paths,
        )

        for op in file_operations:
            existing = manifest.get(op.path)
            if op.operation_type == "CREATE_FILE":
                if existing is not None:
                    raise ApprovalValidationError(
                        f"Cannot CREATE_FILE at '{op.path}': file already exists in "
                        f"referenced snapshot '{snapshot.commit_sha}'."
                    )
            else:
                if existing is None:
                    raise ApprovalValidationError(
                        f"Cannot {op.operation_type} '{op.path}': file was not found in "
                        f"referenced complete snapshot '{snapshot.commit_sha}'."
                    )
                _, doc_ver = existing
                actual_blob_sha = (doc_ver.git_blob_sha or "").lower()
                expected_sha = (op.expected_blob_sha or "").lower()
                if not actual_blob_sha:
                    raise ApprovalValidationError(
                        f"Referenced snapshot entry for '{op.path}' has no recorded Git blob SHA."
                    )
                if actual_blob_sha != expected_sha:
                    raise ApprovalConflictError(
                        f"expected_blob_sha mismatch for '{op.path}' against "
                        f"snapshot '{snapshot.commit_sha}'."
                    )

        return snapshot

    def _validate_and_resolve_investigation_links(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        source_snapshot_id: uuid.UUID | None,
        source_investigation_id: uuid.UUID | None,
        finding_ids: list[uuid.UUID],
        evidence_ids: list[uuid.UUID],
        file_operations: list[ProposedFileOperation],
    ) -> tuple[list[uuid.UUID], list[EvidenceReferenceSnapshot]]:
        op_finding_refs = {
            op.source_metadata.finding_ref
            for op in file_operations
            if op.source_metadata.finding_ref is not None
        }
        op_evidence_refs = {
            ref for op in file_operations for ref in op.source_metadata.evidence_refs
        }

        if source_investigation_id is None:
            if finding_ids or evidence_ids or op_finding_refs or op_evidence_refs:
                raise ApprovalValidationError(
                    "Investigation finding_ids and evidence_ids require source_investigation_id."
                )
            return [], []

        investigation = self._investigations.get_by_id(
            organization_id,
            project_id,
            source_investigation_id,
            load_details=True,
        )
        if investigation is None:
            raise ApprovalNotFoundError("Referenced source investigation not found.")
        if investigation.status not in {
            InvestigationStatus.COMPLETED.value,
            InvestigationStatus.PARTIAL.value,
        }:
            raise ApprovalValidationError(
                "Referenced source investigation must have status 'completed' or 'partial' "
                f"(got '{investigation.status}')."
            )
        if investigation.repository_id is not None and investigation.repository_id != repository_id:
            raise ApprovalValidationError(
                "Referenced investigation is scoped to a different repository."
            )
        if (
            investigation.repository_id is not None
            and source_snapshot_id is not None
            and investigation.snapshot_id is not None
            and investigation.snapshot_id != source_snapshot_id
        ):
            raise ApprovalConflictError(
                "Referenced investigation is pinned to a different repository snapshot."
            )

        finding_map = {item.id: item for item in investigation.findings}
        unique_findings = sorted(set(finding_ids), key=str)
        for fid in unique_findings:
            if fid not in finding_map:
                raise ApprovalNotFoundError(
                    f"Investigation finding '{fid}' was not found in investigation."
                )
        for op_fid in op_finding_refs:
            if op_fid not in finding_map:
                raise ApprovalValidationError(
                    f"File operation finding_ref '{op_fid}' does not belong to investigation."
                )

        ev_by_id = {ev.id: ev for ev in investigation.evidence_items}
        ev_by_ref = {ev.evidence_ref.upper(): ev for ev in investigation.evidence_items}
        for ref in op_evidence_refs:
            ref_ev = ev_by_ref.get(ref)
            if ref_ev is None:
                raise ApprovalValidationError(
                    f"File operation evidence_ref '{ref}' does not exist in investigation."
                )
            if ref_ev.repository_id is not None and ref_ev.repository_id != repository_id:
                raise ApprovalValidationError(
                    f"File operation evidence_ref '{ref_ev.evidence_ref}' belongs to a different "
                    "repository."
                )
            if (
                source_snapshot_id is not None
                and ref_ev.repository_snapshot_id is not None
                and ref_ev.repository_snapshot_id != source_snapshot_id
            ):
                raise ApprovalConflictError(
                    f"File operation evidence_ref '{ref_ev.evidence_ref}' belongs to a different "
                    "repository snapshot."
                )

        resolved_evidence: list[EvidenceReferenceSnapshot] = []
        for eid in sorted(set(evidence_ids), key=str):
            ev = ev_by_id.get(eid)
            if ev is None:
                raise ApprovalNotFoundError(
                    f"Investigation evidence '{eid}' was not found in investigation."
                )
            if ev.repository_id is not None and ev.repository_id != repository_id:
                raise ApprovalValidationError(
                    f"Evidence '{ev.evidence_ref}' belongs to a different repository."
                )
            if (
                source_snapshot_id is not None
                and ev.repository_snapshot_id is not None
                and ev.repository_snapshot_id != source_snapshot_id
            ):
                raise ApprovalConflictError(
                    f"Evidence '{ev.evidence_ref}' belongs to a different repository snapshot."
                )
            resolved_evidence.append(
                EvidenceReferenceSnapshot(
                    evidence_id=ev.id,
                    evidence_ref=ev.evidence_ref,
                    document_id=ev.document_id,
                    document_version_id=ev.document_version_id,
                    repository_id=ev.repository_id,
                    repository_snapshot_id=ev.repository_snapshot_id,
                    file_path=ev.file_path,
                    start_line=ev.start_line,
                    end_line=ev.end_line,
                    commit_sha=ev.commit_sha,
                    git_blob_sha=ev.git_blob_sha,
                )
            )

        return unique_findings, resolved_evidence

    def create_draft(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        actor: User,
        payload: ActionProposalCreateRequest,
    ) -> ActionProposal:
        """Create a validated DRAFT ActionProposal and append CREATED audit event."""
        try:
            # Canonical lock order: Repository -> ActionProposal -> RepositorySnapshot.
            repo = self._require_project_and_repo(
                organization.id,
                project_id,
                payload.repository_id,
                for_update=True,
            )

            membership = self._memberships.get_membership(organization.id, actor.id)
            if membership is None or membership.role not in {
                MembershipRole.OWNER.value,
                MembershipRole.ADMIN.value,
                MembershipRole.MEMBER.value,
            }:
                raise ApprovalForbiddenError("Insufficient permissions to create proposals.")

            try:
                (
                    norm_title,
                    norm_desc,
                    norm_branch,
                    norm_commit,
                    norm_ops,
                    norm_pr,
                ) = validate_and_normalize_proposal_payload(
                    action_type=payload.action_type,
                    title=payload.title,
                    description=payload.description,
                    target_branch=payload.target_branch,
                    base_commit_sha=payload.base_commit_sha,
                    file_operations=payload.file_operations,
                    pull_request=payload.pull_request,
                    settings=self._settings,
                )
            except ProposalValidationError as exc:
                raise ApprovalValidationError(str(exc)) from exc

            norm_branch = self._validate_branch_scope(
                repo=repo,
                action_type=payload.action_type,
                target_branch=norm_branch,
                pull_request=norm_pr,
            )
            self._validate_snapshot_and_file_baselines(
                organization_id=organization.id,
                project_id=project_id,
                repository_id=repo.id,
                target_branch=norm_branch,
                source_snapshot_id=payload.source_snapshot_id,
                base_commit_sha=norm_commit,
                file_operations=norm_ops,
            )
            resolved_findings, resolved_evidence = self._validate_and_resolve_investigation_links(
                organization_id=organization.id,
                project_id=project_id,
                repository_id=repo.id,
                source_snapshot_id=payload.source_snapshot_id,
                source_investigation_id=payload.source_investigation_id,
                finding_ids=payload.finding_ids,
                evidence_ids=payload.evidence_ids,
                file_operations=norm_ops,
            )

            stored_payload, _, digest = compute_canonical_payload_and_hash(
                payload_schema_version=PAYLOAD_SCHEMA_VERSION,
                organization_id=organization.id,
                project_id=project_id,
                repository_id=repo.id,
                action_type=payload.action_type,
                target_branch=norm_branch,
                base_commit_sha=norm_commit,
                source_snapshot_id=payload.source_snapshot_id,
                source_investigation_id=payload.source_investigation_id,
                finding_ids=resolved_findings,
                evidence_references=resolved_evidence,
                file_operations=norm_ops,
                pull_request=norm_pr,
            )

            proposal = ActionProposal(
                organization_id=organization.id,
                project_id=project_id,
                repository_id=repo.id,
                requested_by_user_id=actor.id,
                source_investigation_id=payload.source_investigation_id,
                source_snapshot_id=payload.source_snapshot_id,
                action_type=payload.action_type.value,
                title=norm_title,
                description=norm_desc,
                target_branch=norm_branch,
                base_commit_sha=norm_commit,
                payload_schema_version=PAYLOAD_SCHEMA_VERSION,
                payload_json=stored_payload,
                canonical_payload_snapshot=None,
                payload_sha256=digest,
                status=ProposalStatus.DRAFT.value,
            )

            self._approvals.create_proposal(proposal)
            self._approvals.append_audit_event(
                proposal=proposal,
                event_type=ProposalAuditEventType.CREATED,
                actor_user_id=actor.id,
                previous_status=None,
                new_status=ProposalStatus.DRAFT,
                decision_metadata={
                    "action_type": proposal.action_type,
                    "operation_count": len(norm_ops),
                },
            )
            self._db.commit()
            self._db.refresh(proposal)
            return proposal
        except Exception:
            self._db.rollback()
            raise

    def update_draft(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionProposalUpdateRequest,
    ) -> ActionProposal:
        """Edit an existing DRAFT proposal (prohibited once submitted)."""
        try:
            repo_id = self._approvals.get_repository_id_for_proposal(
                organization.id,
                project_id,
                proposal_id,
            )
            if repo_id is None:
                raise ApprovalNotFoundError("Action proposal not found.")

            # Canonical lock order: Repository -> ActionProposal -> RepositorySnapshot.
            repo = self._require_project_and_repo(
                organization.id,
                project_id,
                repo_id,
                for_update=True,
            )
            proposal = self._approvals.get_by_id(
                organization.id,
                project_id,
                proposal_id,
                for_update=True,
            )
            if proposal is None:
                raise ApprovalNotFoundError("Action proposal not found.")

            membership = self._memberships.get_membership(organization.id, actor.id)
            if membership is None or membership.role == MembershipRole.VIEWER.value:
                raise ApprovalForbiddenError("Insufficient permissions to update proposal.")
            if (
                membership.role == MembershipRole.MEMBER.value
                and proposal.requested_by_user_id != actor.id
            ):
                raise ApprovalForbiddenError("Members may only edit their own draft proposals.")

            if proposal.status != ProposalStatus.DRAFT.value:
                raise ApprovalConflictError(
                    "Submitted proposals are immutable; create a new proposal revision instead."
                )

            fields_set = payload.model_fields_set
            existing_payload = proposal.payload_json or {}
            next_action_type = (
                payload.action_type
                if "action_type" in fields_set and payload.action_type is not None
                else ProposalActionType(proposal.action_type)
            )
            next_title = (
                payload.title
                if "title" in fields_set and payload.title is not None
                else proposal.title
            )
            next_desc = (
                payload.description
                if "description" in fields_set and payload.description is not None
                else proposal.description
            )
            next_branch = (
                payload.target_branch
                if "target_branch" in fields_set and payload.target_branch is not None
                else proposal.target_branch
            )
            next_commit = (
                payload.base_commit_sha
                if "base_commit_sha" in fields_set and payload.base_commit_sha is not None
                else proposal.base_commit_sha
            )
            next_snapshot_id = (
                payload.source_snapshot_id
                if "source_snapshot_id" in fields_set
                else proposal.source_snapshot_id
            )
            if next_snapshot_id is None:
                raise ApprovalValidationError(
                    "A verified complete repository snapshot (source_snapshot_id) is required."
                )
            next_investigation_id = (
                payload.source_investigation_id
                if "source_investigation_id" in fields_set
                else proposal.source_investigation_id
            )
            next_ops = (
                payload.file_operations
                if "file_operations" in fields_set and payload.file_operations is not None
                else [
                    ProposedFileOperation.model_validate(item)
                    for item in existing_payload.get("file_operations", [])
                ]
            )
            if "pull_request" in fields_set:
                next_pr = payload.pull_request
            elif existing_payload.get("pull_request") is not None:
                next_pr = PullRequestProposalSpec.model_validate(existing_payload["pull_request"])
            else:
                next_pr = None

            next_finding_ids = (
                payload.finding_ids
                if "finding_ids" in fields_set and payload.finding_ids is not None
                else [uuid.UUID(str(fid)) for fid in existing_payload.get("finding_ids", [])]
            )
            next_evidence_ids = (
                payload.evidence_ids
                if "evidence_ids" in fields_set and payload.evidence_ids is not None
                else [
                    uuid.UUID(str(ev["evidence_id"]))
                    for ev in existing_payload.get("evidence_references", [])
                ]
            )

            try:
                (
                    norm_title,
                    norm_desc,
                    norm_branch,
                    norm_commit,
                    norm_ops,
                    norm_pr,
                ) = validate_and_normalize_proposal_payload(
                    action_type=next_action_type,
                    title=next_title,
                    description=next_desc,
                    target_branch=next_branch,
                    base_commit_sha=next_commit,
                    file_operations=next_ops,
                    pull_request=next_pr,
                    settings=self._settings,
                )
            except ProposalValidationError as exc:
                raise ApprovalValidationError(str(exc)) from exc

            norm_branch = self._validate_branch_scope(
                repo=repo,
                action_type=next_action_type,
                target_branch=norm_branch,
                pull_request=norm_pr,
            )
            self._validate_snapshot_and_file_baselines(
                organization_id=organization.id,
                project_id=project_id,
                repository_id=proposal.repository_id,
                target_branch=norm_branch,
                source_snapshot_id=next_snapshot_id,
                base_commit_sha=norm_commit,
                file_operations=norm_ops,
            )
            resolved_findings, resolved_evidence = self._validate_and_resolve_investigation_links(
                organization_id=organization.id,
                project_id=project_id,
                repository_id=proposal.repository_id,
                source_snapshot_id=next_snapshot_id,
                source_investigation_id=next_investigation_id,
                finding_ids=next_finding_ids,
                evidence_ids=next_evidence_ids,
                file_operations=norm_ops,
            )

            stored_payload, _, digest = compute_canonical_payload_and_hash(
                payload_schema_version=PAYLOAD_SCHEMA_VERSION,
                organization_id=organization.id,
                project_id=project_id,
                repository_id=proposal.repository_id,
                action_type=next_action_type,
                target_branch=norm_branch,
                base_commit_sha=norm_commit,
                source_snapshot_id=next_snapshot_id,
                source_investigation_id=next_investigation_id,
                finding_ids=resolved_findings,
                evidence_references=resolved_evidence,
                file_operations=norm_ops,
                pull_request=norm_pr,
            )

            proposal.source_snapshot_id = next_snapshot_id
            proposal.source_investigation_id = next_investigation_id
            proposal.action_type = next_action_type.value
            proposal.title = norm_title
            proposal.description = norm_desc
            proposal.target_branch = norm_branch
            proposal.base_commit_sha = norm_commit
            proposal.payload_json = stored_payload
            proposal.payload_sha256 = digest
            proposal.canonical_payload_snapshot = None

            self._db.commit()
            self._db.refresh(proposal)
            return proposal
        except Exception:
            self._db.rollback()
            raise

    def submit_proposal(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionProposalSubmitRequest,
        idempotency_key: str | None = None,
    ) -> ActionProposal:
        """Freeze canonical payload snapshot & transition DRAFT -> PENDING_APPROVAL."""
        norm_idem = _normalize_idempotency_key(idempotency_key)
        ttl_hours = payload.ttl_hours or self._settings.approval_default_ttl_hours
        if ttl_hours > self._settings.approval_max_ttl_hours:
            raise ApprovalValidationError(
                f"ttl_hours cannot exceed {self._settings.approval_max_ttl_hours}."
            )
        req_digest = _compute_request_digest("submit", str(ttl_hours))

        try:
            repo_id = self._approvals.get_repository_id_for_proposal(
                organization.id,
                project_id,
                proposal_id,
            )
            if repo_id is None:
                raise ApprovalNotFoundError("Action proposal not found.")

            # Canonical lock order: Repository -> ActionProposal -> RepositorySnapshot.
            repo = self._require_project_and_repo(
                organization.id,
                project_id,
                repo_id,
                for_update=True,
            )
            proposal = self._approvals.get_by_id(
                organization.id,
                project_id,
                proposal_id,
                for_update=True,
            )
            if proposal is None:
                raise ApprovalNotFoundError("Action proposal not found.")

            membership = self._memberships.get_membership(organization.id, actor.id)
            if membership is None or membership.role == MembershipRole.VIEWER.value:
                raise ApprovalForbiddenError("Insufficient permissions to submit proposal.")
            if (
                membership.role == MembershipRole.MEMBER.value
                and proposal.requested_by_user_id != actor.id
            ):
                raise ApprovalForbiddenError("Members may only submit their own proposals.")

            if norm_idem is not None:
                existing_idem = self._approvals.get_idempotency_record(
                    proposal_id=proposal.id,
                    actor_user_id=actor.id,
                    operation="submit",
                    idempotency_key=norm_idem,
                )
                if existing_idem is not None:
                    if existing_idem.request_digest != req_digest:
                        raise ApprovalConflictError(
                            "Idempotency-Key was already used with different submission settings."
                        )
                    integrity = verify_proposal_payload_integrity(proposal)
                    if not integrity.valid:
                        raise ApprovalConflictError(
                            integrity.reason or "Payload integrity verification failed."
                        )
                    if (
                        proposal.status != existing_idem.recorded_status
                        and proposal.status in TERMINAL_PROPOSAL_STATUSES
                    ):
                        raise ApprovalConflictError(
                            f"Proposal has since transitioned to '{proposal.status}' "
                            "and cannot replay submit."
                        )
                    self._db.rollback()
                    return proposal

            if proposal.status != ProposalStatus.DRAFT.value:
                raise ApprovalConflictError(f"Cannot submit proposal in '{proposal.status}' state.")

            integrity = verify_proposal_payload_integrity(proposal)
            if not integrity.valid:
                raise ApprovalConflictError(
                    integrity.reason or "Draft payload integrity verification failed."
                )

            raw = proposal.payload_json
            ops = [ProposedFileOperation.model_validate(item) for item in raw["file_operations"]]
            pr = (
                PullRequestProposalSpec.model_validate(raw["pull_request"])
                if raw.get("pull_request") is not None
                else None
            )
            finding_ids = [uuid.UUID(str(fid)) for fid in raw.get("finding_ids", [])]
            evidence_ids = [
                uuid.UUID(str(ev["evidence_id"])) for ev in raw.get("evidence_references", [])
            ]

            self._check_active_repo_sync(
                organization_id=organization.id,
                project_id=project_id,
                repository_id=proposal.repository_id,
            )
            self._validate_branch_scope(
                repo=repo,
                action_type=ProposalActionType(proposal.action_type),
                target_branch=proposal.target_branch,
                pull_request=pr,
            )
            self._validate_snapshot_and_file_baselines(
                organization_id=organization.id,
                project_id=project_id,
                repository_id=proposal.repository_id,
                target_branch=proposal.target_branch,
                source_snapshot_id=proposal.source_snapshot_id,
                base_commit_sha=proposal.base_commit_sha,
                file_operations=ops,
            )
            resolved_findings, resolved_evidence = self._validate_and_resolve_investigation_links(
                organization_id=organization.id,
                project_id=project_id,
                repository_id=proposal.repository_id,
                source_snapshot_id=proposal.source_snapshot_id,
                source_investigation_id=proposal.source_investigation_id,
                finding_ids=finding_ids,
                evidence_ids=evidence_ids,
                file_operations=ops,
            )
            stored_payload, canonical_text, digest = compute_canonical_payload_and_hash(
                payload_schema_version=proposal.payload_schema_version,
                organization_id=proposal.organization_id,
                project_id=proposal.project_id,
                repository_id=proposal.repository_id,
                action_type=ProposalActionType(proposal.action_type),
                target_branch=proposal.target_branch,
                base_commit_sha=proposal.base_commit_sha,
                source_snapshot_id=proposal.source_snapshot_id,
                source_investigation_id=proposal.source_investigation_id,
                finding_ids=resolved_findings,
                evidence_references=resolved_evidence,
                file_operations=ops,
                pull_request=pr,
            )

            now = _utcnow()
            proposal.payload_json = stored_payload
            proposal.canonical_payload_snapshot = canonical_text
            proposal.payload_sha256 = digest
            proposal.submitted_at = now
            proposal.expires_at = now + timedelta(hours=ttl_hours)
            proposal.status = ProposalStatus.PENDING_APPROVAL.value

            self._approvals.append_audit_event(
                proposal=proposal,
                event_type=ProposalAuditEventType.SUBMITTED,
                actor_user_id=actor.id,
                previous_status=ProposalStatus.DRAFT,
                new_status=ProposalStatus.PENDING_APPROVAL,
                decision_metadata={
                    "ttl_hours": ttl_hours,
                    "expires_at": proposal.expires_at.isoformat(),
                },
            )
            if norm_idem is not None:
                self._approvals.create_idempotency_record(
                    proposal=proposal,
                    actor_user_id=actor.id,
                    operation="submit",
                    idempotency_key=norm_idem,
                    request_digest=req_digest,
                    recorded_status=proposal.status,
                )

            self._db.commit()
            self._db.refresh(proposal)
            return proposal
        except IntegrityError as exc:
            self._db.rollback()
            raise ApprovalConflictError("Concurrent submission conflict detected.") from exc
        except Exception:
            self._db.rollback()
            raise

    def _check_operations_against_snapshot_manifest(
        self,
        proposal: ActionProposal,
        snapshot: RepositorySnapshot,
    ) -> str | None:
        """Compare proposal target file expectations against an authoritative snapshot manifest."""
        ops = [
            ProposedFileOperation.model_validate(item)
            for item in (proposal.payload_json or {}).get("file_operations", [])
        ]
        manifest = self._load_snapshot_manifest_versions(
            organization_id=proposal.organization_id,
            project_id=proposal.project_id,
            repository_id=proposal.repository_id,
            snapshot_id=snapshot.id,
            paths=[op.path for op in ops],
        )
        for op in ops:
            entry = manifest.get(op.path)
            if op.operation_type == "CREATE_FILE" and entry is not None:
                return (
                    f"Target path '{op.path}' now exists in latest complete snapshot "
                    f"'{snapshot.commit_sha}'."
                )
            if op.operation_type in ("MODIFY_FILE", "DELETE_FILE"):
                if entry is None:
                    return (
                        f"Target path '{op.path}' is absent in latest complete snapshot "
                        f"'{snapshot.commit_sha}'."
                    )
                _, doc_ver = entry
                actual_blob_sha = (doc_ver.git_blob_sha or "").lower()
                if not actual_blob_sha:
                    return (
                        f"Target path '{op.path}' in latest complete snapshot "
                        f"'{snapshot.commit_sha}' lacks a recorded Git blob SHA."
                    )
                if actual_blob_sha != (op.expected_blob_sha or "").lower():
                    return (
                        f"Target blob SHA for '{op.path}' changed in latest complete snapshot "
                        f"'{snapshot.commit_sha}'."
                    )
        return None

    def _detect_staleness_reason(self, proposal: ActionProposal) -> str | None:
        """Fail-closed staleness check comparing source snapshot against branch latest complete."""
        repo = self._repositories.get_by_project_and_id(
            proposal.organization_id,
            proposal.project_id,
            proposal.repository_id,
        )
        if repo is None:
            return "Target repository is no longer connected to the project."
        if repo.default_branch != proposal.target_branch:
            return (
                f"Proposal target branch '{proposal.target_branch}' does not match "
                f"repository default branch '{repo.default_branch}'."
            )
        if proposal.source_snapshot_id is None:
            return "Proposal lacks a verified source snapshot baseline."

        source_snapshot = self._oske.get_snapshot_by_id(
            proposal.organization_id,
            proposal.project_id,
            repo.id,
            proposal.source_snapshot_id,
        )
        if source_snapshot is None:
            return "Referenced source repository snapshot no longer exists."
        if source_snapshot.status != RepositorySnapshotStatus.COMPLETE.value:
            return "Referenced source repository snapshot is incomplete."
        if source_snapshot.branch_name is None:
            return "Referenced source repository snapshot has unknown branch provenance."
        if source_snapshot.branch_name != proposal.target_branch:
            return (
                f"Source snapshot branch '{source_snapshot.branch_name}' does not match "
                f"proposal target branch '{proposal.target_branch}'."
            )
        if source_snapshot.commit_sha.lower() != proposal.base_commit_sha.lower():
            return "Source snapshot commit SHA does not match proposal base_commit_sha."

        self._check_active_repo_sync(
            organization_id=proposal.organization_id,
            project_id=proposal.project_id,
            repository_id=repo.id,
        )

        latest_branch = self._oske.get_latest_snapshot_for_branch(
            proposal.organization_id,
            proposal.project_id,
            repo.id,
            proposal.target_branch,
        )
        if latest_branch is None:
            return f"No verified complete snapshot exists for branch '{proposal.target_branch}'."
        if latest_branch.status != RepositorySnapshotStatus.COMPLETE.value:
            return (
                f"Latest snapshot '{latest_branch.commit_sha}' for branch "
                f"'{proposal.target_branch}' is {latest_branch.status.lower()}; "
                "retry repository synchronization and regenerate the proposal against a complete "
                "snapshot."
            )
        if latest_branch.branch_name != proposal.target_branch:
            return (
                f"Latest snapshot branch '{latest_branch.branch_name}' does not match "
                f"proposal target branch '{proposal.target_branch}'."
            )
        if latest_branch.snapshot_id == source_snapshot.id:
            return None

        return self._check_operations_against_snapshot_manifest(proposal, latest_branch.snapshot)

    def _record_expired_transition(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor_user_id: uuid.UUID,
    ) -> None:
        """Persist EXPIRED transition in a clean atomic transaction before rejecting callers."""
        repo_id = self._approvals.get_repository_id_for_proposal(
            organization_id,
            project_id,
            proposal_id,
        )
        if repo_id is None:
            self._db.rollback()
            return
        # Canonical lock order: Repository -> ActionProposal -> IngestionJob -> Snapshot.
        self._repositories.get_by_project_and_id(
            organization_id,
            project_id,
            repo_id,
            for_update=True,
        )
        proposal = self._approvals.get_by_id(
            organization_id,
            project_id,
            proposal_id,
            for_update=True,
        )
        if proposal is None or proposal.status != ProposalStatus.PENDING_APPROVAL.value:
            self._db.rollback()
            return
        proposal.status = ProposalStatus.EXPIRED.value
        self._approvals.append_audit_event(
            proposal=proposal,
            event_type=ProposalAuditEventType.EXPIRED,
            actor_user_id=actor_user_id,
            previous_status=ProposalStatus.PENDING_APPROVAL,
            new_status=ProposalStatus.EXPIRED,
            decision_metadata={"reason": "Proposal TTL expired prior to review."},
        )
        self._db.commit()

    def _record_stale_transition(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor_user_id: uuid.UUID | None,
        reason: str,
    ) -> None:
        """Persist STALE transition in an atomic transaction before rejecting callers."""
        repo_id = self._approvals.get_repository_id_for_proposal(
            organization_id,
            project_id,
            proposal_id,
        )
        if repo_id is None:
            self._db.rollback()
            return
        self._repositories.get_by_project_and_id(
            organization_id,
            project_id,
            repo_id,
            for_update=True,
        )
        proposal = self._approvals.get_by_id(
            organization_id,
            project_id,
            proposal_id,
            for_update=True,
        )
        if proposal is None or proposal.status not in (
            ProposalStatus.PENDING_APPROVAL.value,
            ProposalStatus.APPROVED.value,
        ):
            self._db.rollback()
            return
        prev = ProposalStatus(proposal.status)
        proposal.status = ProposalStatus.STALE.value
        proposal.stale_at = _utcnow()
        proposal.stale_reason = reason
        self._approvals.append_audit_event(
            proposal=proposal,
            event_type=ProposalAuditEventType.MARKED_STALE,
            actor_user_id=actor_user_id,
            previous_status=prev,
            new_status=ProposalStatus.STALE,
            decision_metadata={"reason": reason},
        )
        self._db.commit()

    def approve_proposal(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionProposalDecisionRequest,
        idempotency_key: str | None = None,
    ) -> ActionProposal:
        """Atomically verify, enforce separation of duties, and approve a pending proposal."""
        return self._decide_proposal(
            organization=organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=actor,
            payload=payload,
            decision=ProposalStatus.APPROVED,
            idempotency_key=idempotency_key,
        )

    def reject_proposal(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionProposalDecisionRequest,
        idempotency_key: str | None = None,
    ) -> ActionProposal:
        """Atomically verify RBAC & payload hash and reject a pending proposal."""
        return self._decide_proposal(
            organization=organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=actor,
            payload=payload,
            decision=ProposalStatus.REJECTED,
            idempotency_key=idempotency_key,
        )

    def _decide_proposal(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionProposalDecisionRequest,
        decision: ProposalStatus,
        idempotency_key: str | None,
    ) -> ActionProposal:
        norm_idem = _normalize_idempotency_key(idempotency_key)
        expected_sha = payload.expected_payload_sha256.strip().lower()
        clean_comment = _sanitize_decision_comment(payload.comment)
        operation = "approve" if decision == ProposalStatus.APPROVED else "reject"
        req_digest = _compute_request_digest(operation, expected_sha, clean_comment or "")

        try:
            # 1. Resolve repository ID without lock, then enforce canonical lock order:
            #    Repository -> ActionProposal -> RepositorySnapshot.
            repo_id = self._approvals.get_repository_id_for_proposal(
                organization.id,
                project_id,
                proposal_id,
            )
            if repo_id is None:
                raise ApprovalNotFoundError("Action proposal not found.")
            self._repositories.get_by_project_and_id(
                organization.id,
                project_id,
                repo_id,
                for_update=True,
            )
            proposal = self._approvals.get_by_id(
                organization.id,
                project_id,
                proposal_id,
                for_update=True,
            )
            if proposal is None:
                raise ApprovalNotFoundError("Action proposal not found.")

            # 2. Verify approver's current membership and role inside transaction.
            membership = self._memberships.get_membership(organization.id, actor.id)
            if membership is None or membership.role not in {
                MembershipRole.OWNER.value,
                MembershipRole.ADMIN.value,
            }:
                raise ApprovalForbiddenError(
                    "Only organization owners and admins may approve or reject proposals."
                )

            # 3. Enforce separation of duties on approval (never allow self-approval).
            if decision == ProposalStatus.APPROVED and (
                proposal.requested_by_user_id is None or proposal.requested_by_user_id == actor.id
            ):
                raise ApprovalForbiddenError(
                    "Self-approval is prohibited: the requester cannot approve their own proposal."
                )

            # 4. Check explicit idempotency key first.
            if norm_idem is not None:
                existing_idem = self._approvals.get_idempotency_record(
                    proposal_id=proposal.id,
                    actor_user_id=actor.id,
                    operation=operation,
                    idempotency_key=norm_idem,
                )
                if existing_idem is not None:
                    if existing_idem.request_digest != req_digest:
                        raise ApprovalConflictError(
                            "Idempotency-Key was reused with different decision parameters."
                        )
                    integrity = verify_proposal_payload_integrity(proposal)
                    if not integrity.valid:
                        raise ApprovalConflictError(
                            integrity.reason or "Proposal cryptographic payload integrity failed."
                        )
                    if (
                        proposal.status != existing_idem.recorded_status
                        and proposal.status in TERMINAL_PROPOSAL_STATUSES
                    ):
                        raise ApprovalConflictError(
                            f"Proposal has since transitioned to '{proposal.status}' "
                            f"and cannot replay '{operation}'."
                        )
                    self._db.rollback()
                    return proposal

            # 5. Handle already-decided proposals cleanly (idempotent same reviewer vs conflict).
            if proposal.status == decision.value:
                hash_matches = (
                    proposal.approved_payload_sha256 == expected_sha
                    if decision == ProposalStatus.APPROVED
                    else proposal.payload_sha256 == expected_sha
                )
                if proposal.reviewed_by_user_id == actor.id and hash_matches:
                    integrity = verify_proposal_payload_integrity(proposal)
                    if not integrity.valid:
                        raise ApprovalConflictError(
                            integrity.reason or "Proposal cryptographic payload integrity failed."
                        )
                    self._db.rollback()
                    return proposal
                raise ApprovalConflictError(
                    f"Proposal has already been {decision.value.lower()} by another reviewer."
                )

            if proposal.status != ProposalStatus.PENDING_APPROVAL.value:
                raise ApprovalConflictError(
                    f"Proposal in state '{proposal.status}' cannot be {operation}ed."
                )

            # 6. Check expiration before accepting decision.
            now = _utcnow()
            if proposal.expires_at is not None and now >= proposal.expires_at:
                self._db.rollback()
                self._record_expired_transition(
                    organization_id=organization.id,
                    project_id=project_id,
                    proposal_id=proposal.id,
                    actor_user_id=actor.id,
                )
                raise ApprovalConflictError("Proposal has expired and cannot be reviewed.")

            # 7. Reject approval during active repository sync, then check snapshot staleness.
            if decision == ProposalStatus.APPROVED:
                self._check_active_repo_sync(
                    organization_id=organization.id,
                    project_id=project_id,
                    repository_id=proposal.repository_id,
                )
                stale_reason = self._detect_staleness_reason(proposal)
                if stale_reason is not None:
                    self._db.rollback()
                    self._record_stale_transition(
                        organization_id=organization.id,
                        project_id=project_id,
                        proposal_id=proposal.id,
                        actor_user_id=actor.id,
                        reason=stale_reason,
                    )
                    raise ApprovalConflictError(f"Proposal marked stale: {stale_reason}")

            # 8. Recompute canonical representation and verify cryptographic hash + expected hash.
            integrity = verify_proposal_payload_integrity(proposal)
            if not integrity.valid:
                raise ApprovalConflictError(
                    integrity.reason or "Proposal cryptographic payload integrity failed."
                )
            if expected_sha != proposal.payload_sha256:
                raise ApprovalConflictError(
                    "expected_payload_sha256 does not match the submitted proposal payload hash."
                )

            # 9. Record decision, update state, and append immutable audit event atomically.
            proposal.status = decision.value
            proposal.reviewed_by_user_id = actor.id
            proposal.reviewed_at = now
            proposal.decision_comment = clean_comment
            if decision == ProposalStatus.APPROVED:
                proposal.approved_payload_sha256 = proposal.payload_sha256

            event_type = (
                ProposalAuditEventType.APPROVED
                if decision == ProposalStatus.APPROVED
                else ProposalAuditEventType.REJECTED
            )
            self._approvals.append_audit_event(
                proposal=proposal,
                event_type=event_type,
                actor_user_id=actor.id,
                previous_status=ProposalStatus.PENDING_APPROVAL,
                new_status=decision,
                decision_metadata={
                    "approved_payload_sha256": (
                        proposal.approved_payload_sha256
                        if decision == ProposalStatus.APPROVED
                        else None
                    ),
                    "has_comment": clean_comment is not None,
                    "comment": clean_comment,
                },
            )
            if norm_idem is not None:
                self._approvals.create_idempotency_record(
                    proposal=proposal,
                    actor_user_id=actor.id,
                    operation=operation,
                    idempotency_key=norm_idem,
                    request_digest=req_digest,
                    recorded_status=proposal.status,
                )

            self._db.commit()
            self._db.refresh(proposal)
            return proposal
        except IntegrityError as exc:
            self._db.rollback()
            raise ApprovalConflictError("Concurrent approval decision conflict.") from exc
        except Exception:
            self._db.rollback()
            raise

    def cancel_proposal(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionProposalCancelRequest,
        idempotency_key: str | None = None,
    ) -> ActionProposal:
        """Cancel a DRAFT or PENDING_APPROVAL proposal (owners/admins or own member proposal)."""
        norm_idem = _normalize_idempotency_key(idempotency_key)
        reason = _sanitize_decision_comment(payload.reason)
        req_digest = _compute_request_digest("cancel", reason or "")

        try:
            repo_id = self._approvals.get_repository_id_for_proposal(
                organization.id,
                project_id,
                proposal_id,
            )
            if repo_id is None:
                raise ApprovalNotFoundError("Action proposal not found.")

            # Canonical lock order: Repository -> ActionProposal -> RepositorySnapshot.
            _ = self._require_project_and_repo(
                organization.id,
                project_id,
                repo_id,
                for_update=True,
            )
            proposal = self._approvals.get_by_id(
                organization.id,
                project_id,
                proposal_id,
                for_update=True,
            )
            if proposal is None:
                raise ApprovalNotFoundError("Action proposal not found.")

            membership = self._memberships.get_membership(organization.id, actor.id)
            if membership is None or membership.role == MembershipRole.VIEWER.value:
                raise ApprovalForbiddenError("Viewers cannot cancel proposals.")
            if (
                membership.role == MembershipRole.MEMBER.value
                and proposal.requested_by_user_id != actor.id
            ):
                raise ApprovalForbiddenError("Members may only cancel their own proposals.")

            if norm_idem is not None:
                existing_idem = self._approvals.get_idempotency_record(
                    proposal_id=proposal.id,
                    actor_user_id=actor.id,
                    operation="cancel",
                    idempotency_key=norm_idem,
                )
                if existing_idem is not None:
                    if existing_idem.request_digest != req_digest:
                        raise ApprovalConflictError(
                            "Idempotency-Key was reused with a different cancellation reason."
                        )
                    if (
                        proposal.status != existing_idem.recorded_status
                        and proposal.status != ProposalStatus.CANCELLED.value
                    ):
                        raise ApprovalConflictError(
                            f"Proposal has since transitioned to '{proposal.status}' "
                            "and cannot replay cancel."
                        )
                    self._db.rollback()
                    return proposal

            if proposal.status == ProposalStatus.CANCELLED.value:
                if proposal.cancelled_by_user_id == actor.id:
                    self._db.rollback()
                    return proposal
                raise ApprovalConflictError("Proposal has already been cancelled.")

            if proposal.status not in (
                ProposalStatus.DRAFT.value,
                ProposalStatus.PENDING_APPROVAL.value,
            ):
                raise ApprovalConflictError(
                    f"Proposal in state '{proposal.status}' cannot be cancelled."
                )

            prev = ProposalStatus(proposal.status)
            proposal.status = ProposalStatus.CANCELLED.value
            proposal.cancelled_by_user_id = actor.id
            proposal.cancelled_at = _utcnow()
            proposal.cancellation_reason = reason

            self._approvals.append_audit_event(
                proposal=proposal,
                event_type=ProposalAuditEventType.CANCELLED,
                actor_user_id=actor.id,
                previous_status=prev,
                new_status=ProposalStatus.CANCELLED,
                decision_metadata={"reason": reason},
            )
            if norm_idem is not None:
                self._approvals.create_idempotency_record(
                    proposal=proposal,
                    actor_user_id=actor.id,
                    operation="cancel",
                    idempotency_key=norm_idem,
                    request_digest=req_digest,
                    recorded_status=proposal.status,
                )

            self._db.commit()
            self._db.refresh(proposal)
            return proposal
        except IntegrityError as exc:
            self._db.rollback()
            raise ApprovalConflictError("Concurrent cancellation conflict.") from exc
        except Exception:
            self._db.rollback()
            raise

    def mark_stale(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        actor: User,
        payload: ActionProposalMarkStaleRequest,
    ) -> ActionProposal:
        """Explicitly mark a pending or unexecuted approved proposal as STALE."""
        reason = payload.reason.strip()
        try:
            repo_id = self._approvals.get_repository_id_for_proposal(
                organization.id,
                project_id,
                proposal_id,
            )
            if repo_id is None:
                raise ApprovalNotFoundError("Action proposal not found.")

            # Canonical lock order: Repository -> ActionProposal -> RepositorySnapshot.
            _ = self._require_project_and_repo(
                organization.id,
                project_id,
                repo_id,
                for_update=True,
            )
            proposal = self._approvals.get_by_id(
                organization.id,
                project_id,
                proposal_id,
                for_update=True,
            )
            if proposal is None:
                raise ApprovalNotFoundError("Action proposal not found.")

            membership = self._memberships.get_membership(organization.id, actor.id)
            if membership is None or membership.role not in {
                MembershipRole.OWNER.value,
                MembershipRole.ADMIN.value,
            }:
                raise ApprovalForbiddenError(
                    "Only organization owners and admins may mark proposals stale."
                )

            if proposal.status == ProposalStatus.STALE.value:
                self._db.rollback()
                return proposal
            if proposal.status not in (
                ProposalStatus.PENDING_APPROVAL.value,
                ProposalStatus.APPROVED.value,
            ):
                raise ApprovalConflictError(
                    f"Proposal in state '{proposal.status}' cannot be marked stale."
                )

            execution = ExecutionRepository(self._db).get_by_proposal_id(
                organization.id,
                project_id,
                proposal.id,
                for_update=True,
            )
            if execution is not None and execution.status in {
                ExecutionStatus.QUEUED.value,
                ExecutionStatus.RUNNING.value,
                ExecutionStatus.SUCCEEDED.value,
                ExecutionStatus.NEEDS_RECONCILIATION.value,
            }:
                raise ApprovalConflictError(
                    f"Proposal cannot be marked stale while execution is '{execution.status}'."
                )

            prev = ProposalStatus(proposal.status)
            proposal.status = ProposalStatus.STALE.value
            proposal.stale_at = _utcnow()
            proposal.stale_reason = reason
            self._approvals.append_audit_event(
                proposal=proposal,
                event_type=ProposalAuditEventType.MARKED_STALE,
                actor_user_id=actor.id,
                previous_status=prev,
                new_status=ProposalStatus.STALE,
                decision_metadata={"reason": reason},
            )
            self._db.commit()
            self._db.refresh(proposal)
            return proposal
        except Exception:
            self._db.rollback()
            raise

    def _compute_baseline_contexts(
        self,
        *,
        organization_id: uuid.UUID,
        proposals: list[ActionProposal],
    ) -> dict[uuid.UUID, ProposalBaselineContext]:
        """Batch-compute snapshot provenance, freshness, and baseline eligibility."""
        if not proposals:
            return {}

        repo_ids = {p.repository_id for p in proposals}
        snap_ids = {p.source_snapshot_id for p in proposals if p.source_snapshot_id is not None}
        target_branches = {p.target_branch for p in proposals}

        repos_by_id: dict[uuid.UUID, Repository] = {}
        if repo_ids:
            for repo_row in self._db.scalars(
                select(Repository).where(
                    Repository.organization_id == organization_id,
                    Repository.id.in_(repo_ids),
                )
            ).all():
                repos_by_id[repo_row.id] = repo_row

        snaps_by_id: dict[uuid.UUID, RepositorySnapshot] = {}
        if snap_ids:
            for snap_row in self._db.scalars(
                select(RepositorySnapshot).where(
                    RepositorySnapshot.organization_id == organization_id,
                    RepositorySnapshot.id.in_(snap_ids),
                )
            ).all():
                snaps_by_id[snap_row.id] = snap_row

        active_sync_repo_ids: set[uuid.UUID] = set()
        if repo_ids:
            active_sync_repo_ids = set(
                self._db.scalars(
                    select(IngestionJob.repository_id).where(
                        IngestionJob.organization_id == organization_id,
                        IngestionJob.repository_id.in_(repo_ids),
                        IngestionJob.job_type == IngestionJobType.REPO_SYNC.value,
                        IngestionJob.status.in_(
                            [IngestionJobStatus.QUEUED.value, IngestionJobStatus.RUNNING.value]
                        ),
                    )
                ).all()
            )

        latest_by_repo_branch: dict[tuple[uuid.UUID, str], RepositorySnapshot] = {}
        if repo_ids and target_branches:
            for snap_row in self._db.scalars(
                select(RepositorySnapshot)
                .where(
                    RepositorySnapshot.organization_id == organization_id,
                    RepositorySnapshot.repository_id.in_(repo_ids),
                    RepositorySnapshot.branch_name.in_(target_branches),
                )
                .order_by(RepositorySnapshot.created_at.desc(), RepositorySnapshot.id.desc())
            ).all():
                if snap_row.branch_name is None:
                    continue
                key = (snap_row.repository_id, snap_row.branch_name)
                if key not in latest_by_repo_branch:
                    latest_by_repo_branch[key] = snap_row

        contexts: dict[uuid.UUID, ProposalBaselineContext] = {}
        for p in proposals:
            repo_row = repos_by_id.get(p.repository_id)
            src_snap = (
                snaps_by_id.get(p.source_snapshot_id) if p.source_snapshot_id is not None else None
            )
            latest_snap = latest_by_repo_branch.get((p.repository_id, p.target_branch))

            src_branch = src_snap.branch_name if src_snap is not None else None
            src_status = src_snap.status if src_snap is not None else None
            latest_id = latest_snap.id if latest_snap is not None else None
            latest_sha = latest_snap.commit_sha if latest_snap is not None else None

            if repo_row is None:
                contexts[p.id] = ProposalBaselineContext(
                    source_snapshot_branch=src_branch,
                    source_snapshot_status=src_status,
                    latest_branch_snapshot_id=latest_id,
                    latest_branch_snapshot_commit_sha=latest_sha,
                    snapshot_freshness="MISSING",
                    baseline_eligible=False,
                    baseline_eligibility_reason="Connected repository no longer exists.",
                )
                continue

            if src_snap is None:
                contexts[p.id] = ProposalBaselineContext(
                    source_snapshot_branch=None,
                    source_snapshot_status=None,
                    latest_branch_snapshot_id=latest_id,
                    latest_branch_snapshot_commit_sha=latest_sha,
                    snapshot_freshness="MISSING",
                    baseline_eligible=False,
                    baseline_eligibility_reason="Referenced repository snapshot is missing.",
                )
                continue

            if src_snap.branch_name is None:
                contexts[p.id] = ProposalBaselineContext(
                    source_snapshot_branch=None,
                    source_snapshot_status=src_status,
                    latest_branch_snapshot_id=latest_id,
                    latest_branch_snapshot_commit_sha=latest_sha,
                    snapshot_freshness="UNKNOWN_BRANCH",
                    baseline_eligible=False,
                    baseline_eligibility_reason=(
                        "Snapshot has unknown branch provenance (legacy) and cannot be used "
                        "as a proposal baseline."
                    ),
                )
                continue

            if (
                src_snap.branch_name != p.target_branch
                or repo_row.default_branch != p.target_branch
            ):
                contexts[p.id] = ProposalBaselineContext(
                    source_snapshot_branch=src_branch,
                    source_snapshot_status=src_status,
                    latest_branch_snapshot_id=latest_id,
                    latest_branch_snapshot_commit_sha=latest_sha,
                    snapshot_freshness="BRANCH_MISMATCH",
                    baseline_eligible=False,
                    baseline_eligibility_reason=(
                        f"Snapshot branch '{src_snap.branch_name}' and target branch "
                        f"'{p.target_branch}' do not match repository default branch "
                        f"'{repo_row.default_branch}'."
                    ),
                )
                continue

            if p.repository_id in active_sync_repo_ids:
                contexts[p.id] = ProposalBaselineContext(
                    source_snapshot_branch=src_branch,
                    source_snapshot_status=src_status,
                    latest_branch_snapshot_id=latest_id,
                    latest_branch_snapshot_commit_sha=latest_sha,
                    snapshot_freshness="SYNC_INPROGRESS",
                    baseline_eligible=False,
                    baseline_eligibility_reason=(
                        "Repository synchronization is currently in progress. Wait for "
                        "synchronization to complete before submitting or approving."
                    ),
                )
                continue

            if src_snap.status != RepositorySnapshotStatus.COMPLETE.value:
                contexts[p.id] = ProposalBaselineContext(
                    source_snapshot_branch=src_branch,
                    source_snapshot_status=src_status,
                    latest_branch_snapshot_id=latest_id,
                    latest_branch_snapshot_commit_sha=latest_sha,
                    snapshot_freshness="INCOMPLETE_NEWER",
                    baseline_eligible=False,
                    baseline_eligibility_reason=(
                        "Referenced repository snapshot is incomplete. Retry synchronization "
                        "and regenerate the proposal against a complete snapshot."
                    ),
                )
                continue

            if latest_snap is None:
                contexts[p.id] = ProposalBaselineContext(
                    source_snapshot_branch=src_branch,
                    source_snapshot_status=src_status,
                    latest_branch_snapshot_id=None,
                    latest_branch_snapshot_commit_sha=None,
                    snapshot_freshness="MISSING",
                    baseline_eligible=False,
                    baseline_eligibility_reason=(
                        f"No verified snapshot exists for branch '{p.target_branch}'."
                    ),
                )
                continue

            if latest_snap.status != RepositorySnapshotStatus.COMPLETE.value:
                contexts[p.id] = ProposalBaselineContext(
                    source_snapshot_branch=src_branch,
                    source_snapshot_status=src_status,
                    latest_branch_snapshot_id=latest_id,
                    latest_branch_snapshot_commit_sha=latest_sha,
                    snapshot_freshness="INCOMPLETE_NEWER",
                    baseline_eligible=False,
                    baseline_eligibility_reason=(
                        f"Latest snapshot '{latest_snap.commit_sha[:8]}' on branch "
                        f"'{p.target_branch}' is {latest_snap.status.lower()}; older complete "
                        "snapshots cannot be used. Retry synchronization and regenerate the "
                        "proposal against a complete snapshot."
                    ),
                )
                continue

            if latest_snap.id != src_snap.id:
                if p.status == ProposalStatus.DRAFT.value:
                    contexts[p.id] = ProposalBaselineContext(
                        source_snapshot_branch=src_branch,
                        source_snapshot_status=src_status,
                        latest_branch_snapshot_id=latest_id,
                        latest_branch_snapshot_commit_sha=latest_sha,
                        snapshot_freshness="OUTDATED",
                        baseline_eligible=False,
                        baseline_eligibility_reason=(
                            f"Newer complete snapshot '{latest_snap.commit_sha[:8]}' exists on "
                            f"branch '{p.target_branch}'. Regenerate the proposal against the "
                            "latest snapshot before submitting."
                        ),
                    )
                else:
                    drift_reason = self._check_operations_against_snapshot_manifest(p, latest_snap)
                    if drift_reason is not None:
                        contexts[p.id] = ProposalBaselineContext(
                            source_snapshot_branch=src_branch,
                            source_snapshot_status=src_status,
                            latest_branch_snapshot_id=latest_id,
                            latest_branch_snapshot_commit_sha=latest_sha,
                            snapshot_freshness="OUTDATED",
                            baseline_eligible=False,
                            baseline_eligibility_reason=drift_reason,
                        )
                    else:
                        contexts[p.id] = ProposalBaselineContext(
                            source_snapshot_branch=src_branch,
                            source_snapshot_status=src_status,
                            latest_branch_snapshot_id=latest_id,
                            latest_branch_snapshot_commit_sha=latest_sha,
                            snapshot_freshness="OUTDATED",
                            baseline_eligible=True,
                            baseline_eligibility_reason=(
                                f"Newer complete snapshot '{latest_snap.commit_sha[:8]}' exists "
                                f"on '{p.target_branch}', but target files remain unchanged."
                            ),
                        )
                continue

            contexts[p.id] = ProposalBaselineContext(
                source_snapshot_branch=src_branch,
                source_snapshot_status=src_status,
                latest_branch_snapshot_id=latest_id,
                latest_branch_snapshot_commit_sha=latest_sha,
                snapshot_freshness="CURRENT",
                baseline_eligible=True,
                baseline_eligibility_reason=None,
            )

        return contexts

    def list_proposals(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID | None = None,
        repository_id: uuid.UUID | None = None,
        source_investigation_id: uuid.UUID | None = None,
        status: ProposalStatus | None = None,
        action_type: ProposalActionType | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[
        list[ActionProposal],
        int,
        dict[uuid.UUID, str],
        dict[uuid.UUID, tuple[str, str | None]],
        dict[uuid.UUID, ProposalBaselineContext],
    ]:
        """List proposals scoped by organization (and optionally project) without N+1 queries."""
        if project_id is not None:
            project = self._projects.get_by_id(
                organization_id=organization.id,
                project_id=project_id,
            )
            if project is None:
                raise ApprovalNotFoundError("Project not found.")

        items, total = self._approvals.list_proposals(
            organization_id=organization.id,
            project_id=project_id,
            repository_id=repository_id,
            source_investigation_id=source_investigation_id,
            status=status,
            action_type=action_type,
            limit=limit,
            offset=offset,
        )
        repo_map, user_map = self._approvals.get_batch_context_maps(
            organization_id=organization.id,
            proposals=items,
        )
        baseline_map = self._compute_baseline_contexts(
            organization_id=organization.id,
            proposals=items,
        )
        return items, total, repo_map, user_map, baseline_map

    def get_proposal_detail(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
    ) -> tuple[
        ActionProposal,
        dict[uuid.UUID, str],
        dict[uuid.UUID, tuple[str, str | None]],
        dict[uuid.UUID, ProposalBaselineContext],
    ]:
        """Retrieve a single proposal and verify tenant/project boundaries."""
        proposal = self._approvals.get_by_id(organization.id, project_id, proposal_id)
        if proposal is None:
            raise ApprovalNotFoundError("Action proposal not found.")
        repo_map, user_map = self._approvals.get_batch_context_maps(
            organization_id=organization.id,
            proposals=[proposal],
        )
        baseline_map = self._compute_baseline_contexts(
            organization_id=organization.id,
            proposals=[proposal],
        )
        return proposal, repo_map, user_map, baseline_map

    def list_audit_events(
        self,
        *,
        organization: Organization,
        project_id: uuid.UUID,
        proposal_id: uuid.UUID,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ProposalAuditEvent], int, dict[uuid.UUID, tuple[str, str | None]]]:
        """List immutable audit events for a tenant-scoped proposal."""
        proposal = self._approvals.get_by_id(organization.id, project_id, proposal_id)
        if proposal is None:
            raise ApprovalNotFoundError("Action proposal not found.")
        events, total = self._approvals.list_audit_events(
            organization_id=organization.id,
            project_id=project_id,
            proposal_id=proposal.id,
            limit=limit,
            offset=offset,
        )
        _, user_map = self._approvals.get_batch_context_maps(
            organization_id=organization.id,
            proposals=[proposal],
            audit_events=events,
        )
        return events, total, user_map

    def get_execution_map(
        self,
        *,
        organization_id: uuid.UUID,
        proposals: list[ActionProposal],
    ) -> tuple[dict[uuid.UUID, ActionExecution], dict[uuid.UUID, str]]:
        """Batch-load ActionExecution rows and execution actor emails without N+1 queries."""
        exec_repo = ExecutionRepository(self._db)
        exec_map = exec_repo.get_for_proposal_ids(
            organization_id=organization_id,
            proposal_ids=[p.id for p in proposals],
        )
        user_ids: set[uuid.UUID] = set()
        for ex in exec_map.values():
            if ex.requested_by_user_id is not None:
                user_ids.add(ex.requested_by_user_id)
            if ex.cancelled_by_user_id is not None:
                user_ids.add(ex.cancelled_by_user_id)
        user_map = exec_repo.get_user_email_map(user_ids)
        return exec_map, user_map

    def get_provenance_maps(
        self,
        *,
        organization_id: uuid.UUID,
        proposals: list[ActionProposal],
        include_findings: bool = False,
    ) -> tuple[
        dict[uuid.UUID, tuple[str, str]],
        dict[tuple[uuid.UUID, uuid.UUID], InvestigationFinding],
    ]:
        """Batch-load derived Investigation summaries and InvestigationFinding display rows."""
        return self._approvals.get_provenance_context_maps(
            organization_id=organization_id,
            proposals=proposals,
            include_findings=include_findings,
        )


def invalidate_superseded_proposals_best_effort(
    session_factory: sessionmaker[Session],
    *,
    settings: Settings,
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    default_branch: str,
    commit_sha: str,
) -> int:
    """Mark pending or approved proposals STALE when a newer snapshot alters target files."""
    try:
        with session_factory() as db:
            service = ApprovalService(db=db, settings=settings)
            repo = ApprovalRepository(db)
            # Canonical lock order: Repository -> ActionProposal -> RepositorySnapshot.
            RepositoryRepository(db).get_by_project_and_id(
                organization_id,
                project_id,
                repository_id,
                for_update=True,
            )
            if (
                IngestionJobRepository(db).get_active_repo_sync_job(
                    organization_id,
                    repository_id,
                    project_id=project_id,
                )
                is not None
            ):
                db.rollback()
                return 0
            candidates = repo.find_active_proposals_for_repo(
                organization_id,
                project_id,
                repository_id,
                target_branch=None,
                for_update=True,
            )
            marked = 0
            exec_repo = ExecutionRepository(db)
            for proposal in candidates:
                exec_row = exec_repo.get_by_proposal_id(
                    organization_id,
                    project_id,
                    proposal.id,
                    for_update=True,
                )
                if exec_row is not None and exec_row.status in {
                    ExecutionStatus.RUNNING.value,
                    ExecutionStatus.SUCCEEDED.value,
                    ExecutionStatus.NEEDS_RECONCILIATION.value,
                }:
                    continue
                reason = service._detect_staleness_reason(proposal)
                if reason is None:
                    continue
                prev = ProposalStatus(proposal.status)
                proposal.status = ProposalStatus.STALE.value
                proposal.stale_at = _utcnow()
                proposal.stale_reason = reason
                repo.append_audit_event(
                    proposal=proposal,
                    event_type=ProposalAuditEventType.MARKED_STALE,
                    actor_user_id=None,
                    previous_status=prev,
                    new_status=ProposalStatus.STALE,
                    decision_metadata={
                        "reason": reason,
                        "superseded_by_branch": default_branch,
                        "superseded_by_commit_sha": commit_sha,
                    },
                )
                marked += 1
            if marked > 0:
                db.commit()
            else:
                db.rollback()
            return marked
    except Exception as exc:  # pragma: no cover - defensive non-blocking sync hook
        logger.warning(
            "Non-blocking proposal staleness check skipped repo_id=%s reason=%s",
            repository_id,
            exc,
        )
        return 0
