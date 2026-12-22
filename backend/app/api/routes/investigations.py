"""Tenant-scoped HTTP routes for asynchronous multi-agent repository investigations."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import (
    OrgAccessContext,
    get_investigation_service,
    get_org_context,
    rate_limit_investigation,
    require_org_role,
    verify_csrf,
)
from app.models.ingestion_job import IngestionJob
from app.models.investigation import Investigation, InvestigationStatus
from app.models.membership import MembershipRole
from app.schemas.investigation import (
    InvestigationAgentStepResponse,
    InvestigationCreateRequest,
    InvestigationEvidenceResponse,
    InvestigationFindingResponse,
    InvestigationListResponse,
    InvestigationReportResponse,
    InvestigationResponse,
    InvestigationStepsResponse,
    ValidatedCitationResponse,
)
from app.services.investigation_service import (
    InvestigationConflictError,
    InvestigationNotFoundError,
    InvestigationProjectNotFoundError,
    InvestigationRepositoryNotFoundError,
    InvestigationService,
    InvestigationSnapshotNotFoundError,
)

investigations_router = APIRouter(
    prefix="/organizations/{org_id}/projects/{project_id}",
    tags=["investigations"],
)


def _to_investigation_response(
    inv: Investigation,
    job: IngestionJob | None,
) -> InvestigationResponse:
    return InvestigationResponse(
        id=inv.id,
        organization_id=inv.organization_id,
        project_id=inv.project_id,
        repository_id=inv.repository_id,
        snapshot_id=inv.snapshot_id,
        resolved_snapshot_id=inv.resolved_snapshot_id,
        resolved_commit_sha=inv.resolved_commit_sha,
        created_by_user_id=inv.created_by_user_id,
        question=inv.question,
        source_scope=inv.source_scope,  # type: ignore[arg-type]
        status=inv.status,
        job_id=job.id if job is not None else None,
        job_status=job.status if job is not None else None,
        attempt_count=job.attempt_count if job is not None else 0,
        max_attempts=job.max_attempts if job is not None else 3,
        error_code=inv.error_code,
        error_message=inv.error_message,
        execution_metadata=dict(inv.execution_metadata_json or {}),
        warnings=list(inv.warnings_json or []),
        started_at=inv.started_at,
        completed_at=inv.completed_at,
        created_at=inv.created_at,
        updated_at=inv.updated_at,
    )


def _to_step_response(step: object) -> InvestigationAgentStepResponse:
    return InvestigationAgentStepResponse(
        id=step.id,  # type: ignore[attr-defined]
        step_order=step.step_order,  # type: ignore[attr-defined]
        agent_name=step.agent_name,  # type: ignore[attr-defined]
        iteration_number=step.iteration_number,  # type: ignore[attr-defined]
        status=step.status,  # type: ignore[attr-defined]
        summary=step.summary,  # type: ignore[attr-defined]
        tool_calls_count=step.tool_calls_count,  # type: ignore[attr-defined]
        prompt_tokens=step.prompt_tokens,  # type: ignore[attr-defined]
        completion_tokens=step.completion_tokens,  # type: ignore[attr-defined]
        duration_ms=step.duration_ms,  # type: ignore[attr-defined]
        warnings=list(step.warnings_json or []),  # type: ignore[attr-defined]
        created_at=step.created_at,  # type: ignore[attr-defined]
    )


@investigations_router.post(
    "/investigations",
    response_model=InvestigationResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_investigation)],
    summary="Start a bounded asynchronous multi-agent repository investigation",
)
def start_investigation(
    project_id: uuid.UUID,
    payload: InvestigationCreateRequest,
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
    service: Annotated[InvestigationService, Depends(get_investigation_service)],
) -> InvestigationResponse:
    """Create and queue an evidence-grounded LangGraph investigation inside a project."""
    try:
        inv, job = service.start_investigation(
            ctx.organization,
            project_id,
            actor_user_id=ctx.user.id,
            question=payload.question,
            repository_id=payload.repository_id,
            snapshot_id=payload.snapshot_id,
            source_scope=payload.source_scope,
        )
    except (
        InvestigationProjectNotFoundError,
        InvestigationRepositoryNotFoundError,
        InvestigationSnapshotNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvestigationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _to_investigation_response(inv, job)


@investigations_router.get(
    "/investigations",
    response_model=InvestigationListResponse,
    summary="List investigations for an accessible project",
)
def list_investigations(
    project_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[InvestigationService, Depends(get_investigation_service)],
    status_filter: Annotated[InvestigationStatus | None, Query(alias="status")] = None,
    repository_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InvestigationListResponse:
    """List investigations strictly scoped to the authorized organization and project."""
    try:
        pairs, total = service.list_investigations(
            ctx.organization,
            project_id,
            status=status_filter,
            repository_id=repository_id,
            limit=limit,
            offset=offset,
        )
    except (
        InvestigationProjectNotFoundError,
        InvestigationRepositoryNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return InvestigationListResponse(
        items=[_to_investigation_response(inv, job) for inv, job in pairs],
        total=total,
        limit=limit,
        offset=offset,
    )


@investigations_router.get(
    "/investigations/{investigation_id}",
    response_model=InvestigationResponse,
    summary="Retrieve investigation status and execution summary",
)
def get_investigation(
    project_id: uuid.UUID,
    investigation_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[InvestigationService, Depends(get_investigation_service)],
) -> InvestigationResponse:
    """Retrieve current status and summary for one project investigation."""
    try:
        inv, job = service.get_investigation(ctx.organization, project_id, investigation_id)
    except (InvestigationProjectNotFoundError, InvestigationNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _to_investigation_response(inv, job)


@investigations_router.get(
    "/investigations/{investigation_id}/steps",
    response_model=InvestigationStepsResponse,
    summary="Retrieve detailed LangGraph agent execution steps for an investigation",
)
def get_investigation_steps(
    project_id: uuid.UUID,
    investigation_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[InvestigationService, Depends(get_investigation_service)],
) -> InvestigationStepsResponse:
    """Retrieve bounded agent execution telemetry steps without hidden prompts."""
    try:
        inv, job = service.get_investigation(
            ctx.organization,
            project_id,
            investigation_id,
            load_details=True,
        )
    except (InvestigationProjectNotFoundError, InvestigationNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return InvestigationStepsResponse(
        investigation_id=inv.id,
        status=inv.status,
        job_id=job.id if job is not None else None,
        job_status=job.status if job is not None else None,
        attempt_count=job.attempt_count if job is not None else 0,
        max_attempts=job.max_attempts if job is not None else 3,
        execution_metadata=dict(inv.execution_metadata_json or {}),
        steps=[_to_step_response(s) for s in inv.agent_steps],
    )


@investigations_router.get(
    "/investigations/{investigation_id}/report",
    response_model=InvestigationReportResponse,
    summary="Retrieve completed investigation report, validated findings, and evidence catalogue",
)
def get_investigation_report(
    project_id: uuid.UUID,
    investigation_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[InvestigationService, Depends(get_investigation_service)],
) -> InvestigationReportResponse:
    """Retrieve full validated report for a completed or partial investigation."""
    try:
        inv, job = service.get_investigation_report(ctx.organization, project_id, investigation_id)
    except (InvestigationProjectNotFoundError, InvestigationNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvestigationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    report_payload = inv.report_json or {}
    return InvestigationReportResponse(
        investigation=_to_investigation_response(inv, job),
        executive_summary=str(report_payload.get("executive_summary") or ""),
        reasoning_summary=str(report_payload.get("reasoning_summary") or ""),
        final_report_md=inv.final_report_md or "",
        plan=inv.plan_json,
        findings=[
            InvestigationFindingResponse(
                id=f.id,
                finding_order=f.finding_order,
                title=f.title,
                finding_type=f.finding_type,
                support_status=f.support_status,
                severity=f.severity,
                confidence_score=f.confidence_score,
                statement=f.statement,
                observed_facts=list(f.observed_facts_json or []),
                inferred_explanations=list(f.inferred_explanations_json or []),
                verification_notes=f.verification_notes,
                citations=[
                    ValidatedCitationResponse.model_validate(c) for c in (f.citations_json or [])
                ],
            )
            for f in inv.findings
        ],
        evidence=[
            InvestigationEvidenceResponse(
                id=e.id,
                evidence_ref=e.evidence_ref,
                document_id=e.document_id,
                document_version_id=e.document_version_id,
                document_chunk_id=e.document_chunk_id,
                repository_id=e.repository_id,
                repository_snapshot_id=e.repository_snapshot_id,
                file_path=e.file_path,
                source_type=e.source_type,
                language=e.language,
                start_line=e.start_line,
                end_line=e.end_line,
                commit_sha=e.commit_sha,
                git_blob_sha=e.git_blob_sha,
                excerpt=e.excerpt,
                rrf_score=e.rrf_score,
                retrieval_lanes=list(e.retrieval_lanes_json or []),
            )
            for e in inv.evidence_items
        ],
        agent_steps=[_to_step_response(s) for s in inv.agent_steps],
        uncertainties=list(inv.uncertainties_json or []),
        warnings=list(inv.warnings_json or []),
    )


@investigations_router.post(
    "/investigations/{investigation_id}/retry",
    response_model=InvestigationResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_investigation)],
    summary="Retry an eligible failed or partial investigation",
)
def retry_investigation(
    project_id: uuid.UUID,
    investigation_id: uuid.UUID,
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
    service: Annotated[InvestigationService, Depends(get_investigation_service)],
) -> InvestigationResponse:
    """Re-queue an eligible failed or partial investigation via the durable dispatcher."""
    try:
        inv, job = service.retry_investigation(
            ctx.organization,
            project_id,
            investigation_id,
            actor_user_id=ctx.user.id,
        )
    except (InvestigationProjectNotFoundError, InvestigationNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvestigationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _to_investigation_response(inv, job)
