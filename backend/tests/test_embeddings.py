"""Offline unit tests for Task 08 Milestone 1 embedding providers and prefix helpers."""

from __future__ import annotations

import json
import math

import httpx
import pytest

from app.ai.rag.embeddings import (
    DEFAULT_EMBEDDING_DIM,
    DEFAULT_EMBEDDING_MODEL,
    DeterministicTestEmbeddingProvider,
    EmbeddingDimensionMismatchError,
    EmbeddingProvider,
    EmbeddingProviderUnavailableError,
    EmbeddingTimeoutError,
    EmbeddingValidationError,
    FastEmbedOnnxProvider,
    OllamaEmbeddingProvider,
    build_document_embedding_input,
    build_embedding_provider,
    build_query_embedding_input,
)
from app.core.config import Settings


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_canonical_prefixes_and_embedding_input_hash_reproducibility() -> None:
    first = build_document_embedding_input(
        "def verify_jwt(token: str) -> dict:",
        context_prefix="File: backend/app/core/security.py | Scope: verify_jwt",
    )
    second = build_document_embedding_input(
        "def verify_jwt(token: str) -> dict:",
        context_prefix="  File: backend/app/core/security.py | Scope: verify_jwt  ",
    )
    changed_prefix = build_document_embedding_input(
        "def verify_jwt(token: str) -> dict:",
        context_prefix="File: backend/app/core/other.py | Scope: verify_jwt",
    )
    no_prefix = build_document_embedding_input("def verify_jwt(token: str) -> dict:")

    assert first.text == (
        "search_document: File: backend/app/core/security.py | Scope: verify_jwt\n\n"
        "def verify_jwt(token: str) -> dict:"
    )
    assert (
        first.chunk_hash
        == second.chunk_hash
        == changed_prefix.chunk_hash
        == no_prefix.chunk_hash
    )
    assert first.embedding_input_hash == second.embedding_input_hash
    assert first.embedding_input_hash != changed_prefix.embedding_input_hash
    assert first.embedding_input_hash != no_prefix.embedding_input_hash

    assert build_query_embedding_input("  Why does login return 401? ") == (
        "search_query: Why does login return 401?"
    )


def test_ollama_provider_request_construction_batching_and_prefixes() -> None:
    recorded_batches: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            payload = json.loads(request.content.decode("utf-8"))
            recorded_batches.append(payload)
            batch_inputs = payload["input"]
            vectors = [[float(idx + 1)] * DEFAULT_EMBEDDING_DIM for idx in range(len(batch_inputs))]
            return httpx.Response(200, json={"embeddings": vectors})
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "modified_at": "2026-12-20T00:00:00Z",
                    "model_info": {
                        "general.architecture": "nomic-bert",
                        "general.quantization_version": 2,
                    },
                },
            )
        return httpx.Response(404)

    client = httpx.Client(
        base_url="http://127.0.0.1:11434",
        transport=httpx.MockTransport(handler),
    )
    provider = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        batch_size=2,
        http_client=client,
    )
    assert isinstance(provider, EmbeddingProvider)
    assert provider.metadata.model_name == DEFAULT_EMBEDDING_MODEL
    assert provider.metadata.dimensions == DEFAULT_EMBEDDING_DIM
    assert provider.fetch_model_revision() == "v1.5:nomic-bert:q2"

    doc_vectors = provider.embed_documents(
        [
            ("first chunk", "File: a.py"),
            ("second chunk", None),
            "third chunk",
        ]
    )
    assert len(doc_vectors) == 3
    assert len(recorded_batches) == 2
    assert recorded_batches[0] == {
        "model": "nomic-embed-text:v1.5",
        "input": [
            "search_document: File: a.py\n\nfirst chunk",
            "search_document: second chunk",
        ],
        "truncate": True,
    }
    assert recorded_batches[1] == {
        "model": "nomic-embed-text:v1.5",
        "input": ["search_document: third chunk"],
        "truncate": True,
    }

    query_vec = provider.embed_query("refresh token grace period")
    assert len(query_vec) == DEFAULT_EMBEDDING_DIM
    assert recorded_batches[2]["input"] == ["search_query: refresh token grace period"]


def test_ollama_provider_validates_dimensions_timeouts_and_unavailable_errors() -> None:
    def bad_dim_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3]]})

    bad_dim_provider = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(bad_dim_handler),
        ),
    )
    with pytest.raises(EmbeddingDimensionMismatchError, match="expected 768"):
        bad_dim_provider.embed_query("hello")

    def wrong_count_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": []})

    wrong_count_provider = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(wrong_count_handler),
        ),
    )
    with pytest.raises(EmbeddingDimensionMismatchError, match="Expected 1 embedding vectors"):
        wrong_count_provider.embed_document("some text")

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_provider = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        timeout_seconds=1.5,
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(timeout_handler),
        ),
    )
    with pytest.raises(EmbeddingTimeoutError, match="1.5s"):
        timeout_provider.embed_query("test")

    def connect_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    down_provider = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(connect_error_handler),
        ),
    )
    with pytest.raises(EmbeddingProviderUnavailableError, match="unreachable"):
        down_provider.embed_query("test")

    def model_missing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model not found"})

    missing_provider = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(model_missing_handler),
        ),
    )
    with pytest.raises(EmbeddingProviderUnavailableError, match="not installed locally"):
        missing_provider.embed_query("test")


