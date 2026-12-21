"""Hybrid retrieval orchestrator coordinating scope, three lanes, RRF, and partial fallback."""

from __future__ import annotations

import time
import uuid

from sqlalchemy.orm import Session

from app.ai.rag.embeddings import EmbeddingProvider, EmbeddingValidationError
from app.ai.retrieval.dense import DenseRetriever
from app.ai.retrieval.evidence import EvidenceBuilder
from app.ai.retrieval.fusion import ReciprocalRankFusion
from app.ai.retrieval.lexical import LexicalRetriever
from app.ai.retrieval.models import (
    LaneResult,
    LaneStatus,
    RetrievalAllLanesFailedError,
    RetrievalResult,
    RetrievalValidationError,
    SourceScope,
)
from app.ai.retrieval.scope_resolver import ScopeResolver
from app.ai.retrieval.structural import StructuralRetriever
from app.core.config import Settings


class RetrievalOrchestrator:
    """Executes Dense + Lexical + OSKE Structural retrieval and fuses ranks using RRF."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._embedding_provider = embedding_provider
        self._scope_resolver = ScopeResolver(db)
        self._evidence_builder = EvidenceBuilder()

    def search(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        query: str,
        limit: int | None = None,
        repository_id: uuid.UUID | None = None,
        snapshot_id: uuid.UUID | None = None,
        source_scope: SourceScope = "all",
        language: str | None = None,
        path_prefix: str | None = None,
        rrf_k: int | None = None,
        candidate_limit: int | None = None,
        dense_candidate_limit: int | None = None,
        lexical_allow_or_fallback: bool = True,
        enable_dense: bool = True,
        enable_lexical: bool = True,
        enable_structural: bool = True,
    ) -> RetrievalResult:
        """Run version-pinned hybrid retrieval across enabled lanes and fuse ranked chunks."""
        started = time.monotonic()
        clean_query = query.replace("\x00", " ").strip()
        if not clean_query:
            raise RetrievalValidationError("Search query must not be empty.")
        if len(clean_query) > self._settings.ai_retrieval_max_query_chars:
            max_chars = self._settings.ai_retrieval_max_query_chars
            raise RetrievalValidationError(
                f"Search query exceeds maximum length ({max_chars} characters)."
            )

        effective_limit = limit or self._settings.ai_retrieval_default_limit
        if effective_limit < 1 or effective_limit > self._settings.ai_retrieval_max_limit:
            raise RetrievalValidationError(
                f"limit must be between 1 and {self._settings.ai_retrieval_max_limit}."
            )

        if not (enable_dense or enable_lexical or enable_structural):
            raise RetrievalValidationError("At least one retrieval lane must be enabled.")

        effective_k = rrf_k or self._settings.ai_retrieval_rrf_k
        effective_cand_limit = max(
            effective_limit,
            candidate_limit or self._settings.ai_retrieval_candidate_limit,
        )
        dense_limit = (
            max(effective_limit, dense_candidate_limit)
            if dense_candidate_limit is not None
            else effective_cand_limit
        )

        scope = self._scope_resolver.resolve(
            organization_id=organization_id,
            project_id=project_id,
            repository_id=repository_id,
            snapshot_id=snapshot_id,
            source_scope=source_scope,
            language=language,
            path_prefix=path_prefix,
        )

        dense_retriever = DenseRetriever(
            self._db,
            settings=self._settings,
            embedding_provider=self._embedding_provider,
        )
        try:
            active_meta = dense_retriever.provider.metadata
            lexical_retriever = LexicalRetriever(
                self._db,
                settings=self._settings,
                embedding_model=active_meta.model_name,
                embedding_model_revision=active_meta.model_revision,
            )
            structural_retriever = StructuralRetriever(
                self._db,
                settings=self._settings,
                embedding_model=active_meta.model_name,
                embedding_model_revision=active_meta.model_revision,
            )

            lane_results: list[LaneResult] = []
            if enable_dense:
                try:
                    lane_results.append(
                        dense_retriever.search(clean_query, scope=scope, limit=dense_limit)
                    )
                except EmbeddingValidationError as exc:
                    raise RetrievalValidationError(str(exc)) from exc
            if enable_lexical:
                lane_results.append(
                    lexical_retriever.search(
                        clean_query,
                        scope=scope,
                        limit=effective_cand_limit,
                        allow_or_fallback=lexical_allow_or_fallback,
                    )
                )
            if enable_structural and source_scope != "docs":
                lane_results.append(
                    structural_retriever.search(
                        clean_query, scope=scope, limit=effective_cand_limit
                    )
                )
            elif enable_structural and source_scope == "docs":
                lane_results.append(
                    LaneResult(
                        lane="structural",
                        status=LaneStatus.SKIPPED.value,
                        candidates=[],
                        candidate_count=0,
                        elapsed_ms=0,
                        warnings=["Structural OSKE lane skipped when source_scope='docs'."],
                    )
                )
        finally:
            dense_retriever.close()

        # If eligible documents exist, fail clearly only when EVERY non-skipped lane is unavailable.
        non_skipped = [res for res in lane_results if res.status != LaneStatus.SKIPPED.value]
        if scope.eligible_version_ids and non_skipped:
            working_lanes = [
                res
                for res in non_skipped
                if res.status in {LaneStatus.AVAILABLE.value, LaneStatus.PARTIAL.value}
            ]
            if not working_lanes:
                raise RetrievalAllLanesFailedError(
                    "All enabled retrieval lanes failed or are unavailable."
                )

        fusion = ReciprocalRankFusion(k=effective_k)
        fused = fusion.fuse(
            lane_results,
            limit=effective_limit,
            candidate_limit_per_lane=max(effective_cand_limit, dense_limit),
        )
        evidence = self._evidence_builder.build(fused, scope=scope)

        combined_warnings: list[str] = []
        seen_warn: set[str] = set()
        for warn in [*scope.warnings, *(w for lr in lane_results for w in lr.warnings)]:
            if warn not in seen_warn:
                seen_warn.add(warn)
                combined_warnings.append(warn)

        elapsed_ms = int((time.monotonic() - started) * 1000)
        return RetrievalResult(
            query=clean_query,
            limit=effective_limit,
            evidence=evidence,
            scope=scope,
            lane_results=lane_results,
            rrf_k=effective_k,
            embedding_model=active_meta.model_name,
            embedding_model_revision=active_meta.model_revision,
            chunker_version=self._settings.ai_chunker_version,
            warnings=combined_warnings,
            elapsed_ms=elapsed_ms,
        )
