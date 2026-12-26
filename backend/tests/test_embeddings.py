"""Offline unit tests for Task 08 Milestone 1 embedding providers and prefix helpers."""

from __future__ import annotations

import json
import math

import httpx
import pytest

from app.ai.rag.embeddings import (
    DEFAULT_EMBEDDING_DIM,
    DEFAULT_EMBEDDING_MAX_TOKENS,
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
    estimate_token_count,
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
        first.chunk_hash == second.chunk_hash == changed_prefix.chunk_hash == no_prefix.chunk_hash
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
        "truncate": False,
    }
    assert recorded_batches[1] == {
        "model": "nomic-embed-text:v1.5",
        "input": ["search_document: third chunk"],
        "truncate": False,
    }

    canonical_first = build_document_embedding_input("first chunk", context_prefix="File: a.py")
    assert recorded_batches[0]["input"][0] == canonical_first.text

    query_vec = provider.embed_query("refresh token grace period")
    assert len(query_vec) == DEFAULT_EMBEDDING_DIM
    assert recorded_batches[2]["input"] == ["search_query: refresh token grace period"]

    # Also verify immutable /api/tags digest provenance and exact tag checks
    expected_digest = "0a109f422b47e3a30ba2b10eca18548e" + "944e8a23073ee3f3e947efcf3c45e59f"

    def tag_only_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "nomic-embed-text:v1.5",
                            "digest": expected_digest,
                        }
                    ]
                },
            )
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "modified_at": "2026-12-26T00:00:00Z",
                    "model_info": {"general.file_type": 1},
                },
            )
        return httpx.Response(404)

    digest_provider = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(tag_only_handler),
        ),
    )
    assert digest_provider.is_available() is True
    assert digest_provider.fetch_model_revision() == "v1.5@sha256:0a109f422b47e3a3"

    wrong_tag_provider = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(
                lambda req: (
                    httpx.Response(200, json={"models": [{"name": "nomic-embed-text:latest"}]})
                    if req.url.path == "/api/tags"
                    else httpx.Response(404)
                )
            ),
        ),
    )
    assert wrong_tag_provider.is_available() is False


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

    def context_exceeded_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": "the input length exceeds the context length"},
        )

    context_err_provider = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(context_exceeded_handler),
        ),
    )
    with pytest.raises(EmbeddingValidationError, match="without truncation"):
        context_err_provider.embed_document("valid chars but server context rejected")

    # Pre-flight token limit prevents oversized input from hitting runtime at all
    token_capped_ollama = OllamaEmbeddingProvider(
        base_url="http://127.0.0.1:11434",
        max_input_chars=10_000,
        max_input_tokens=5,
        http_client=httpx.Client(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(context_exceeded_handler),
        ),
    )
    with pytest.raises(EmbeddingValidationError, match="silent truncation"):
        token_capped_ollama.embed_document("one two three four five six seven")


