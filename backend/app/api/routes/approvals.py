"""Tenant-scoped FastAPI routes for ActionProposal governance and audit history."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status

from app.api.deps import (
    OrgAccessContext,
    get_approval_service,
    get_org_context,
    rate_limit_approvals,
    require_org_role,
    verify_csrf,
)
from app.api.routes.executions import to_execution_response
from app.models.approval import (
    ActionProposal,
    ProposalActionType,
    ProposalAuditEvent,
    ProposalAuditEventType,
    ProposalStatus,
)
from app.models.execution import ActionExecution
from app.models.investigation import InvestigationFinding
from app.models.membership import MembershipRole
from app.schemas.approval import (
    ActionProposalCancelRequest,
    ActionProposalCountsResponse,
    ActionProposalCreateRequest,
    ActionProposalDecisionRequest,
    ActionProposalDetailResponse,
    ActionProposalListResponse,
    ActionProposalMarkStaleRequest,
    ActionProposalResponse,
    ActionProposalSubmitRequest,
    ActionProposalUpdateRequest,
    EvidenceReferenceSnapshot,
    ProposalAuditEventListResponse,
    ProposalAuditEventResponse,
    ProposalFindingSummary,
    ProposedFileOperation,
    PullRequestProposalSpec,
)
from app.services.approval_service import (
    ApprovalConflictError,
    ApprovalForbiddenError,
    ApprovalNotFoundError,
    ApprovalService,
    ApprovalValidationError,
    ProposalBaselineContext,
)
from app.services.proposal_integrity import verify_proposal_payload_integrity

org_approvals_router = APIRouter(
    prefix="/organizations/{org_id}/proposals",
    tags=["approvals"],
)

project_approvals_router = APIRouter(
    prefix="/organizations/{org_id}/projects/{project_id}/proposals",
    tags=["approvals"],
)


def _compute_file_counts(payload_json: dict[str, object]) -> ActionProposalCountsResponse:
    raw_ops = payload_json.get("file_operations")
    if not isinstance(raw_ops, list):
        return ActionProposalCountsResponse()
    added = 0
    modified = 0
    deleted = 0
    for item in raw_ops:
        if not isinstance(item, dict):
            continue
        op_type = item.get("operation_type")
        if op_type == "CREATE_FILE":
            added += 1
        elif op_type == "MODIFY_FILE":
            modified += 1
        elif op_type == "DELETE_FILE":
            deleted += 1
    return ActionProposalCountsResponse(
        added=added,
        modified=modified,
        deleted=deleted,
        total_operations=len(raw_ops),
    )


def _to_proposal_response(
    proposal: ActionProposal,
    *,
    repo_map: dict[uuid.UUID, str],
    user_map: dict[uuid.UUID, tuple[str, str | None]],
    baseline_map: dict[uuid.UUID, ProposalBaselineContext] | None = None,
    execution_map: dict[uuid.UUID, ActionExecution] | None = None,
    investigation_map: dict[uuid.UUID, tuple[str, str]] | None = None,
) -> ActionProposalResponse:
    integrity = verify_proposal_payload_integrity(proposal)
    baseline = (baseline_map or {}).get(proposal.id, ProposalBaselineContext())
    execution = (execution_map or {}).get(proposal.id)
    inv_info = (
        (investigation_map or {}).get(proposal.source_investigation_id)
        if proposal.source_investigation_id is not None
        else None
    )
    raw_finding_ids = (proposal.payload_json or {}).get("finding_ids") or []
    req_user = (
        user_map.get(proposal.requested_by_user_id)
        if proposal.requested_by_user_id is not None
        else None
    )
    rev_user = (
        user_map.get(proposal.reviewed_by_user_id)
        if proposal.reviewed_by_user_id is not None
        else None
    )
    return ActionProposalResponse(
        id=proposal.id,
        organization_id=proposal.organization_id,
        project_id=proposal.project_id,
        repository_id=proposal.repository_id,
        repository_full_name=repo_map.get(proposal.repository_id),
        requested_by_user_id=proposal.requested_by_user_id,
        requester_email=req_user[0] if req_user else None,
        requester_full_name=req_user[1] if req_user else None,
        source_investigation_id=proposal.source_investigation_id,
        source_investigation_question=inv_info[0] if inv_info else None,
        source_investigation_status=inv_info[1] if inv_info else None,
        linked_findings_count=len(raw_finding_ids),
        source_snapshot_id=proposal.source_snapshot_id,
        source_snapshot_branch=baseline.source_snapshot_branch,
        source_snapshot_status=baseline.source_snapshot_status,
        latest_branch_snapshot_id=baseline.latest_branch_snapshot_id,
        latest_branch_snapshot_commit_sha=baseline.latest_branch_snapshot_commit_sha,
        snapshot_freshness=baseline.snapshot_freshness,
        baseline_eligible=baseline.baseline_eligible,
        baseline_eligibility_reason=baseline.baseline_eligibility_reason,
        action_type=ProposalActionType(proposal.action_type),
        title=proposal.title,
        description=proposal.description,
        target_branch=proposal.target_branch,
        base_commit_sha=proposal.base_commit_sha,
        payload_schema_version=proposal.payload_schema_version,
        payload_sha256=proposal.payload_sha256,
        status=ProposalStatus(proposal.status),
        submitted_at=proposal.submitted_at,
        expires_at=proposal.expires_at,
        reviewed_by_user_id=proposal.reviewed_by_user_id,
        reviewer_email=rev_user[0] if rev_user else None,
        reviewed_at=proposal.reviewed_at,
        decision_comment=proposal.decision_comment,
        approved_payload_sha256=proposal.approved_payload_sha256,
        cancelled_by_user_id=proposal.cancelled_by_user_id,
        cancelled_at=proposal.cancelled_at,
        cancellation_reason=proposal.cancellation_reason,
        stale_at=proposal.stale_at,
        stale_reason=proposal.stale_reason,
        execution_status=execution.status if execution is not None else "NOT_EXECUTED",
        integrity_verified=integrity.valid,
        file_counts=_compute_file_counts(proposal.payload_json or {}),
        created_at=proposal.created_at,
        updated_at=proposal.updated_at,
    )


def _to_proposal_detail_response(
    proposal: ActionProposal,
    *,
    repo_map: dict[uuid.UUID, str],
    user_map: dict[uuid.UUID, tuple[str, str | None]],
    baseline_map: dict[uuid.UUID, ProposalBaselineContext] | None = None,
    execution_map: dict[uuid.UUID, ActionExecution] | None = None,
    execution_user_map: dict[uuid.UUID, str] | None = None,
    investigation_map: dict[uuid.UUID, tuple[str, str]] | None = None,
    finding_map: dict[tuple[uuid.UUID, uuid.UUID], InvestigationFinding] | None = None,
) -> ActionProposalDetailResponse:
    base = _to_proposal_response(
        proposal,
        repo_map=repo_map,
        user_map=user_map,
        baseline_map=baseline_map,
        execution_map=execution_map,
        investigation_map=investigation_map,
    )
    integrity = verify_proposal_payload_integrity(proposal)
    raw = proposal.payload_json or {}
    ops = [ProposedFileOperation.model_validate(item) for item in raw.get("file_operations", [])]
    pr = (
        PullRequestProposalSpec.model_validate(raw["pull_request"])
        if raw.get("pull_request") is not None
        else None
    )
    findings = [uuid.UUID(str(fid)) for fid in raw.get("finding_ids", [])]
    linked_findings: list[ProposalFindingSummary] = []
    if proposal.source_investigation_id is not None and finding_map:
        for fid in findings:
            f_row = finding_map.get((proposal.source_investigation_id, fid))
            if f_row is not None:
                linked_findings.append(
                    ProposalFindingSummary(
                        id=f_row.id,
                        title=f_row.title,
                        support_status=f_row.support_status,
                        finding_type=f_row.finding_type,
                    )
                )
    evidence = [
        EvidenceReferenceSnapshot.model_validate(item)
        for item in raw.get("evidence_references", [])
    ]
    execution = (execution_map or {}).get(proposal.id)
    execution_resp = (
        to_execution_response(execution, user_map=execution_user_map or {})
        if execution is not None
        else None
    )
    return ActionProposalDetailResponse(
        **base.model_dump(),
        file_operations=ops,
        pull_request=pr,
        finding_ids=findings,
        linked_findings=linked_findings,
        evidence_references=evidence,
        canonical_payload_snapshot=proposal.canonical_payload_snapshot,
        integrity_error=integrity.reason,
        execution=execution_resp,
    )


def _load_proposal_detail_response(
    *,
    service: ApprovalService,
    ctx: OrgAccessContext,
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
) -> ActionProposalDetailResponse:
    loaded, repo_map, user_map, baseline_map = service.get_proposal_detail(
        organization=ctx.organization,
        project_id=project_id,
        proposal_id=proposal_id,
    )
    execution_map, execution_user_map = service.get_execution_map(
        organization_id=ctx.organization.id,
        proposals=[loaded],
    )
    investigation_map, finding_map = service.get_provenance_maps(
        organization_id=ctx.organization.id,
        proposals=[loaded],
        include_findings=True,
    )
    return _to_proposal_detail_response(
        loaded,
        repo_map=repo_map,
        user_map=user_map,
        baseline_map=baseline_map,
        execution_map=execution_map,
        execution_user_map=execution_user_map,
        investigation_map=investigation_map,
        finding_map=finding_map,
    )


def _to_audit_event_response(
    event: ProposalAuditEvent,
    *,
    user_map: dict[uuid.UUID, tuple[str, str | None]],
) -> ProposalAuditEventResponse:
    actor = user_map.get(event.actor_user_id) if event.actor_user_id is not None else None
    return ProposalAuditEventResponse(
        id=event.id,
        organization_id=event.organization_id,
        project_id=event.project_id,
        proposal_id=event.proposal_id,
        sequence_no=event.sequence_no,
        event_type=ProposalAuditEventType(event.event_type),
        actor_user_id=event.actor_user_id,
        actor_email=actor[0] if actor else None,
        previous_status=(
            ProposalStatus(event.previous_status) if event.previous_status is not None else None
        ),
        new_status=ProposalStatus(event.new_status),
        payload_sha256=event.payload_sha256,
        decision_metadata_json=dict(event.decision_metadata_json or {}),
        created_at=event.created_at,
    )


def _handle_approval_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ApprovalNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, ApprovalForbiddenError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, ApprovalValidationError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        )
    if isinstance(exc, ApprovalConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Unexpected proposal workflow error.",
    )


@org_approvals_router.get(
    "",
    response_model=ActionProposalListResponse,
    summary="List action proposals across an organization",
)
def list_organization_proposals(
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
    project_id: uuid.UUID | None = None,
    repository_id: uuid.UUID | None = None,
    source_investigation_id: uuid.UUID | None = None,
    proposal_status: Annotated[ProposalStatus | None, Query(alias="status")] = None,
    action_type: ProposalActionType | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ActionProposalListResponse:
    """List proposals visible within the authenticated user's organization."""
    try:
        items, total, repo_map, user_map, baseline_map = service.list_proposals(
            organization=ctx.organization,
            project_id=project_id,
            repository_id=repository_id,
            source_investigation_id=source_investigation_id,
            status=proposal_status,
            action_type=action_type,
            limit=limit,
            offset=offset,
        )
    except ApprovalNotFoundError as exc:
        raise _handle_approval_error(exc) from exc

    execution_map, _ = service.get_execution_map(
        organization_id=ctx.organization.id,
        proposals=items,
    )
    investigation_map, _ = service.get_provenance_maps(
        organization_id=ctx.organization.id,
        proposals=items,
        include_findings=False,
    )
    return ActionProposalListResponse(
        items=[
            _to_proposal_response(
                item,
                repo_map=repo_map,
                user_map=user_map,
                baseline_map=baseline_map,
                execution_map=execution_map,
                investigation_map=investigation_map,
            )
            for item in items
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@project_approvals_router.get(
    "",
    response_model=ActionProposalListResponse,
    summary="List action proposals scoped to a project",
)
def list_project_proposals(
    project_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
    repository_id: uuid.UUID | None = None,
    source_investigation_id: uuid.UUID | None = None,
    proposal_status: Annotated[ProposalStatus | None, Query(alias="status")] = None,
    action_type: ProposalActionType | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ActionProposalListResponse:
    """List proposals belonging strictly to the requested project."""
    try:
        items, total, repo_map, user_map, baseline_map = service.list_proposals(
            organization=ctx.organization,
            project_id=project_id,
            repository_id=repository_id,
            source_investigation_id=source_investigation_id,
            status=proposal_status,
            action_type=action_type,
            limit=limit,
            offset=offset,
        )
    except ApprovalNotFoundError as exc:
        raise _handle_approval_error(exc) from exc

    execution_map, _ = service.get_execution_map(
        organization_id=ctx.organization.id,
        proposals=items,
    )
    investigation_map, _ = service.get_provenance_maps(
        organization_id=ctx.organization.id,
        proposals=items,
        include_findings=False,
    )
    return ActionProposalListResponse(
        items=[
            _to_proposal_response(
                item,
                repo_map=repo_map,
                user_map=user_map,
                baseline_map=baseline_map,
                execution_map=execution_map,
                investigation_map=investigation_map,
            )
            for item in items
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@project_approvals_router.post(
    "",
    response_model=ActionProposalDetailResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_approvals)],
    summary="Create a new DRAFT action proposal",
)
def create_proposal(
    project_id: uuid.UUID,
    payload: ActionProposalCreateRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(
            require_org_role(
                MembershipRole.OWNER,
                MembershipRole.ADMIN,
                MembershipRole.MEMBER,
            )
        ),
    ],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ActionProposalDetailResponse:
    """Create a validated DRAFT proposal without executing external writes."""
    try:
        proposal = service.create_draft(
            organization=ctx.organization,
            project_id=project_id,
            actor=ctx.user,
            payload=payload,
        )
        return _load_proposal_detail_response(
            service=service,
            ctx=ctx,
            project_id=project_id,
            proposal_id=proposal.id,
        )
    except (
        ApprovalNotFoundError,
        ApprovalForbiddenError,
        ApprovalValidationError,
        ApprovalConflictError,
    ) as exc:
        raise _handle_approval_error(exc) from exc


@project_approvals_router.get(
    "/{proposal_id}",
    response_model=ActionProposalDetailResponse,
    summary="Inspect action proposal details and cryptographic integrity",
)
def get_proposal_detail(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ActionProposalDetailResponse:
    """Return full proposal metadata, file diffs/operations, evidence refs, and SHA-256 check."""
    try:
        return _load_proposal_detail_response(
            service=service,
            ctx=ctx,
            project_id=project_id,
            proposal_id=proposal_id,
        )
    except ApprovalNotFoundError as exc:
        raise _handle_approval_error(exc) from exc


@project_approvals_router.patch(
    "/{proposal_id}",
    response_model=ActionProposalDetailResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_approvals)],
    summary="Edit a DRAFT action proposal",
)
def update_draft_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    payload: ActionProposalUpdateRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(
            require_org_role(
                MembershipRole.OWNER,
                MembershipRole.ADMIN,
                MembershipRole.MEMBER,
            )
        ),
    ],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ActionProposalDetailResponse:
    """Update an editable DRAFT proposal; submitted proposals reject edits with 409 Conflict."""
    try:
        proposal = service.update_draft(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=ctx.user,
            payload=payload,
        )
        return _load_proposal_detail_response(
            service=service,
            ctx=ctx,
            project_id=project_id,
            proposal_id=proposal.id,
        )
    except (
        ApprovalNotFoundError,
        ApprovalForbiddenError,
        ApprovalValidationError,
        ApprovalConflictError,
    ) as exc:
        raise _handle_approval_error(exc) from exc


@project_approvals_router.post(
    "/{proposal_id}/submit",
    response_model=ActionProposalDetailResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_approvals)],
    summary="Submit a DRAFT proposal for human review",
)
def submit_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    ctx: Annotated[
        OrgAccessContext,
        Depends(
            require_org_role(
                MembershipRole.OWNER,
                MembershipRole.ADMIN,
                MembershipRole.MEMBER,
            )
        ),
    ],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
    payload: ActionProposalSubmitRequest | None = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ActionProposalDetailResponse:
    """Freeze canonical payload snapshot and transition DRAFT -> PENDING_APPROVAL."""
    resolved_payload = payload or ActionProposalSubmitRequest()
    try:
        proposal = service.submit_proposal(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=ctx.user,
            payload=resolved_payload,
            idempotency_key=idempotency_key,
        )
        return _load_proposal_detail_response(
            service=service,
            ctx=ctx,
            project_id=project_id,
            proposal_id=proposal.id,
        )
    except (
        ApprovalNotFoundError,
        ApprovalForbiddenError,
        ApprovalValidationError,
        ApprovalConflictError,
    ) as exc:
        raise _handle_approval_error(exc) from exc


