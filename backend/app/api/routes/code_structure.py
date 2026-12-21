"""Tenant-scoped HTTP routes for Tree-sitter structural analysis and OSKE graph queries."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status

from app.api.deps import (
    OrgAccessContext,
    get_code_analysis_service,
    get_org_context,
    require_org_role,
    verify_csrf,
)
from app.models.membership import MembershipRole
from app.models.oske import (
    CodeAnalysisStatus,
    CodeEntityType,
    CodeRelationshipType,
    RelationshipProvenance,
    RelationshipResolutionStatus,
)
from app.schemas.ingestion import IngestionJobResponse
from app.schemas.oske import (
    CodeAnalysisRunListResponse,
    CodeAnalysisRunResponse,
    CodeAnalysisTriggerRequest,
    CodeEntityDetailResponse,
    CodeEntityListResponse,
    CodeEntityResponse,
    CodeEntitySummaryResponse,
    CodeRelationshipListResponse,
    CodeRelationshipResponse,
    CodeStructureStatusResponse,
    CodeStructureSummaryResponse,
    RepositorySnapshotListResponse,
    RepositorySnapshotResponse,
)
from app.services.code_analysis_service import (
    CodeAnalysisService,
    OSKEConflictError,
    OSKEEntityNotFoundError,
    OSKEJobNotFoundError,
    OSKEProjectNotFoundError,
    OSKERepositoryNotFoundError,
    OSKERunNotFoundError,
    OSKESnapshotNotFoundError,
)

code_structure_router = APIRouter(
    prefix="/organizations/{org_id}/projects/{project_id}/repositories/{repo_id}/code-structure",
    tags=["code-structure"],
)


@code_structure_router.post(
    "/analyze",
    response_model=IngestionJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf)],
    summary="Trigger Tree-sitter OSKE structural analysis for a repository snapshot",
)
def trigger_code_analysis(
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
    service: Annotated[CodeAnalysisService, Depends(get_code_analysis_service)],
    payload: Annotated[CodeAnalysisTriggerRequest | None, Body()] = None,
) -> IngestionJobResponse:
    """Queue asynchronous Tree-sitter analysis against a verified repository snapshot."""
    opts = payload or CodeAnalysisTriggerRequest()
    try:
        job = service.trigger_repository_analysis(
            ctx.organization,
            project_id,
            repo_id,
            actor_user_id=ctx.user.id,
            snapshot_id=opts.snapshot_id,
            force=opts.force,
        )
    except (
        OSKEProjectNotFoundError,
        OSKERepositoryNotFoundError,
        OSKESnapshotNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except OSKEConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return IngestionJobResponse.model_validate(job)


@code_structure_router.post(
    "/jobs/{job_id}/retry",
    response_model=IngestionJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf)],
    summary="Retry a failed or partial OSKE structural analysis job",
)
def retry_code_analysis_job(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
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
    service: Annotated[CodeAnalysisService, Depends(get_code_analysis_service)],
) -> IngestionJobResponse:
    """Re-queue an eligible failed or partial code analysis job."""
    try:
        job = service.retry_analysis_job(
            ctx.organization,
            project_id,
            repo_id,
            job_id,
            actor_user_id=ctx.user.id,
        )
    except (
        OSKEProjectNotFoundError,
        OSKERepositoryNotFoundError,
        OSKESnapshotNotFoundError,
        OSKEJobNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except OSKEConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return IngestionJobResponse.model_validate(job)


@code_structure_router.get(
    "/status",
    response_model=CodeStructureStatusResponse,
    summary="Retrieve repository OSKE snapshot and analysis status",
)
def get_code_structure_status(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[CodeAnalysisService, Depends(get_code_analysis_service)],
) -> CodeStructureStatusResponse:
    """Return latest snapshot, latest completed run, active job, and supported languages."""
    try:
        data = service.get_status(ctx.organization, project_id, repo_id)
    except (OSKEProjectNotFoundError, OSKERepositoryNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return CodeStructureStatusResponse(
        organization_id=data["organization_id"],
        project_id=data["project_id"],
        repository_id=data["repository_id"],
        parser_version=data["parser_version"],
        grammar_fingerprint=data["grammar_fingerprint"],
        supported_languages=data["supported_languages"],
        latest_snapshot=(
            RepositorySnapshotResponse.model_validate(data["latest_snapshot"])
            if data["latest_snapshot"] is not None
            else None
        ),
        latest_complete_snapshot=(
            RepositorySnapshotResponse.model_validate(data["latest_complete_snapshot"])
            if data["latest_complete_snapshot"] is not None
            else None
        ),
        latest_completed_run=(
            CodeAnalysisRunResponse.model_validate(data["latest_completed_run"])
            if data["latest_completed_run"] is not None
            else None
        ),
        active_job=(
            IngestionJobResponse.model_validate(data["active_job"])
            if data["active_job"] is not None
            else None
        ),
        recent_jobs=[IngestionJobResponse.model_validate(j) for j in data["recent_jobs"]],
    )


@code_structure_router.get(
    "/snapshots",
    response_model=RepositorySnapshotListResponse,
    summary="List immutable commit snapshots for a repository",
)
def list_repository_snapshots(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[CodeAnalysisService, Depends(get_code_analysis_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RepositorySnapshotListResponse:
    """List verified repository snapshots newest-first."""
    try:
        items, total = service.list_snapshots(
            ctx.organization,
            project_id,
            repo_id,
            limit=limit,
            offset=offset,
        )
    except (OSKEProjectNotFoundError, OSKERepositoryNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return RepositorySnapshotListResponse(
        items=[RepositorySnapshotResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@code_structure_router.get(
    "/runs",
    response_model=CodeAnalysisRunListResponse,
    summary="List versioned OSKE structural analysis runs for a repository",
)
def list_code_analysis_runs(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[CodeAnalysisService, Depends(get_code_analysis_service)],
    snapshot_id: Annotated[uuid.UUID | None, Query()] = None,
    run_status: Annotated[CodeAnalysisStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CodeAnalysisRunListResponse:
    """List Tree-sitter analysis generations scoped to org, project, and repository."""
    try:
        items, total = service.list_runs(
            ctx.organization,
            project_id,
            repo_id,
            snapshot_id=snapshot_id,
            status=run_status,
            limit=limit,
            offset=offset,
        )
    except (
        OSKEProjectNotFoundError,
        OSKERepositoryNotFoundError,
        OSKESnapshotNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return CodeAnalysisRunListResponse(
        items=[CodeAnalysisRunResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@code_structure_router.get(
    "/summary",
    response_model=CodeStructureSummaryResponse,
    summary="Retrieve aggregated OSKE entity and relationship metrics",
)
def get_code_structure_summary(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[CodeAnalysisService, Depends(get_code_analysis_service)],
    snapshot_id: Annotated[uuid.UUID | None, Query()] = None,
    analysis_run_id: Annotated[uuid.UUID | None, Query()] = None,
) -> CodeStructureSummaryResponse:
    """Return aggregate OSKE counts for an analysis run or latest snapshot run."""
    try:
        run, counts = service.get_structure_summary(
            ctx.organization,
            project_id,
            repo_id,
            analysis_run_id=analysis_run_id,
            snapshot_id=snapshot_id,
        )
    except (
        OSKEProjectNotFoundError,
        OSKERepositoryNotFoundError,
        OSKESnapshotNotFoundError,
        OSKERunNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return CodeStructureSummaryResponse(
        organization_id=ctx.organization.id,
        project_id=project_id,
        repository_id=repo_id,
        snapshot_id=run.snapshot_id,
        analysis_run_id=run.id,
        parser_version=run.parser_version,
        grammar_fingerprint=run.grammar_fingerprint,
        files_total=run.files_total,
        files_parsed=run.files_parsed,
        files_failed=run.files_failed,
        entities_count=run.entities_count,
        relationships_count=run.relationships_count,
        **counts,
    )


@code_structure_router.get(
    "/entities",
    response_model=CodeEntityListResponse,
    summary="List filtered structural code entities",
)
def list_code_entities(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[CodeAnalysisService, Depends(get_code_analysis_service)],
    snapshot_id: Annotated[uuid.UUID | None, Query()] = None,
    analysis_run_id: Annotated[uuid.UUID | None, Query()] = None,
    entity_type: Annotated[CodeEntityType | None, Query()] = None,
    language: Annotated[str | None, Query(max_length=32)] = None,
    path_prefix: Annotated[str | None, Query(max_length=256)] = None,
    parent_entity_id: Annotated[uuid.UUID | None, Query()] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CodeEntityListResponse:
    """List bounded OSKE entities for an analysis generation with filters."""
    try:
        run, items, total = service.list_entities(
            ctx.organization,
            project_id,
            repo_id,
            analysis_run_id=analysis_run_id,
            snapshot_id=snapshot_id,
            entity_type=entity_type.value if entity_type is not None else None,
            language=language,
            path_prefix=path_prefix,
            parent_entity_id=parent_entity_id,
            search=search,
            limit=limit,
            offset=offset,
        )
    except (
        OSKEProjectNotFoundError,
        OSKERepositoryNotFoundError,
        OSKESnapshotNotFoundError,
        OSKERunNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return CodeEntityListResponse(
        analysis_run_id=run.id,
        snapshot_id=run.snapshot_id,
        items=[CodeEntityResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@code_structure_router.get(
    "/entities/{entity_id}",
    response_model=CodeEntityDetailResponse,
    summary="Retrieve an individual structural code entity with lineage and children",
)
def get_code_entity(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    entity_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[CodeAnalysisService, Depends(get_code_analysis_service)],
) -> CodeEntityDetailResponse:
    """Retrieve one OSKE entity alongside root-to-parent ancestors and direct children."""
    try:
        entity, ancestors, children = service.get_entity_detail(
            ctx.organization,
            project_id,
            repo_id,
            entity_id,
        )
    except (
        OSKEProjectNotFoundError,
        OSKERepositoryNotFoundError,
        OSKEEntityNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    base = CodeEntityResponse.model_validate(entity)
    return CodeEntityDetailResponse(
        **base.model_dump(),
        ancestors=[CodeEntitySummaryResponse.model_validate(a) for a in ancestors],
        children=[CodeEntitySummaryResponse.model_validate(c) for c in children],
    )


@code_structure_router.get(
    "/entities/{entity_id}/relationships",
    response_model=CodeRelationshipListResponse,
    summary="List directed OSKE relationships for a structural entity",
)
def list_code_entity_relationships(
    project_id: uuid.UUID,
    repo_id: uuid.UUID,
    entity_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    service: Annotated[CodeAnalysisService, Depends(get_code_analysis_service)],
    direction: Annotated[Literal["outgoing", "incoming", "both"], Query()] = "both",
    relationship_type: Annotated[CodeRelationshipType | None, Query()] = None,
    resolution_status: Annotated[RelationshipResolutionStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CodeRelationshipListResponse:
    """List outgoing/incoming OSKE edges filtered by relationship type and resolution."""
    try:
        entity, rows, total = service.list_entity_relationships(
            ctx.organization,
            project_id,
            repo_id,
            entity_id,
            direction=direction,
            relationship_type=(relationship_type.value if relationship_type is not None else None),
            resolution_status=(resolution_status.value if resolution_status is not None else None),
            limit=limit,
            offset=offset,
        )
    except (
        OSKEProjectNotFoundError,
        OSKERepositoryNotFoundError,
        OSKEEntityNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    items = [
        CodeRelationshipResponse(
            id=rel.id,
            organization_id=rel.organization_id,
            project_id=rel.project_id,
            repository_id=rel.repository_id,
            snapshot_id=rel.snapshot_id,
            analysis_run_id=rel.analysis_run_id,
            relationship_type=CodeRelationshipType(rel.relationship_type),
            source_entity_id=rel.source_entity_id,
            target_entity_id=rel.target_entity_id,
            target_name=rel.target_name,
            source_path=rel.source_path,
            start_line=rel.start_line,
            end_line=rel.end_line,
            start_byte=rel.start_byte,
            end_byte=rel.end_byte,
            resolution_status=RelationshipResolutionStatus(rel.resolution_status),
            resolution_provenance=RelationshipProvenance(rel.resolution_provenance),
            metadata_json=rel.metadata_json,
            source_entity=CodeEntitySummaryResponse.model_validate(src_ent),
            target_entity=(
                CodeEntitySummaryResponse.model_validate(tgt_ent) if tgt_ent is not None else None
            ),
            created_at=rel.created_at,
        )
        for rel, src_ent, tgt_ent in rows
    ]
    return CodeRelationshipListResponse(
        entity_id=entity.id,
        analysis_run_id=entity.analysis_run_id,
        direction=direction,
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )
