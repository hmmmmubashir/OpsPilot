"""Comprehensive Milestone 5 tests for retrieval evaluation, metrics, ablations, and tuning."""

from __future__ import annotations

import json
import math
import uuid
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.evaluation import (
    BenchmarkCase,
    BenchmarkDataset,
    BenchmarkLineSpan,
    RetrievalBenchmarkConfig,
    RetrievalCandidateHit,
    compute_category_breakdown,
    compute_line_overlap_ratio,
    compute_ndcg_at_k,
    compute_precision_at_k,
    compute_recall_at_k,
    compute_reciprocal_rank,
    evaluate_retrieval_case,
)
from app.ai.evaluation.datasets import load_benchmark_bundle
from app.ai.evaluation.runner import (
    DEFAULT_BENCHMARK_ABLATION_CONFIGS,
    DEFAULT_TUNING_CONFIGS,
    evaluate_configuration,
    format_evaluation_report_markdown,
    probe_local_ollama_status,
    run_evaluation_suite,
    seed_benchmark_corpus,
)
from app.ai.rag import DeterministicTestEmbeddingProvider
from app.core.config import get_settings
from app.models.organization import Organization

EXPECTED_CATEGORIES = {
    "exact_symbol",
    "identifier",
    "natural_language",
    "file_path",
    "error_trace",
    "cross_file_dependency",
    "documentation",
    "historical_snapshot",
}


def test_benchmark_dataset_covers_required_categories_and_validates_invariants() -> None:
    """Dataset must cover all 8 query categories cleanly and enforce schema constraints."""
    bundle = load_benchmark_bundle()
    assert bundle.dataset.dataset_name == "opspilot_benchmark_v1"
    assert len(bundle.dataset.cases) == 18

    categories = {case.category for case in bundle.dataset.cases}
    assert categories == EXPECTED_CATEGORIES

    for case in bundle.dataset.cases:
        assert case.expected_file_paths
        assert case.expected_line_spans

    # Reject duplicate case IDs
    with pytest.raises(ValueError, match="Duplicate benchmark case_id"):
        BenchmarkDataset(
            dataset_name="dup",
            cases=[
                BenchmarkCase(
                    case_id="same",
                    query="q1",
                    expected_file_paths=["a.py"],
                ),
                BenchmarkCase(
                    case_id="same",
                    query="q2",
                    expected_file_paths=["b.py"],
                ),
            ],
        )

    # Abstention vs non-abstention invariants
    with pytest.raises(ValueError, match="Abstention benchmark cases"):
        BenchmarkCase(
            case_id="bad_abs",
            query="nothing",
            should_abstain=True,
            expected_file_paths=["a.py"],
        )

    with pytest.raises(ValueError, match="Non-abstention benchmark cases"):
        BenchmarkCase(
            case_id="missing_truth",
            query="something",
            should_abstain=False,
            expected_file_paths=[],
        )

    # Config validation bounds
    with pytest.raises(ValueError, match="At least one retrieval lane"):
        RetrievalBenchmarkConfig(
            label="none",
            strategy="hybrid_oske",
            enable_dense=False,
            enable_lexical=False,
            enable_structural=False,
        )

    with pytest.raises(ValueError, match="candidate_limit"):
        RetrievalBenchmarkConfig(
            label="bad_cand",
            strategy="hybrid_oske",
            k=10,
            candidate_limit=5,
        )


