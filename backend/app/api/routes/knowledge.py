"""Tenant-scoped HTTP routes for knowledge chunking, embedding triggers, status, and search."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status

from app.ai.retrieval import (
    RetrievalAllLanesFailedError,
    RetrievalProjectNotFoundError,
    RetrievalRepositoryNotFoundError,
    RetrievalSnapshotIncompleteError,
    RetrievalSnapshotNotFoundError,
    RetrievalValidationError,
)
from app.api.deps import (
    OrgAccessContext,
    get_knowledge_indexing_service,
    get_org_context,
    get_retrieval_service,
    rate_limit_knowledge_search,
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
from app.schemas.retrieval import (
    ActiveEmbeddingMetadataResponse,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
    RetrievalLaneTraceResponse,
    RetrievalScopeTraceResponse,
    RetrievedEvidenceResponse,
    SelectedSnapshotTraceResponse,
)
from app.services.knowledge_indexing_service import (
    KnowledgeConflictError,
    KnowledgeDocumentNotFoundError,
    KnowledgeIndexingService,
    KnowledgeJobNotFoundError,
    KnowledgeProjectNotFoundError,
    KnowledgeRepositoryNotFoundError,
)
from app.services.retrieval_service import RetrievalService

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


@knowledge_router.post(
    "/knowledge/search",
    response_model=KnowledgeSearchResponse,
    dependencies=[Depends(verify_csrf), Depends(rate_limit_knowledge_search)],
    summary="Execute tenant-scoped version-pinned hybrid retrieval across code and docs",
)
def search_project_knowledge(
    project_id: uuid.UUID,
    payload: KnowledgeSearchRequest,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[RetrievalService, Depends(get_retrieval_service)],
) -> KnowledgeSearchResponse:
    """Search current uploads and COMPLETE snapshots via Dense + Lexical + OSKE + RRF."""
    try:
        result = service.search_project_knowledge(
            ctx.organization,
            project_id,
            query=payload.query,
            limit=payload.limit,
            repository_id=payload.repository_id,
            snapshot_id=payload.snapshot_id,
            source_scope=payload.source_scope,
            language=payload.language,
            path_prefix=payload.path_prefix,
        )
    except (
        RetrievalProjectNotFoundError,
        RetrievalRepositoryNotFoundError,
        RetrievalSnapshotNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RetrievalSnapshotIncompleteError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RetrievalValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except RetrievalAllLanesFailedError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return KnowledgeSearchResponse(
        query=result.query,
        limit=result.limit,
        evidence=[
            RetrievedEvidenceResponse(
                evidence_id=ev.evidence_id,
                chunk_id=ev.chunk_id,
                organization_id=ev.organization_id,
                project_id=ev.project_id,
                document_id=ev.document_id,
                document_version_id=ev.document_version_id,
                repository_id=ev.repository_id,
                repository_full_name=ev.repository_full_name,
                repository_snapshot_id=ev.repository_snapshot_id,
                commit_sha=ev.commit_sha,
                tree_sha=ev.tree_sha,
                document_version_commit_sha=ev.document_version_commit_sha,
                git_blob_sha=ev.git_blob_sha,
                source_type=ev.source_type,
                file_path=ev.file_path,
                language=ev.language,
                chunk_kind=ev.chunk_kind,
                section_path=ev.section_path,
                start_line=ev.start_line,
                end_line=ev.end_line,
                content=ev.content,
                metadata_json=ev.metadata_json,
                rrf_score=ev.rrf_score,
                dense_rank=ev.dense_rank,
                dense_distance=ev.dense_distance,
                lexical_rank=ev.lexical_rank,
                lexical_score=ev.lexical_score,
                structural_rank=ev.structural_rank,
                matched_entity_ids=list(ev.matched_entity_ids),
                matched_relationship_ids=list(ev.matched_relationship_ids),
                embedding_model=ev.embedding_model,
                embedding_model_revision=ev.embedding_model_revision,
                chunker_version=ev.chunker_version,
            )
            for ev in result.evidence
        ],
        scope=RetrievalScopeTraceResponse(
            organization_id=result.scope.organization_id,
            project_id=result.scope.project_id,
            repository_id=result.scope.repository_id,
            snapshot_id=result.scope.snapshot_id,
            source_scope=result.scope.source_scope,
            language=result.scope.language,
            path_prefix=result.scope.path_prefix,
            eligible_version_count=len(result.scope.eligible_version_ids),
        ),
        selected_snapshots=[
            SelectedSnapshotTraceResponse(
                repository_id=snap.repository_id,
                repository_full_name=snap.repository_full_name,
                snapshot_id=snap.snapshot_id,
                commit_sha=snap.commit_sha,
                tree_sha=snap.tree_sha,
                snapshot_status=snap.snapshot_status,
                newer_incomplete_exists=snap.newer_incomplete_exists,
                analysis_run_id=snap.analysis_run_id,
                analysis_run_status=snap.analysis_run_status,
                analysis_diagnostics_count=snap.analysis_diagnostics_count,
            )
            for snap in result.scope.selected_snapshots
        ],
        active_embedding=ActiveEmbeddingMetadataResponse(
            embedding_model=result.embedding_model,
            embedding_model_revision=result.embedding_model_revision,
            chunker_version=result.chunker_version,
        ),
        lane_traces=[
            RetrievalLaneTraceResponse(
                lane=lr.lane,
                status=lr.status,
                candidate_count=lr.candidate_count,
                elapsed_ms=lr.elapsed_ms,
                warnings=lr.warnings,
                metadata=lr.metadata,
            )
            for lr in result.lane_results
        ],
        rrf_k=result.rrf_k,
        warnings=result.warnings,
        elapsed_ms=result.elapsed_ms,
    )
