"""HTTP routes for project documentation uploads, lifecycle, and ingestion jobs."""

import hashlib
import uuid
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)

from app.api.deps import (
    OrgAccessContext,
    get_document_service,
    get_org_context,
    require_org_role,
    verify_csrf,
)
from app.core.config import Settings, get_settings
from app.models.document import Document, DocumentSourceType, DocumentStatus, DocumentVersion
from app.models.ingestion_job import IngestionJobStatus, IngestionJobType
from app.models.membership import MembershipRole
from app.schemas.ingestion import (
    DocumentDetailResponse,
    DocumentListResponse,
    DocumentResponse,
    DocumentUploadResponse,
    DocumentVersionResponse,
    IngestionJobListResponse,
    IngestionJobResponse,
)
from app.services.document_service import (
    DocumentConflictError,
    DocumentJobNotFoundError,
    DocumentNotFoundError,
    DocumentProjectNotFoundError,
    DocumentService,
    DocumentServiceError,
    DocumentValidationError,
    DuplicateDocumentUploadError,
)

project_documents_router = APIRouter(
    prefix="/organizations/{org_id}/projects/{project_id}/documents",
    tags=["documents"],
)
project_ingestion_jobs_router = APIRouter(
    prefix="/organizations/{org_id}/projects/{project_id}/ingestion-jobs",
    tags=["ingestion-jobs"],
)

_UPLOAD_CHUNK_BYTES = 64 * 1024  # 64 KiB bounded read chunks


async def _read_upload_bounded(file: UploadFile, *, max_bytes: int) -> tuple[bytes, str]:
    """Stream an UploadFile in bounded chunks while computing SHA-256."""
    hasher = hashlib.sha256()
    chunks: list[bytes] = []
    total_size = 0
    try:
        while True:
            chunk = await file.read(_UPLOAD_CHUNK_BYTES)
            if not chunk:
                break
            total_size += len(chunk)
            if total_size > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail={
                        "code": "file_too_large",
                        "message": (
                            f"Uploaded file exceeds maximum allowed size ({max_bytes} bytes)."
                        ),
                    },
                )
            hasher.update(chunk)
            chunks.append(chunk)
    finally:
        await file.close()
    return b"".join(chunks), hasher.hexdigest()


def _to_document_response(
    doc: Document,
    current_ver: DocumentVersion | None,
) -> DocumentResponse:
    file_size = (
        doc.raw_file_size_bytes
        if doc.raw_file_size_bytes is not None
        else (current_ver.size_bytes if current_ver is not None else None)
    )
    return DocumentResponse(
        id=doc.id,
        organization_id=doc.organization_id,
        project_id=doc.project_id,
        repository_id=doc.repository_id,
        source_type=DocumentSourceType(doc.source_type),
        title=doc.title,
        filename=doc.file_path,
        mime_type=doc.mime_type,
        language=doc.language,
        file_size_bytes=file_size,
        raw_file_sha256=doc.raw_file_sha256,
        status=DocumentStatus(doc.status),
        last_commit_sha=doc.last_commit_sha,
        error_code=doc.error_code,
        error_message=doc.error_message,
        created_by_user_id=doc.created_by_user_id,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
        current_version=(
            DocumentVersionResponse.model_validate(current_ver)
            if current_ver is not None
            else None
        ),
    )


