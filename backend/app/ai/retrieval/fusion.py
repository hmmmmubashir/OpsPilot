"""Reciprocal Rank Fusion (RRF) combining dense, lexical, and structural retrieval lanes."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from app.ai.retrieval.models import (
    ChunkRowSnapshot,
    FusedChunkCandidate,
    LaneResult,
)


@dataclass(slots=True)
class _Accumulator:
    chunk: ChunkRowSnapshot
    rrf_score: float = 0.0
    lane_count: int = 0
    best_rank: int = 10**9
    dense_rank: int | None = None
    dense_distance: float | None = None
    lexical_rank: int | None = None
    lexical_score: float | None = None
    structural_rank: int | None = None
    structural_score: float | None = None
    matched_entity_ids: set[uuid.UUID] = field(default_factory=set)
    matched_relationship_ids: set[uuid.UUID] = field(default_factory=set)


class ReciprocalRankFusion:
    """Rank-based candidate fusion using `RRF_score(d) = sum(1 / (k + rank_i(d)))`."""

    def __init__(self, *, k: int = 60) -> None:
        if k < 1:
            raise ValueError("RRF smoothing constant k must be at least 1.")
        self._k = k

    @property
    def k(self) -> int:
        """Return the configured RRF smoothing constant."""
        return self._k

    def fuse(
        self,
        lane_results: list[LaneResult],
        *,
        limit: int = 10,
        candidate_limit_per_lane: int | None = None,
    ) -> list[FusedChunkCandidate]:
        """Deduplicate chunks across lanes, sum RRF scores, and break ties deterministically."""
        if limit < 1:
            raise ValueError("limit must be at least 1.")

        accumulators: dict[uuid.UUID, _Accumulator] = {}

        for lane_result in lane_results:
            candidates = (
                lane_result.candidates[:candidate_limit_per_lane]
                if candidate_limit_per_lane is not None
                else lane_result.candidates
            )
            seen_in_lane: set[uuid.UUID] = set()
            for idx, cand in enumerate(candidates, start=1):
                chunk_id = cand.chunk.id
                if chunk_id in seen_in_lane:
                    continue
                seen_in_lane.add(chunk_id)

                rank_pos = cand.rank if cand.rank >= 1 else idx
                acc = accumulators.get(chunk_id)
                if acc is None:
                    acc = _Accumulator(chunk=cand.chunk)
                    accumulators[chunk_id] = acc

                acc.rrf_score += 1.0 / (self._k + rank_pos)
                acc.lane_count += 1
                acc.best_rank = min(acc.best_rank, rank_pos)

                if lane_result.lane == "dense":
                    acc.dense_rank = rank_pos
                    acc.dense_distance = cand.score
                elif lane_result.lane == "lexical":
                    acc.lexical_rank = rank_pos
                    acc.lexical_score = cand.score
                elif lane_result.lane == "structural":
                    acc.structural_rank = rank_pos
                    acc.structural_score = cand.score
                    acc.matched_entity_ids.update(cand.matched_entity_ids)
                    acc.matched_relationship_ids.update(cand.matched_relationship_ids)

        ordered = sorted(
            accumulators.values(),
            key=lambda acc: (
                -round(acc.rrf_score, 12),
                -acc.lane_count,
                acc.best_rank,
                acc.chunk.document_version_id,
                acc.chunk.chunk_index,
                acc.chunk.id,
            ),
        )[:limit]

        return [
            FusedChunkCandidate(
                chunk=acc.chunk,
                rrf_score=round(acc.rrf_score, 8),
                dense_rank=acc.dense_rank,
                dense_distance=acc.dense_distance,
                lexical_rank=acc.lexical_rank,
                lexical_score=acc.lexical_score,
                structural_rank=acc.structural_rank,
                structural_score=acc.structural_score,
                matched_entity_ids=tuple(sorted(acc.matched_entity_ids)),
                matched_relationship_ids=tuple(sorted(acc.matched_relationship_ids)),
            )
            for acc in ordered
        ]
