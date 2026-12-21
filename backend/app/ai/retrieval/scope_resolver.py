"""Version-accurate tenant scope resolver for uploaded docs and immutable snapshots."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.retrieval.models import (
    EligibleVersionContext,
    ResolvedRetrievalScope,
    RetrievalProjectNotFoundError,
    RetrievalRepositoryNotFoundError,
    RetrievalSnapshotIncompleteError,
    RetrievalSnapshotNotFoundError,
    RetrievalValidationError,
    SelectedAnalysisRun,
    SelectedSnapshotInfo,
    SourceScope,
)
from app.models.document import Document, DocumentSourceType, DocumentStatus, DocumentVersion
from app.models.oske import (
    CodeAnalysisStatus,
    RepositorySnapshot,
    RepositorySnapshotFile,
    RepositorySnapshotStatus,
)
from app.models.repository import Repository
from app.repositories.oske_repository import OSKERepository
from app.repositories.project_repository import ProjectRepository
from app.repositories.repository_repository import RepositoryRepository

_ELIGIBLE_DOC_STATUSES = (DocumentStatus.EXTRACTED.value, DocumentStatus.INDEXED.value)


def normalize_path_prefix(raw: str | None) -> str | None:
    """Normalize optional POSIX path prefix filter without allowing NUL characters."""
    if raw is None:
        return None
    if "\x00" in raw:
        raise RetrievalValidationError("path_prefix must not contain NUL bytes.")
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")
    return cleaned or None


def normalize_language(raw: str | None) -> str | None:
    """Normalize optional language filter cleanly."""
    if raw is None:
        return None
    cleaned = raw.strip().lower()
    return cleaned or None


class ScopeResolver:
    """Resolves exact tenant-isolated DocumentVersion & OSKE scopes before retrieval runs."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._projects = ProjectRepository(db)
        self._repositories = RepositoryRepository(db)
        self._oske = OSKERepository(db)

    def resolve(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID | None = None,
        snapshot_id: uuid.UUID | None = None,
        source_scope: SourceScope = "all",
        language: str | None = None,
        path_prefix: str | None = None,
    ) -> ResolvedRetrievalScope:
        """Resolve eligible uploaded DocumentVersions, COMPLETE snapshots, and OSKE runs."""
        project = self._projects.get_by_id(organization_id=organization_id, project_id=project_id)
        if project is None:
            raise RetrievalProjectNotFoundError("Project not found.")

        norm_lang = normalize_language(language)
        norm_prefix = normalize_path_prefix(path_prefix)
        warnings: list[str] = []

        if snapshot_id is not None and source_scope == "docs":
            raise RetrievalValidationError(
                "Historical snapshot_id cannot be combined with source_scope='docs'."
            )

        selected_snapshots: list[SelectedSnapshotInfo] = []
        usable_runs: list[SelectedAnalysisRun] = []
        structural_unavailable: list[str] = []
        eligible_versions: dict[uuid.UUID, EligibleVersionContext] = {}

        # Explicit historical snapshot mode
        if snapshot_id is not None:
            snapshot = self._resolve_explicit_snapshot(
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repository_id,
                snapshot_id=snapshot_id,
            )
            repo = self._repositories.get_by_project_and_id(
                organization_id,
                project_id,
                snapshot.repository_id,
            )
            if repo is None:
                raise RetrievalRepositoryNotFoundError("Repository not found.")

            self._collect_snapshot_scope(
                organization_id=organization_id,
                project_id=project_id,
                repo=repo,
                snapshot=snapshot,
                newer_incomplete_exists=False,
                norm_lang=norm_lang,
                norm_prefix=norm_prefix,
                eligible_versions=eligible_versions,
                selected_snapshots=selected_snapshots,
                usable_runs=usable_runs,
                structural_unavailable=structural_unavailable,
                warnings=warnings,
            )
            return ResolvedRetrievalScope(
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repo.id,
                snapshot_id=snapshot.id,
                source_scope=source_scope,
                language=norm_lang,
                path_prefix=norm_prefix,
                eligible_versions=eligible_versions,
                eligible_version_ids=tuple(eligible_versions.keys()),
                selected_snapshots=tuple(selected_snapshots),
                usable_analysis_runs=tuple(usable_runs),
                structural_unavailable_repos=tuple(structural_unavailable),
                warnings=tuple(warnings),
            )

        # Repository-scoped mode (latest COMPLETE snapshot only, no uploaded docs)
        if repository_id is not None:
            repo = self._repositories.get_by_project_and_id(
                organization_id,
                project_id,
                repository_id,
            )
            if repo is None:
                raise RetrievalRepositoryNotFoundError("Repository not found.")

            if source_scope == "docs":
                warnings.append(
                    "source_scope='docs' with repository_id excludes repository source files."
                )
            else:
                self._resolve_latest_complete_for_repo(
                    organization_id=organization_id,
                    project_id=project_id,
                    repo=repo,
                    norm_lang=norm_lang,
                    norm_prefix=norm_prefix,
                    eligible_versions=eligible_versions,
                    selected_snapshots=selected_snapshots,
                    usable_runs=usable_runs,
                    structural_unavailable=structural_unavailable,
                    warnings=warnings,
                )

            return ResolvedRetrievalScope(
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repository_id,
                snapshot_id=None,
                source_scope=source_scope,
                language=norm_lang,
                path_prefix=norm_prefix,
                eligible_versions=eligible_versions,
                eligible_version_ids=tuple(eligible_versions.keys()),
                selected_snapshots=tuple(selected_snapshots),
                usable_analysis_runs=tuple(usable_runs),
                structural_unavailable_repos=tuple(structural_unavailable),
                warnings=tuple(warnings),
            )

        # Project-wide current mode
        if source_scope in {"all", "docs"}:
            self._collect_uploaded_docs(
                organization_id=organization_id,
                project_id=project_id,
                norm_lang=norm_lang,
                norm_prefix=norm_prefix,
                eligible_versions=eligible_versions,
            )

        if source_scope in {"all", "code"}:
            repos = self._repositories.list_by_project(organization_id, project_id)
            for repo in repos:
                self._resolve_latest_complete_for_repo(
                    organization_id=organization_id,
                    project_id=project_id,
                    repo=repo,
                    norm_lang=norm_lang,
                    norm_prefix=norm_prefix,
                    eligible_versions=eligible_versions,
                    selected_snapshots=selected_snapshots,
                    usable_runs=usable_runs,
                    structural_unavailable=structural_unavailable,
                    warnings=warnings,
                )

        return ResolvedRetrievalScope(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=None,
            snapshot_id=None,
            source_scope=source_scope,
            language=norm_lang,
            path_prefix=norm_prefix,
            eligible_versions=eligible_versions,
            eligible_version_ids=tuple(eligible_versions.keys()),
            selected_snapshots=tuple(selected_snapshots),
            usable_analysis_runs=tuple(usable_runs),
            structural_unavailable_repos=tuple(structural_unavailable),
            warnings=tuple(warnings),
        )

    def _resolve_explicit_snapshot(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID | None,
        snapshot_id: uuid.UUID,
    ) -> RepositorySnapshot:
        if repository_id is not None:
            repo = self._repositories.get_by_project_and_id(
                organization_id,
                project_id,
                repository_id,
            )
            if repo is None:
                raise RetrievalRepositoryNotFoundError("Repository not found.")
            snapshot = self._oske.get_snapshot_by_id(
                organization_id,
                project_id,
                repository_id,
                snapshot_id,
            )
        else:
            snapshot = self._db.scalar(
                select(RepositorySnapshot).where(
                    RepositorySnapshot.organization_id == organization_id,
                    RepositorySnapshot.project_id == project_id,
                    RepositorySnapshot.id == snapshot_id,
                )
            )

        if snapshot is None:
            raise RetrievalSnapshotNotFoundError("Repository snapshot not found.")
        if snapshot.status != RepositorySnapshotStatus.COMPLETE.value:
            raise RetrievalSnapshotIncompleteError(
                f"Snapshot '{snapshot.commit_sha}' is incomplete and cannot be queried."
            )
        return snapshot

    def _resolve_latest_complete_for_repo(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repo: Repository,
        norm_lang: str | None,
        norm_prefix: str | None,
        eligible_versions: dict[uuid.UUID, EligibleVersionContext],
        selected_snapshots: list[SelectedSnapshotInfo],
        usable_runs: list[SelectedAnalysisRun],
        structural_unavailable: list[str],
        warnings: list[str],
    ) -> None:
        latest_any = self._oske.get_latest_snapshot(
            organization_id,
            project_id,
            repo.id,
            status=None,
        )
        latest_complete = self._oske.get_latest_snapshot(
            organization_id,
            project_id,
            repo.id,
            status=RepositorySnapshotStatus.COMPLETE,
        )
        newer_incomplete = (
            latest_any is not None
            and latest_any.status != RepositorySnapshotStatus.COMPLETE.value
            and (latest_complete is None or latest_any.id != latest_complete.id)
        )
        if newer_incomplete and latest_any is not None:
            if latest_complete is not None:
                warnings.append(
                    f"Repository '{repo.full_name}' has a newer incomplete snapshot "
                    f"({latest_any.commit_sha}); using latest complete snapshot "
                    f"({latest_complete.commit_sha})."
                )
            else:
                warnings.append(
                    f"Repository '{repo.full_name}' only has an incomplete snapshot "
                    f"({latest_any.commit_sha}); excluded from retrieval."
                )

        if latest_complete is None:
            structural_unavailable.append(repo.full_name)
            return

        self._collect_snapshot_scope(
            organization_id=organization_id,
            project_id=project_id,
            repo=repo,
            snapshot=latest_complete,
            newer_incomplete_exists=newer_incomplete,
            norm_lang=norm_lang,
            norm_prefix=norm_prefix,
            eligible_versions=eligible_versions,
            selected_snapshots=selected_snapshots,
            usable_runs=usable_runs,
            structural_unavailable=structural_unavailable,
            warnings=warnings,
        )

    def _collect_snapshot_scope(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repo: Repository,
        snapshot: RepositorySnapshot,
        newer_incomplete_exists: bool,
        norm_lang: str | None,
        norm_prefix: str | None,
        eligible_versions: dict[uuid.UUID, EligibleVersionContext],
        selected_snapshots: list[SelectedSnapshotInfo],
        usable_runs: list[SelectedAnalysisRun],
        structural_unavailable: list[str],
        warnings: list[str],
    ) -> None:
        # Resolve snapshot-pinned OSKE analysis run (never mix another snapshot's graph).
        run = self._oske.get_latest_completed_run(
            organization_id,
            project_id,
            repo.id,
            snapshot_id=snapshot.id,
        )
        run_diag_count = len(run.diagnostics_json) if run is not None else 0
        if run is None:
            structural_unavailable.append(repo.full_name)
            warnings.append(
                f"Structural OSKE graph unavailable for '{repo.full_name}' at commit "
                f"{snapshot.commit_sha}."
            )
        else:
            if run.status == CodeAnalysisStatus.PARTIAL.value:
                warnings.append(
                    f"Using partial OSKE analysis run for '{repo.full_name}' at commit "
                    f"{snapshot.commit_sha} ({run.files_failed} file failures, "
                    f"{run_diag_count} diagnostics)."
                )
            usable_runs.append(
                SelectedAnalysisRun(
                    repository_id=repo.id,
                    repository_full_name=repo.full_name,
                    snapshot_id=snapshot.id,
                    analysis_run_id=run.id,
                    status=run.status,
                    diagnostics_count=run_diag_count,
                )
            )

        selected_snapshots.append(
            SelectedSnapshotInfo(
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                snapshot_id=snapshot.id,
                commit_sha=snapshot.commit_sha,
                tree_sha=snapshot.tree_sha,
                snapshot_status=snapshot.status,
                newer_incomplete_exists=newer_incomplete_exists,
                analysis_run_id=run.id if run is not None else None,
                analysis_run_status=run.status if run is not None else None,
                analysis_diagnostics_count=run_diag_count,
            )
        )

        # Load exact manifest entries joined to Document & DocumentVersion; NEVER filter is_current.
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
                RepositorySnapshotFile.repository_id == repo.id,
                RepositorySnapshotFile.snapshot_id == snapshot.id,
                Document.status.in_(_ELIGIBLE_DOC_STATUSES),
                DocumentVersion.content_text.is_not(None),
            )
            .order_by(RepositorySnapshotFile.file_path.asc())
        ).all()

        for mf, doc, ver in rows:
            effective_lang = (mf.language or doc.language or "").lower() or None
            if norm_lang is not None and effective_lang != norm_lang:
                continue
            if norm_prefix is not None and not mf.file_path.lower().startswith(norm_prefix.lower()):
                continue
            eligible_versions[ver.id] = EligibleVersionContext(
                organization_id=organization_id,
                project_id=project_id,
                document_id=doc.id,
                document_version_id=ver.id,
                source_type=doc.source_type,
                file_path=mf.file_path,
                title=doc.title,
                language=mf.language or doc.language,
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                repository_snapshot_id=snapshot.id,
                snapshot_commit_sha=snapshot.commit_sha,
                snapshot_tree_sha=snapshot.tree_sha,
                document_version_commit_sha=ver.commit_sha,
                git_blob_sha=mf.git_blob_sha or ver.git_blob_sha,
                page_count=ver.page_count,
                version_number=ver.version_number,
            )

    def _collect_uploaded_docs(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        norm_lang: str | None,
        norm_prefix: str | None,
        eligible_versions: dict[uuid.UUID, EligibleVersionContext],
    ) -> None:
        rows = self._db.execute(
            select(Document, DocumentVersion)
            .join(
                DocumentVersion,
                (DocumentVersion.organization_id == Document.organization_id)
                & (DocumentVersion.project_id == Document.project_id)
                & (DocumentVersion.document_id == Document.id),
            )
            .where(
                Document.organization_id == organization_id,
                Document.project_id == project_id,
                Document.source_type == DocumentSourceType.UPLOADED_DOC.value,
                Document.status.in_(_ELIGIBLE_DOC_STATUSES),
                DocumentVersion.is_current.is_(True),
                DocumentVersion.content_text.is_not(None),
            )
            .order_by(Document.created_at.asc(), Document.id.asc())
        ).all()

        for doc, ver in rows:
            doc_lang = (doc.language or "").lower() or None
            if norm_lang is not None and doc_lang != norm_lang:
                continue
            if norm_prefix is not None and not doc.file_path.lower().startswith(
                norm_prefix.lower()
            ):
                continue
            eligible_versions[ver.id] = EligibleVersionContext(
                organization_id=organization_id,
                project_id=project_id,
                document_id=doc.id,
                document_version_id=ver.id,
                source_type=doc.source_type,
                file_path=doc.file_path,
                title=doc.title,
                language=doc.language,
                repository_id=None,
                repository_full_name=None,
                repository_snapshot_id=None,
                snapshot_commit_sha=None,
                snapshot_tree_sha=None,
                document_version_commit_sha=ver.commit_sha,
                git_blob_sha=None,
                page_count=ver.page_count,
                version_number=ver.version_number,
            )