@project_approvals_router.post(
    "/{proposal_id}/approve",
    response_model=ActionProposalDetailResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_approvals)],
    summary="Approve a pending proposal bound to its exact SHA-256 payload hash",
)
def approve_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    payload: ActionProposalDecisionRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ActionProposalDetailResponse:
    """Record explicit human approval without executing external GitHub writes."""
    try:
        proposal = service.approve_proposal(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=ctx.user,
            payload=payload,
            idempotency_key=idempotency_key,
        )
        return _load_proposal_detail_response(
            service=service,
            ctx=ctx,
            project_id=project_id,
            proposal_id=proposal.id,
        )
    except (
        ApprovalNotFoundError,
        ApprovalForbiddenError,
        ApprovalValidationError,
        ApprovalConflictError,
    ) as exc:
        raise _handle_approval_error(exc) from exc


@project_approvals_router.post(
    "/{proposal_id}/reject",
    response_model=ActionProposalDetailResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_approvals)],
    summary="Reject a pending proposal",
)
def reject_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    payload: ActionProposalDecisionRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ActionProposalDetailResponse:
    """Record explicit rejection bound to exact reviewed payload SHA-256."""
    try:
        proposal = service.reject_proposal(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=ctx.user,
            payload=payload,
            idempotency_key=idempotency_key,
        )
        return _load_proposal_detail_response(
            service=service,
            ctx=ctx,
            project_id=project_id,
            proposal_id=proposal.id,
        )
    except (
        ApprovalNotFoundError,
        ApprovalForbiddenError,
        ApprovalValidationError,
        ApprovalConflictError,
    ) as exc:
        raise _handle_approval_error(exc) from exc


