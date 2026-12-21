"""Evaluation benchmark schemas and deterministic retrieval metric calculators."""

from app.ai.evaluation.metrics import (
    aggregate_retrieval_metrics,
    compute_line_overlap_ratio,
    compute_ndcg_at_k,
    compute_precision_at_k,
    compute_recall_at_k,
    compute_reciprocal_rank,
    evaluate_retrieval_case,
)
from app.ai.evaluation.schemas import (
    DEFAULT_EMBEDDING_COMPARISON_BASELINE,
    BenchmarkCase,
    BenchmarkDataset,
    BenchmarkLineSpan,
    EmbeddingCandidateProfile,
    RetrievalBenchmarkSummary,
    RetrievalCandidateHit,
    RetrievalCaseMetrics,
)

__all__ = [
    "BenchmarkCase",
    "BenchmarkDataset",
    "BenchmarkLineSpan",
    "DEFAULT_EMBEDDING_COMPARISON_BASELINE",
    "EmbeddingCandidateProfile",
    "RetrievalBenchmarkSummary",
    "RetrievalCandidateHit",
    "RetrievalCaseMetrics",
    "aggregate_retrieval_metrics",
    "compute_line_overlap_ratio",
    "compute_ndcg_at_k",
    "compute_precision_at_k",
    "compute_recall_at_k",
    "compute_reciprocal_rank",
    "evaluate_retrieval_case",
]
