"""Local zero-cost embedding provider abstractions, prefixing, and implementations."""

from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_MODEL = "nomic-embed-text:v1.5"
DEFAULT_EMBEDDING_REVISION = "v1.5"
DEFAULT_EMBEDDING_DIM = 768
DEFAULT_EMBEDDING_MAX_TOKENS = 8192
NOMIC_SPECIAL_TOKEN_OVERHEAD = 2  # [CLS] and [SEP] tokens added during encoding

_FASTEMBED_MODEL_MAP: dict[str, str] = {
    "nomic-embed-text:v1.5": "nomic-ai/nomic-embed-text-v1.5",
    "nomic-ai/nomic-embed-text-v1.5": "nomic-ai/nomic-embed-text-v1.5",
}

_EXPECTED_MODEL_DIMS: dict[str, int] = {
    "nomic-embed-text:v1.5": DEFAULT_EMBEDDING_DIM,
    "nomic-ai/nomic-embed-text-v1.5": DEFAULT_EMBEDDING_DIM,
}

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_EST_TOKEN_UNIT_RE = re.compile(r"[A-Za-z0-9_]+|[^\sA-Za-z0-9_]")


class EmbeddingTask(StrEnum):
    """Nomic-compatible asymmetric retrieval task prefixes."""

    DOCUMENT = "search_document"
    QUERY = "search_query"


class EmbeddingError(Exception):
    """Base error for embedding validation and runtime failures."""


class EmbeddingValidationError(EmbeddingError):
    """Raised when input text or batch configuration is invalid."""


class EmbeddingDimensionMismatchError(EmbeddingError):
    """Raised when a provider returns vectors with unexpected count or dimensions."""


class EmbeddingTimeoutError(EmbeddingError):
    """Raised when a local embedding runtime exceeds configured timeout."""


class EmbeddingProviderUnavailableError(EmbeddingError):
    """Raised when the configured local embedding runtime is unreachable or unready."""


@dataclass(frozen=True, slots=True)
class CanonicalEmbeddingInput:
    """Reproducible prefixed embedding input paired with content and input SHA-256 hashes."""

    text: str
    chunk_hash: str
    embedding_input_hash: str


@dataclass(frozen=True, slots=True)
class EmbeddingModelMetadata:
    """Immutable metadata identifying the active embedding model and constraints."""

    provider_name: str
    model_name: str
    model_revision: str
    dimensions: int
    max_input_chars: int
    max_input_tokens: int
    supports_task_prefixes: bool = True


