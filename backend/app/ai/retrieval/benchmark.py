"""Evaluation harness comparing dense, lexical, structural, and hybrid RRF ablations."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.ai.evaluation.metrics import aggregate_retrieval_metrics, evaluate_retrieval_case
from app.ai.evaluation.schemas import (
    BenchmarkCase,
    BenchmarkDataset,
    BenchmarkLineSpan,
    RetrievalBenchmarkSummary,
    RetrievalCandidateHit,
)
from app.ai.rag.embeddings import EmbeddingProvider
from app.ai.retrieval.orchestrator import RetrievalOrchestrator
from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class AblationProfile:
    """Lane toggle configuration mapped to canonical evaluation strategy identifiers."""

    label: str
    strategy: str
    enable_dense: bool
    enable_lexical: bool
    enable_structural: bool


DEFAULT_ABLATION_PROFILES: tuple[AblationProfile, ...] = (
    AblationProfile("dense_only", "vector", True, False, False),
    AblationProfile("lexical_only", "keyword", False, True, False),
    AblationProfile("structural_only", "structural", False, False, True),
    AblationProfile("dense_lexical", "hybrid", True, True, False),
    AblationProfile("hybrid_all", "hybrid_oske", True, True, True),
)


def build_default_hybrid_benchmark_fixture() -> BenchmarkDataset:
    """Construct an initial deterministic multi-source benchmark dataset (no fabricated scores)."""
    return BenchmarkDataset(
        dataset_name="opspilot_m4_initial_hybrid_fixture",
        version="1.0",
        repository_hint="synthetic-auth-service",
        cases=[
            BenchmarkCase(
                case_id="exact_symbol_call",
                query="Where does SessionController call verify_token?",
                expected_file_paths=["src/auth/controller.py", "src/auth/tokens.py"],
                expected_entities=["SessionController", "verify_token"],
                expected_line_spans=[
                    BenchmarkLineSpan(file_path="src/auth/controller.py", start_line=6, end_line=15)
                ],
            ),
            BenchmarkCase(
                case_id="error_code_and_runbook",
                query="ERR_SESSION_ROTATION_REUSE incident mitigation",
                expected_file_paths=["docs/runbook.md"],
                expected_line_spans=[
                    BenchmarkLineSpan(file_path="docs/runbook.md", start_line=1, end_line=10)
                ],
            ),
            BenchmarkCase(
                case_id="camel_case_interface",
                query="TokenVerifier validate_signature",
                expected_file_paths=["src/auth/tokens.py"],
                expected_line_spans=[
                    BenchmarkLineSpan(file_path="src/auth/tokens.py", start_line=1, end_line=12)
                ],
            ),
            BenchmarkCase(
                case_id="two_hop_structural_dependency",
                query="handle_login",
                expected_file_paths=["src/auth/controller.py", "src/auth/tokens.py"],
                expected_entities=["handle_login", "verify_token"],
            ),
        ],
    )


def evaluate_retrieval_ablations(
    db: Session,
    *,
    settings: Settings,
    embedding_provider: EmbeddingProvider,
    organization_id: uuid.UUID,
    project_id: uuid.UUID,
    dataset: BenchmarkDataset,
    k: int = 5,
) -> dict[str, RetrievalBenchmarkSummary]:
    """Run all five ablation modes deterministically against PostgreSQL & pgvector."""
    orchestrator = RetrievalOrchestrator(
        db,
        settings=settings,
        embedding_provider=embedding_provider,
    )
    meta = embedding_provider.metadata
    summaries: dict[str, RetrievalBenchmarkSummary] = {}

    for profile in DEFAULT_ABLATION_PROFILES:
        case_metrics = []
        for case in dataset.cases:
            res = orchestrator.search(
                organization_id=organization_id,
                project_id=project_id,
                query=case.query,
                limit=k,
                enable_dense=profile.enable_dense,
                enable_lexical=profile.enable_lexical,
                enable_structural=profile.enable_structural,
            )
            hits = [
                RetrievalCandidateHit(
                    file_path=ev.file_path,
                    start_line=ev.start_line,
                    end_line=ev.end_line,
                    document_version_id=str(ev.document_version_id),
                )
                for ev in res.evidence
            ]
            case_metrics.append(evaluate_retrieval_case(case, hits, k=k))

        summaries[profile.label] = aggregate_retrieval_metrics(
            dataset_name=dataset.dataset_name,
            strategy=profile.strategy,  # type: ignore[arg-type]
            embedding_model=meta.model_name,
            embedding_model_revision=meta.model_revision,
            k=k,
            case_metrics=case_metrics,
        )
    return summaries
