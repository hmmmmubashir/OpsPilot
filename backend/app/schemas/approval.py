"""Pydantic v2 request, response, and typed action payload schemas for Task 10 approvals."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.approval import (
    ProposalActionType,
    ProposalAuditEventType,
    ProposalStatus,
)
from app.models.execution import (
    ExecutionAuditEventType,
    ExecutionStage,
    ExecutionStatus,
)

SnapshotFreshness = Literal[
    "CURRENT",
    "OUTDATED",
    "INCOMPLETE_NEWER",
    "SYNC_INPROGRESS",
    "UNKNOWN_BRANCH",
    "BRANCH_MISMATCH",
    "MISSING",
]


def _check_no_floats(value: object, *, field_name: str = "payload") -> None:
    if isinstance(value, float):
        raise ValueError(
            f"Floating-point values are prohibited in {field_name} for canonical hashing."
        )
    if isinstance(value, dict):
        for k, v in value.items():
            _check_no_floats(v, field_name=f"{field_name}.{k}")
    elif isinstance(value, list | tuple):
        for idx, item in enumerate(value):
            _check_no_floats(item, field_name=f"{field_name}[{idx}]")


class FileOperationSourceMetadata(BaseModel):
    """Typed non-arbitrary provenance metadata for a single proposed file operation."""

    model_config = ConfigDict(extra="forbid")

    summary: str | None = Field(default=None, max_length=300)
    language: str | None = Field(default=None, max_length=64)
    finding_ref: uuid.UUID | None = None
    evidence_refs: list[str] = Field(default_factory=list, max_length=16)


class ProposedFileOperation(BaseModel):
    """Strongly typed representation of a proposed file change."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=512)
    operation_type: Literal["CREATE_FILE", "MODIFY_FILE", "DELETE_FILE"]
    expected_blob_sha: str | None = Field(default=None, max_length=64)
    proposed_content: str | None = Field(default=None)
    unified_diff: str | None = Field(default=None)
    encoding: Literal["utf-8"] = "utf-8"
    source_metadata: FileOperationSourceMetadata = Field(
        default_factory=FileOperationSourceMetadata
    )

    @model_validator(mode="after")
    def validate_operation_contract(self) -> ProposedFileOperation:
        """Enforce type-specific invariants without accepting untyped dictionaries."""
        _check_no_floats(self.model_dump(mode="python"), field_name="file_operation")

        if self.operation_type == "CREATE_FILE":
            if self.expected_blob_sha is not None and self.expected_blob_sha.strip():
                raise ValueError("CREATE_FILE operations must not specify expected_blob_sha.")
            self.expected_blob_sha = None
            if self.proposed_content is None:
                raise ValueError("CREATE_FILE operations require proposed_content.")
        elif self.operation_type == "MODIFY_FILE":
            if not self.expected_blob_sha or not self.expected_blob_sha.strip():
                raise ValueError("MODIFY_FILE operations require expected_blob_sha.")
            if self.proposed_content is None and self.unified_diff is None:
                raise ValueError("MODIFY_FILE operations require proposed_content or unified_diff.")
        elif self.operation_type == "DELETE_FILE":
            if not self.expected_blob_sha or not self.expected_blob_sha.strip():
                raise ValueError("DELETE_FILE operations require expected_blob_sha.")
            if self.proposed_content is not None:
                raise ValueError("DELETE_FILE operations must not carry proposed_content.")

        cleaned_refs = sorted(
            {ref.strip().upper() for ref in self.source_metadata.evidence_refs if ref.strip()}
        )
        self.source_metadata = FileOperationSourceMetadata(
            summary=self.source_metadata.summary.strip() if self.source_metadata.summary else None,
            language=(
                self.source_metadata.language.strip().lower()
                if self.source_metadata.language
                else None
            ),
            finding_ref=self.source_metadata.finding_ref,
            evidence_refs=cleaned_refs,
        )
        return self


class PullRequestProposalSpec(BaseModel):
    """Typed pull-request proposal metadata (never executed in Milestone 1).

    Future executor contract (Milestone 2+):
    - ``base_branch`` MUST match the proposal's verified ``target_branch``.
    - File mutations MUST derive solely from the approved ``file_operations`` and
      re-verified canonical SHA-256 payload, never from ambient branch state.
    - A newly created ``head_branch`` MUST branch strictly from ``base_commit_sha``.
    - Reusing an existing ``head_branch`` MUST verify an explicitly approved head SHA
      and abort on branch movement or content drift rather than opening a PR with
      unreviewed commits.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=1, max_length=8000)
    head_branch: str = Field(min_length=1, max_length=255)
    base_branch: str = Field(min_length=1, max_length=255)
    draft: bool = True

    @model_validator(mode="after")
    def validate_branches(self) -> PullRequestProposalSpec:
        if self.head_branch.strip() == self.base_branch.strip():
            raise ValueError("head_branch and base_branch must differ.")
        return self


class EvidenceReferenceSnapshot(BaseModel):
    """Authoritative server-resolved investigation evidence citation attached to a proposal."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: uuid.UUID
    evidence_ref: str = Field(min_length=2, max_length=16)
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    repository_id: uuid.UUID | None = None
    repository_snapshot_id: uuid.UUID | None = None
    file_path: str = Field(min_length=1, max_length=1024)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    commit_sha: str | None = Field(default=None, max_length=64)
    git_blob_sha: str | None = Field(default=None, max_length=64)


