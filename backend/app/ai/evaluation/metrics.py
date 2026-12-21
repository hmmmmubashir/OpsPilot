"""Deterministic retrieval evaluation metrics (Recall@K, Precision@K, MRR, NDCG@K)."""

from __future__ import annotations

import math
from collections.abc import Sequence

from app.ai.evaluation.schemas import (
    BenchmarkCase,
    BenchmarkLineSpan,
    CategoryMetricsSummary,
    RetrievalBenchmarkSummary,
    RetrievalCandidateHit,
    RetrievalCaseMetrics,
)


def compute_recall_at_k(
    retrieved_files: Sequence[str],
    expected_files: Sequence[str],
    *,
    k: int,
) -> float:
    """Compute Recall@K over distinct expected file paths."""
    if k <= 0:
        raise ValueError("k must be positive")
    expected_set = set(expected_files)
    if not expected_set:
        return 1.0 if not retrieved_files[:k] else 0.0
    top_k = set(retrieved_files[:k])
    return len(top_k & expected_set) / len(expected_set)


def compute_precision_at_k(
    retrieved_files: Sequence[str],
    expected_files: Sequence[str],
    *,
    k: int,
) -> float:
    """Compute Precision@K over the top-K retrieved items."""
    if k <= 0:
        raise ValueError("k must be positive")
    top_k = list(retrieved_files[:k])
    if not top_k:
        return 1.0 if not expected_files else 0.0
    expected_set = set(expected_files)
    hits = sum(1 for file_path in top_k if file_path in expected_set)
    return hits / len(top_k)


def compute_reciprocal_rank(
    retrieved_files: Sequence[str],
    expected_files: Sequence[str],
    *,
    k: int | None = None,
) -> float:
    """Compute Reciprocal Rank (1 / 1-based rank of first relevant hit)."""
    expected_set = set(expected_files)
    if not expected_set:
        return 1.0 if not (retrieved_files[:k] if k else retrieved_files) else 0.0
    window = retrieved_files[:k] if k is not None else retrieved_files
    for index, file_path in enumerate(window, start=1):
        if file_path in expected_set:
            return 1.0 / index
    return 0.0


def compute_ndcg_at_k(
    retrieved_files: Sequence[str],
    expected_files: Sequence[str],
    *,
    k: int,
) -> float:
    """Compute binary-relevance NDCG@K deduplicating repeated file hits by first position."""
    if k <= 0:
        raise ValueError("k must be positive")
    expected_set = set(expected_files)
    if not expected_set:
        return 1.0 if not retrieved_files[:k] else 0.0

    seen: set[str] = set()
    dcg = 0.0
    for rank, file_path in enumerate(retrieved_files[:k], start=1):
        if file_path in expected_set and file_path not in seen:
            seen.add(file_path)
            dcg += 1.0 / math.log2(rank + 1)

    ideal_hits = min(len(expected_set), k)
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return dcg / idcg if idcg > 0.0 else 0.0


def compute_line_overlap_ratio(
    hits: Sequence[RetrievalCandidateHit],
    expected_spans: Sequence[BenchmarkLineSpan],
) -> float:
    """Compute fraction of expected line spans overlapped by retrieved hits in the same file."""
    if not expected_spans:
        return 1.0

    covered_ratio_sum = 0.0
    for expected in expected_spans:
        expected_len = expected.end_line - expected.start_line + 1
        covered_lines: set[int] = set()
        for hit in hits:
            if hit.file_path != expected.file_path:
                continue
            overlap_start = max(expected.start_line, hit.start_line)
            overlap_end = min(expected.end_line, hit.end_line)
            if overlap_end >= overlap_start:
                covered_lines.update(range(overlap_start, overlap_end + 1))
        covered_ratio_sum += len(covered_lines) / expected_len
    return covered_ratio_sum / len(expected_spans)


