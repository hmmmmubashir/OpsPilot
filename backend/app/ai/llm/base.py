"""Local-only structured LLM provider contracts, exceptions, and telemetry metadata."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel

TModel = TypeVar("TModel", bound=BaseModel)


class LLMError(Exception):
    """Base exception for local structured LLM generation failures."""


class LLMProviderUnavailableError(LLMError):
    """Raised when the configured local LLM runtime or model is unreachable/uninstalled."""


class LLMTimeoutError(LLMError):
    """Raised when a local LLM inference call exceeds its configured timeout budget."""


class LLMResponseValidationError(LLMError):
    """Raised when prompt bounds are exceeded or structured JSON output fails validation."""


@dataclass(frozen=True, slots=True)
class LLMGenerationMetadata:
    """Bounded operational metadata returned alongside a validated structured response."""

    provider_name: str
    model_name: str
    context_window: int
    prompt_tokens: int
    completion_tokens: int
    duration_ms: int


@runtime_checkable
class StructuredLLMProvider(Protocol):
    """Typed contract for local-only structured-output LLM providers."""

    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    @property
    def context_window(self) -> int: ...

    def is_available(self) -> bool: ...

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[TModel],
        agent_name: str,
        step_index: int = 0,
    ) -> tuple[TModel, LLMGenerationMetadata]: ...

    def close(self) -> None: ...