def test_fastembed_provider_request_construction_prefixes_and_validation() -> None:
    class _Encoding:
        def __init__(self, ids: list[int]) -> None:
            self.ids = ids

    class _CloneableFakeTokenizer:
        """Simulates HuggingFace `tokenizers.Tokenizer` with initialization-time truncation."""

        def __init__(self, max_length: int | None = 8192) -> None:
            self.truncation: dict[str, int] | None = (
                {"max_length": max_length} if max_length is not None else None
            )

        def to_str(self) -> str:
            max_len = self.truncation["max_length"] if self.truncation else None
            return json.dumps({"max_length": max_len})

        @classmethod
        def from_str(cls, data: str) -> _CloneableFakeTokenizer:
            parsed = json.loads(data)
            return cls(max_length=parsed["max_length"])

        def no_truncation(self) -> None:
            self.truncation = None

        def encode(self, text: str, add_special_tokens: bool = True) -> _Encoding:
            words = text.split()
            ids = list(range(len(words) + (2 if add_special_tokens else 0)))
            if self.truncation is not None:
                ids = ids[: self.truncation["max_length"]]
            return _Encoding(ids)

    seen_batches: list[tuple[list[str], int]] = []

    class FakeFastEmbedBackend:
        class _InnerModel:
            def __init__(self, max_length: int = 8192) -> None:
                self.tokenizer = _CloneableFakeTokenizer(max_length=max_length)

        def __init__(self, max_length: int = 8192) -> None:
            self.model = self._InnerModel(max_length=max_length)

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

    fake_backend = FakeFastEmbedBackend(max_length=8192)
    provider = FastEmbedOnnxProvider(
        model_name="nomic-embed-text:v1.5",
        batch_size=2,
        backend=fake_backend,
    )
    assert provider.metadata.model_name == "nomic-ai/nomic-embed-text-v1.5"
    assert provider.metadata.dimensions == 768
    assert provider.metadata.max_input_tokens == DEFAULT_EMBEDDING_MAX_TOKENS

    vecs = provider.embed_documents(["alpha", ("beta", "Doc: guide.md"), "gamma"])
    assert len(vecs) == 3
    assert seen_batches == [
        (["search_document: alpha", "search_document: Doc: guide.md\n\nbeta"], 2),
        (["search_document: gamma"], 1),
    ]

    q_vec = provider.embed_query("login 401")
    assert len(q_vec) == 768
    assert seen_batches[2] == (["search_query: login 401"], 1)
    # Backend's own shared tokenizer MUST keep its original truncation setting intact
    assert fake_backend.model.tokenizer.truncation == {"max_length": 8192}

    with pytest.raises(EmbeddingDimensionMismatchError, match="schema requires 768"):
        FastEmbedOnnxProvider(model_name="nomic-embed-text:v1.5", dimensions=384)
    with pytest.raises(EmbeddingValidationError, match="1..8192"):
        FastEmbedOnnxProvider(model_name="nomic-embed-text:v1.5", max_input_tokens=9000)

    # Oversized input where backend tokenizer truncates at 16 tokens must still be caught & rejected
    # before backend.embed() is ever called, without mutating backend.model.tokenizer.
    trunc_calls: list[list[str]] = []

    class TruncatingBackend(FakeFastEmbedBackend):
        def embed(
            self,
            documents: list[str],
            batch_size: int = 256,
            parallel: int | None = None,
            **kwargs: object,
        ) -> list[list[float]]:
            del batch_size, parallel, kwargs
            trunc_calls.append(list(documents))
            return [[0.01] * DEFAULT_EMBEDDING_DIM for _ in documents]

    trunc_backend = TruncatingBackend(max_length=16)
    trunc_provider = FastEmbedOnnxProvider(
        model_name="nomic-embed-text:v1.5",
        max_input_chars=10_000,
        max_input_tokens=8192,
        backend=trunc_backend,
    )
    # 20 words + prefix + 2 special tokens = 23 tokens > 16; backend tokenizer alone caps at 16
    oversized_text = " ".join(f"tok{i}" for i in range(20))
    assert len(trunc_backend.model.tokenizer.encode(oversized_text).ids) == 16
    with pytest.raises(EmbeddingValidationError, match="refusing silent truncation"):
        trunc_provider.embed_document(oversized_text)
    assert trunc_calls == []
    assert trunc_backend.model.tokenizer.truncation == {"max_length": 16}

    # Normal-sized input passes and dispatches cleanly
    ok_vec = trunc_provider.embed_document("normal short chunk")
    assert len(ok_vec) == 768
    assert len(trunc_calls) == 1

    # Uncloneable / missing tokenizer fails safely rather than silently proceeding
    class UnverifiableBackend:
        class _InnerModel:
            class _NonCloneableTokenizer:
                @staticmethod
                def encode(text: str) -> list[int]:
                    return [1, 2, 3][: len(text)]

            tokenizer = _NonCloneableTokenizer()

        model = _InnerModel()

        def embed(self, documents: list[str], **kwargs: object) -> list[list[float]]:
            del kwargs
            raise AssertionError("embed() must not be called when tokenizer cannot be verified")

    unverifiable_provider = FastEmbedOnnxProvider(
        model_name="nomic-embed-text:v1.5",
        backend=UnverifiableBackend(),
    )
    with pytest.raises(EmbeddingValidationError, match="non-truncating tokenizer"):
        unverifiable_provider.embed_query("check failure")

    class NonFiniteBackend(FakeFastEmbedBackend):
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


def test_settings_enforce_768d_compatible_models_and_4096_llm_context() -> None:
    defaults = Settings()
    assert defaults.ai_embedding_model == "nomic-embed-text:v1.5"
    assert defaults.ai_embedding_dim == 768
    assert defaults.ai_llm_model == "qwen3:4b-instruct"
    assert defaults.ai_llm_context_window == 4096
    assert estimate_token_count("def verify_jwt(token):") >= 4

    with pytest.raises(ValueError, match="768"):
        Settings(ai_embedding_dim=384)

    with pytest.raises(ValueError, match="8192"):
        Settings(ai_embedding_max_input_tokens=8193)

    with pytest.raises(EmbeddingValidationError, match="1..8192"):
        OllamaEmbeddingProvider(
            base_url="http://127.0.0.1:11434",
            max_input_tokens=8193,
        )

    with pytest.raises(ValueError, match="Unsupported ai_embedding_model"):
        Settings(ai_embedding_model="BAAI/bge-small-en-v1.5")

    with pytest.raises(ValueError, match="Unsupported ai_embedding_model"):
        Settings(ai_embedding_model="mxbai-embed-large")

    # Larger LLM context window remains configurable for benchmarking
    benchmark_settings = Settings(ai_llm_context_window=8192)
    assert benchmark_settings.ai_llm_context_window == 8192
