"""Sparse lexical and identifier-aware retrieval lane using PostgreSQL search_tsv."""

from __future__ import annotations

import logging
import re
import time
import uuid

from sqlalchemy import func, literal, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.ai.retrieval.dense import _chunk_projection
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

_SIMPLE_LEXEME_RE = re.compile(r"[A-Za-z0-9_]+")
_IDENT_OR_PATH_RE = re.compile(r"[A-Za-z0-9_./:-]+")
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def extract_safe_lexemes(query: str) -> list[str]:
    """Extract ordered unique PostgreSQL-safe simple lexemes (expanding CamelCase & paths)."""
    cleaned = query.replace("\x00", " ").strip()
    seen: set[str] = set()
    ordered: list[str] = []

    def _push(token: str) -> None:
        low = token.lower()
        if len(low) < 2 or low in seen:
            return
        seen.add(low)
        ordered.append(low)

    for raw in _SIMPLE_LEXEME_RE.findall(cleaned):
        _push(raw)
        if "_" in raw:
            for part in raw.split("_"):
                _push(part)
        camel_split = _CAMEL_BOUNDARY_RE.sub(r"\1 \2", raw)
        if camel_split != raw:
            for part in camel_split.split():
                _push(part)
    return ordered[:16]


def extract_identifier_terms(query: str) -> list[str]:
    """Identify exact code/path/error-code tokens worth direct substring matching."""
    cleaned = query.replace("\x00", " ").strip()
    seen: set[str] = set()
    terms: list[str] = []
    for raw in _IDENT_OR_PATH_RE.findall(cleaned):
        stripped = raw.strip(".,:;!?()[]{}\"'`")
        if len(stripped) < 3:
            continue
        is_code_like = (
            "_" in stripped
            or "/" in stripped
            or "." in stripped
            or "-" in stripped
            or any(c.isupper() for c in stripped[1:])
            or any(c.isdigit() for c in stripped)
        )
        if is_code_like and stripped not in seen:
            seen.add(stripped)
            terms.append(stripped)
    return terms[:8]