class ActionProposalCreateRequest(BaseModel):
    """Create a DRAFT ActionProposal anchored to a complete RepositorySnapshot."""

    model_config = ConfigDict(extra="forbid")

    repository_id: uuid.UUID
    source_investigation_id: uuid.UUID | None = None
    source_snapshot_id: uuid.UUID
    action_type: ProposalActionType
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=1, max_length=8000)
    target_branch: str = Field(min_length=1, max_length=255)
    base_commit_sha: str = Field(min_length=7, max_length=64)
    file_operations: list[ProposedFileOperation] = Field(min_length=1, max_length=20)
    pull_request: PullRequestProposalSpec | None = None
    finding_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    evidence_ids: list[uuid.UUID] = Field(default_factory=list, max_length=40)


class ActionProposalUpdateRequest(BaseModel):
    """Edit an existing DRAFT ActionProposal (rejected once submitted)."""

    model_config = ConfigDict(extra="forbid")

    source_investigation_id: uuid.UUID | None = None
    source_snapshot_id: uuid.UUID | None = None
    source_snapshot_branch: str | None = None
    source_snapshot_status: str | None = None
    latest_branch_snapshot_id: uuid.UUID | None = None
    latest_branch_snapshot_commit_sha: str | None = None
    snapshot_freshness: SnapshotFreshness = "CURRENT"
    baseline_eligible: bool = True
    baseline_eligibility_reason: str | None = None
    action_type: ProposalActionType | None = None
    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, min_length=1, max_length=8000)
    target_branch: str | None = Field(default=None, min_length=1, max_length=255)
    base_commit_sha: str | None = Field(default=None, min_length=7, max_length=64)
    file_operations: list[ProposedFileOperation] | None = Field(
        default=None, min_length=1, max_length=20
    )
    pull_request: PullRequestProposalSpec | None = None
    finding_ids: list[uuid.UUID] | None = Field(default=None, max_length=20)
    evidence_ids: list[uuid.UUID] | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def validate_non_null_snapshot_if_provided(self) -> ActionProposalUpdateRequest:
        """Disallow clearing source_snapshot_id to null once explicitly set."""
        if "source_snapshot_id" in self.model_fields_set and self.source_snapshot_id is None:
            raise ValueError("source_snapshot_id cannot be cleared to null.")
        return self


class ActionProposalSubmitRequest(BaseModel):
    """Submit a DRAFT proposal for human approval."""

    model_config = ConfigDict(extra="forbid")

    ttl_hours: int | None = Field(default=None, ge=1, le=720)


class ActionProposalDecisionRequest(BaseModel):
    """Explicit human approval or rejection bound to the exact reviewed payload SHA-256."""

    model_config = ConfigDict(extra="forbid")

    expected_payload_sha256: str = Field(min_length=64, max_length=64)
    comment: str | None = Field(default=None, max_length=2000)


class ActionProposalCancelRequest(BaseModel):
    """Cancel a DRAFT or PENDING_APPROVAL proposal."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=1000)


class ActionProposalMarkStaleRequest(BaseModel):
    """Explicitly mark a pending or approved-unexecuted proposal as STALE."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=1000)


class ProposalFindingSummary(BaseModel):
    """Derived read-only summary of a linked InvestigationFinding (never hashed)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    support_status: str
    finding_type: str


class ActionProposalCountsResponse(BaseModel):
    """Summary counts of proposed file modifications for review queues."""

    added: int = 0
    modified: int = 0
    deleted: int = 0
    total_operations: int = 0


class ActionProposalResponse(BaseModel):
    """Summary/list representation of an ActionProposal."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    repository_id: uuid.UUID
    repository_full_name: str | None = None
    requested_by_user_id: uuid.UUID | None = None
    requester_email: str | None = None
    requester_full_name: str | None = None
    source_investigation_id: uuid.UUID | None = None
    source_investigation_question: str | None = None
    source_investigation_status: str | None = None
    linked_findings_count: int = 0
    source_snapshot_id: uuid.UUID | None = None
    source_snapshot_branch: str | None = None
    source_snapshot_status: str | None = None
    latest_branch_snapshot_id: uuid.UUID | None = None
    latest_branch_snapshot_commit_sha: str | None = None
    snapshot_freshness: SnapshotFreshness = "CURRENT"
    baseline_eligible: bool = True
    baseline_eligibility_reason: str | None = None
    action_type: ProposalActionType
    title: str
    description: str
    target_branch: str
    base_commit_sha: str
    payload_schema_version: str
    payload_sha256: str
    status: ProposalStatus
    submitted_at: datetime | None = None
    expires_at: datetime | None = None
    reviewed_by_user_id: uuid.UUID | None = None
    reviewer_email: str | None = None
    reviewed_at: datetime | None = None
    decision_comment: str | None = None
    approved_payload_sha256: str | None = None
    cancelled_by_user_id: uuid.UUID | None = None
    cancelled_at: datetime | None = None
    cancellation_reason: str | None = None
    stale_at: datetime | None = None
    stale_reason: str | None = None
    execution_status: Literal[
        "NOT_EXECUTED",
        "QUEUED",
        "RUNNING",
        "SUCCEEDED",
        "FAILED",
        "NEEDS_RECONCILIATION",
        "CANCELLED",
    ] = "NOT_EXECUTED"
    integrity_verified: bool
    file_counts: ActionProposalCountsResponse
    created_at: datetime
    updated_at: datetime