def test_fastembed_provider_request_construction_prefixes_and_validation() -> None:
    seen_batches: list[tuple[list[str], int]] = []

    class FakeFastEmbedBackend:
        def embed(
            self,
            documents: list[str],
            batch_size: int = 256,
            parallel: int | None = None,
            **kwargs: object,
        ) -> list[list[float]]:
            del parallel, kwargs
            seen_batches.append((list(documents), batch_size))
            return [[0.01] * DEFAULT_EMBEDDING_DIM for _ in documents]

    provider = FastEmbedOnnxProvider(
        model_name="nomic-embed-text:v1.5",
        batch_size=2,
        backend=FakeFastEmbedBackend(),
    )
    assert provider.metadata.model_name == "nomic-ai/nomic-embed-text-v1.5"
    assert provider.metadata.dimensions == 768

    vecs = provider.embed_documents(["alpha", ("beta", "Doc: guide.md"), "gamma"])
    assert len(vecs) == 3
    assert seen_batches == [
        (["search_document: alpha", "search_document: Doc: guide.md\n\nbeta"], 2),
        (["search_document: gamma"], 1),
    ]

    q_vec = provider.embed_query("login 401")
    assert len(q_vec) == 768
    assert seen_batches[2] == (["search_query: login 401"], 1)

    with pytest.raises(EmbeddingDimensionMismatchError, match="requires 768 dimensions"):
        FastEmbedOnnxProvider(model_name="nomic-embed-text:v1.5", dimensions=384)

    class NonFiniteBackend:
        def embed(
            self,
            documents: list[str],
            batch_size: int = 256,
            parallel: int | None = None,
            **kwargs: object,
        ) -> list[list[float]]:
            del batch_size, parallel, kwargs
            return [[0.0] * 767 + [float("nan")] for _ in documents]

    nan_provider = FastEmbedOnnxProvider(
        model_name="nomic-embed-text:v1.5",
        backend=NonFiniteBackend(),
    )
    with pytest.raises(EmbeddingDimensionMismatchError, match="non-finite"):
        nan_provider.embed_query("nan test")


def test_deterministic_provider_empty_limits_and_settings_factory() -> None:
    provider = DeterministicTestEmbeddingProvider(max_input_chars=120)
    assert provider.embed_documents([]) == []

    with pytest.raises(EmbeddingValidationError, match="must not be empty"):
        provider.embed_query("   ")
    with pytest.raises(EmbeddingValidationError, match="must not be empty"):
        provider.embed_document("\n\t ")
    with pytest.raises(EmbeddingValidationError, match="exceeds limit"):
        provider.embed_document("x" * 200)

    doc_auth = provider.embed_document(
        "def verify_jwt_access_token(token: str): return decode(token)",
        context_prefix="File: backend/app/core/security.py",
    )
    doc_other = provider.embed_document(
        "CREATE TABLE organizations (id UUID PRIMARY KEY)",
        context_prefix="File: schema.sql",
    )
    query_auth = provider.embed_query("verify_jwt_access_token security decode")

    assert math.isclose(math.sqrt(sum(v * v for v in doc_auth)), 1.0, rel_tol=1e-6)
    assert _cosine(query_auth, doc_auth) > _cosine(query_auth, doc_other)
    assert doc_auth == provider.embed_document(
        "def verify_jwt_access_token(token: str): return decode(token)",
        context_prefix="File: backend/app/core/security.py",
    )

    det_settings = Settings(
        ai_embedding_provider="deterministic",
        ai_embedding_batch_size=8,
        ai_embedding_concurrency=1,
    )
    built_det = build_embedding_provider(det_settings)
    assert isinstance(built_det, DeterministicTestEmbeddingProvider)
    assert built_det.metadata.dimensions == 768

    # Probe an unused local port so Ollama is unreachable and CPU fallback engages cleanly
    fallback_settings = Settings(
        ai_embedding_provider="ollama",
        ai_ollama_base_url="http://127.0.0.1:59999",
        ai_embedding_cpu_fallback_enabled=True,
    )
    built_fallback = build_embedding_provider(fallback_settings, probe_ollama=True)
    assert isinstance(built_fallback, FastEmbedOnnxProvider)
