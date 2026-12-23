"""Tenant-scoped HTTP and SSE routes for multi-agent repository investigations."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import (
    OrgAccessContext,
    get_investigation_service,
    get_org_context,
    rate_limit_investigation,
    require_org_role,
    verify_csrf,
)
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models.ingestion_job import IngestionJob
from app.models.investigation import Investigation, InvestigationEvent, InvestigationStatus
from app.models.membership import MembershipRole
from app.repositories.investigation_repository import InvestigationRepository
from app.schemas.investigation import (
    InvestigationAgentStepResponse,
    InvestigationCreateRequest,
    InvestigationEvidenceResponse,
    InvestigationFindingResponse,
    InvestigationListResponse,
    InvestigationProgressEventResponse,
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

_TERMINAL_INVESTIGATION_STATUSES = {
    InvestigationStatus.COMPLETED.value,
    InvestigationStatus.PARTIAL.value,
    InvestigationStatus.FAILED.value,
    InvestigationStatus.CANCELLED.value,
}


def _compute_duration_ms(inv: Investigation) -> int | None:
    meta_duration = (inv.execution_metadata_json or {}).get("total_duration_ms")
    if isinstance(meta_duration, (int, float)) and meta_duration >= 0:
        return int(meta_duration)
    if inv.started_at is not None and inv.completed_at is not None:
        return max(0, int((inv.completed_at - inv.started_at).total_seconds() * 1000))
    return None


def _is_retryable(inv: Investigation, job: IngestionJob | None) -> bool:
    if inv.status not in {
        InvestigationStatus.FAILED.value,
        InvestigationStatus.PARTIAL.value,
    }:
        return False
    if job is not None and job.status in {"queued", "running"}:
        return False
    return True


def _to_investigation_response(
    inv: Investigation,
    job: IngestionJob | None,
    *,
    summary_counts: tuple[int, int, int, str | None] = (0, 0, 0, None),
) -> InvestigationResponse:
    evidence_count, finding_count, supported_count, current_stage = summary_counts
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
        current_stage=current_stage,
        evidence_count=evidence_count,
        finding_count=finding_count,
        supported_finding_count=supported_count,
        duration_ms=_compute_duration_ms(inv),
        retryable=_is_retryable(inv, job),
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


def _to_event_response(ev: InvestigationEvent) -> InvestigationProgressEventResponse:
    return InvestigationProgressEventResponse(
        id=ev.id,
        sequence_no=ev.sequence_no,
        event_type=ev.event_type,
        agent_name=ev.agent_name,
        iteration_number=ev.iteration_number,
        status=ev.status,
        message=ev.message,
        metadata=dict(ev.metadata_json or {}),
        created_at=ev.created_at,
    )


def _parse_last_event_id(raw: str | None) -> int:
    if not raw:
        return 0
    cleaned = raw.strip()
    if cleaned.isdigit():
        return max(0, int(cleaned))
    return 0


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

    counts_map = service.get_summary_counts(
        ctx.organization.id,
        project_id,
        [inv.id for inv, _ in pairs],
    )
    return InvestigationListResponse(
        items=[
            _to_investigation_response(
                inv,
                job,
                summary_counts=counts_map.get(inv.id, (0, 0, 0, None)),
            )
            for inv, job in pairs
        ],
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
    counts_map = service.get_summary_counts(ctx.organization.id, project_id, [inv.id])
    return _to_investigation_response(
        inv,
        job,
        summary_counts=counts_map.get(inv.id, (0, 0, 0, None)),
    )


@investigations_router.get(
    "/investigations/{investigation_id}/steps",
    response_model=InvestigationStepsResponse,
    summary="Retrieve detailed LangGraph agent steps and durable progress events",
)
def get_investigation_steps(
    project_id: uuid.UUID,
    investigation_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[InvestigationService, Depends(get_investigation_service)],
) -> InvestigationStepsResponse:
    """Retrieve bounded agent execution telemetry steps and events without hidden prompts."""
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
        events=[_to_event_response(e) for e in inv.events],
    )


@investigations_router.get(
    "/investigations/{investigation_id}/events",
    summary="Stream durable Server-Sent Events (SSE) for investigation progress",
)
async def stream_investigation_events(
    project_id: uuid.UUID,
    investigation_id: uuid.UUID,
    request: Request,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[InvestigationService, Depends(get_investigation_service)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    after_sequence: Annotated[int, Query(ge=0)] = 0,
) -> StreamingResponse:
    """Stream allowlisted investigation lifecycle events cleanly with Last-Event-ID replay."""
    try:
        service.get_investigation(ctx.organization, project_id, investigation_id)
    except (InvestigationProjectNotFoundError, InvestigationNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    db_bind = db.get_bind()
    # Close the initial lookup transaction cleanly so no idle transaction stays open during SSE.
    db.rollback()

    org_id = ctx.organization.id
    initial_cursor = max(
        after_sequence,
        _parse_last_event_id(request.headers.get("last-event-id")),
    )
    poll_interval = settings.investigation_sse_poll_interval_seconds
    heartbeat_interval = settings.investigation_sse_heartbeat_seconds
    max_stream_seconds = settings.investigation_sse_max_stream_seconds
    batch_limit = settings.investigation_sse_batch_limit
    tick_factory = sessionmaker(
        bind=db_bind,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    async def _event_generator() -> AsyncIterator[str]:
        cursor = initial_cursor
        started_at = time.monotonic()
        last_emit_at = started_at

        while True:
            if await request.is_disconnected():
                break

            with tick_factory() as tick_db:
                repo = InvestigationRepository(tick_db)
                inv_row = repo.get_by_id(org_id, project_id, investigation_id)
                if inv_row is None:
                    break
                inv_status = inv_row.status
                rows = repo.list_events_after(
                    org_id,
                    project_id,
                    investigation_id,
                    after_sequence=cursor,
                    limit=batch_limit,
                )
                serialized = [_to_event_response(ev) for ev in rows]
                tick_db.rollback()

            for item in serialized:
                cursor = item.sequence_no
                last_emit_at = time.monotonic()
                payload_json = item.model_dump_json()
                yield (
                    f"id: {item.sequence_no}\nevent: {item.event_type}\ndata: {payload_json}\n\n"
                )

            if inv_status in _TERMINAL_INVESTIGATION_STATUSES and len(serialized) < batch_limit:
                break

            now_mono = time.monotonic()
            if (now_mono - started_at) >= max_stream_seconds:
                break

            if (now_mono - last_emit_at) >= heartbeat_interval:
                last_emit_at = now_mono
                hb = json.dumps({"timestamp": datetime.now(UTC).isoformat()})
                yield f"event: heartbeat\ndata: {hb}\n\n"

            if len(serialized) >= batch_limit:
                continue

            await asyncio.sleep(poll_interval)

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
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

    counts_map = service.get_summary_counts(ctx.organization.id, project_id, [inv.id])
    report_payload = inv.report_json or {}
    return InvestigationReportResponse(
        investigation=_to_investigation_response(
            inv,
            job,
            summary_counts=counts_map.get(inv.id, (0, 0, 0, None)),
        ),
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