def compute_sha256_text(text: str) -> str:
    """Return lowercase hexadecimal SHA-256 digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ollama_model_matches(installed_name: str, target_name: str) -> bool:
    """Return True only when an installed Ollama model matches the exact requested tag."""
    clean_installed = installed_name.strip()
    clean_target = target_name.strip()
    if not clean_installed or not clean_target:
        return False
    if clean_installed == clean_target:
        return True
    if ":" not in clean_target and clean_installed == f"{clean_target}:latest":
        return True
    if clean_target.endswith(":latest") and clean_installed == clean_target.removesuffix(":latest"):
        return True
    return False


def estimate_token_count(text: str) -> int:
    """Conservative zero-dependency token estimator for code and documentation."""
    total = 0
    for unit in _EST_TOKEN_UNIT_RE.findall(text):
        total += 1 if len(unit) <= 4 else math.ceil(len(unit) / 3)
    return total


def _validate_input_limits(
    prefixed_text: str,
    *,
    max_input_chars: int | None,
    max_input_tokens: int | None,
    label: str,
) -> None:
    if max_input_chars is not None and len(prefixed_text) > max_input_chars:
        raise EmbeddingValidationError(
            f"{label} length ({len(prefixed_text)} chars) exceeds limit ({max_input_chars})."
        )
    if max_input_tokens is not None:
        if max_input_tokens > DEFAULT_EMBEDDING_MAX_TOKENS:
            raise EmbeddingValidationError(
                f"Configured max_input_tokens ({max_input_tokens}) exceeds "
                f"Nomic maximum context ({DEFAULT_EMBEDDING_MAX_TOKENS})."
            )
        # Reserve space for model special tokens ([CLS]/[SEP]) alongside task-prefixed input.
        estimated_tokens = estimate_token_count(prefixed_text) + NOMIC_SPECIAL_TOKEN_OVERHEAD
        if estimated_tokens > max_input_tokens:
            raise EmbeddingValidationError(
                f"{label} estimated token count including special-token overhead "
                f"({estimated_tokens}) exceeds limit ({max_input_tokens}); "
                "input would risk silent truncation."
            )


def build_document_embedding_input(
    content: str,
    *,
    context_prefix: str | None = None,
    max_input_chars: int | None = None,
    max_input_tokens: int | None = None,
) -> CanonicalEmbeddingInput:
    """Build canonical `search_document:` input combining optional context_prefix and content."""
    if not content or not content.strip():
        raise EmbeddingValidationError("Document content for embedding must not be empty.")

    clean_prefix = context_prefix.strip() if context_prefix else ""
    body = f"{clean_prefix}\n\n{content}" if clean_prefix else content
    prefixed = f"{EmbeddingTask.DOCUMENT.value}: {body}"

    _validate_input_limits(
        prefixed,
        max_input_chars=max_input_chars,
        max_input_tokens=max_input_tokens,
        label="Embedding input",
    )

    return CanonicalEmbeddingInput(
        text=prefixed,
        chunk_hash=compute_sha256_text(content),
        embedding_input_hash=compute_sha256_text(prefixed),
    )


def build_query_embedding_input(
    query: str,
    *,
    max_input_chars: int | None = None,
    max_input_tokens: int | None = None,
) -> str:
    """Build canonical `search_query:` prefixed query input."""
    trimmed = query.strip() if query else ""
    if not trimmed:
        raise EmbeddingValidationError("Search query for embedding must not be empty.")

    prefixed = f"{EmbeddingTask.QUERY.value}: {trimmed}"
    _validate_input_limits(
        prefixed,
        max_input_chars=max_input_chars,
        max_input_tokens=max_input_tokens,
        label="Query",
    )
    return prefixed


@runtime_checkable
class TokenizerLike(Protocol):
    """Minimal HuggingFace `tokenizers.Tokenizer`-compatible protocol for untruncated counting."""

    def encode(self, sequence: str, *args: Any, **kwargs: Any) -> Any: ...

    def no_truncation(self) -> None: ...


@runtime_checkable
class FastEmbedBackend(Protocol):
    """Minimal protocol satisfied by `fastembed.TextEmbedding` and offline test doubles."""

    def embed(
        self,
        documents: str | Iterable[str],
        batch_size: int = 256,
        parallel: int | None = None,
        **kwargs: Any,
    ) -> Iterable[Any]: ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Typed provider contract for local zero-cost embedding inference."""

    @property
    def metadata(self) -> EmbeddingModelMetadata: ...

    def embed_query(self, query: str) -> list[float]: ...

    def embed_document(
        self,
        content: str,
        *,
        context_prefix: str | None = None,
    ) -> list[float]: ...

    def embed_documents(
        self,
        items: Sequence[str | tuple[str, str | None]],
    ) -> list[list[float]]: ...