class LexicalRetriever:
    """Executes tenant/version-pinned PostgreSQL FTS (`search_tsv`) + identifier matching."""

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
        allow_or_fallback: bool = True,
    ) -> LaneResult:
        """Run primary AND FTS query, controlled OR fallback, and code identifier boosts."""
        started = time.monotonic()
        target_limit = max(1, limit or self._settings.ai_retrieval_candidate_limit)

        if not scope.eligible_version_ids:
            return LaneResult(
                lane="lexical",
                status=LaneStatus.AVAILABLE.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )

        clean_query = " ".join(query.replace("\x00", " ").split())
        lexemes = extract_safe_lexemes(clean_query)
        ident_terms = extract_identifier_terms(clean_query)

        if not lexemes and not ident_terms:
            return LaneResult(
                lane="lexical",
                status=LaneStatus.SKIPPED.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                warnings=["Lexical query contained no searchable terms."],
            )

        try:
            with self._db.begin_nested():
                self._db.execute(
                    text("SELECT set_config('statement_timeout', :ms, true)"),
                    {"ms": str(self._settings.ai_retrieval_sql_timeout_ms)},
                )
        except SQLAlchemyError as exc:
            logger.warning("Failed setting lexical statement_timeout: %s", exc)

        base_filters = (
            DocumentChunk.organization_id == scope.organization_id,
            DocumentChunk.project_id == scope.project_id,
            DocumentChunk.document_version_id.in_(scope.eligible_version_ids),
            DocumentChunk.embedding_model == self._embedding_model,
            DocumentChunk.embedding_model_revision == self._embedding_revision,
            DocumentChunk.chunker_version == self._settings.ai_chunker_version,
        )

        merged: dict[uuid.UUID, tuple[ChunkRowSnapshot, float, str]] = {}
        used_or_fallback = False

        try:
            # 1. Primary AND search via websearch_to_tsquery('simple', ...)
            if clean_query:
                and_tsq = func.websearch_to_tsquery("simple", clean_query)
                and_rank = func.ts_rank_cd(DocumentChunk.search_tsv, and_tsq).label("lex_rank")
                and_rows = self._db.execute(
                    select(DocumentChunk, and_rank)
                    .where(*base_filters, DocumentChunk.search_tsv.op("@@")(and_tsq))
                    .order_by(and_rank.desc(), DocumentChunk.id.asc())
                    .limit(target_limit)
                ).all()
                for row, rank_val in and_rows:
                    score = float(rank_val or 0.0) + 1.0
                    merged[row.id] = (_chunk_projection(row), score, "and")

            # 2. Controlled OR-relaxed fallback when AND misses partial multi-term queries
            if allow_or_fallback and len(merged) < target_limit and lexemes:
                or_expr = " | ".join(lexemes)
                or_tsq = func.to_tsquery("simple", or_expr)
                or_rank = func.ts_rank_cd(DocumentChunk.search_tsv, or_tsq).label("lex_rank")
                or_rows = self._db.execute(
                    select(DocumentChunk, or_rank)
                    .where(*base_filters, DocumentChunk.search_tsv.op("@@")(or_tsq))
                    .order_by(or_rank.desc(), DocumentChunk.id.asc())
                    .limit(target_limit)
                ).all()
                if or_rows:
                    used_or_fallback = True
                for row, rank_val in or_rows:
                    score = float(rank_val or 0.0)
                    if row.id in merged:
                        prev_chunk, prev_score, mode = merged[row.id]
                        merged[row.id] = (prev_chunk, max(prev_score, score + 1.0), mode)
                    else:
                        merged[row.id] = (_chunk_projection(row), score, "or")

            # 3. Parameterized identifier / file-path / error-code exact match boost
            if ident_terms:
                like_clauses = []
                for term in ident_terms:
                    pat = f"%{_escape_like(term)}%"
                    like_clauses.append(DocumentChunk.content.ilike(pat, escape="\\"))
                    like_clauses.append(DocumentChunk.section_path.ilike(pat, escape="\\"))
                    like_clauses.append(DocumentChunk.context_prefix.ilike(pat, escape="\\"))

                ident_rows = self._db.scalars(
                    select(DocumentChunk)
                    .where(*base_filters, or_(*like_clauses))
                    .order_by(DocumentChunk.chunk_index.asc(), DocumentChunk.id.asc())
                    .limit(target_limit)
                ).all()
                for row in ident_rows:
                    hay_exact = " ".join(
                        filter(None, [row.section_path, row.context_prefix, row.content])
                    )
                    hay_low = hay_exact.lower()
                    boost = 0.0
                    for term in ident_terms:
                        if term in hay_exact:
                            boost += 0.6
                        elif term.lower() in hay_low:
                            boost += 0.35
                    if row.id in merged:
                        prev_chunk, prev_score, mode = merged[row.id]
                        merged[row.id] = (prev_chunk, prev_score + boost, f"{mode}+ident")
                    else:
                        merged[row.id] = (_chunk_projection(row), boost, "ident")

            # Preserve unused literal import usage cleanly? Avoid unused literal; check lint.
            _ = literal(1)
        except SQLAlchemyError as exc:
            logger.warning("Lexical retrieval SQL query failed: %s", exc)
            return LaneResult(
                lane="lexical",
                status=LaneStatus.UNAVAILABLE.value,
                candidates=[],
                candidate_count=0,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                warnings=["Lexical full-text query timed out or failed in PostgreSQL."],
            )

        sorted_items = sorted(
            merged.values(),
            key=lambda item: (
                -item[1],
                item[0].document_version_id,
                item[0].chunk_index,
                item[0].id,
            ),
        )[:target_limit]

        candidates = [
            LaneCandidate(
                chunk=chunk_snap,
                rank=idx,
                score=round(score, 6),
                notes={"match_mode": mode},
            )
            for idx, (chunk_snap, score, mode) in enumerate(sorted_items, start=1)
        ]

        return LaneResult(
            lane="lexical",
            status=LaneStatus.AVAILABLE.value,
            candidates=candidates,
            candidate_count=len(candidates),
            elapsed_ms=int((time.monotonic() - started) * 1000),
            metadata={
                "used_or_fallback": used_or_fallback,
                "lexeme_count": len(lexemes),
                "identifier_terms": ident_terms,
            },
        )
