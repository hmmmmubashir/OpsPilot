"""Pydantic v2 schemas for Task 08 retrieval benchmarks and baseline comparisons."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class BenchmarkLineSpan(BaseModel):
    """Expected line range inside a specific file path."""

    file_path: str = Field(min_length=1, max_length=1024)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_span(self) -> "BenchmarkLineSpan":
        if self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        return self


class BenchmarkCase(BaseModel):
    """Single golden benchmark evaluation question with expected ground-truth targets."""

    case_id: str = Field(min_length=1, max_length=128)
    category: str = Field(default="general", min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=2000)
    source_scope: Literal["all", "code", "docs"] = "all"
    snapshot_tag: str | None = Field(default=None, max_length=64)
    expected_file_paths: list[str] = Field(default_factory=list)
    expected_entities: list[str] = Field(default_factory=list)
    expected_line_spans: list[BenchmarkLineSpan] = Field(default_factory=list)
    expected_facts: list[str] = Field(default_factory=list)
    should_abstain: bool = False
    notes: str | None = None

    @model_validator(mode="after")
    def validate_ground_truth(self) -> "BenchmarkCase":
        if self.should_abstain and self.expected_file_paths:
            raise ValueError("Abstention benchmark cases must not declare expected_file_paths.")
        if not self.should_abstain and not self.expected_file_paths:
            raise ValueError("Non-abstention benchmark cases must declare expected_file_paths.")
        return self


class BenchmarkDataset(BaseModel):
    """Versioned benchmark corpus specification for reproducible evaluation."""

    dataset_name: str = Field(min_length=1, max_length=128)
    version: str = Field(default="1.0", min_length=1, max_length=32)
    repository_hint: str | None = None
    cases: list[BenchmarkCase] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_case_ids(self) -> "BenchmarkDataset":
        seen: set[str] = set()
        for case in self.cases:
            if case.case_id in seen:
                raise ValueError(f"Duplicate benchmark case_id: {case.case_id!r}")
            seen.add(case.case_id)
        return self


class RetrievalCandidateHit(BaseModel):
    """Minimal normalized retrieval candidate fed into metric calculators."""

    file_path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    entity_name: str | None = None
    document_version_id: str | None = None


class RetrievalCaseMetrics(BaseModel):
    """Deterministic per-question retrieval metrics at cutoff K."""

    case_id: str
    category: str = "general"
    k: int = Field(ge=1)
    recall_at_k: float = Field(ge=0.0, le=1.0)
    precision_at_k: float = Field(ge=0.0, le=1.0)
    reciprocal_rank: float = Field(ge=0.0, le=1.0)
    ndcg_at_k: float = Field(ge=0.0, le=1.0)
    line_span_coverage: float = Field(ge=0.0, le=1.0)
    latency_ms: float | None = Field(default=None, ge=0.0)
    retrieved_file_paths: list[str] = Field(default_factory=list)
    expected_file_paths: list[str] = Field(default_factory=list)


class CategoryMetricsSummary(BaseModel):
    """Aggregate metrics broken down by query category."""

    category: str
    case_count: int = Field(ge=1)
    mean_recall_at_k: float = Field(ge=0.0, le=1.0)
    mean_precision_at_k: float = Field(ge=0.0, le=1.0)
    mrr: float = Field(ge=0.0, le=1.0)
    mean_ndcg_at_k: float = Field(ge=0.0, le=1.0)
    mean_line_span_coverage: float = Field(ge=0.0, le=1.0)
    mean_latency_ms: float | None = Field(default=None, ge=0.0)


class RetrievalBenchmarkConfig(BaseModel):
    """Validated retrieval tuning configuration recorded for benchmark reproducibility."""

    label: str = Field(min_length=1, max_length=128)
    strategy: Literal["keyword", "vector", "structural", "hybrid", "hybrid_oske"]
    k: int = Field(default=5, ge=1, le=50)
    rrf_k: int = Field(default=60, ge=1, le=1000)
    candidate_limit: int = Field(default=30, ge=1, le=200)
    dense_candidate_limit: int | None = Field(default=None, ge=1, le=200)
    lexical_allow_or_fallback: bool = True
    structural_seed_limit: int = Field(default=12, ge=1, le=50)
    structural_max_hops: int = Field(default=2, ge=1, le=2)
    structural_max_expanded: int = Field(default=40, ge=1, le=200)
    enable_dense: bool = True
    enable_lexical: bool = True
    enable_structural: bool = True

    @model_validator(mode="after")
    def validate_bounds(self) -> "RetrievalBenchmarkConfig":
        if not (self.enable_dense or self.enable_lexical or self.enable_structural):
            raise ValueError("At least one retrieval lane must be enabled.")
        if self.candidate_limit < self.k:
            raise ValueError("candidate_limit must be greater than or equal to k.")
        return self


class AblationRunReport(BaseModel):
    """Measured aggregate, category-level, latency, and per-case results for one configuration."""

    config: RetrievalBenchmarkConfig
    summary: "RetrievalBenchmarkSummary"
    mean_latency_ms: float = Field(ge=0.0)
    p95_latency_ms: float = Field(ge=0.0)
    category_breakdown: list[CategoryMetricsSummary] = Field(default_factory=list)
    case_results: list[RetrievalCaseMetrics] = Field(default_factory=list)


class OllamaSmokeCheckResult(BaseModel):
    """Observed status and optional live smoke-check telemetry for local Ollama models."""

    base_url: str
    reachable: bool
    installed_models: list[str] = Field(default_factory=list)
    embedding_model_target: str
    embedding_model_installed: bool = False
    generation_model_target: str
    generation_model_installed: bool = False
    smoke_test_executed: bool = False
    smoke_test_passed: bool | None = None
    observed_dimensions: int | None = None
    query_latency_ms: float | None = None
    document_latency_ms: float | None = None
    unavailable_behavior_verified: bool = False
    notes: str = ""


class EvaluationReport(BaseModel):
    """Complete structured evaluation & tuning report generated from real PostgreSQL runs."""

    generated_at: str
    dataset_name: str
    dataset_version: str
    total_cases: int = Field(ge=1)
    categories: list[str]
    provider_name: str
    embedding_model: str
    embedding_model_revision: str
    ablations: list[AblationRunReport]
    tuning_experiments: list[AblationRunReport]
    ollama_verification: OllamaSmokeCheckResult
    limitations: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)


class RetrievalBenchmarkSummary(BaseModel):
    """Aggregated retrieval metrics across a benchmark run (zero invented values)."""

    dataset_name: str
    strategy: Literal["keyword", "vector", "structural", "hybrid", "hybrid_oske"]
    embedding_model: str
    embedding_model_revision: str
    k: int = Field(ge=1)
    case_count: int = Field(ge=1)
    mean_recall_at_k: float = Field(ge=0.0, le=1.0)
    mean_precision_at_k: float = Field(ge=0.0, le=1.0)
    mrr: float = Field(ge=0.0, le=1.0)
    mean_ndcg_at_k: float = Field(ge=0.0, le=1.0)
    mean_line_span_coverage: float = Field(ge=0.0, le=1.0)


class EmbeddingCandidateProfile(BaseModel):
    """Structured comparison entry for local embedding model selection before locking scale."""

    model_name: str
    huggingface_or_ollama_id: str
    dimensions: int = Field(ge=1)
    context_tokens: int = Field(ge=1)
    license_name: str
    requires_task_prefixes: bool
    strengths: str
    trade_offs: str


DEFAULT_EMBEDDING_COMPARISON_BASELINE: tuple[EmbeddingCandidateProfile, ...] = (
    EmbeddingCandidateProfile(
        model_name="nomic-embed-text:v1.5",
        huggingface_or_ollama_id="nomic-ai/nomic-embed-text-v1.5",
        dimensions=768,
        context_tokens=8192,
        license_name="Apache 2.0",
        requires_task_prefixes=True,
        strengths=(
            "Unified 768-dim representation for both English technical docs and code; fits cleanly "
            "in ~275 MB alongside local generation LLMs on RTX 4050 6 GB VRAM; supported by both "
            "Ollama and FastEmbed CPU ONNX."
        ),
        trade_offs=(
            "Requires strict `search_document:` and `search_query:` prefixes; slightly less "
            "specialized on dense multi-language code syntax than pure code-trained embedders."
        ),
    ),
    EmbeddingCandidateProfile(
        model_name="jina-embeddings-v2-base-code",
        huggingface_or_ollama_id="jinaai/jina-embeddings-v2-base-code",
        dimensions=768,
        context_tokens=8192,
        license_name="Apache 2.0",
        requires_task_prefixes=False,
        strengths=(
            "Trained specifically on code/docstring pairs across 30+ languages with matching "
            "768-dim, 8192-token footprint; strong candidate for Milestone 5 ablation testing."
        ),
        trade_offs=(
            "Weaker on general non-code natural-language PDFs/runbooks; lacks pre-packaged parity "
            "across both standard Ollama library tags and FastEmbed default registries."
        ),
    ),
)