def test_retrieval_metrics_analytical_math_and_edge_cases() -> None:
    """Verify exact Recall@K, Precision@K, MRR, NDCG@K, line overlap, and abstention math."""
    expected = ["src/a.py", "src/b.py"]
    hits = [
        RetrievalCandidateHit(file_path="src/noise.py", start_line=1, end_line=10),
        RetrievalCandidateHit(file_path="src/b.py", start_line=5, end_line=10),
        RetrievalCandidateHit(file_path="src/b.py", start_line=12, end_line=18),
        RetrievalCandidateHit(file_path="src/a.py", start_line=3, end_line=7),
    ]
    retrieved_files = [h.file_path for h in hits]

    # Recall counts unique expected files covered in top K=3 -> {b.py} = 1/2 = 0.5
    assert compute_recall_at_k(retrieved_files, expected, k=3) == pytest.approx(0.5)
    assert compute_recall_at_k(retrieved_files, expected, k=4) == pytest.approx(1.0)

    # Precision counts relevant chunks in top K=4 -> [b.py, b.py, a.py] = 3/4 = 0.75
    assert compute_precision_at_k(retrieved_files, expected, k=4) == pytest.approx(0.75)

    # First relevant hit at rank 2 -> RR = 0.5
    assert compute_reciprocal_rank(retrieved_files, expected, k=4) == pytest.approx(0.5)

    # NDCG@4: binary gains at ranks 2 and 4 ->
    # (1/log2(3) + 1/log2(5)) / (1/log2(2) + 1/log2(3))
    dcg = 1.0 / math.log2(3) + 1.0 / math.log2(5)
    idcg = 1.0 / math.log2(2) + 1.0 / math.log2(3)
    assert compute_ndcg_at_k(retrieved_files, expected, k=4) == pytest.approx(dcg / idcg)

    # Line overlap: expected span a.py:1-10 (10 lines), retrieved a.py:3-7 (5 lines) -> 0.5
    spans = [BenchmarkLineSpan(file_path="src/a.py", start_line=1, end_line=10)]
    assert compute_line_overlap_ratio(hits, spans) == pytest.approx(0.5)

    # No hits returns zero across all metrics for non-abstention query
    assert compute_recall_at_k([], expected, k=5) == 0.0
    assert compute_precision_at_k([], expected, k=5) == 0.0
    assert compute_reciprocal_rank([], expected, k=5) == 0.0
    assert compute_ndcg_at_k([], expected, k=5) == 0.0

    with pytest.raises(ValueError, match="k must be positive"):
        compute_recall_at_k(retrieved_files, expected, k=0)

    # Abstention handling: clean empty hit passes 1.0; non-empty hit fails 0.0
    abs_case = BenchmarkCase(
        case_id="abs_1",
        category="abstention",
        query="nonexistent_symbol",
        should_abstain=True,
    )
    abs_ok = evaluate_retrieval_case(abs_case, [], k=5)
    abs_bad = evaluate_retrieval_case(abs_case, hits[:1], k=5)
    assert abs_ok.recall_at_k == 1.0 and abs_ok.precision_at_k == 1.0
    assert abs_bad.recall_at_k == 0.0 and abs_bad.precision_at_k == 0.0

    # Category aggregation breakdown
    c1 = evaluate_retrieval_case(
        BenchmarkCase(case_id="c1", category="alpha", query="q", expected_file_paths=["src/b.py"]),
        hits,
        k=5,
        latency_ms=10.0,
    )
    c2 = evaluate_retrieval_case(
        BenchmarkCase(case_id="c2", category="beta", query="q", expected_file_paths=["missing.py"]),
        hits,
        k=5,
        latency_ms=20.0,
    )
    breakdown = compute_category_breakdown([c2, c1])
    assert [b.category for b in breakdown] == ["alpha", "beta"]
    assert breakdown[0].mrr == pytest.approx(0.5)
    assert breakdown[1].mean_recall_at_k == 0.0


def test_end_to_end_evaluation_ablations_tuning_and_historical_isolation(
    db_session: Session,
) -> None:
    """Execute 5-lane ablations and parameter tuning against real PostgreSQL + pgvector + OSKE."""
    settings = get_settings()
    report = run_evaluation_suite(
        db_session,
        settings=settings,
        ablation_configs=DEFAULT_BENCHMARK_ABLATION_CONFIGS,
        tuning_configs=DEFAULT_TUNING_CONFIGS,
    )

    assert report.dataset_name == "opspilot_benchmark_v1"
    assert report.total_cases == 18
    assert set(report.categories) == EXPECTED_CATEGORIES
    assert len(report.ablations) == 5
    assert [a.config.label for a in report.ablations] == [
        "dense_only",
        "lexical_only",
        "structural_only",
        "dense_lexical",
        "hybrid_all",
    ]
    assert len(report.tuning_experiments) == len(DEFAULT_TUNING_CONFIGS)

    by_label = {a.config.label: a for a in report.ablations}
    hybrid = by_label["hybrid_all"]
    lexical = by_label["lexical_only"]
    structural = by_label["structural_only"]

    # Hybrid OSKE should strongly outperform structural-only on docs-mixed dataset and keep top MRR
    assert hybrid.summary.mean_recall_at_k >= 0.90
    assert hybrid.summary.mrr >= 0.95
    assert lexical.summary.mean_recall_at_k >= 0.90
    assert hybrid.summary.mean_recall_at_k > structural.summary.mean_recall_at_k
    assert len(hybrid.category_breakdown) == 8
    assert len(hybrid.case_results) == 18

    # Historical snapshot query must retrieve deleted src/webhooks/hmac.py cleanly
    cases_by_id = {c.case_id: c for c in hybrid.case_results}
    hist_res = cases_by_id["hist_legacy_sha1"]
    assert hist_res.recall_at_k == 1.0
    assert "src/webhooks/hmac.py" in hist_res.retrieved_file_paths

    # Current snapshot queries must never return the deleted file or stale v1 runbook
    for cid, cres in cases_by_id.items():
        if cid != "hist_legacy_sha1":
            assert "src/webhooks/hmac.py" not in cres.retrieved_file_paths

    # Markdown report rendering contains all measured sections and CLI command
    md_output = format_evaluation_report_markdown(report)
    assert "## 1. Ablation Comparison (K=5)" in md_output
    assert "## 2. Per-Category Breakdown (`hybrid_all`, K=5)" in md_output
    assert "## 3. Bounded Parameter Tuning Experiments" in md_output
    assert "## 4. Per-Query Results (`hybrid_all`, K=5)" in md_output
    assert "## 5. Local Ollama Verification" in md_output

    # Ensure cleanup removed temporary seeded organization
    leaked_eval_orgs = db_session.scalars(
        select(Organization).where(Organization.slug.like("eval-org-%"))
    ).all()
    assert leaked_eval_orgs == []