@project_documents_router.post(
    "",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf)],
    summary="Upload technical documentation to a project",
)
async def upload_project_document(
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
    document_service: Annotated[DocumentService, Depends(get_document_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File(...)],
    title: Annotated[str | None, Form(max_length=512)] = None,
) -> DocumentUploadResponse:
    """Validate, persist, and queue asynchronous extraction for an uploaded document."""
    raw_bytes, raw_sha256 = await _read_upload_bounded(
        file,
        max_bytes=settings.ingestion_max_upload_bytes,
    )
    try:
        doc, job = document_service.upload_document(
            ctx.organization,
            project_id,
            filename=file.filename or "",
            raw_bytes=raw_bytes,
            raw_sha256=raw_sha256,
            title=title,
            actor_user_id=ctx.user.id,
        )
    except DocumentProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DuplicateDocumentUploadError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except DocumentValidationError as exc:
        raise HTTPException(
            status_code=exc.http_status,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except DocumentServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    return DocumentUploadResponse(
        document=_to_document_response(doc, None),
        ingestion_job=IngestionJobResponse.model_validate(job),
    )


@project_documents_router.get(
    "",
    response_model=DocumentListResponse,
    summary="List project documents (metadata only)",
)
def list_project_documents(
    project_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    document_service: Annotated[DocumentService, Depends(get_document_service)],
    source_type: Annotated[DocumentSourceType | None, Query()] = None,
    doc_status: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    mime_type: Annotated[str | None, Query(max_length=255)] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentListResponse:
    """List documents in a project strictly scoped by organization and project."""
    try:
        rows, total = document_service.list_project_documents(
            ctx.organization,
            project_id,
            source_type=source_type,
            status=doc_status,
            mime_type=mime_type,
            search=search,
            limit=limit,
            offset=offset,
        )
    except DocumentProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return DocumentListResponse(
        items=[_to_document_response(doc, ver) for doc, ver in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@project_documents_router.get(
    "/{document_id}",
    response_model=DocumentDetailResponse,
    summary="Get project document metadata and optional bounded preview",
)
def get_project_document(
    project_id: uuid.UUID,
    document_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    document_service: Annotated[DocumentService, Depends(get_document_service)],
    include_preview: Annotated[bool, Query()] = False,
) -> DocumentDetailResponse:
    """Retrieve document metadata with opt-in 4,000-character preview truncation."""
    try:
        detail = document_service.get_document_detail(
            ctx.organization,
            project_id,
            document_id,
            include_preview=include_preview,
        )
    except (DocumentProjectNotFoundError, DocumentNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    base = _to_document_response(detail.document, detail.current_version)
    return DocumentDetailResponse(
        **base.model_dump(),
        preview=detail.preview,
        preview_truncated=detail.preview_truncated,
    )


@project_documents_router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_csrf)],
    summary="Delete an uploaded project document",
)
def delete_project_document(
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
    document_service: Annotated[DocumentService, Depends(get_document_service)],
) -> Response:
    """Delete an uploaded document cleanly while protecting repo files and pinned evidence."""
    try:
        document_service.delete_document(
            ctx.organization,
            project_id,
            document_id,
            actor_user_id=ctx.user.id,
        )
    except (DocumentProjectNotFoundError, DocumentNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DocumentConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@project_ingestion_jobs_router.get(
    "",
    response_model=IngestionJobListResponse,
    summary="List ingestion jobs for a project",
)
def list_project_ingestion_jobs(
    project_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    document_service: Annotated[DocumentService, Depends(get_document_service)],
    job_type: Annotated[IngestionJobType | None, Query()] = None,
    job_status: Annotated[IngestionJobStatus | None, Query(alias="status")] = None,
    repository_id: Annotated[uuid.UUID | None, Query()] = None,
    document_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IngestionJobListResponse:
    """List repository sync and document extraction jobs for a project."""
    try:
        jobs, total = document_service.list_project_ingestion_jobs(
            ctx.organization,
            project_id,
            job_type=job_type,
            status=job_status,
            repository_id=repository_id,
            document_id=document_id,
            limit=limit,
            offset=offset,
        )
    except DocumentProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return IngestionJobListResponse(
        items=[IngestionJobResponse.model_validate(item) for item in jobs],
        total=total,
        limit=limit,
        offset=offset,
    )


@project_ingestion_jobs_router.get(
    "/{job_id}",
    response_model=IngestionJobResponse,
    summary="Get project ingestion job status",
)
def get_project_ingestion_job(
    project_id: uuid.UUID,
    job_id: uuid.UUID,
    ctx: Annotated[OrgAccessContext, Depends(get_org_context)],
    document_service: Annotated[DocumentService, Depends(get_document_service)],
) -> IngestionJobResponse:
    """Retrieve a single ingestion job scoped strictly to org and project."""
    try:
        job = document_service.get_project_ingestion_job(
            ctx.organization,
            project_id,
            job_id,
        )
    except (DocumentProjectNotFoundError, DocumentJobNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return IngestionJobResponse.model_validate(job)


@project_ingestion_jobs_router.post(
    "/{job_id}/retry",
    response_model=IngestionJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(verify_csrf)],
    summary="Retry a failed or partial ingestion job",
)
def retry_project_ingestion_job(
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
    document_service: Annotated[DocumentService, Depends(get_document_service)],
) -> IngestionJobResponse:
    """Re-queue an eligible failed or partial ingestion job via the durable dispatcher."""
    try:
        job = document_service.retry_project_ingestion_job(
            ctx.organization,
            project_id,
            job_id,
            actor_user_id=ctx.user.id,
        )
    except (
        DocumentProjectNotFoundError,
        DocumentJobNotFoundError,
        DocumentNotFoundError,
    ) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DocumentConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return IngestionJobResponse.model_validate(job)
