"""Tenant-scoped SQLAlchemy 2 repository for OSKE snapshots, runs, entities, and edges."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import case, delete, func, or_, select, text
from sqlalchemy.orm import Session, aliased

from app.models.document import DocumentVersion
from app.models.oske import (
    CodeAnalysisRun,
    CodeAnalysisStatus,
    CodeEntity,
    CodeRelationship,
    RepositorySnapshot,
    RepositorySnapshotFile,
    RepositorySnapshotStatus,
)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True, slots=True)
class SnapshotManifestEntryInput:
    """Verified file-to-DocumentVersion tuple persisted into a RepositorySnapshot manifest."""

    document_id: uuid.UUID
    document_version_id: uuid.UUID
    file_path: str
    git_blob_sha: str | None
    language: str | None


@dataclass(frozen=True, slots=True)
class LatestBranchSnapshotInfo:
    """Deterministic newest snapshot record for a repository branch regardless of status."""

    snapshot_id: uuid.UUID
    branch_name: str | None
    commit_sha: str
    tree_sha: str
    status: str
    created_at: datetime
    snapshot: RepositorySnapshot


class OSKERepository:
    """Strict tenant-scoped persistence and graph query repository for OSKE records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    # ------------------------------------------------------------------
    # RepositorySnapshot & Manifest
    # ------------------------------------------------------------------

    def get_snapshot_by_id(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        snapshot_id: uuid.UUID,
    ) -> RepositorySnapshot | None:
        """Fetch a RepositorySnapshot scoped by org, project, repository, and ID."""
        stmt = select(RepositorySnapshot).where(
            RepositorySnapshot.organization_id == organization_id,
            RepositorySnapshot.project_id == project_id,
            RepositorySnapshot.repository_id == repository_id,
            RepositorySnapshot.id == snapshot_id,
        )
        return self._db.scalar(stmt)

    def get_snapshot_by_commit(
        self,
        organization_id: uuid.UUID,
        repository_id: uuid.UUID,
        commit_sha: str,
        *,
        tree_sha: str | None = None,
        branch_name: str | None = None,
        status: RepositorySnapshotStatus | None = None,
    ) -> RepositorySnapshot | None:
        """Find a snapshot matching repository, commit/tree SHA, and optional branch."""
        stmt = select(RepositorySnapshot).where(
            RepositorySnapshot.organization_id == organization_id,
            RepositorySnapshot.repository_id == repository_id,
            RepositorySnapshot.commit_sha == commit_sha,
        )
        if tree_sha is not None:
            stmt = stmt.where(RepositorySnapshot.tree_sha == tree_sha)
        if branch_name is not None:
            stmt = stmt.where(RepositorySnapshot.branch_name == branch_name.strip())
        if status is not None:
            stmt = stmt.where(RepositorySnapshot.status == status.value)
        stmt = stmt.order_by(
            RepositorySnapshot.created_at.desc(), RepositorySnapshot.id.desc()
        ).limit(1)
        return self._db.scalar(stmt)

    def get_latest_snapshot(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        branch_name: str | None = None,
        status: RepositorySnapshotStatus | None = None,
        for_update: bool = False,
    ) -> RepositorySnapshot | None:
        """Return newest snapshot for a repository, optionally scoped by branch and status."""
        stmt = select(RepositorySnapshot).where(
            RepositorySnapshot.organization_id == organization_id,
            RepositorySnapshot.project_id == project_id,
            RepositorySnapshot.repository_id == repository_id,
        )
        if branch_name is not None:
            stmt = stmt.where(RepositorySnapshot.branch_name == branch_name.strip())
        if status is not None:
            stmt = stmt.where(RepositorySnapshot.status == status.value)
        stmt = stmt.order_by(RepositorySnapshot.created_at.desc(), RepositorySnapshot.id.desc())
        if for_update:
            stmt = stmt.with_for_update()
        return self._db.scalar(stmt.limit(1))

    def get_latest_snapshot_for_branch(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        branch_name: str,
        *,
        for_update: bool = False,
    ) -> LatestBranchSnapshotInfo | None:
        """Return newest snapshot for exact branch regardless of COMPLETE/INCOMPLETE status."""
        snapshot = self.get_latest_snapshot(
            organization_id,
            project_id,
            repository_id,
            branch_name=branch_name,
            status=None,
            for_update=for_update,
        )
        if snapshot is None:
            return None
        return LatestBranchSnapshotInfo(
            snapshot_id=snapshot.id,
            branch_name=snapshot.branch_name,
            commit_sha=snapshot.commit_sha,
            tree_sha=snapshot.tree_sha,
            status=snapshot.status,
            created_at=snapshot.created_at,
            snapshot=snapshot,
        )

    def list_snapshots(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[RepositorySnapshot], int]:
        """List immutable snapshots newest-first alongside total count."""
        conditions = [
            RepositorySnapshot.organization_id == organization_id,
            RepositorySnapshot.project_id == project_id,
            RepositorySnapshot.repository_id == repository_id,
        ]
        total = int(
            self._db.scalar(select(func.count(RepositorySnapshot.id)).where(*conditions)) or 0
        )
        items = list(
            self._db.scalars(
                select(RepositorySnapshot)
                .where(*conditions)
                .order_by(RepositorySnapshot.created_at.desc(), RepositorySnapshot.id.desc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return items, total

    def record_snapshot_with_manifest(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        commit_sha: str,
        tree_sha: str,
        status: RepositorySnapshotStatus,
        expected_file_count: int,
        manifest_entries: list[SnapshotManifestEntryInput],
        branch_name: str | None = None,
        metadata_json: dict[str, Any] | None = None,
    ) -> RepositorySnapshot:
        """Persist or finalize an immutable commit/tree/branch snapshot and its manifest files."""
        norm_branch: str | None = None
        if branch_name is not None:
            norm_branch = branch_name.strip()
            if not norm_branch:
                raise ValueError("branch_name cannot be empty when explicitly provided.")

        branch_filter = (
            RepositorySnapshot.branch_name == norm_branch
            if norm_branch is not None
            else RepositorySnapshot.branch_name.is_(None)
        )
        existing = self._db.scalar(
            select(RepositorySnapshot)
            .where(
                RepositorySnapshot.organization_id == organization_id,
                RepositorySnapshot.repository_id == repository_id,
                RepositorySnapshot.commit_sha == commit_sha,
                RepositorySnapshot.tree_sha == tree_sha,
                branch_filter,
            )
            .with_for_update()
        )
        if existing is not None:
            has_runs = (
                self._db.scalar(
                    select(CodeAnalysisRun.id)
                    .where(
                        CodeAnalysisRun.organization_id == organization_id,
                        CodeAnalysisRun.snapshot_id == existing.id,
                    )
                    .limit(1)
                )
                is not None
            )
            if existing.status == RepositorySnapshotStatus.COMPLETE.value or has_runs:
                # Historical completed or analyzed snapshots stay immutable.
                return existing

            # Refresh incomplete unanalyzed snapshot manifest cleanly.
            self._db.execute(
                delete(RepositorySnapshotFile).where(
                    RepositorySnapshotFile.organization_id == organization_id,
                    RepositorySnapshotFile.snapshot_id == existing.id,
                )
            )
            self._db.flush()
            existing.status = status.value
            existing.file_count = len(manifest_entries)
            existing.expected_file_count = expected_file_count
            if metadata_json is not None:
                existing.metadata_json = metadata_json
            snapshot = existing
        else:
            snapshot = RepositorySnapshot(
                organization_id=organization_id,
                project_id=project_id,
                repository_id=repository_id,
                branch_name=norm_branch,
                commit_sha=commit_sha,
                tree_sha=tree_sha,
                status=status.value,
                file_count=len(manifest_entries),
                expected_file_count=expected_file_count,
                metadata_json=metadata_json or {},
            )
            self._db.add(snapshot)
            self._db.flush()

        seen_versions: set[uuid.UUID] = set()
        for entry in manifest_entries:
            # One unique DocumentVersion per file in the manifest; guard defensive duplicates.
            if entry.document_version_id in seen_versions:
                continue
            seen_versions.add(entry.document_version_id)
            self._db.add(
                RepositorySnapshotFile(
                    organization_id=organization_id,
                    project_id=project_id,
                    repository_id=repository_id,
                    snapshot_id=snapshot.id,
                    document_id=entry.document_id,
                    document_version_id=entry.document_version_id,
                    file_path=entry.file_path,
                    git_blob_sha=entry.git_blob_sha,
                    language=entry.language,
                )
            )
        self._db.flush()
        return snapshot

    def list_snapshot_manifest_with_versions(
        self,
        organization_id: uuid.UUID,
        snapshot_id: uuid.UUID,
    ) -> list[tuple[RepositorySnapshotFile, DocumentVersion]]:
        """Load ordered verified `(RepositorySnapshotFile, DocumentVersion)` entries."""
        stmt = (
            select(RepositorySnapshotFile, DocumentVersion)
            .join(
                DocumentVersion,
                (DocumentVersion.organization_id == RepositorySnapshotFile.organization_id)
                & (DocumentVersion.id == RepositorySnapshotFile.document_version_id),
            )
            .where(
                RepositorySnapshotFile.organization_id == organization_id,
                RepositorySnapshotFile.snapshot_id == snapshot_id,
            )
            .order_by(RepositorySnapshotFile.file_path.asc())
        )
        return [(row[0], row[1]) for row in self._db.execute(stmt).all()]

    # ------------------------------------------------------------------
    # CodeAnalysisRun
    # ------------------------------------------------------------------

    def get_run_by_id(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> CodeAnalysisRun | None:
        """Fetch an analysis run strictly scoped by tenant, project, and repository."""
        stmt = select(CodeAnalysisRun).where(
            CodeAnalysisRun.organization_id == organization_id,
            CodeAnalysisRun.project_id == project_id,
            CodeAnalysisRun.repository_id == repository_id,
            CodeAnalysisRun.id == run_id,
        )
        return self._db.scalar(stmt)

    def get_matching_completed_run(
        self,
        organization_id: uuid.UUID,
        snapshot_id: uuid.UUID,
        *,
        parser_version: str,
        grammar_fingerprint: str,
    ) -> CodeAnalysisRun | None:
        """Return newest completed/partial run for exact snapshot + parser + grammar."""
        stmt = (
            select(CodeAnalysisRun)
            .where(
                CodeAnalysisRun.organization_id == organization_id,
                CodeAnalysisRun.snapshot_id == snapshot_id,
                CodeAnalysisRun.parser_version == parser_version,
                CodeAnalysisRun.grammar_fingerprint == grammar_fingerprint,
                CodeAnalysisRun.status.in_(
                    [CodeAnalysisStatus.COMPLETED.value, CodeAnalysisStatus.PARTIAL.value]
                ),
            )
            .order_by(CodeAnalysisRun.created_at.desc(), CodeAnalysisRun.id.desc())
            .limit(1)
        )
        return self._db.scalar(stmt)

    def get_latest_completed_run(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        snapshot_id: uuid.UUID | None = None,
    ) -> CodeAnalysisRun | None:
        """Return newest completed/partial analysis run for a repository or specific snapshot."""
        stmt = select(CodeAnalysisRun).where(
            CodeAnalysisRun.organization_id == organization_id,
            CodeAnalysisRun.project_id == project_id,
            CodeAnalysisRun.repository_id == repository_id,
            CodeAnalysisRun.status.in_(
                [CodeAnalysisStatus.COMPLETED.value, CodeAnalysisStatus.PARTIAL.value]
            ),
        )
        if snapshot_id is not None:
            stmt = stmt.where(CodeAnalysisRun.snapshot_id == snapshot_id)
        completed_first = case(
            (CodeAnalysisRun.status == CodeAnalysisStatus.COMPLETED.value, 0),
            else_=1,
        )
        stmt = stmt.order_by(
            completed_first.asc(),
            CodeAnalysisRun.completed_at.desc().nullslast(),
            CodeAnalysisRun.created_at.desc(),
            CodeAnalysisRun.id.desc(),
        )
        return self._db.scalar(stmt.limit(1))

    def list_runs(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        *,
        snapshot_id: uuid.UUID | None = None,
        status: CodeAnalysisStatus | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[CodeAnalysisRun], int]:
        """List code analysis runs newest-first alongside total count."""
        conditions = [
            CodeAnalysisRun.organization_id == organization_id,
            CodeAnalysisRun.project_id == project_id,
            CodeAnalysisRun.repository_id == repository_id,
        ]
        if snapshot_id is not None:
            conditions.append(CodeAnalysisRun.snapshot_id == snapshot_id)
        if status is not None:
            conditions.append(CodeAnalysisRun.status == status.value)

        total = int(self._db.scalar(select(func.count(CodeAnalysisRun.id)).where(*conditions)) or 0)
        items = list(
            self._db.scalars(
                select(CodeAnalysisRun)
                .where(*conditions)
                .order_by(CodeAnalysisRun.created_at.desc(), CodeAnalysisRun.id.desc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return items, total

    def create_analysis_run(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        snapshot_id: uuid.UUID,
        parser_version: str,
        grammar_fingerprint: str,
        started_at: datetime,
    ) -> CodeAnalysisRun:
        """Insert a running CodeAnalysisRun generation for a verified RepositorySnapshot."""
        run = CodeAnalysisRun(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            snapshot_id=snapshot_id,
            parser_version=parser_version,
            grammar_fingerprint=grammar_fingerprint,
            analysis_key=f"{snapshot_id}:{parser_version}:{uuid.uuid4().hex[:12]}",
            status=CodeAnalysisStatus.RUNNING.value,
            started_at=started_at,
        )
        self._db.add(run)
        self._db.flush()
        return run

    # ------------------------------------------------------------------
    # CodeEntity & CodeRelationship
    # ------------------------------------------------------------------

    def persist_entities_and_relationships(
        self,
        *,
        entities: list[CodeEntity],
        relationships: list[CodeRelationship],
    ) -> None:
        """Persist topological parent-first entities and resolved relationships cleanly."""
        if entities:
            self._db.add_all(entities)
            self._db.flush()
        if relationships:
            self._db.add_all(relationships)
            self._db.flush()

    def list_entities(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        analysis_run_id: uuid.UUID,
        *,
        entity_type: str | None = None,
        language: str | None = None,
        path_prefix: str | None = None,
        parent_entity_id: uuid.UUID | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[CodeEntity], int]:
        """List code entities within one verified analysis run with bounded filtering."""
        conditions = [
            CodeEntity.organization_id == organization_id,
            CodeEntity.project_id == project_id,
            CodeEntity.repository_id == repository_id,
            CodeEntity.analysis_run_id == analysis_run_id,
        ]
        if entity_type:
            conditions.append(CodeEntity.entity_type == entity_type)
        if language:
            conditions.append(CodeEntity.language == language)
        if path_prefix:
            escaped = _escape_like(path_prefix.strip())
            conditions.append(CodeEntity.path.ilike(f"{escaped}%", escape="\\"))
        if parent_entity_id is not None:
            conditions.append(CodeEntity.parent_entity_id == parent_entity_id)
        if search:
            term = f"%{_escape_like(search.strip())}%"
            conditions.append(
                or_(
                    CodeEntity.name.ilike(term, escape="\\"),
                    CodeEntity.qualified_name.ilike(term, escape="\\"),
                    CodeEntity.path.ilike(term, escape="\\"),
                )
            )

        total = int(self._db.scalar(select(func.count(CodeEntity.id)).where(*conditions)) or 0)
        items = list(
            self._db.scalars(
                select(CodeEntity)
                .where(*conditions)
                .order_by(
                    CodeEntity.path.asc(),
                    CodeEntity.start_line.asc().nullsfirst(),
                    CodeEntity.qualified_name.asc(),
                    CodeEntity.id.asc(),
                )
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return items, total

    def get_entity(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        entity_id: uuid.UUID,
    ) -> CodeEntity | None:
        """Fetch one CodeEntity strictly scoped to org, project, and repository."""
        stmt = select(CodeEntity).where(
            CodeEntity.organization_id == organization_id,
            CodeEntity.project_id == project_id,
            CodeEntity.repository_id == repository_id,
            CodeEntity.id == entity_id,
        )
        return self._db.scalar(stmt)

    def get_entity_ancestors(
        self,
        organization_id: uuid.UUID,
        analysis_run_id: uuid.UUID,
        entity_id: uuid.UUID,
        *,
        max_depth: int = 32,
    ) -> list[CodeEntity]:
        """Return ordered `[root -> ... -> immediate parent]` lineage using recursive CTE."""
        cte_sql = text(
            """
            WITH RECURSIVE lineage AS (
                SELECT id, parent_entity_id, 0 AS depth
                FROM code_entities
                WHERE organization_id = :org_id
                  AND analysis_run_id = :run_id
                  AND id = :entity_id
                UNION ALL
                SELECT parent.id, parent.parent_entity_id, l.depth + 1
                FROM code_entities parent
                JOIN lineage l ON parent.id = l.parent_entity_id
                WHERE parent.organization_id = :org_id
                  AND parent.analysis_run_id = :run_id
                  AND l.depth < :max_depth
            )
            SELECT id FROM lineage WHERE depth > 0 ORDER BY depth DESC
            """
        )
        ancestor_ids = list(
            self._db.scalars(
                cte_sql,
                {
                    "org_id": organization_id,
                    "run_id": analysis_run_id,
                    "entity_id": entity_id,
                    "max_depth": max_depth,
                },
            ).all()
        )
        if not ancestor_ids:
            return []
        entities = {
            e.id: e
            for e in self._db.scalars(
                select(CodeEntity).where(
                    CodeEntity.organization_id == organization_id,
                    CodeEntity.analysis_run_id == analysis_run_id,
                    CodeEntity.id.in_(ancestor_ids),
                )
            ).all()
        }
        return [entities[aid] for aid in ancestor_ids if aid in entities]

    def list_entity_children(
        self,
        organization_id: uuid.UUID,
        analysis_run_id: uuid.UUID,
        parent_entity_id: uuid.UUID,
        *,
        limit: int = 100,
    ) -> list[CodeEntity]:
        """Return direct child structural entities for one parent node."""
        stmt = (
            select(CodeEntity)
            .where(
                CodeEntity.organization_id == organization_id,
                CodeEntity.analysis_run_id == analysis_run_id,
                CodeEntity.parent_entity_id == parent_entity_id,
            )
            .order_by(
                CodeEntity.start_line.asc().nullsfirst(),
                CodeEntity.name.asc(),
                CodeEntity.id.asc(),
            )
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

    def list_entity_relationships(
        self,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        repository_id: uuid.UUID,
        analysis_run_id: uuid.UUID,
        entity_id: uuid.UUID,
        *,
        direction: str = "both",
        relationship_type: str | None = None,
        resolution_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[tuple[CodeRelationship, CodeEntity, CodeEntity | None]], int]:
        """List directed relationships for an entity alongside source/target summaries."""
        src_alias = aliased(CodeEntity)
        tgt_alias = aliased(CodeEntity)

        conditions = [
            CodeRelationship.organization_id == organization_id,
            CodeRelationship.project_id == project_id,
            CodeRelationship.repository_id == repository_id,
            CodeRelationship.analysis_run_id == analysis_run_id,
        ]
        if direction == "outgoing":
            conditions.append(CodeRelationship.source_entity_id == entity_id)
        elif direction == "incoming":
            conditions.append(CodeRelationship.target_entity_id == entity_id)
        else:
            conditions.append(
                or_(
                    CodeRelationship.source_entity_id == entity_id,
                    CodeRelationship.target_entity_id == entity_id,
                )
            )
        if relationship_type:
            conditions.append(CodeRelationship.relationship_type == relationship_type)
        if resolution_status:
            conditions.append(CodeRelationship.resolution_status == resolution_status)

        total = int(
            self._db.scalar(select(func.count(CodeRelationship.id)).where(*conditions)) or 0
        )
        stmt = (
            select(CodeRelationship, src_alias, tgt_alias)
            .join(
                src_alias,
                (src_alias.organization_id == CodeRelationship.organization_id)
                & (src_alias.analysis_run_id == CodeRelationship.analysis_run_id)
                & (src_alias.id == CodeRelationship.source_entity_id),
            )
            .outerjoin(
                tgt_alias,
                (tgt_alias.organization_id == CodeRelationship.organization_id)
                & (tgt_alias.analysis_run_id == CodeRelationship.analysis_run_id)
                & (tgt_alias.id == CodeRelationship.target_entity_id),
            )
            .where(*conditions)
            .order_by(
                CodeRelationship.relationship_type.asc(),
                CodeRelationship.start_line.asc().nullsfirst(),
                CodeRelationship.id.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        rows = [(r[0], r[1], r[2]) for r in self._db.execute(stmt).all()]
        return rows, total

    def get_run_summary_counts(
        self,
        organization_id: uuid.UUID,
        analysis_run_id: uuid.UUID,
    ) -> dict[str, Any]:
        """Compute aggregate counts by entity type, language, and relationship resolution."""
        entity_type_rows = self._db.execute(
            select(CodeEntity.entity_type, func.count(CodeEntity.id))
            .where(
                CodeEntity.organization_id == organization_id,
                CodeEntity.analysis_run_id == analysis_run_id,
            )
            .group_by(CodeEntity.entity_type)
        ).all()
        language_rows = self._db.execute(
            select(CodeEntity.language, func.count(CodeEntity.id))
            .where(
                CodeEntity.organization_id == organization_id,
                CodeEntity.analysis_run_id == analysis_run_id,
                CodeEntity.language.is_not(None),
            )
            .group_by(CodeEntity.language)
        ).all()
        rel_type_rows = self._db.execute(
            select(CodeRelationship.relationship_type, func.count(CodeRelationship.id))
            .where(
                CodeRelationship.organization_id == organization_id,
                CodeRelationship.analysis_run_id == analysis_run_id,
            )
            .group_by(CodeRelationship.relationship_type)
        ).all()
        res_status_rows = self._db.execute(
            select(CodeRelationship.resolution_status, func.count(CodeRelationship.id))
            .where(
                CodeRelationship.organization_id == organization_id,
                CodeRelationship.analysis_run_id == analysis_run_id,
            )
            .group_by(CodeRelationship.resolution_status)
        ).all()
        provenance_rows = self._db.execute(
            select(CodeRelationship.resolution_provenance, func.count(CodeRelationship.id))
            .where(
                CodeRelationship.organization_id == organization_id,
                CodeRelationship.analysis_run_id == analysis_run_id,
            )
            .group_by(CodeRelationship.resolution_provenance)
        ).all()
        return {
            "entity_counts_by_type": {str(r[0]): int(r[1]) for r in entity_type_rows},
            "entity_counts_by_language": {str(r[0]): int(r[1]) for r in language_rows},
            "relationship_counts_by_type": {str(r[0]): int(r[1]) for r in rel_type_rows},
            "relationship_counts_by_status": {str(r[0]): int(r[1]) for r in res_status_rows},
            "relationship_counts_by_provenance": {str(r[0]): int(r[1]) for r in provenance_rows},
        }
