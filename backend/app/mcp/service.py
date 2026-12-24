"""Application service powering OpsPilot's read-only project-scoped MCP server."""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.rag.embeddings import EmbeddingProvider
from app.ai.retrieval.models import RetrievalValidationError
from app.core.config import Settings
from app.mcp.auth import MCPAccessContext, MCPAuthError, MCPScopeError, authenticate_mcp_request
from app.mcp.schemas import (
    UNTRUSTED_CONTENT_NOTICE,
    MCPCitationItem,
    MCPCodeEntityOutput,
    MCPCodeEntitySummary,
    MCPCodeRelationshipItem,
    MCPEntityRelationshipsOutput,
    MCPEvidenceItem,
    MCPFindingItem,
    MCPInvestigationListOutput,
    MCPInvestigationReportOutput,
    MCPInvestigationSummaryItem,
    MCPSearchCodeEntitiesOutput,
    MCPSearchKnowledgeOutput,
    MCPSearchResultItem,
    MCPSnapshotItem,
    MCPSnapshotListOutput,
)
from app.models.oske import CodeEntity, CodeEntityType, RepositorySnapshot
from app.repositories.investigation_repository import InvestigationRepository
from app.repositories.oske_repository import OSKERepository
from app.repositories.repository_repository import RepositoryRepository
from app.services.code_analysis_service import (
    CodeAnalysisService,
    OSKEEntityNotFoundError,
    OSKERepositoryNotFoundError,
    OSKERunNotFoundError,
    OSKESnapshotNotFoundError,
)
from app.services.investigation_service import (
    InvestigationConflictError,
    InvestigationNotFoundError,
    InvestigationService,
)
from app.services.retrieval_service import RetrievalService


class MCPToolExecutionError(Exception):
    """Sanitized operational error surfaced cleanly through MCP tool responses."""


_SUPPORT_SORT_ORDER: dict[str, int] = {
    "supported": 0,
    "partially_supported": 1,
    "unsupported": 2,
    "contradicted": 3,
}


def _truncate_text(value: str, limit: int) -> tuple[str, bool]:
    if len(value) <= limit:
        return value, False
    return value[: max(0, limit - 3)].rstrip() + "...", True


def _parse_uuid(raw: str | uuid.UUID | None, *, field_name: str) -> uuid.UUID | None:
    if raw is None:
        return None
    if isinstance(raw, uuid.UUID):
        return raw
    try:
        return uuid.UUID(str(raw).strip())
    except ValueError as exc:
        raise MCPToolExecutionError(f"Invalid UUID format for '{field_name}'.") from exc


def _to_entity_summary(entity: CodeEntity) -> MCPCodeEntitySummary:
    return MCPCodeEntitySummary(
        id=entity.id,
        repository_id=entity.repository_id,
        snapshot_id=entity.snapshot_id,
        analysis_run_id=entity.analysis_run_id,
        entity_type=entity.entity_type,
        name=entity.name,
        qualified_name=entity.qualified_name,
        file_path=entity.path,
        language=entity.language,
        start_line=entity.start_line,
        end_line=entity.end_line,
        signature=entity.signature,
    )


