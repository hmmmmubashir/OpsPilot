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
    query: str = Field(min_length=1, max_length=2000)
    expected_file_paths: list[str] = Field(default_factory=list)
    expected_entities: list[str] = Field(default_factory=list)
    expected_line_spans: list[BenchmarkLineSpan] = Field(default_factory=list)
    expected_facts: list[str] = Field(default_factory=list)
    should_abstain: bool = False
    notes: str | None = None


class BenchmarkDataset(BaseModel):
    """Versioned benchmark corpus specification for reproducible evaluation."""

    dataset_name: str = Field(min_length=1, max_length=128)
    version: str = Field(default="1.0", min_length=1, max_length=32)
    repository_hint: str | None = None
    cases: list[BenchmarkCase] = Field(min_length=1)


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
    k: int = Field(ge=1)
    recall_at_k: float = Field(ge=0.0, le=1.0)
    precision_at_k: float = Field(ge=0.0, le=1.0)
    reciprocal_rank: float = Field(ge=0.0, le=1.0)
    ndcg_at_k: float = Field(ge=0.0, le=1.0)
    line_span_coverage: float = Field(ge=0.0, le=1.0)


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