class _BaseEmbeddingProvider:
    """Shared batching, prefix validation, concurrency bounding, and vector checks."""

    def __init__(
        self,
        *,
        metadata: EmbeddingModelMetadata,
        batch_size: int = 16,
        concurrency: int = 1,
    ) -> None:
        if batch_size < 1:
            raise EmbeddingValidationError("Embedding batch_size must be at least 1.")
        if concurrency < 1:
            raise EmbeddingValidationError("Embedding concurrency must be at least 1.")
        if metadata.dimensions != DEFAULT_EMBEDDING_DIM:
            raise EmbeddingDimensionMismatchError(
                f"Active schema requires {DEFAULT_EMBEDDING_DIM} dimensions; "
                f"got {metadata.dimensions}."
            )
        if metadata.model_name not in _EXPECTED_MODEL_DIMS:
            raise EmbeddingValidationError(
                f"Model {metadata.model_name!r} is not supported for the current "
                f"{DEFAULT_EMBEDDING_DIM}-dim schema."
            )
        if not (1 <= metadata.max_input_tokens <= DEFAULT_EMBEDDING_MAX_TOKENS):
            raise EmbeddingValidationError(
                f"max_input_tokens ({metadata.max_input_tokens}) must be within "
                f"1..{DEFAULT_EMBEDDING_MAX_TOKENS} for {metadata.model_name!r}."
            )

        self._metadata = metadata
        self._batch_size = batch_size
        self._semaphore = threading.BoundedSemaphore(concurrency)

    @property
    def metadata(self) -> EmbeddingModelMetadata:
        return self._metadata

    def embed_query(self, query: str) -> list[float]:
        prefixed = build_query_embedding_input(
            query,
            max_input_chars=self._metadata.max_input_chars,
            max_input_tokens=self._metadata.max_input_tokens,
        )
        vectors = self._run_batches([prefixed])
        return vectors[0]

    def embed_document(
        self,
        content: str,
        *,
        context_prefix: str | None = None,
    ) -> list[float]:
        return self.embed_documents([(content, context_prefix)])[0]

    def embed_documents(
        self,
        items: Sequence[str | tuple[str, str | None]],
    ) -> list[list[float]]:
        if not items:
            return []

        prepared: list[str] = []
        for entry in items:
            if isinstance(entry, tuple):
                content, context_prefix = entry
            else:
                content, context_prefix = entry, None
            canonical = build_document_embedding_input(
                content,
                context_prefix=context_prefix,
                max_input_chars=self._metadata.max_input_chars,
                max_input_tokens=self._metadata.max_input_tokens,
            )
            prepared.append(canonical.text)
        return self._run_batches(prepared)

    def _run_batches(self, prefixed_texts: list[str]) -> list[list[float]]:
        results: list[list[float]] = []
        for start in range(0, len(prefixed_texts), self._batch_size):
            batch = prefixed_texts[start : start + self._batch_size]
            with self._semaphore:
                raw_vectors = self._embed_prefixed_batch(batch)
            validated = self._validate_vectors(raw_vectors, expected_count=len(batch))
            results.extend(validated)
        return results

    def _validate_vectors(
        self,
        raw_vectors: Sequence[Sequence[float]],
        *,
        expected_count: int,
    ) -> list[list[float]]:
        if len(raw_vectors) != expected_count:
            raise EmbeddingDimensionMismatchError(
                f"Expected {expected_count} embedding vectors, got {len(raw_vectors)}."
            )
        expected_dim = self._metadata.dimensions
        normalized: list[list[float]] = []
        for idx, vec in enumerate(raw_vectors):
            values = [float(v) for v in vec]
            if len(values) != expected_dim:
                raise EmbeddingDimensionMismatchError(
                    f"Vector at index {idx} has {len(values)} dimensions; expected {expected_dim}."
                )
            if not all(math.isfinite(v) for v in values):
                raise EmbeddingDimensionMismatchError(
                    f"Vector at index {idx} contains non-finite values."
                )
            normalized.append(values)
        return normalized

    def _embed_prefixed_batch(self, batch: list[str]) -> list[list[float]]:
        raise NotImplementedError  # pragma: no cover


