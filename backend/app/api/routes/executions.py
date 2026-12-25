"""Tenant-scoped FastAPI routes for controlled GitHub ActionExecution governance."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status

from app.api.deps import (
    OrgAccessContext,
    get_execution_service,
    get_org_context,
    rate_limit_action_executions,
    require_org_role,
    verify_csrf,
)
from app.models.execution import (
    ActionExecution,
    ActionExecutionAuditEvent,
    ExecutionAuditEventType,
    ExecutionStage,
    ExecutionStatus,
)
from app.models.membership import MembershipRole
from app.schemas.approval import (
    ActionExecutionAuditEventListResponse,
    ActionExecutionAuditEventResponse,
    ActionExecutionCancelRequest,
    ActionExecutionResponse,
    ActionExecutionRetryRequest,
    ActionProposalExecuteRequest,
)
from app.services.execution_service import (
    ActionExecutionService,
    ExecutionConflictError,
    ExecutionForbiddenError,
    ExecutionNotFoundError,
    ExecutionValidationError,
)

project_executions_router = APIRouter(
    prefix="/organizations/{org_id}/projects/{project_id}/proposals",
    tags=["executions"],
)


def to_execution_response(
    execution: ActionExecution,
    *,
    user_map: dict[uuid.UUID, str],
) -> ActionExecutionResponse:
    """Serialize an ActionExecution ORM row into the API response contract."""
    return ActionExecutionResponse(
        id=execution.id,
        organization_id=execution.organization_id,
        project_id=execution.project_id,
        proposal_id=execution.proposal_id,
        repository_id=execution.repository_id,
        requested_by_user_id=execution.requested_by_user_id,
        requester_email=(
            user_map.get(execution.requested_by_user_id)
            if execution.requested_by_user_id is not None
            else None
        ),
        approved_payload_sha256=execution.approved_payload_sha256,
        idempotency_key=execution.idempotency_key,
        status=ExecutionStatus(execution.status),
        current_stage=ExecutionStage(execution.current_stage),
        attempt_count=execution.attempt_count,
        started_at=execution.started_at,
        completed_at=execution.completed_at,
        failure_code=execution.failure_code,
        failure_message=execution.failure_message,
        github_repository_id=execution.github_repository_id,
        github_branch_name=execution.github_branch_name,
        target_branch=execution.target_branch,
        base_commit_sha=execution.base_commit_sha,
        resulting_tree_sha=execution.resulting_tree_sha,
        resulting_commit_sha=execution.resulting_commit_sha,
        created_pull_request_number=execution.created_pull_request_number,
        pull_request_url=execution.pull_request_url,
        remote_verification_json=dict(execution.remote_verification_json or {}),
        last_reconciled_at=execution.last_reconciled_at,
        cancelled_by_user_id=execution.cancelled_by_user_id,
        cancelled_at=execution.cancelled_at,
        cancellation_reason=execution.cancellation_reason,
        created_at=execution.created_at,
        updated_at=execution.updated_at,
    )


def _to_execution_audit_event_response(
    event: ActionExecutionAuditEvent,
    *,
    user_map: dict[uuid.UUID, str],
) -> ActionExecutionAuditEventResponse:
    return ActionExecutionAuditEventResponse(
        id=event.id,
        organization_id=event.organization_id,
        project_id=event.project_id,
        execution_id=event.execution_id,
        proposal_id=event.proposal_id,
        sequence_no=event.sequence_no,
        event_type=ExecutionAuditEventType(event.event_type),
        actor_user_id=event.actor_user_id,
        actor_email=user_map.get(event.actor_user_id) if event.actor_user_id is not None else None,
        previous_status=(
            ExecutionStatus(event.previous_status) if event.previous_status is not None else None
        ),
        new_status=ExecutionStatus(event.new_status),
        previous_stage=(
            ExecutionStage(event.previous_stage) if event.previous_stage is not None else None
        ),
        new_stage=ExecutionStage(event.new_stage),
        approved_payload_sha256=event.approved_payload_sha256,
        metadata_json=dict(event.metadata_json or {}),
        created_at=event.created_at,
    )


def _handle_execution_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ExecutionNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, ExecutionForbiddenError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, ExecutionValidationError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        )
    if isinstance(exc, ExecutionConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Unexpected action execution workflow error.",
    )


@project_executions_router.post(
    "/{proposal_id}/execute",
    response_model=ActionExecutionResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_action_executions)],
    summary="Queue controlled GitHub branch and PR execution for an APPROVED proposal",
)
def execute_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    response: Response,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    service: Annotated[ActionExecutionService, Depends(get_execution_service)],
    payload: ActionProposalExecuteRequest | None = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ActionExecutionResponse:
    """Create a durable QUEUED ActionExecution after verifying approval integrity and duties."""
    resolved = payload or ActionProposalExecuteRequest()
    try:
        execution, replayed = service.request_execution(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=ctx.user,
            payload=resolved,
            idempotency_key=idempotency_key,
        )
        loaded, user_map = service.get_execution(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
        )
    except (
        ExecutionNotFoundError,
        ExecutionForbiddenError,
        ExecutionValidationError,
        ExecutionConflictError,
    ) as exc:
        raise _handle_execution_error(exc) from exc

    response.status_code = status.HTTP_200_OK if replayed else status.HTTP_202_ACCEPTED
    return to_execution_response(loaded or execution, user_map=user_map)


@project_executions_router.get(
    "/{proposal_id}/execution",
    response_model=ActionExecutionResponse,
    summary="Retrieve execution status and GitHub PR metadata for a proposal",
)
def get_proposal_execution(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[ActionExecutionService, Depends(get_execution_service)],
) -> ActionExecutionResponse:
    """Return authoritative ActionExecution record scoped to org, project, and proposal."""
    try:
        execution, user_map = service.get_execution(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
        )
    except ExecutionNotFoundError as exc:
        raise _handle_execution_error(exc) from exc

    return to_execution_response(execution, user_map=user_map)


@project_executions_router.get(
    "/{proposal_id}/execution/audit-events",
    response_model=ActionExecutionAuditEventListResponse,
    summary="Retrieve append-only execution audit history for a proposal",
)
def list_proposal_execution_audit_events(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[ActionExecutionService, Depends(get_execution_service)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ActionExecutionAuditEventListResponse:
    """Return chronological execution stage and lifecycle transitions."""
    try:
        events, total, user_map = service.list_audit_events(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            limit=limit,
            offset=offset,
        )
    except ExecutionNotFoundError as exc:
        raise _handle_execution_error(exc) from exc

    return ActionExecutionAuditEventListResponse(
        items=[_to_execution_audit_event_response(ev, user_map=user_map) for ev in events],
        total=total,
        limit=limit,
        offset=offset,
    )


@project_executions_router.post(
    "/{proposal_id}/execution/cancel",
    response_model=ActionExecutionResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_action_executions)],
    summary="Cancel a QUEUED execution strictly before worker writes start",
)
def cancel_proposal_execution(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    service: Annotated[ActionExecutionService, Depends(get_execution_service)],
    payload: ActionExecutionCancelRequest | None = None,
) -> ActionExecutionResponse:
    """Cancel an unstarted QUEUED execution atomically with its PostgreSQL job."""
    resolved = payload or ActionExecutionCancelRequest()
    try:
        execution = service.cancel_execution(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=ctx.user,
            payload=resolved,
        )
        loaded, user_map = service.get_execution(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
        )
    except (
        ExecutionNotFoundError,
        ExecutionForbiddenError,
        ExecutionValidationError,
        ExecutionConflictError,
    ) as exc:
        raise _handle_execution_error(exc) from exc

    return to_execution_response(loaded or execution, user_map=user_map)


@project_executions_router.post(
    "/{proposal_id}/execution/retry",
    response_model=ActionExecutionResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_action_executions)],
    summary="Retry or reconcile a FAILED or NEEDS_RECONCILIATION execution",
)
def retry_proposal_execution(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    ctx: Annotated[
        OrgAccessContext,
        Depends(require_org_role(MembershipRole.OWNER, MembershipRole.ADMIN)),
    ],
    service: Annotated[ActionExecutionService, Depends(get_execution_service)],
    payload: ActionExecutionRetryRequest | None = None,
) -> ActionExecutionResponse:
    """Requeue staged execution without duplicating created branch or PR artifacts."""
    resolved = payload or ActionExecutionRetryRequest()
    try:
        execution = service.retry_execution(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
            actor=ctx.user,
            payload=resolved,
        )
        loaded, user_map = service.get_execution(
            organization=ctx.organization,
            project_id=project_id,
            proposal_id=proposal_id,
        )
    except (
        ExecutionNotFoundError,
        ExecutionForbiddenError,
        ExecutionValidationError,
        ExecutionConflictError,
    ) as exc:
        raise _handle_execution_error(exc) from exc

    return to_execution_response(loaded or execution, user_map=user_map)