@project_approvals_router.post(
    "/{proposal_id}/cancel",
    response_model=ActionProposalDetailResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_approvals)],
    summary="Cancel a DRAFT or PENDING_APPROVAL proposal",
)
def cancel_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    ctx: Annotated[
        OrgAccessContext,
        Depends(
            require_org_role(
                MembershipRole.OWNER,
                MembershipRole.ADMIN,
                MembershipRole.MEMBER,
            )
        ),
    ],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
    payload: ActionProposalCancelRequest | None = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ActionProposalDetailResponse:
    """Cancel an unreviewed proposal (owners/admins or requesting member)."""
    resolved_payload = payload or ActionProposalCancelRequest()
    try:
        proposal = service.cancel_proposal(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=ctx.user,
            payload=resolved_payload,
            idempotency_key=idempotency_key,
        )
        return _load_proposal_detail_response(
            service=service,
            ctx=ctx,
            project_id=project_id,
            proposal_id=proposal.id,
        )
    except (
        ApprovalNotFoundError,
        ApprovalForbiddenError,
        ApprovalValidationError,
        ApprovalConflictError,
    ) as exc:
        raise _handle_approval_error(exc) from exc


@project_approvals_router.post(
    "/{proposal_id}/mark-stale",
    response_model=ActionProposalDetailResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_approvals)],
    summary="Mark a pending or unexecuted approved proposal as STALE",
)
def mark_proposal_stale(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    payload: ActionProposalMarkStaleRequest,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ActionProposalDetailResponse:
    """Invalidate a pending or unexecuted approved proposal due to repository drift."""
    try:
        proposal = service.mark_stale(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=ctx.user,
            payload=payload,
        )
        return _load_proposal_detail_response(
            service=service,
            ctx=ctx,
            project_id=project_id,
            proposal_id=proposal.id,
        )
    except (
        ApprovalNotFoundError,
        ApprovalForbiddenError,
        ApprovalValidationError,
        ApprovalConflictError,
    ) as exc:
        raise _handle_approval_error(exc) from exc


@project_approvals_router.get(
    "/{proposal_id}/audit-events",
    response_model=ProposalAuditEventListResponse,
    summary="Retrieve append-only audit history for an action proposal",
)
def list_proposal_audit_events(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProposalAuditEventListResponse:
    """Return chronological audit trail events for a tenant-scoped proposal."""
    try:
        events, total, user_map = service.list_audit_events(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            limit=limit,
            offset=offset,
        )
    except ApprovalNotFoundError as exc:
        raise _handle_approval_error(exc) from exc

    return ProposalAuditEventListResponse(
        items=[_to_audit_event_response(ev, user_map=user_map) for ev in events],
        total=total,
        limit=limit,
        offset=offset,
    )