class ActionProposalExecuteRequest(BaseModel):
    """Explicit authenticated request to execute an APPROVED ActionProposal."""

    model_config = ConfigDict(extra="forbid")

    expected_payload_sha256: str | None = Field(default=None, min_length=64, max_length=64)


class ActionExecutionCancelRequest(BaseModel):
    """Cancel a QUEUED execution before external GitHub writes begin."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=1000)


class ActionExecutionRetryRequest(BaseModel):
    """Retry or reconcile an existing FAILED or NEEDS_RECONCILIATION execution."""

    model_config = ConfigDict(extra="forbid")

    expected_payload_sha256: str | None = Field(default=None, min_length=64, max_length=64)


class ActionExecutionResponse(BaseModel):
    """Authoritative status, stage, and remote GitHub artifact summary for an execution."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    proposal_id: uuid.UUID
    repository_id: uuid.UUID
    requested_by_user_id: uuid.UUID | None = None
    requester_email: str | None = None
    approved_payload_sha256: str
    idempotency_key: str
    status: ExecutionStatus
    current_stage: ExecutionStage
    attempt_count: int
    started_at: datetime | None = None
    completed_at: datetime | None = None
    failure_code: str | None = None
    failure_message: str | None = None
    github_repository_id: int
    github_branch_name: str
    target_branch: str
    base_commit_sha: str
    resulting_tree_sha: str | None = None
    resulting_commit_sha: str | None = None
    created_pull_request_number: int | None = None
    pull_request_url: str | None = None
    remote_verification_json: dict[str, object] = Field(default_factory=dict)
    last_reconciled_at: datetime | None = None
    cancelled_by_user_id: uuid.UUID | None = None
    cancelled_at: datetime | None = None
    cancellation_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class ActionExecutionAuditEventResponse(BaseModel):
    """Append-only execution transition audit record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    execution_id: uuid.UUID
    proposal_id: uuid.UUID
    sequence_no: int
    event_type: ExecutionAuditEventType
    actor_user_id: uuid.UUID | None = None
    actor_email: str | None = None
    previous_status: ExecutionStatus | None = None
    new_status: ExecutionStatus
    previous_stage: ExecutionStage | None = None
    new_stage: ExecutionStage
    approved_payload_sha256: str
    metadata_json: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class ActionExecutionAuditEventListResponse(BaseModel):
    """Paginated chronological audit history for an ActionExecution."""

    items: list[ActionExecutionAuditEventResponse]
    total: int
    limit: int
    offset: int


class ActionProposalDetailResponse(ActionProposalResponse):
    """Detailed proposal inspection payload including typed operations & verified evidence."""

    file_operations: list[ProposedFileOperation]
    pull_request: PullRequestProposalSpec | None = None
    finding_ids: list[uuid.UUID] = Field(default_factory=list)
    linked_findings: list[ProposalFindingSummary] = Field(default_factory=list)
    evidence_references: list[EvidenceReferenceSnapshot] = Field(default_factory=list)
    canonical_payload_snapshot: str | None = None
    integrity_error: str | None = None
    execution: ActionExecutionResponse | None = None
    execution_notice: str = (
        "Controlled execution requires explicit approval, live GitHub verification, and delivers "
        "changes strictly through a dedicated branch and pull request."
    )


class ActionProposalListResponse(BaseModel):
    """Paginated tenant-scoped ActionProposal list."""

    items: list[ActionProposalResponse]
    total: int
    limit: int
    offset: int


class ProposalAuditEventResponse(BaseModel):
    """Append-only audit record returned to authorized reviewers."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    proposal_id: uuid.UUID
    sequence_no: int
    event_type: ProposalAuditEventType
    actor_user_id: uuid.UUID | None = None
    actor_email: str | None = None
    previous_status: ProposalStatus | None = None
    new_status: ProposalStatus
    payload_sha256: str
    decision_metadata_json: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class ProposalAuditEventListResponse(BaseModel):
    """Paginated chronological audit history for one proposal."""

    items: list[ProposalAuditEventResponse]
    total: int
    limit: int
    offset: int
