"""Dense semantic vector retrieval lane backed by EmbeddingProvider and pgvector HNSW."""

from __future__ import annotations

import logging
import time

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.ai.rag.embeddings import (
    EmbeddingDimensionMismatchError,
    EmbeddingProvider,
    EmbeddingProviderUnavailableError,
    EmbeddingTimeoutError,
    build_embedding_provider,
)
from app.ai.retrieval.models import (
    ChunkRowSnapshot,
    LaneCandidate,
    LaneResult,
    LaneStatus,
    ResolvedRetrievalScope,
)
from app.core.config import Settings
from app.models.document_chunk import DocumentChunk

logger = logging.getLogger(__name__)


def _chunk_projection(row: DocumentChunk) -> ChunkRowSnapshot:
    return ChunkRowSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        project_id=row.project_id,
        document_id=row.document_id,
        document_version_id=row.document_version_id,
        chunk_index=row.chunk_index,
        chunk_kind=row.chunk_kind,
        section_path=row.section_path,
        language=row.language,
        start_line=row.start_line,
        end_line=row.end_line,
        token_count=row.token_count,
        content=row.content,
        metadata_json=dict(row.metadata_json or {}),
        embedding_model=row.embedding_model,
        embedding_model_revision=row.embedding_model_revision,
        chunker_version=row.chunker_version,
    )


class DenseRetriever:
    """Executes tenant- and version-pinned cosine similarity search via pgvector."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._owns_provider = embedding_provider is None
        self._provider = embedding_provider or build_embedding_provider(
            settings, probe_ollama=False
        )

    @property
    def provider(self) -> EmbeddingProvider:
        """Expose configured EmbeddingProvider metadata without copying credentials."""
        return self._provider

    def close(self) -> None:
        """Close owned HTTP client resources when constructed internally."""
        if self._owns_provider and hasattr(self._provider, "close"):
            self._provider.close()  # type: ignore[attr-defined]

    def search(
        self,
        query: str,
        *,
        scope: ResolvedRetrievalScope,
        limit: int | None = None,
    ) -> LaneResult:
        """Embed the user query and run filtered cosine-distance search in PostgreSQL."""
        started = time.monotonic()
        target_limit = max(1, limit or self._settings.ai_retrieval_candidate_limit)
        warnings: list[str] = []

        if not scope.eligible_version_ids:
            return LaneResult(
                lane="dense",
                status=LaneStatus.AVAILABLE.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                metadata={"underfilled": False, "hnsw_iterative_scan": None},
            )

        # Let EmbeddingValidationError propagate cleanly (invalid/overlong user query -> 422).
        try:
            query_vector = self._provider.embed_query(query)
        except (
            EmbeddingProviderUnavailableError,
            EmbeddingTimeoutError,
            EmbeddingDimensionMismatchError,
        ) as exc:
            logger.warning(
                "Dense retrieval unavailable for project_id=%s: %s",
                scope.project_id,
                exc,
            )
            return LaneResult(
                lane="dense",
                status=LaneStatus.UNAVAILABLE.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                warnings=[f"Semantic vector search unavailable: {exc}"],
            )

        meta = self._provider.metadata
        hnsw_configured = False
        try:
            with self._db.begin_nested():
                # Touch vector type so pgvector GUCs are registered on fresh pooled connections.
                self._db.execute(text("SELECT '[0]'::vector"))
                self._db.execute(
                    text("SELECT set_config('hnsw.iterative_scan', :scan, true)"),
                    {"scan": self._settings.ai_retrieval_hnsw_iterative_scan},
                )
                self._db.execute(
                    text("SELECT set_config('hnsw.ef_search', :ef, true)"),
                    {"ef": str(self._settings.ai_retrieval_hnsw_ef_search)},
                )
                self._db.execute(
                    text("SELECT set_config('hnsw.max_scan_tuples', :tuples, true)"),
                    {"tuples": str(self._settings.ai_retrieval_hnsw_max_scan_tuples)},
                )
                self._db.execute(
                    text("SELECT set_config('statement_timeout', :ms, true)"),
                    {"ms": str(self._settings.ai_retrieval_sql_timeout_ms)},
                )
                hnsw_configured = True
        except SQLAlchemyError as exc:
            logger.warning("Failed setting local HNSW search parameters cleanly: %s", exc)
            warnings.append("Applied default PostgreSQL HNSW settings after local GUC fallback.")

        try:
            distance_expr = DocumentChunk.embedding.cosine_distance(query_vector).label(
                "cosine_distance"
            )
            stmt = (
                select(DocumentChunk, distance_expr)
                .where(
                    DocumentChunk.organization_id == scope.organization_id,
                    DocumentChunk.project_id == scope.project_id,
                    DocumentChunk.document_version_id.in_(scope.eligible_version_ids),
                    DocumentChunk.embedding_model == meta.model_name,
                    DocumentChunk.embedding_model_revision == meta.model_revision,
                    DocumentChunk.chunker_version == self._settings.ai_chunker_version,
                )
                .order_by(distance_expr.asc(), DocumentChunk.id.asc())
                .limit(target_limit)
            )
            rows = self._db.execute(stmt).all()
        except SQLAlchemyError as exc:
            logger.warning("Dense retrieval SQL query failed: %s", exc)
            return LaneResult(
                lane="dense",
                status=LaneStatus.UNAVAILABLE.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                warnings=["Semantic vector query timed out or failed in PostgreSQL."],
            )

        candidates: list[LaneCandidate] = []
        for idx, (chunk_row, distance_val) in enumerate(rows, start=1):
            dist = float(distance_val) if distance_val is not None else 1.0
            candidates.append(
                LaneCandidate(
                    chunk=_chunk_projection(chunk_row),
                    rank=idx,
                    score=dist,
                )
            )

        underfilled = 0 < len(candidates) < target_limit
        return LaneResult(
            lane="dense",
            status=LaneStatus.AVAILABLE.value,
            candidates=candidates,
            candidate_count=len(candidates),
            elapsed_ms=int((time.monotonic() - started) * 1000),
            warnings=warnings,
            metadata={
                "underfilled": underfilled,
                "hnsw_configured": hnsw_configured,
                "hnsw_iterative_scan": self._settings.ai_retrieval_hnsw_iterative_scan,
                "hnsw_ef_search": self._settings.ai_retrieval_hnsw_ef_search,
                "hnsw_max_scan_tuples": self._settings.ai_retrieval_hnsw_max_scan_tuples,
            },
        )