def evaluate_retrieval_case(
    case: BenchmarkCase,
    hits: Sequence[RetrievalCandidateHit],
    *,
    k: int = 5,
    latency_ms: float | None = None,
) -> RetrievalCaseMetrics:
    """Evaluate a single BenchmarkCase deterministically against retrieved candidates."""
    top_k_hits = list(hits[:k])
    retrieved_files = [hit.file_path for hit in top_k_hits]

    if case.should_abstain:
        is_clean = len(top_k_hits) == 0
        score = 1.0 if is_clean else 0.0
        return RetrievalCaseMetrics(
            case_id=case.case_id,
            category=case.category,
            k=k,
            recall_at_k=score,
            precision_at_k=score,
            reciprocal_rank=score,
            ndcg_at_k=score,
            line_span_coverage=score,
            latency_ms=latency_ms,
            retrieved_file_paths=retrieved_files,
            expected_file_paths=[],
        )

    return RetrievalCaseMetrics(
        case_id=case.case_id,
        category=case.category,
        k=k,
        recall_at_k=compute_recall_at_k(retrieved_files, case.expected_file_paths, k=k),
        precision_at_k=compute_precision_at_k(retrieved_files, case.expected_file_paths, k=k),
        reciprocal_rank=compute_reciprocal_rank(retrieved_files, case.expected_file_paths, k=k),
        ndcg_at_k=compute_ndcg_at_k(retrieved_files, case.expected_file_paths, k=k),
        line_span_coverage=compute_line_overlap_ratio(top_k_hits, case.expected_line_spans),
        latency_ms=latency_ms,
        retrieved_file_paths=retrieved_files,
        expected_file_paths=list(case.expected_file_paths),
    )


def compute_category_breakdown(
    case_metrics: Sequence[RetrievalCaseMetrics],
) -> list[CategoryMetricsSummary]:
    """Compute per-category mean retrieval metrics in deterministic category order."""
    grouped: dict[str, list[RetrievalCaseMetrics]] = {}
    for metric in case_metrics:
        grouped.setdefault(metric.category, []).append(metric)

    summaries: list[CategoryMetricsSummary] = []
    for category in sorted(grouped):
        items = grouped[category]
        count = len(items)
        latencies = [m.latency_ms for m in items if m.latency_ms is not None]
        summaries.append(
            CategoryMetricsSummary(
                category=category,
                case_count=count,
                mean_recall_at_k=sum(m.recall_at_k for m in items) / count,
                mean_precision_at_k=sum(m.precision_at_k for m in items) / count,
                mrr=sum(m.reciprocal_rank for m in items) / count,
                mean_ndcg_at_k=sum(m.ndcg_at_k for m in items) / count,
                mean_line_span_coverage=sum(m.line_span_coverage for m in items) / count,
                mean_latency_ms=(sum(latencies) / len(latencies)) if latencies else None,
            )
        )
    return summaries


def aggregate_retrieval_metrics(
    *,
    dataset_name: str,
    strategy: str,
    embedding_model: str,
    embedding_model_revision: str,
    k: int,
    case_metrics: Sequence[RetrievalCaseMetrics],
) -> RetrievalBenchmarkSummary:
    """Compute mean Recall@K, Precision@K, MRR, NDCG@K, and line span coverage."""
    if not case_metrics:
        raise ValueError("case_metrics must contain at least one evaluated case")
    count = len(case_metrics)
    return RetrievalBenchmarkSummary(
        dataset_name=dataset_name,
        strategy=strategy,  # type: ignore[arg-type]
        embedding_model=embedding_model,
        embedding_model_revision=embedding_model_revision,
        k=k,
        case_count=count,
        mean_recall_at_k=sum(m.recall_at_k for m in case_metrics) / count,
        mean_precision_at_k=sum(m.precision_at_k for m in case_metrics) / count,
        mrr=sum(m.reciprocal_rank for m in case_metrics) / count,
        mean_ndcg_at_k=sum(m.ndcg_at_k for m in case_metrics) / count,
        mean_line_span_coverage=sum(m.line_span_coverage for m in case_metrics) / count,
    )