class OllamaEmbeddingProvider(_BaseEmbeddingProvider):
    """Local Ollama `/api/embed` client supporting bounded timeouts and dimension checks."""

    def __init__(
        self,
        *,
        base_url: str,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        model_revision: str = DEFAULT_EMBEDDING_REVISION,
        dimensions: int = DEFAULT_EMBEDDING_DIM,
        batch_size: int = 16,
        timeout_seconds: float = 30.0,
        concurrency: int = 1,
        max_input_chars: int = 24_000,
        max_input_tokens: int = 8192,
        keep_alive: str | int | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            metadata=EmbeddingModelMetadata(
                provider_name="ollama",
                model_name=model_name,
                model_revision=model_revision,
                dimensions=dimensions,
                max_input_chars=max_input_chars,
                max_input_tokens=max_input_tokens,
            ),
            batch_size=batch_size,
            concurrency=concurrency,
        )
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._keep_alive = keep_alive
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            base_url=self._base_url,
            timeout=httpx.Timeout(timeout_seconds),
        )

    def close(self) -> None:
        """Close the owned httpx client when created by this provider."""
        if self._owns_client:
            self._client.close()

    def is_available(self) -> bool:
        """Return whether Ollama responds cleanly AND the exact configured model is installed."""
        try:
            response = self._client.get("/api/tags", timeout=min(self._timeout_seconds, 3.0))
            if response.status_code != 200:
                return False
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return False
        models = payload.get("models", []) if isinstance(payload, dict) else []
        return any(
            isinstance(item, dict)
            and isinstance(item.get("name"), str)
            and ollama_model_matches(item["name"], self._metadata.model_name)
            for item in models
        )

    def _fetch_tag_digest(self) -> str | None:
        """Inspect `/api/tags` for the exact matching model's immutable SHA-256 digest."""
        try:
            response = self._client.get("/api/tags", timeout=min(self._timeout_seconds, 3.0))
            if response.status_code != 200:
                return None
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return None
        models = payload.get("models", []) if isinstance(payload, dict) else []
        for item in models:
            if (
                isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and ollama_model_matches(item["name"], self._metadata.model_name)
                and isinstance(item.get("digest"), str)
                and item["digest"].strip()
            ):
                return item["digest"].strip()
        return None

    def fetch_model_revision(self) -> str:
        """Inspect Ollama `/api/show` and `/api/tags` for immutable digest/revision provenance."""
        payload: Any = None
        try:
            response = self._client.post(
                "/api/show",
                json={"model": self._metadata.model_name},
                timeout=min(self._timeout_seconds, 5.0),
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            payload = None

        if isinstance(payload, dict):
            model_info = payload.get("model_info")
            if isinstance(model_info, dict):
                file_type = model_info.get("general.quantization_version")
                arch = model_info.get("general.architecture")
                if arch and file_type is not None:
                    return f"{self._metadata.model_revision}:{arch}:q{file_type}"

        digest = self._fetch_tag_digest()
        if digest:
            return f"{self._metadata.model_revision}@sha256:{digest[:16]}"

        if isinstance(payload, dict):
            modified_at = payload.get("modified_at")
            if isinstance(modified_at, str) and modified_at:
                return f"{self._metadata.model_revision}@{modified_at}"
        return self._metadata.model_revision

    def _embed_prefixed_batch(self, batch: list[str]) -> list[list[float]]:
        request_payload: dict[str, Any] = {
            "model": self._metadata.model_name,
            "input": batch,
            "truncate": False,
        }
        if self._keep_alive is not None:
            request_payload["keep_alive"] = self._keep_alive
        try:
            response = self._client.post(
                "/api/embed",
                json=request_payload,
                timeout=self._timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise EmbeddingTimeoutError(
                f"Ollama embedding request timed out after {self._timeout_seconds}s."
            ) from exc
        except httpx.RequestError as exc:
            raise EmbeddingProviderUnavailableError(
                f"Ollama embedding server unreachable at {self._base_url}."
            ) from exc

        if response.status_code == 400:
            err_msg = "Ollama rejected embedding input (context length exceeded or invalid input)."
            try:
                err_payload = response.json()
                if isinstance(err_payload, dict) and isinstance(err_payload.get("error"), str):
                    err_msg = (
                        "Ollama rejected embedding input without truncation: "
                        f"{err_payload['error'][:200]}"
                    )
            except ValueError:
                pass
            raise EmbeddingValidationError(err_msg)
        if response.status_code == 404:
            raise EmbeddingProviderUnavailableError(
                f"Ollama model {self._metadata.model_name!r} is not installed locally."
            )
        if response.status_code >= 400:
            raise EmbeddingProviderUnavailableError(
                f"Ollama embedding request failed with HTTP {response.status_code}."
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise EmbeddingProviderUnavailableError(
                "Ollama returned invalid JSON from /api/embed."
            ) from exc

        embeddings = payload.get("embeddings") if isinstance(payload, dict) else None
        if not isinstance(embeddings, list):
            raise EmbeddingDimensionMismatchError(
                "Ollama response did not include an 'embeddings' list."
            )
        return embeddings


class FastEmbedOnnxProvider(_BaseEmbeddingProvider):
    """CPU ONNX fallback embedding provider compatible with `nomic-embed-text:v1.5`."""

    def __init__(
        self,
        *,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        model_revision: str = DEFAULT_EMBEDDING_REVISION,
        dimensions: int = DEFAULT_EMBEDDING_DIM,
        batch_size: int = 16,
        concurrency: int = 1,
        max_input_chars: int = 24_000,
        max_input_tokens: int = DEFAULT_EMBEDDING_MAX_TOKENS,
        cache_dir: str | None = None,
        threads: int | None = None,
        backend: FastEmbedBackend | None = None,
        tokenizer: TokenizerLike | None = None,
    ) -> None:
        resolved_model = _FASTEMBED_MODEL_MAP.get(model_name, model_name)
        super().__init__(
            metadata=EmbeddingModelMetadata(
                provider_name="fastembed",
                model_name=resolved_model,
                model_revision=model_revision,
                dimensions=dimensions,
                max_input_chars=max_input_chars,
                max_input_tokens=max_input_tokens,
            ),
            batch_size=batch_size,
            concurrency=concurrency,
        )
        self._cache_dir = cache_dir
        self._threads = threads
        self._backend = backend
        self._injected_tokenizer = tokenizer
        self._validation_tokenizer: TokenizerLike | None = None
        self._backend_max_length: int | None = None

    def _get_backend(self) -> FastEmbedBackend:
        if self._backend is not None:
            return self._backend
        try:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]
        except ImportError as exc:
            raise EmbeddingProviderUnavailableError(
                "FastEmbed CPU fallback is not installed; install optional extra "
                "`pip install -e .[ai-cpu]`."
            ) from exc

        try:
            self._backend = TextEmbedding(
                model_name=self._metadata.model_name,
                cache_dir=self._cache_dir,
                threads=self._threads,
            )
        except Exception as exc:
            raise EmbeddingProviderUnavailableError(
                f"Unable to initialize FastEmbed model {self._metadata.model_name!r}."
            ) from exc
        return self._backend

    @staticmethod
    def _clone_non_truncating_tokenizer(source_tokenizer: Any) -> TokenizerLike | None:
        """Clone an independent tokenizer with truncation disabled without mutating source."""
        to_str_fn = getattr(source_tokenizer, "to_str", None)
        from_str_fn = getattr(type(source_tokenizer), "from_str", None)
        if callable(to_str_fn) and callable(from_str_fn):
            serialized = to_str_fn()
            if not isinstance(serialized, str) or not serialized:
                return None
            cloned = from_str_fn(serialized)
            if cloned is source_tokenizer:
                return None
            no_trunc = getattr(cloned, "no_truncation", None)
            if not callable(no_trunc):
                return None
            no_trunc()
            if getattr(cloned, "truncation", None) is not None:
                return None
            if callable(getattr(cloned, "encode", None)):
                return cloned  # type: ignore[return-value]
        return None

    def _resolve_validation_tokenizer(self, backend: FastEmbedBackend) -> TokenizerLike:
        """Obtain a verified non-truncating tokenizer without altering the backend's tokenizer."""
        if self._validation_tokenizer is not None:
            return self._validation_tokenizer

        inner_model = getattr(backend, "model", None)
        source_tokenizer = getattr(inner_model, "tokenizer", None) or getattr(
            backend, "tokenizer", None
        )
        if source_tokenizer is not None:
            trunc_cfg = getattr(source_tokenizer, "truncation", None)
            if isinstance(trunc_cfg, dict) and isinstance(trunc_cfg.get("max_length"), int):
                self._backend_max_length = trunc_cfg["max_length"]

        candidate = self._injected_tokenizer
        if candidate is not None:
            cloned = self._clone_non_truncating_tokenizer(candidate)
            if cloned is not None:
                self._validation_tokenizer = cloned
                return cloned
            if getattr(candidate, "truncation", None) is None and callable(
                getattr(candidate, "no_truncation", None)
            ):
                candidate.no_truncation()
                if getattr(candidate, "truncation", None) is None:
                    self._validation_tokenizer = candidate
                    return candidate

        if source_tokenizer is not None:
            cloned = self._clone_non_truncating_tokenizer(source_tokenizer)
            if cloned is not None:
                self._validation_tokenizer = cloned
                return cloned

        raise EmbeddingValidationError(
            "Unable to establish a non-truncating tokenizer for FastEmbed input validation; "
            "refusing to proceed without verifying original token count."
        )

    @staticmethod
    def _count_tokens_untruncated(tokenizer: TokenizerLike, text: str) -> int:
        """Encode full original input including special tokens without silent truncation."""
        try:
            encoded = tokenizer.encode(text, add_special_tokens=True)
            overhead = 0
        except TypeError:
            encoded = tokenizer.encode(text)
            overhead = NOMIC_SPECIAL_TOKEN_OVERHEAD

        token_ids = getattr(encoded, "ids", encoded)
        if not isinstance(token_ids, Sequence):
            raise EmbeddingValidationError(
                "FastEmbed validation tokenizer returned unexpected token sequence."
            )
        return len(token_ids) + overhead

    def _check_backend_token_limits(self, backend: FastEmbedBackend, batch: list[str]) -> None:
        """Verify original untruncated token lengths before calling FastEmbed embed()."""
        val_tokenizer = self._resolve_validation_tokenizer(backend)
        max_tokens = self._metadata.max_input_tokens
        if self._backend_max_length is not None:
            max_tokens = min(max_tokens, self._backend_max_length)

        for text in batch:
            token_count = self._count_tokens_untruncated(val_tokenizer, text)
            if token_count > max_tokens:
                raise EmbeddingValidationError(
                    f"FastEmbed original tokenized input length ({token_count}) exceeds "
                    f"context limit ({max_tokens}); refusing silent truncation."
                )

    def _embed_prefixed_batch(self, batch: list[str]) -> list[list[float]]:
        backend = self._get_backend()
        self._check_backend_token_limits(backend, batch)
        try:
            raw_iter = backend.embed(list(batch), batch_size=len(batch))
            vectors: list[list[float]] = []
            for item in raw_iter:
                if hasattr(item, "tolist"):
                    vectors.append([float(x) for x in item.tolist()])
                else:
                    vectors.append([float(x) for x in item])
            return vectors
        except TimeoutError as exc:
            raise EmbeddingTimeoutError("FastEmbed embedding execution timed out.") from exc
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingProviderUnavailableError(
                f"FastEmbed execution failed: {type(exc).__name__}"
            ) from exc


class DeterministicTestEmbeddingProvider(_BaseEmbeddingProvider):
    """Offline reproducible dense vector generator for CI and unit/integration tests."""

    def __init__(
        self,
        *,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        model_revision: str = "deterministic-v1",
        dimensions: int = DEFAULT_EMBEDDING_DIM,
        batch_size: int = 16,
        concurrency: int = 1,
        max_input_chars: int = 24_000,
        max_input_tokens: int = 8192,
    ) -> None:
        super().__init__(
            metadata=EmbeddingModelMetadata(
                provider_name="deterministic",
                model_name=model_name,
                model_revision=model_revision,
                dimensions=dimensions,
                max_input_chars=max_input_chars,
                max_input_tokens=max_input_tokens,
            ),
            batch_size=batch_size,
            concurrency=concurrency,
        )

    def _embed_prefixed_batch(self, batch: list[str]) -> list[list[float]]:
        return [self._hash_embed(text) for text in batch]

    def _hash_embed(self, text: str) -> list[float]:
        dim = self._metadata.dimensions
        vec = [0.0] * dim

        # Strip asymmetric task prefix when extracting shared semantic tokens so matching
        # query and document keywords align in cosine space while preserving deterministic sign.
        if text.startswith("search_document: "):
            semantic_body = text[len("search_document: ") :]
        elif text.startswith("search_query: "):
            semantic_body = text[len("search_query: ") :]
        else:
            semantic_body = text

        tokens = _TOKEN_RE.findall(semantic_body.lower())
        if not tokens:
            tokens = [semantic_body.lower()]

        for token in tokens:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            slot = int.from_bytes(digest[:4], "little") % dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[slot] += sign

        # Add character trigrams for identifier/substring sensitivity.
        compact = re.sub(r"\s+", " ", semantic_body.lower())
        for idx in range(max(len(compact) - 2, 0)):
            trigram = compact[idx : idx + 3]
            digest = hashlib.blake2b(trigram.encode("utf-8"), digest_size=8).digest()
            slot = int.from_bytes(digest[:4], "little") % dim
            sign = 0.25 if (digest[4] & 1) == 0 else -0.25
            vec[slot] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            vec[0] = 1.0
            return vec
        return [v / norm for v in vec]


def build_embedding_provider(
    settings: Settings,
    *,
    probe_ollama: bool = False,
) -> EmbeddingProvider:
    """Instantiate configured embedding provider with optional CPU fallback."""
    if settings.ai_embedding_provider == "deterministic":
        return DeterministicTestEmbeddingProvider(
            model_name=settings.ai_embedding_model,
            model_revision=settings.ai_embedding_model_revision,
            dimensions=settings.ai_embedding_dim,
            batch_size=settings.ai_embedding_batch_size,
            concurrency=settings.ai_embedding_concurrency,
            max_input_chars=settings.ai_embedding_max_input_chars,
            max_input_tokens=settings.ai_embedding_max_input_tokens,
        )

    if settings.ai_embedding_provider == "fastembed":
        return FastEmbedOnnxProvider(
            model_name=settings.ai_embedding_model,
            model_revision=settings.ai_embedding_model_revision,
            dimensions=settings.ai_embedding_dim,
            batch_size=settings.ai_embedding_batch_size,
            concurrency=settings.ai_embedding_concurrency,
            max_input_chars=settings.ai_embedding_max_input_chars,
            max_input_tokens=settings.ai_embedding_max_input_tokens,
        )

    ollama_provider = OllamaEmbeddingProvider(
        base_url=settings.ai_ollama_base_url,
        model_name=settings.ai_embedding_model,
        model_revision=settings.ai_embedding_model_revision,
        dimensions=settings.ai_embedding_dim,
        batch_size=settings.ai_embedding_batch_size,
        timeout_seconds=settings.ai_embedding_timeout_seconds,
        concurrency=settings.ai_embedding_concurrency,
        max_input_chars=settings.ai_embedding_max_input_chars,
        max_input_tokens=settings.ai_embedding_max_input_tokens,
    )
    if (
        probe_ollama
        and settings.ai_embedding_cpu_fallback_enabled
        and not ollama_provider.is_available()
    ):
        ollama_provider.close()
        logger.warning(
            "Ollama unreachable at %s; falling back to FastEmbed CPU provider.",
            settings.ai_ollama_base_url,
        )
        return FastEmbedOnnxProvider(
            model_name=settings.ai_embedding_model,
            model_revision=settings.ai_embedding_model_revision,
            dimensions=settings.ai_embedding_dim,
            batch_size=settings.ai_embedding_batch_size,
            concurrency=settings.ai_embedding_concurrency,
            max_input_chars=settings.ai_embedding_max_input_chars,
            max_input_tokens=settings.ai_embedding_max_input_tokens,
        )
    return ollama_provider