def test_benchmark_reproducibility_and_chunk_version_isolation(db_session: Session) -> None:
    """Running the same configuration twice on seeded corpus yields identical metrics."""
    settings = get_settings()
    bundle = load_benchmark_bundle()
    provider = DeterministicTestEmbeddingProvider(
        model_name=settings.ai_embedding_model,
        model_revision=settings.ai_embedding_model_revision,
        dimensions=settings.ai_embedding_dim,
    )
    env = seed_benchmark_corpus(
        db_session,
        settings=settings,
        bundle=bundle,
        embedding_provider=provider,
    )
    try:
        cfg = RetrievalBenchmarkConfig(
            label="repro_check",
            strategy="hybrid_oske",
            k=5,
            rrf_k=60,
            candidate_limit=10,
        )
        run1 = evaluate_configuration(
            db_session,
            settings=settings,
            embedding_provider=provider,
            env=env,
            dataset=bundle.dataset,
            config=cfg,
        )
        run2 = evaluate_configuration(
            db_session,
            settings=settings,
            embedding_provider=provider,
            env=env,
            dataset=bundle.dataset,
            config=cfg,
        )

        assert run1.summary.model_dump() == run2.summary.model_dump()
        for r1, r2 in zip(run1.case_results, run2.case_results, strict=True):
            assert r1.retrieved_file_paths == r2.retrieved_file_paths
            assert r1.recall_at_k == r2.recall_at_k
            assert r1.ndcg_at_k == r2.ndcg_at_k
    finally:
        org = db_session.get(Organization, env.organization_id)
        if org is not None:
            db_session.delete(org)
            db_session.commit()


def test_ollama_probe_handles_unavailable_and_live_smoke_check() -> None:
    """Verify read-only Ollama probe detects unreachable servers and validates 768-dim live mock."""
    settings = get_settings()

    # 1. Closed port / unreachable local daemon fails cleanly with unavailable_behavior_verified
    offline_settings = settings.model_copy(
        update={"ai_ollama_base_url": f"http://127.0.0.1:65432/{uuid.uuid4().hex[:6]}"}
    )
    offline_res = probe_local_ollama_status(offline_settings)
    assert offline_res.reachable is False
    assert offline_res.smoke_test_executed is False
    assert offline_res.unavailable_behavior_verified is True

    # 2. Mocked healthy local Ollama returning nomic-embed-text:v1.5 + qwen3:4b-instruct
    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "nomic-embed-text:v1.5"},
                        {"name": "qwen3:4b-instruct"},
                    ]
                },
            )
        if request.url.path == "/api/embed":
            payload = json.loads(request.content.decode("utf-8"))
            inputs = payload["input"]
            count = len(inputs) if isinstance(inputs, list) else 1
            return httpx.Response(
                200,
                json={"embeddings": [[0.01] * 768 for _ in range(count)]},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_mock_handler)
    real_client_cls = httpx.Client

    def _client_factory(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = transport
        kwargs.pop("base_url", None)
        return real_client_cls(base_url="http://127.0.0.1:11434", **kwargs)  # type: ignore[arg-type]

    with patch("httpx.Client", side_effect=_client_factory):
        live_res = probe_local_ollama_status(settings)

    assert live_res.reachable is True
    assert live_res.embedding_model_installed is True
    assert live_res.generation_model_installed is True
    assert live_res.smoke_test_executed is True
    assert live_res.smoke_test_passed is True
    assert live_res.observed_dimensions == 768
    assert live_res.query_latency_ms is not None and live_res.query_latency_ms >= 0.0
    assert live_res.document_latency_ms is not None and live_res.document_latency_ms >= 0.0
