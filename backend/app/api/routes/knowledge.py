"""Tenant-scoped HTTP routes for knowledge chunking, embedding triggers, and status."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status

from app.api.deps import (
    OrgAccessContext,
    get_knowledge_indexing_service,
    get_org_context,
    require_org_role,
    verify_csrf,
)
from app.models.ingestion_job import IngestionJobStatus
from app.models.membership import MembershipRole
from app.schemas.ingestion import (
    IngestionJobListResponse,
    IngestionJobResponse,
    KnowledgeIndexingStatusResponse,
    KnowledgeIndexRequest,
)
from app.services.knowledge_indexing_service import (
    KnowledgeConflictError,
    KnowledgeDocumentNotFoundError,
    KnowledgeIndexingService,
    KnowledgeJobNotFoundError,
    KnowledgeProjectNotFoundError,
    KnowledgeRepositoryNotFoundError,
)

knowledge_router = APIRouter(
    prefix="/organizations/{org_id}/projects/{project_id}",
    tags=["knowledge-indexing"],
)


@knowledge_router.post(
    "/knowledge/index",
    response_model=IngestionJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf)],
    summary="Queue project-wide knowledge chunking and embedding indexing",
)
def trigger_project_indexing(
    project_id: uuid.UUID,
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
    service: Annotated[KnowledgeIndexingService, Depends(get_knowledge_indexing_service)],
    payload: Annotated[KnowledgeIndexRequest | None, Body()] = None,
) -> IngestionJobResponse:
    """Queue asynchronous chunking and embedding indexing for all eligible project sources."""
    opts = payload or KnowledgeIndexRequest()
    try:
        job = service.trigger_project_indexing(
            ctx.organization,
            project_id,
            actor_user_id=ctx.user.id,
            force=opts.force,
        )
    except KnowledgeProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except KnowledgeConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return IngestionJobResponse.model_validate(job)


@knowledge_router.post(
    "/repositories/{repo_id}/index",
    response_model=IngestionJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf)],
    summary="Queue knowledge indexing for a connected repository",
)
def trigger_repository_indexing(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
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
    service: Annotated[KnowledgeIndexingService, Depends(get_knowledge_indexing_service)],
    payload: Annotated[KnowledgeIndexRequest | None, Body()] = None,
) -> IngestionJobResponse:
    """Queue asynchronous chunking and embedding indexing scoped to one repository."""
    opts = payload or KnowledgeIndexRequest()
    try:
        job = service.trigger_repository_indexing(
            ctx.organization,
            project_id,
            repo_id,
            actor_user_id=ctx.user.id,
            force=opts.force,
        )
    except (KnowledgeProjectNotFoundError, KnowledgeRepositoryNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except KnowledgeConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return IngestionJobResponse.model_validate(job)


@knowledge_router.post(
    "/documents/{document_id}/index",
    response_model=IngestionJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf)],
    summary="Queue knowledge indexing for a specific extracted document",
)
def trigger_document_indexing(
    project_id: uuid.UUID,
    document_id: uuid.UUID,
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
    service: Annotated[KnowledgeIndexingService, Depends(get_knowledge_indexing_service)],
    payload: Annotated[KnowledgeIndexRequest | None, Body()] = None,
) -> IngestionJobResponse:
    """Queue asynchronous chunking and embedding indexing scoped to one document."""
    opts = payload or KnowledgeIndexRequest()
    try:
        job = service.trigger_document_indexing(
            ctx.organization,
            project_id,
            document_id,
            actor_user_id=ctx.user.id,
            force=opts.force,
        )
    except (KnowledgeProjectNotFoundError, KnowledgeDocumentNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except KnowledgeConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return IngestionJobResponse.model_validate(job)


@knowledge_router.get(
    "/knowledge/status",
    response_model=KnowledgeIndexingStatusResponse,
    summary="Get project knowledge indexing coverage summary",
)
def get_project_indexing_status(
    project_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[KnowledgeIndexingService, Depends(get_knowledge_indexing_service)],
    repository_id: Annotated[uuid.UUID | None, Query()] = None,
) -> KnowledgeIndexingStatusResponse:
    """Return aggregate indexing progress for a project or one repository."""
    try:
        summary = service.get_indexing_summary(
            ctx.organization,
            project_id,
            repository_id=repository_id,
        )
    except (KnowledgeProjectNotFoundError, KnowledgeRepositoryNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return KnowledgeIndexingStatusResponse(
        organization_id=ctx.organization.id,
        project_id=project_id,
        repository_id=repository_id,
        total_eligible_documents=summary.total_eligible_documents,
        indexed_documents=summary.indexed_documents,
        unindexed_documents=summary.unindexed_documents,
        failed_documents=summary.failed_documents,
        total_chunks=summary.total_chunks,
        active_model=summary.active_model,
        active_model_revision=summary.active_model_revision,
        active_chunker_version=summary.active_chunker_version,
    )


@knowledge_router.get(
    "/knowledge/jobs",
    response_model=IngestionJobListResponse,
    summary="List project knowledge indexing jobs",
)
def list_knowledge_jobs(
    project_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[KnowledgeIndexingService, Depends(get_knowledge_indexing_service)],
    job_status: Annotated[IngestionJobStatus | None, Query(alias="status")] = None,
    repository_id: Annotated[uuid.UUID | None, Query()] = None,
    document_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IngestionJobListResponse:
    """List knowledge indexing jobs strictly scoped to organization and project."""
    try:
        jobs, total = service.list_knowledge_jobs(
            ctx.organization,
            project_id,
            status=job_status,
            repository_id=repository_id,
            document_id=document_id,
            limit=limit,
            offset=offset,
        )
    except KnowledgeProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return IngestionJobListResponse(
        items=[IngestionJobResponse.model_validate(item) for item in jobs],
        total=total,
        limit=limit,
        offset=offset,
    )


@knowledge_router.get(
    "/knowledge/jobs/{job_id}",
    response_model=IngestionJobResponse,
    summary="Get knowledge indexing job status",
)
def get_knowledge_job(
    project_id: uuid.UUID,
    job_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[KnowledgeIndexingService, Depends(get_knowledge_indexing_service)],
) -> IngestionJobResponse:
    """Retrieve one knowledge indexing job scoped strictly to org and project."""
    try:
        job = service.get_knowledge_job(ctx.organization, project_id, job_id)
    except (KnowledgeProjectNotFoundError, KnowledgeJobNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return IngestionJobResponse.model_validate(job)


@knowledge_router.post(
    "/knowledge/jobs/{job_id}/retry",
    response_model=IngestionJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf)],
    summary="Retry a failed or partial knowledge indexing job",
)
def retry_knowledge_job(
    project_id: uuid.UUID,
    job_id: uuid.UUID,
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
    service: Annotated[KnowledgeIndexingService, Depends(get_knowledge_indexing_service)],
) -> IngestionJobResponse:
    """Re-queue an eligible failed or partial knowledge indexing job via the durable dispatcher."""
    try:
        job = service.retry_knowledge_job(
            ctx.organization,
            project_id,
            job_id,
            actor_user_id=ctx.user.id,
        )
    except (
        KnowledgeProjectNotFoundError,
        KnowledgeJobNotFoundError,
        KnowledgeDocumentNotFoundError,
        KnowledgeRepositoryNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except KnowledgeConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return IngestionJobResponse.model_validate(job)
