"""Ollama HTTP structured-output LLM provider for local zero-spend inference."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.ai.llm.base import (
    LLMGenerationMetadata,
    LLMProviderUnavailableError,
    LLMResponseValidationError,
    LLMTimeoutError,
)
from app.ai.rag.embeddings import estimate_token_count, ollama_model_matches
from app.core.config import Settings

logger = logging.getLogger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)


def _extract_json_object(raw_content: str) -> str:
    """Strip optional outer Markdown JSON code fence without mutating inner JSON."""
    text = raw_content.strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


class OllamaLLMProvider:
    """Local Ollama `/api/chat` structured JSON provider with strict timeouts and retries."""

    def __init__(
        self,
        *,
        base_url: str,
        model_name: str,
        context_window: int = 4096,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        temperature: float = 0.1,
        max_output_tokens: int = 1024,
        max_input_chars: int = 14_000,
        keep_alive: str | int | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model_name = model_name
        self._context_window = context_window
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._temperature = temperature
        self._max_output_tokens = max_output_tokens
        self._max_input_chars = max_input_chars
        self._keep_alive = keep_alive
        self._client = httpx.Client(
            base_url=self._base_url,
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> OllamaLLMProvider:
        """Construct an OllamaLLMProvider from validated application settings."""
        return cls(
            base_url=settings.ai_ollama_base_url,
            model_name=settings.ai_llm_model,
            context_window=settings.ai_llm_context_window,
            timeout_seconds=settings.ai_llm_timeout_seconds,
            max_retries=settings.ai_llm_max_retries,
            temperature=settings.ai_llm_temperature,
            max_output_tokens=settings.ai_llm_max_output_tokens,
            max_input_chars=settings.investigation_max_context_chars + 4000,
            transport=transport,
        )

    @property
    def provider_name(self) -> str:
        return "ollama"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def context_window(self) -> int:
        return self._context_window

    @property
    def max_prompt_tokens(self) -> int:
        """Conservative prompt token ceiling leaving headroom for output & schema overhead."""
        overhead = min(512, max(192, self._context_window // 8))
        return max(256, self._context_window - self._max_output_tokens - overhead)

    def close(self) -> None:
        """Close the underlying HTTP client cleanly."""
        self._client.close()

    def is_available(self) -> bool:
        """Probe Ollama `/api/tags` to verify the daemon and exact model tag exist locally."""
        try:
            resp = self._client.get("/api/tags", timeout=min(self._timeout_seconds, 2.5))
        except httpx.HTTPError:
            return False
        if resp.status_code != 200:
            return False
        try:
            models = resp.json().get("models", [])
        except ValueError:
            return False
        return any(
            isinstance(item, dict)
            and isinstance(item.get("name"), str)
            and ollama_model_matches(item["name"], self._model_name)
            for item in models
        )

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[TModel],
        agent_name: str,
        step_index: int = 0,
    ) -> tuple[TModel, LLMGenerationMetadata]:
        """Request schema-constrained structured output from local Ollama `/api/chat`."""
        total_chars = len(system_prompt) + len(user_prompt)
        if total_chars > self._max_input_chars:
            raise LLMResponseValidationError(
                f"Prompt length ({total_chars} chars) for agent '{agent_name}' exceeds "
                f"configured bound ({self._max_input_chars} chars)."
            )
        est_prompt_tokens = (
            estimate_token_count(system_prompt) + estimate_token_count(user_prompt) + 64
        )
        if est_prompt_tokens > self.max_prompt_tokens:
            raise LLMResponseValidationError(
                f"Prompt estimated tokens ({est_prompt_tokens}) for agent '{agent_name}' "
                f"exceed safe context budget ({self.max_prompt_tokens} for "
                f"num_ctx={self._context_window}, num_predict={self._max_output_tokens})."
            )

        payload: dict[str, object] = {
            "model": self._model_name,
            "stream": False,
            "format": response_schema.model_json_schema(),
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "options": {
                "num_ctx": self._context_window,
                "temperature": self._temperature,
                "num_predict": self._max_output_tokens,
            },
        }
        if self._keep_alive is not None:
            payload["keep_alive"] = self._keep_alive

        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            started = time.monotonic()
            try:
                response = self._client.post("/api/chat", json=payload)
            except httpx.TimeoutException as exc:
                last_error = LLMTimeoutError(
                    f"Ollama timed out after {self._timeout_seconds}s during agent "
                    f"'{agent_name}' (step={step_index})."
                )
                logger.warning(
                    "Ollama timeout agent=%s attempt=%d/%d",
                    agent_name,
                    attempt + 1,
                    self._max_retries + 1,
                )
                last_error.__cause__ = exc
                continue
            except httpx.ConnectError as exc:
                raise LLMProviderUnavailableError(
                    f"Local Ollama daemon is unreachable at {self._base_url}."
                ) from exc
            except httpx.HTTPError as exc:
                raise LLMProviderUnavailableError(
                    f"Ollama transport error for agent '{agent_name}': {type(exc).__name__}"
                ) from exc

            duration_ms = max(0, int((time.monotonic() - started) * 1000))

            if response.status_code == 404:
                raise LLMProviderUnavailableError(
                    f"Local Ollama model '{self._model_name}' is not installed at {self._base_url}."
                )
            if response.status_code >= 500 or response.status_code == 429:
                last_error = LLMProviderUnavailableError(
                    f"Ollama returned transient HTTP {response.status_code} for agent "
                    f"'{agent_name}'."
                )
                continue
            if response.status_code >= 400:
                raise LLMResponseValidationError(
                    f"Ollama rejected request for agent '{agent_name}' "
                    f"with HTTP {response.status_code}."
                )

            try:
                body = response.json()
                message = body.get("message") or {}
                raw_content = message.get("content")
                if not isinstance(raw_content, str) or not raw_content.strip():
                    raise ValueError("Ollama response omitted message.content JSON payload.")
                cleaned_json = _extract_json_object(raw_content)
                parsed_dict = json.loads(cleaned_json)
                validated = response_schema.model_validate(parsed_dict)
            except (ValueError, ValidationError, TypeError) as exc:
                last_error = LLMResponseValidationError(
                    f"Malformed structured output from Ollama for agent '{agent_name}': {exc}"
                )
                logger.warning(
                    "Malformed Ollama structured response agent=%s attempt=%d/%d",
                    agent_name,
                    attempt + 1,
                    self._max_retries + 1,
                )
                continue

            meta = LLMGenerationMetadata(
                provider_name=self.provider_name,
                model_name=self._model_name,
                context_window=self._context_window,
                prompt_tokens=max(0, int(body.get("prompt_eval_count") or 0)),
                completion_tokens=max(0, int(body.get("eval_count") or 0)),
                duration_ms=duration_ms,
            )
            if meta.prompt_tokens >= max(1, self._context_window - 64):
                logger.warning(
                    "Ollama prompt_eval_count=%d approached/hit num_ctx=%d for agent=%s",
                    meta.prompt_tokens,
                    self._context_window,
                    agent_name,
                )
            return validated, meta

        assert last_error is not None
        raise last_error
