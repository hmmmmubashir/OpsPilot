"""OSKE structural graph retrieval lane: seed matching, bounded 1-2 hop BFS, chunk mapping."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass

from sqlalchemy import and_, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.ai.retrieval.dense import _chunk_projection
from app.ai.retrieval.lexical import extract_identifier_terms, extract_safe_lexemes
from app.ai.retrieval.models import (
    ChunkRowSnapshot,
    LaneCandidate,
    LaneResult,
    LaneStatus,
    ResolvedRetrievalScope,
    SelectedAnalysisRun,
)
from app.core.config import Settings
from app.models.document_chunk import DocumentChunk, DocumentChunkKind
from app.models.oske import (
    CodeAnalysisStatus,
    CodeEntity,
    CodeEntityType,
    CodeRelationship,
    RelationshipProvenance,
    RelationshipResolutionStatus,
)

logger = logging.getLogger(__name__)

_STRUCTURAL_ENTITY_TYPES = (
    CodeEntityType.CLASS.value,
    CodeEntityType.INTERFACE.value,
    CodeEntityType.RECORD.value,
    CodeEntityType.ENUM.value,
    CodeEntityType.TYPE_ALIAS.value,
    CodeEntityType.FUNCTION.value,
    CodeEntityType.METHOD.value,
    CodeEntityType.CONSTRUCTOR.value,
    CodeEntityType.ARROW_FUNCTION.value,
    CodeEntityType.MODULE.value,
    CodeEntityType.FILE.value,
)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(slots=True)
class _EntityActivation:
    entity: CodeEntity
    score: float
    hop: int
    matched_entity_ids: set[uuid.UUID]
    matched_relationship_ids: set[uuid.UUID]


def _score_seed_entity(entity: CodeEntity, exact_terms: list[str], lexemes: list[str]) -> float:
    name_low = entity.name.lower()
    qname_low = entity.qualified_name.lower()
    path_low = entity.path.lower()
    sig_low = (entity.signature or "").lower()

    best = 0.0
    for term in exact_terms:
        t_low = term.lower()
        if entity.qualified_name == term:
            best = max(best, 12.0)
        elif entity.name == term:
            best = max(best, 10.0)
        elif qname_low == t_low or name_low == t_low:
            best = max(best, 8.5)
        elif path_low == t_low or path_low.endswith(f"/{t_low}"):
            best = max(best, 7.5)
        elif qname_low.endswith(f".{t_low}"):
            best = max(best, 7.0)
        elif t_low in name_low or t_low in qname_low:
            best = max(best, 4.5)
        elif t_low in sig_low or t_low in path_low:
            best = max(best, 3.0)

    for lex in lexemes:
        if entity.name.lower() == lex:
            best = max(best, 6.5)
        elif lex in name_low or lex in qname_low:
            best = max(best, 2.5)
        elif lex in path_low or lex in sig_low:
            best = max(best, 1.5)

    # Prefer declared types and callables over container files/modules on ties.
    if best > 0.0 and entity.entity_type not in {
        CodeEntityType.FILE.value,
        CodeEntityType.MODULE.value,
    }:
        best += 0.4
    return best


def _chunk_overlap_score(chunk: DocumentChunk, entity: CodeEntity) -> float:
    if entity.start_line is None or entity.end_line is None:
        base = 1.0 if chunk.chunk_kind == DocumentChunkKind.CODE_SYMBOL.value else 0.7
        return base / (1.0 + chunk.chunk_index * 0.1)

    overlap_start = max(chunk.start_line, entity.start_line)
    overlap_end = min(chunk.end_line, entity.end_line)
    if overlap_end < overlap_start:
        return 0.0
    overlap_lines = overlap_end - overlap_start + 1
    entity_lines = max(1, entity.end_line - entity.start_line + 1)
    coverage = overlap_lines / entity_lines
    bonus = 0.25 if chunk.chunk_kind == DocumentChunkKind.CODE_SYMBOL.value else 0.0
    return 1.0 + coverage + bonus


class StructuralRetriever:
    """Queries snapshot-pinned OSKE entities, expands bounded 1-2 hop graphs, and maps chunks."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings,
        embedding_model: str | None = None,
        embedding_model_revision: str | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._embedding_model = embedding_model or settings.ai_embedding_model
        self._embedding_revision = embedding_model_revision or settings.ai_embedding_model_revision

    def search(
        self,
        query: str,
        *,
        scope: ResolvedRetrievalScope,
        limit: int | None = None,
    ) -> LaneResult:
        """Match CodeEntities, expand bounded relationships, and resolve verified chunks."""
        started = time.monotonic()
        target_limit = max(1, limit or self._settings.ai_retrieval_candidate_limit)
        warnings: list[str] = []

        if not scope.usable_analysis_runs:
            msg = (
                "Structural OSKE search unavailable: no completed/partial analysis run for "
                "selected snapshot(s)."
            )
            return LaneResult(
                lane="structural",
                status=LaneStatus.UNAVAILABLE.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                warnings=[msg],
                metadata={
                    "runs_used": 0,
                    "unavailable_repos": list(scope.structural_unavailable_repos),
                },
            )

        if not scope.eligible_version_ids:
            return LaneResult(
                lane="structural",
                status=LaneStatus.AVAILABLE.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )

        clean_query = " ".join(query.replace("\x00", " ").split())
        ident_terms = extract_identifier_terms(clean_query)
        lexemes = extract_safe_lexemes(clean_query)
        search_terms = list(dict.fromkeys([*ident_terms, *lexemes]))[:12]

        if not search_terms:
            return LaneResult(
                lane="structural",
                status=LaneStatus.SKIPPED.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                warnings=["Structural query contained no code or symbol terms."],
            )

        try:
            with self._db.begin_nested():
                self._db.execute(
                    text("SELECT set_config('statement_timeout', :ms, true)"),
                    {"ms": str(self._settings.ai_retrieval_sql_timeout_ms)},
                )
        except SQLAlchemyError as exc:
            logger.warning("Failed setting structural statement_timeout: %s", exc)

        seed_limit = self._settings.ai_retrieval_structural_seed_limit
        max_hops = self._settings.ai_retrieval_structural_max_hops
        max_expanded = self._settings.ai_retrieval_structural_max_expanded

        all_activations: dict[uuid.UUID, _EntityActivation] = {}
        partial_runs_used = 0
        runs_scanned = 0
        edges_inspected = 0
        ambiguous_edges_seen = 0
        unresolved_edges_seen = 0

        try:
            for run in scope.usable_analysis_runs:
                runs_scanned += 1
                if run.status == CodeAnalysisStatus.PARTIAL.value:
                    partial_runs_used += 1
                run_acts, stats = self._search_single_run(
                    organization_id=scope.organization_id,
                    project_id=scope.project_id,
                    run=run,
                    ident_terms=ident_terms,
                    lexemes=lexemes,
                    search_terms=search_terms,
                    seed_limit=seed_limit,
                    max_hops=max_hops,
                    max_expanded=max_expanded,
                )
                all_activations.update(run_acts)
                edges_inspected += stats["edges_inspected"]
                ambiguous_edges_seen += stats["ambiguous_edges"]
                unresolved_edges_seen += stats["unresolved_edges"]
        except SQLAlchemyError as exc:
            logger.warning("Structural OSKE retrieval query failed: %s", exc)
            return LaneResult(
                lane="structural",
                status=LaneStatus.UNAVAILABLE.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                warnings=["OSKE structural query timed out or failed in PostgreSQL."],
            )

        if not all_activations:
            status_val = (
                LaneStatus.PARTIAL.value if partial_runs_used > 0 else LaneStatus.AVAILABLE.value
            )
            return LaneResult(
                lane="structural",
                status=status_val,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                warnings=warnings,
                metadata={
                    "runs_used": runs_scanned,
                    "partial_runs_used": partial_runs_used,
                    "matched_entities": 0,
                    "edges_inspected": edges_inspected,
                },
            )

        # Map activated entities strictly through eligible manifest DocumentVersion IDs -> chunks
        version_activations: dict[uuid.UUID, list[_EntityActivation]] = {}
        for act in all_activations.values():
            ver_id = act.entity.source_document_version_id
            if ver_id is None or ver_id not in scope.eligible_versions:
                continue
            version_activations.setdefault(ver_id, []).append(act)

        chunk_scores: dict[
            uuid.UUID, tuple[ChunkRowSnapshot, float, set[uuid.UUID], set[uuid.UUID]]
        ]
        chunk_scores = {}
        unmapped_entities = 0

        if version_activations:
            try:
                chunk_rows = list(
                    self._db.scalars(
                        select(DocumentChunk).where(
                            DocumentChunk.organization_id == scope.organization_id,
                            DocumentChunk.project_id == scope.project_id,
                            DocumentChunk.document_version_id.in_(
                                tuple(version_activations.keys())
                            ),
                            DocumentChunk.embedding_model == self._embedding_model,
                            DocumentChunk.embedding_model_revision == self._embedding_revision,
                            DocumentChunk.chunker_version == self._settings.ai_chunker_version,
                        )
                    ).all()
                )
            except SQLAlchemyError as exc:
                logger.warning("Structural chunk-mapping query failed: %s", exc)
                return LaneResult(
                    lane="structural",
                    status=LaneStatus.UNAVAILABLE.value,
                    candidates=[],
                    candidate_count=0,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                    warnings=["Failed mapping OSKE entities to indexed chunks."],
                )

            chunks_by_ver: dict[uuid.UUID, list[DocumentChunk]] = {}
            for chunk_row in chunk_rows:
                chunks_by_ver.setdefault(chunk_row.document_version_id, []).append(chunk_row)

            for ver_id, acts in version_activations.items():
                ver_chunks = chunks_by_ver.get(ver_id, [])
                for act in acts:
                    matched_any = False
                    for chunk_row in ver_chunks:
                        overlap = _chunk_overlap_score(chunk_row, act.entity)
                        if overlap <= 0.0:
                            continue
                        matched_any = True
                        contrib = act.score * overlap
                        if chunk_row.id in chunk_scores:
                            snap, cur_score, ent_ids, rel_ids = chunk_scores[chunk_row.id]
                            ent_ids.update(act.matched_entity_ids)
                            rel_ids.update(act.matched_relationship_ids)
                            chunk_scores[chunk_row.id] = (
                                snap,
                                cur_score + contrib,
                                ent_ids,
                                rel_ids,
                            )
                        else:
                            chunk_scores[chunk_row.id] = (
                                _chunk_projection(chunk_row),
                                contrib,
                                set(act.matched_entity_ids),
                                set(act.matched_relationship_ids),
                            )
                    if not matched_any:
                        unmapped_entities += 1

        if unmapped_entities > 0:
            warnings.append(
                f"{unmapped_entities} matched OSKE structural entities had no overlapping "
                "indexed chunks and were omitted without fabrication."
            )

        sorted_chunks = sorted(
            chunk_scores.values(),
            key=lambda item: (
                -item[1],
                item[0].document_version_id,
                item[0].chunk_index,
                item[0].id,
            ),
        )[:target_limit]

        candidates = [
            LaneCandidate(
                chunk=snap,
                rank=idx,
                score=round(score, 6),
                matched_entity_ids=tuple(sorted(ent_ids)),
                matched_relationship_ids=tuple(sorted(rel_ids)),
            )
            for idx, (snap, score, ent_ids, rel_ids) in enumerate(sorted_chunks, start=1)
        ]

        lane_status = (
            LaneStatus.PARTIAL.value
            if (partial_runs_used > 0 or scope.structural_unavailable_repos)
            else LaneStatus.AVAILABLE.value
        )
        return LaneResult(
            lane="structural",
            status=lane_status,
            candidates=candidates,
            candidate_count=len(candidates),
            elapsed_ms=int((time.monotonic() - started) * 1000),
            warnings=warnings,
            metadata={
                "runs_used": runs_scanned,
                "partial_runs_used": partial_runs_used,
                "matched_entities": len(all_activations),
                "edges_inspected": edges_inspected,
                "ambiguous_edges_seen": ambiguous_edges_seen,
                "unresolved_edges_seen": unresolved_edges_seen,
                "unmapped_entities": unmapped_entities,
            },
        )

    def _search_single_run(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        run: SelectedAnalysisRun,
        ident_terms: list[str],
        lexemes: list[str],
        search_terms: list[str],
        seed_limit: int,
        max_hops: int,
        max_expanded: int,
    ) -> tuple[dict[uuid.UUID, _EntityActivation], dict[str, int]]:
        term_filters = []
        for term in search_terms:
            pat = f"%{_escape_like(term)}%"
            term_filters.append(CodeEntity.name.ilike(pat, escape="\\"))
            term_filters.append(CodeEntity.qualified_name.ilike(pat, escape="\\"))
            term_filters.append(CodeEntity.path.ilike(pat, escape="\\"))
            term_filters.append(CodeEntity.signature.ilike(pat, escape="\\"))

        raw_candidates = list(
            self._db.scalars(
                select(CodeEntity)
                .where(
                    CodeEntity.organization_id == organization_id,
                    CodeEntity.project_id == project_id,
                    CodeEntity.repository_id == run.repository_id,
                    CodeEntity.snapshot_id == run.snapshot_id,
                    CodeEntity.analysis_run_id == run.analysis_run_id,
                    CodeEntity.entity_type.in_(_STRUCTURAL_ENTITY_TYPES),
                    or_(*term_filters),
                )
                .limit(seed_limit * 6)
            ).all()
        )

        scored_seeds: list[tuple[float, CodeEntity]] = []
        for ent in raw_candidates:
            score = _score_seed_entity(ent, ident_terms, lexemes)
            if score > 0.0:
                scored_seeds.append((score, ent))

        scored_seeds.sort(key=lambda pair: (-pair[0], pair[1].qualified_name, pair[1].id))
        seeds = scored_seeds[:seed_limit]

        activations: dict[uuid.UUID, _EntityActivation] = {}
        frontier: list[uuid.UUID] = []
        for score, ent in seeds:
            activations[ent.id] = _EntityActivation(
                entity=ent,
                score=score,
                hop=0,
                matched_entity_ids={ent.id},
                matched_relationship_ids=set(),
            )
            frontier.append(ent.id)

        stats = {"edges_inspected": 0, "ambiguous_edges": 0, "unresolved_edges": 0}
        if not frontier:
            return activations, stats

        # Seed direct structural children (e.g. methods on a matched class) cleanly in hop 1.
        direct_children = list(
            self._db.scalars(
                select(CodeEntity)
                .where(
                    CodeEntity.organization_id == organization_id,
                    CodeEntity.project_id == project_id,
                    CodeEntity.repository_id == run.repository_id,
                    CodeEntity.snapshot_id == run.snapshot_id,
                    CodeEntity.analysis_run_id == run.analysis_run_id,
                    CodeEntity.parent_entity_id.in_(frontier),
                    CodeEntity.entity_type.in_(
                        (
                            CodeEntityType.METHOD.value,
                            CodeEntityType.CONSTRUCTOR.value,
                            CodeEntityType.FUNCTION.value,
                            CodeEntityType.CLASS.value,
                        )
                    ),
                )
                .limit(max(0, max_expanded - len(activations)))
            ).all()
        )
        for child_ent in direct_children:
            if child_ent.id in activations or child_ent.parent_entity_id is None:
                continue
            parent_act = activations.get(child_ent.parent_entity_id)
            if parent_act is None:
                continue
            activations[child_ent.id] = _EntityActivation(
                entity=child_ent,
                score=parent_act.score * 0.85,
                hop=1,
                matched_entity_ids=set(parent_act.matched_entity_ids) | {child_ent.id},
                matched_relationship_ids=set(parent_act.matched_relationship_ids),
            )
            frontier.append(child_ent.id)

        # Bounded hop-by-hop graph traversal within the exact (org, proj, repo, snapshot, run).
        for hop in range(1, max_hops + 1):
            if not frontier or len(activations) >= max_expanded:
                break

            edges = list(
                self._db.scalars(
                    select(CodeRelationship)
                    .where(
                        CodeRelationship.organization_id == organization_id,
                        CodeRelationship.project_id == project_id,
                        CodeRelationship.repository_id == run.repository_id,
                        CodeRelationship.snapshot_id == run.snapshot_id,
                        CodeRelationship.analysis_run_id == run.analysis_run_id,
                        or_(
                            CodeRelationship.source_entity_id.in_(frontier),
                            and_(
                                CodeRelationship.target_entity_id.is_not(None),
                                CodeRelationship.target_entity_id.in_(frontier),
                            ),
                        ),
                    )
                    .order_by(CodeRelationship.relationship_type.asc(), CodeRelationship.id.asc())
                    .limit(max_expanded * 4)
                ).all()
            )
            stats["edges_inspected"] += len(edges)

            neighbor_ids_needed: set[uuid.UUID] = set()
            frontier_set = set(frontier)
            for edge in edges:
                if edge.resolution_status == RelationshipResolutionStatus.AMBIGUOUS.value:
                    stats["ambiguous_edges"] += 1
                    if edge.source_entity_id in activations:
                        activations[edge.source_entity_id].matched_relationship_ids.add(edge.id)
                    continue
                if edge.target_entity_id is None:
                    stats["unresolved_edges"] += 1
                    if edge.source_entity_id in activations:
                        activations[edge.source_entity_id].matched_relationship_ids.add(edge.id)
                    continue

                if (
                    edge.source_entity_id in frontier_set
                    and edge.target_entity_id not in activations
                ):
                    neighbor_ids_needed.add(edge.target_entity_id)
                if (
                    edge.target_entity_id in frontier_set
                    and edge.source_entity_id not in activations
                ):
                    neighbor_ids_needed.add(edge.source_entity_id)

            neighbor_entities: dict[uuid.UUID, CodeEntity] = {}
            if neighbor_ids_needed:
                remaining_slots = max(0, max_expanded - len(activations))
                if remaining_slots > 0:
                    target_ids = sorted(neighbor_ids_needed)[:remaining_slots]
                    rows = list(
                        self._db.scalars(
                            select(CodeEntity).where(
                                CodeEntity.organization_id == organization_id,
                                CodeEntity.project_id == project_id,
                                CodeEntity.repository_id == run.repository_id,
                                CodeEntity.snapshot_id == run.snapshot_id,
                                CodeEntity.analysis_run_id == run.analysis_run_id,
                                CodeEntity.id.in_(target_ids),
                            )
                        ).all()
                    )
                    neighbor_entities = {row.id: row for row in rows}

            next_frontier: list[uuid.UUID] = []
            for edge in edges:
                if edge.target_entity_id is None:
                    continue
                prov_weight = (
                    1.0
                    if edge.resolution_provenance
                    == RelationshipProvenance.STATICALLY_RESOLVED.value
                    else 0.55
                )
                hop_decay = 0.65**hop

                pairs = (
                    (edge.source_entity_id, edge.target_entity_id),
                    (edge.target_entity_id, edge.source_entity_id),
                )
                for src_id, dst_id in pairs:
                    if src_id not in frontier_set:
                        continue
                    src_act = activations[src_id]
                    src_act.matched_relationship_ids.add(edge.id)
                    if dst_id in activations:
                        activations[dst_id].matched_relationship_ids.add(edge.id)
                        continue
                    dst_ent = neighbor_entities.get(dst_id)
                    if dst_ent is None:
                        continue
                    if dst_ent.entity_type in {
                        CodeEntityType.REPOSITORY.value,
                        CodeEntityType.DIRECTORY.value,
                    }:
                        continue
                    propagated = src_act.score * prov_weight * hop_decay
                    activations[dst_id] = _EntityActivation(
                        entity=dst_ent,
                        score=propagated,
                        hop=hop,
                        matched_entity_ids=set(src_act.matched_entity_ids) | {dst_id},
                        matched_relationship_ids=set(src_act.matched_relationship_ids) | {edge.id},
                    )
                    next_frontier.append(dst_id)

            frontier = next_frontier

        return activations, stats