class OpsPilotMCPService:
    """Executes strictly read-only, project-scoped MCP queries reusing OpsPilot services."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
        token_supplier: Callable[[], str],
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._token_supplier = token_supplier
        self._embedding_provider = embedding_provider

    def _run_authenticated[T](
        self,
        *,
        required_scope: str,
        requested_project_id: uuid.UUID | None,
        handler: Callable[[Session, MCPAccessContext], T],
    ) -> T:
        raw_token = self._token_supplier()
        with self._session_factory() as db:
            try:
                ctx = authenticate_mcp_request(
                    db,
                    raw_token,
                    required_scope=required_scope,
                    requested_project_id=requested_project_id,
                    record_usage=True,
                )
                db.commit()
            except (MCPAuthError, MCPScopeError):
                db.rollback()
                raise

            try:
                result = handler(db, ctx)
                db.rollback()
                return result
            except (MCPAuthError, MCPScopeError, MCPToolExecutionError):
                db.rollback()
                raise
            except Exception:
                db.rollback()
                raise

    def _resolve_entity_in_project(
        self,
        db: Session,
        ctx: MCPAccessContext,
        entity_id: uuid.UUID,
        repository_id: uuid.UUID | None = None,
    ) -> CodeEntity:
        stmt = select(CodeEntity).where(
            CodeEntity.organization_id == ctx.organization.id,
            CodeEntity.project_id == ctx.project.id,
            CodeEntity.id == entity_id,
        )
        if repository_id is not None:
            stmt = stmt.where(CodeEntity.repository_id == repository_id)
        entity = db.scalar(stmt)
        if entity is None:
            raise MCPToolExecutionError("Code entity not found in this project.")
        return entity

    def search_project_knowledge(
        self,
        *,
        query: str,
        project_id: str | None = None,
        repository_id: str | None = None,
        snapshot_id: str | None = None,
        source_scope: Literal["all", "code", "docs"] = "all",
        language: str | None = None,
        path_prefix: str | None = None,
        limit: int = 8,
    ) -> MCPSearchKnowledgeOutput:
        clean_query = " ".join(query.split())
        if len(clean_query) < 2 or len(clean_query) > 500:
            raise MCPToolExecutionError("Query must be between 2 and 500 characters.")
        if limit < 1 or limit > self._settings.mcp_max_search_limit:
            raise MCPToolExecutionError(
                f"Search limit must be between 1 and {self._settings.mcp_max_search_limit}."
            )
        req_proj = _parse_uuid(project_id, field_name="project_id")
        repo_uuid = _parse_uuid(repository_id, field_name="repository_id")
        snap_uuid = _parse_uuid(snapshot_id, field_name="snapshot_id")

        def _op(db: Session, ctx: MCPAccessContext) -> MCPSearchKnowledgeOutput:
            retrieval = RetrievalService(
                db,
                settings=self._settings,
                embedding_provider=self._embedding_provider,
            )
            try:
                res = retrieval.search_project_knowledge(
                    ctx.organization,
                    ctx.project.id,
                    query=clean_query,
                    limit=limit,
                    repository_id=repo_uuid,
                    snapshot_id=snap_uuid,
                    source_scope=source_scope,
                    language=language.strip() if language else None,
                    path_prefix=path_prefix.strip() if path_prefix else None,
                )
            except RetrievalValidationError as exc:
                raise MCPToolExecutionError(str(exc)) from exc
            except Exception as exc:
                raise MCPToolExecutionError(str(exc)) from exc

            items: list[MCPSearchResultItem] = []
            max_chars = self._settings.mcp_max_snippet_chars
            for idx, ev in enumerate(res.evidence[:limit], start=1):
                snippet, truncated = _truncate_text(ev.content, max_chars)
                lanes: list[str] = []
                if ev.dense_rank is not None:
                    lanes.append("dense")
                if ev.lexical_rank is not None:
                    lanes.append("lexical")
                if ev.structural_rank is not None:
                    lanes.append("structural")
                items.append(
                    MCPSearchResultItem(
                        evidence_ref=f"E{idx}",
                        chunk_id=ev.chunk_id,
                        document_id=ev.document_id,
                        document_version_id=ev.document_version_id,
                        repository_id=ev.repository_id,
                        repository_snapshot_id=ev.repository_snapshot_id,
                        file_path=ev.file_path,
                        source_type=ev.source_type,
                        language=ev.language,
                        start_line=ev.start_line,
                        end_line=ev.end_line,
                        commit_sha=ev.commit_sha,
                        document_version_commit_sha=ev.document_version_commit_sha,
                        git_blob_sha=ev.git_blob_sha,
                        section_heading=ev.section_path,
                        rrf_score=round(ev.rrf_score, 6),
                        retrieval_lanes=lanes,
                        snippet=snippet,
                        snippet_truncated=truncated,
                    )
                )

            return MCPSearchKnowledgeOutput(
                organization_id=ctx.organization.id,
                project_id=ctx.project.id,
                project_slug=ctx.project.slug,
                query=clean_query,
                source_scope=source_scope,
                total=len(items),
                lane_statuses={str(lr.lane): str(lr.status) for lr in res.lane_results},
                warnings=list(res.warnings),
                results=items,
            )

        return self._run_authenticated(
            required_scope="knowledge:read",
            requested_project_id=req_proj,
            handler=_op,
        )

    def search_code_entities(
        self,
        *,
        project_id: str | None = None,
        repository_id: str | None = None,
        snapshot_id: str | None = None,
        query: str | None = None,
        entity_type: str | None = None,
        language: str | None = None,
        path_prefix: str | None = None,
        limit: int = 10,
    ) -> MCPSearchCodeEntitiesOutput:
        if limit < 1 or limit > self._settings.mcp_max_search_limit:
            raise MCPToolExecutionError(
                f"Entity limit must be between 1 and {self._settings.mcp_max_search_limit}."
            )
        if query is not None and len(query.strip()) > 120:
            raise MCPToolExecutionError("Entity query must not exceed 120 characters.")
        if entity_type is not None:
            valid_types = {e.value for e in CodeEntityType}
            if entity_type not in valid_types:
                raise MCPToolExecutionError(f"Unsupported entity_type '{entity_type}'.")

        req_proj = _parse_uuid(project_id, field_name="project_id")
        repo_uuid = _parse_uuid(repository_id, field_name="repository_id")
        snap_uuid = _parse_uuid(snapshot_id, field_name="snapshot_id")

        def _op(db: Session, ctx: MCPAccessContext) -> MCPSearchCodeEntitiesOutput:
            repos_repo = RepositoryRepository(db)
            analysis_service = CodeAnalysisService(db, settings=self._settings)
            if repo_uuid is not None:
                repo = repos_repo.get_by_project_and_id(
                    ctx.organization.id, ctx.project.id, repo_uuid
                )
                if repo is None:
                    raise MCPToolExecutionError("Repository not found in this project.")
                target_repos = [repo]
            else:
                target_repos = repos_repo.list_by_project(ctx.organization.id, ctx.project.id)

            warnings: list[str] = []
            collected: list[MCPCodeEntitySummary] = []
            total_matches = 0

            for repo in target_repos:
                try:
                    _run, items, total = analysis_service.list_entities(
                        ctx.organization,
                        ctx.project.id,
                        repo.id,
                        snapshot_id=snap_uuid if repo_uuid is not None else None,
                        entity_type=entity_type,
                        language=language.strip() if language else None,
                        path_prefix=path_prefix.strip() if path_prefix else None,
                        search=query.strip() if query else None,
                        limit=limit,
                        offset=0,
                    )
                except OSKESnapshotNotFoundError as exc:
                    raise MCPToolExecutionError(str(exc)) from exc
                except OSKERunNotFoundError:
                    warnings.append(
                        f"Repository '{repo.full_name}' has no completed OSKE analysis run yet."
                    )
                    continue

                total_matches += total
                for ent in items:
                    collected.append(_to_entity_summary(ent))

            collected.sort(
                key=lambda e: (e.file_path, e.start_line or 0, e.qualified_name, str(e.id))
            )
            return MCPSearchCodeEntitiesOutput(
                project_id=ctx.project.id,
                total=total_matches,
                warnings=warnings,
                items=collected[:limit],
            )

        return self._run_authenticated(
            required_scope="oske:read",
            requested_project_id=req_proj,
            handler=_op,
        )

    def get_code_entity(
        self,
        *,
        entity_id: str,
        project_id: str | None = None,
        repository_id: str | None = None,
    ) -> MCPCodeEntityOutput:
        req_proj = _parse_uuid(project_id, field_name="project_id")
        ent_uuid = _parse_uuid(entity_id, field_name="entity_id")
        repo_uuid = _parse_uuid(repository_id, field_name="repository_id")
        assert ent_uuid is not None

        def _op(db: Session, ctx: MCPAccessContext) -> MCPCodeEntityOutput:
            ent = self._resolve_entity_in_project(db, ctx, ent_uuid, repository_id=repo_uuid)
            analysis_service = CodeAnalysisService(db, settings=self._settings)
            try:
                entity, ancestors, children = analysis_service.get_entity_detail(
                    ctx.organization,
                    ctx.project.id,
                    ent.repository_id,
                    ent.id,
                )
            except (OSKERepositoryNotFoundError, OSKEEntityNotFoundError) as exc:
                raise MCPToolExecutionError(str(exc)) from exc

            repo = RepositoryRepository(db).get_by_project_and_id(
                ctx.organization.id, ctx.project.id, entity.repository_id
            )
            snap = OSKERepository(db).get_snapshot_by_id(
                ctx.organization.id,
                ctx.project.id,
                entity.repository_id,
                entity.snapshot_id,
            )
            docstring = (
                _truncate_text(entity.docstring, self._settings.mcp_max_snippet_chars)[0]
                if entity.docstring
                else None
            )
            return MCPCodeEntityOutput(
                id=entity.id,
                organization_id=entity.organization_id,
                project_id=entity.project_id,
                repository_id=entity.repository_id,
                repository_full_name=repo.full_name if repo is not None else None,
                snapshot_id=entity.snapshot_id,
                snapshot_commit_sha=snap.commit_sha if snap is not None else None,
                snapshot_status=snap.status if snap is not None else None,
                analysis_run_id=entity.analysis_run_id,
                entity_type=entity.entity_type,
                name=entity.name,
                qualified_name=entity.qualified_name,
                file_path=entity.path,
                language=entity.language,
                start_line=entity.start_line,
                end_line=entity.end_line,
                start_byte=entity.start_byte,
                end_byte=entity.end_byte,
                signature=entity.signature,
                docstring=docstring,
                ancestors=[_to_entity_summary(a) for a in ancestors[:20]],
                children=[_to_entity_summary(c) for c in children[:30]],
            )

        return self._run_authenticated(
            required_scope="oske:read",
            requested_project_id=req_proj,
            handler=_op,
        )

    def get_entity_relationships(
        self,
        *,
        entity_id: str,
        project_id: str | None = None,
        direction: Literal["outgoing", "incoming", "both"] = "both",
        depth: int = 1,
        relationship_type: str | None = None,
        resolution_status: str | None = None,
        limit: int = 20,
    ) -> MCPEntityRelationshipsOutput:
        if depth < 1 or depth > self._settings.mcp_max_graph_depth:
            raise MCPToolExecutionError(
                f"Traversal depth must be between 1 and {self._settings.mcp_max_graph_depth}."
            )
        if limit < 1 or limit > self._settings.mcp_max_list_limit:
            raise MCPToolExecutionError(
                f"Relationship limit must be between 1 and {self._settings.mcp_max_list_limit}."
            )
        req_proj = _parse_uuid(project_id, field_name="project_id")
        ent_uuid = _parse_uuid(entity_id, field_name="entity_id")
        assert ent_uuid is not None

        def _op(db: Session, ctx: MCPAccessContext) -> MCPEntityRelationshipsOutput:
            root = self._resolve_entity_in_project(db, ctx, ent_uuid)
            oske = OSKERepository(db)

            seen_edge_ids: set[uuid.UUID] = set()
            collected_edges: list[MCPCodeRelationshipItem] = []
            visited_nodes: set[uuid.UUID] = {root.id}
            frontier: deque[tuple[uuid.UUID, int]] = deque([(root.id, 1)])
            total_direct = 0

            while frontier and len(collected_edges) < limit:
                curr_id, curr_hop = frontier.popleft()
                remaining = limit - len(collected_edges)
                rows, total = oske.list_entity_relationships(
                    ctx.organization.id,
                    ctx.project.id,
                    root.repository_id,
                    root.analysis_run_id,
                    curr_id,
                    direction=direction,
                    relationship_type=relationship_type,
                    resolution_status=resolution_status,
                    limit=remaining,
                    offset=0,
                )
                if curr_id == root.id:
                    total_direct = total

                for rel, src_ent, tgt_ent in rows:
                    if rel.id in seen_edge_ids:
                        continue
                    seen_edge_ids.add(rel.id)
                    collected_edges.append(
                        MCPCodeRelationshipItem(
                            id=rel.id,
                            hop=curr_hop,
                            relationship_type=rel.relationship_type,
                            resolution_status=rel.resolution_status,  # type: ignore[arg-type]
                            resolution_provenance=rel.resolution_provenance,  # type: ignore[arg-type]
                            source_path=rel.source_path,
                            start_line=rel.start_line,
                            end_line=rel.end_line,
                            target_name=rel.target_name,
                            source_entity=_to_entity_summary(src_ent),
                            target_entity=(
                                _to_entity_summary(tgt_ent) if tgt_ent is not None else None
                            ),
                        )
                    )
                    if len(collected_edges) >= limit:
                        break
                    # Only expand hop 2 along verified resolved endpoints; never invent targets.
                    if curr_hop < depth and rel.resolution_status == "resolved":
                        for cand_id in (src_ent.id, tgt_ent.id if tgt_ent else None):
                            if cand_id is not None and cand_id not in visited_nodes:
                                visited_nodes.add(cand_id)
                                frontier.append((cand_id, curr_hop + 1))

            warnings: list[str] = []
            if len(collected_edges) >= limit and total_direct > len(collected_edges):
                warnings.append(
                    f"Output bounded at {limit} relationships out of {total_direct} direct matches."
                )

            return MCPEntityRelationshipsOutput(
                project_id=ctx.project.id,
                root_entity=_to_entity_summary(root),
                direction=direction,
                depth=depth,
                total_direct_relationships=total_direct,
                returned_edges=len(collected_edges),
                warnings=warnings,
                relationships=collected_edges,
            )

        return self._run_authenticated(
            required_scope="oske:read",
            requested_project_id=req_proj,
            handler=_op,
        )

    def list_repository_snapshots(
        self,
        *,
        project_id: str | None = None,
        repository_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> MCPSnapshotListOutput:
        if limit < 1 or limit > self._settings.mcp_max_list_limit:
            raise MCPToolExecutionError(
                f"Snapshot limit must be between 1 and {self._settings.mcp_max_list_limit}."
            )
        if offset < 0:
            raise MCPToolExecutionError("Offset must be non-negative.")

        req_proj = _parse_uuid(project_id, field_name="project_id")
        repo_uuid = _parse_uuid(repository_id, field_name="repository_id")

        def _op(db: Session, ctx: MCPAccessContext) -> MCPSnapshotListOutput:
            repos_repo = RepositoryRepository(db)
            analysis_service = CodeAnalysisService(db, settings=self._settings)

            if repo_uuid is not None:
                repo = repos_repo.get_by_project_and_id(
                    ctx.organization.id, ctx.project.id, repo_uuid
                )
                if repo is None:
                    raise MCPToolExecutionError("Repository not found in this project.")
                snaps, total = analysis_service.list_snapshots(
                    ctx.organization,
                    ctx.project.id,
                    repo.id,
                    limit=limit,
                    offset=offset,
                )
                items = [
                    MCPSnapshotItem(
                        id=s.id,
                        repository_id=s.repository_id,
                        repository_full_name=repo.full_name,
                        commit_sha=s.commit_sha,
                        tree_sha=s.tree_sha,
                        status=s.status,  # type: ignore[arg-type]
                        is_complete=(s.status == "complete"),
                        file_count=s.file_count,
                        expected_file_count=s.expected_file_count,
                        created_at=s.created_at,
                    )
                    for s in snaps
                ]
                return MCPSnapshotListOutput(project_id=ctx.project.id, total=total, items=items)

            repos = repos_repo.list_by_project(ctx.organization.id, ctx.project.id)
            repo_name_map = {r.id: r.full_name for r in repos}
            all_rows: list[RepositorySnapshot] = []
            total_all = 0
            for repo in repos:
                snaps, cnt = analysis_service.list_snapshots(
                    ctx.organization,
                    ctx.project.id,
                    repo.id,
                    limit=limit + offset,
                    offset=0,
                )
                all_rows.extend(snaps)
                total_all += cnt
            all_rows.sort(key=lambda s: (s.created_at, s.id), reverse=True)
            sliced = all_rows[offset : offset + limit]
            return MCPSnapshotListOutput(
                project_id=ctx.project.id,
                total=total_all,
                items=[
                    MCPSnapshotItem(
                        id=s.id,
                        repository_id=s.repository_id,
                        repository_full_name=repo_name_map.get(s.repository_id, ""),
                        commit_sha=s.commit_sha,
                        tree_sha=s.tree_sha,
                        status=s.status,  # type: ignore[arg-type]
                        is_complete=(s.status == "complete"),
                        file_count=s.file_count,
                        expected_file_count=s.expected_file_count,
                        created_at=s.created_at,
                    )
                    for s in sliced
                ],
            )

        return self._run_authenticated(
            required_scope="oske:read",
            requested_project_id=req_proj,
            handler=_op,
        )

    def list_investigations(
        self,
        *,
        project_id: str | None = None,
        status_filter: str | None = None,
        repository_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> MCPInvestigationListOutput:
        if limit < 1 or limit > self._settings.mcp_max_list_limit:
            raise MCPToolExecutionError(
                f"Investigation limit must be between 1 and {self._settings.mcp_max_list_limit}."
            )
        if offset < 0:
            raise MCPToolExecutionError("Offset must be non-negative.")

        req_proj = _parse_uuid(project_id, field_name="project_id")
        repo_uuid = _parse_uuid(repository_id, field_name="repository_id")

        def _op(db: Session, ctx: MCPAccessContext) -> MCPInvestigationListOutput:
            inv_service = InvestigationService(db, settings=self._settings)
            try:
                pairs, total = inv_service.list_investigations(
                    ctx.organization,
                    ctx.project.id,
                    status=status_filter,
                    repository_id=repo_uuid,
                    limit=limit,
                    offset=offset,
                )
            except Exception as exc:
                raise MCPToolExecutionError(str(exc)) from exc

            counts_map = InvestigationRepository(db).get_summary_counts(
                ctx.organization.id,
                ctx.project.id,
                [inv.id for inv, _ in pairs],
            )
            items = []
            for inv, _job in pairs:
                ev_cnt, f_cnt, sup_cnt, _stage = counts_map.get(inv.id, (0, 0, 0, None))
                items.append(
                    MCPInvestigationSummaryItem(
                        id=inv.id,
                        question=inv.question,
                        status=inv.status,
                        source_scope=inv.source_scope,
                        repository_id=inv.repository_id,
                        snapshot_id=inv.snapshot_id,
                        resolved_snapshot_id=inv.resolved_snapshot_id,
                        resolved_commit_sha=inv.resolved_commit_sha,
                        finding_count=f_cnt,
                        supported_finding_count=sup_cnt,
                        evidence_count=ev_cnt,
                        created_at=inv.created_at,
                        completed_at=inv.completed_at,
                    )
                )
            return MCPInvestigationListOutput(
                project_id=ctx.project.id,
                total=total,
                items=items,
            )

        return self._run_authenticated(
            required_scope="investigations:read",
            requested_project_id=req_proj,
            handler=_op,
        )

    def get_investigation_report(
        self,
        *,
        investigation_id: str,
        project_id: str | None = None,
    ) -> MCPInvestigationReportOutput:
        req_proj = _parse_uuid(project_id, field_name="project_id")
        inv_uuid = _parse_uuid(investigation_id, field_name="investigation_id")
        assert inv_uuid is not None

        def _op(db: Session, ctx: MCPAccessContext) -> MCPInvestigationReportOutput:
            inv_service = InvestigationService(db, settings=self._settings)
            try:
                inv, _job = inv_service.get_investigation_report(
                    ctx.organization,
                    ctx.project.id,
                    inv_uuid,
                )
            except (InvestigationNotFoundError, InvestigationConflictError) as exc:
                raise MCPToolExecutionError(str(exc)) from exc

            report_json = dict(inv.report_json or {})
            ordered_findings = sorted(
                inv.findings,
                key=lambda f: (
                    _SUPPORT_SORT_ORDER.get(f.support_status, 9),
                    f.finding_order,
                    str(f.id),
                ),
            )
            max_chars = self._settings.mcp_max_snippet_chars

            findings_out: list[MCPFindingItem] = []
            for f in ordered_findings:
                cites = [
                    MCPCitationItem(
                        evidence_ref=str(c.get("evidence_ref", "")),
                        file_path=str(c.get("file_path", "")),
                        source_type=str(c.get("source_type", "")),
                        start_line=int(c.get("start_line", 1)),
                        end_line=int(c.get("end_line", 1)),
                        commit_sha=c.get("commit_sha"),
                        repository_id=_parse_uuid(
                            c.get("repository_id"),
                            field_name="repository_id",
                        ),
                        repository_snapshot_id=_parse_uuid(
                            c.get("repository_snapshot_id"),
                            field_name="repository_snapshot_id",
                        ),
                        relevance_note=str(c.get("relevance_note", "")),
                    )
                    for c in list(f.citations_json or [])
                ]
                findings_out.append(
                    MCPFindingItem(
                        finding_order=f.finding_order,
                        title=f.title,
                        finding_type=f.finding_type,
                        support_status=f.support_status,  # type: ignore[arg-type]
                        severity=f.severity,
                        confidence_score=float(f.confidence_score),
                        statement=f.statement,
                        observed_facts=list(f.observed_facts_json or []),
                        inferred_explanations=list(f.inferred_explanations_json or []),
                        verification_notes=f.verification_notes,
                        citations=cites,
                    )
                )

            evidence_out: list[MCPEvidenceItem] = []
            for ev in sorted(inv.evidence_items, key=lambda e: (e.evidence_ref, str(e.id))):
                excerpt, trunc = _truncate_text(ev.excerpt, max_chars)
                evidence_out.append(
                    MCPEvidenceItem(
                        evidence_ref=ev.evidence_ref,
                        file_path=ev.file_path,
                        source_type=ev.source_type,
                        language=ev.language,
                        start_line=ev.start_line,
                        end_line=ev.end_line,
                        commit_sha=ev.commit_sha,
                        git_blob_sha=ev.git_blob_sha,
                        repository_id=ev.repository_id,
                        repository_snapshot_id=ev.repository_snapshot_id,
                        rrf_score=float(ev.rrf_score),
                        retrieval_lanes=list(ev.retrieval_lanes_json or []),
                        excerpt=excerpt,
                        excerpt_truncated=trunc,
                    )
                )

            return MCPInvestigationReportOutput(
                investigation_id=inv.id,
                project_id=inv.project_id,
                question=inv.question,
                status=inv.status,
                source_scope=inv.source_scope,
                repository_id=inv.repository_id,
                resolved_snapshot_id=inv.resolved_snapshot_id,
                resolved_commit_sha=inv.resolved_commit_sha,
                executive_summary=str(report_json.get("executive_summary", "")),
                findings=findings_out,
                evidence=evidence_out,
                uncertainties=list(inv.uncertainties_json or []),
                warnings=list(inv.warnings_json or []),
                created_at=inv.created_at,
                completed_at=inv.completed_at,
            )

        return self._run_authenticated(
            required_scope="investigations:read",
            requested_project_id=req_proj,
            handler=_op,
        )

    def get_project_overview_resource(self) -> dict[str, Any]:
        """Return bounded project overview metadata as a JSON-serializable MCP resource payload."""

        def _op(db: Session, ctx: MCPAccessContext) -> dict[str, Any]:
            repos = RepositoryRepository(db).list_by_project(ctx.organization.id, ctx.project.id)
            inv_service = InvestigationService(db, settings=self._settings)
            inv_pairs, inv_total = inv_service.list_investigations(
                ctx.organization, ctx.project.id, limit=5, offset=0
            )
            return {
                "untrusted_content_notice": UNTRUSTED_CONTENT_NOTICE,
                "organization": {
                    "id": str(ctx.organization.id),
                    "name": ctx.organization.name,
                    "slug": ctx.organization.slug,
                },
                "project": {
                    "id": str(ctx.project.id),
                    "name": ctx.project.name,
                    "slug": ctx.project.slug,
                    "status": ctx.project.status,
                    "description": ctx.project.description,
                },
                "repositories": [
                    {
                        "id": str(r.id),
                        "full_name": r.full_name,
                        "default_branch": r.default_branch,
                        "index_status": r.index_status,
                        "last_indexed_commit_sha": r.last_indexed_commit_sha,
                    }
                    for r in repos[:20]
                ],
                "recent_investigations_total": inv_total,
                "recent_investigations": [
                    {
                        "id": str(inv.id),
                        "question": inv.question,
                        "status": inv.status,
                        "created_at": inv.created_at.isoformat(),
                    }
                    for inv, _ in inv_pairs
                ],
            }

        return self._run_authenticated(
            required_scope="knowledge:read",
            requested_project_id=None,
            handler=_op,
        )
