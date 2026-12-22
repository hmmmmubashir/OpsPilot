"""Local structured LLM provider package for OpsPilot agents."""

from app.ai.llm.base import (
    LLMError,
    LLMGenerationMetadata,
    LLMProviderUnavailableError,
    LLMResponseValidationError,
    LLMTimeoutError,
    StructuredLLMProvider,
)
from app.ai.llm.fake import FakeLLMProvider, RecordedLLMCall
from app.ai.llm.ollama import OllamaLLMProvider
from app.core.config import Settings


def build_llm_provider(settings: Settings) -> StructuredLLMProvider:
    """Build the configured local LLM provider without silent test fallback in production."""
    if settings.ai_llm_provider == "ollama":
        return OllamaLLMProvider.from_settings(settings)
    if settings.ai_llm_provider == "fake":
        raise LLMProviderUnavailableError(
            "FakeLLMProvider cannot be instantiated implicitly from configuration; "
            "pass an explicit test FakeLLMProvider instance in automated tests."
        )
    raise LLMProviderUnavailableError(f"Unsupported ai_llm_provider: {settings.ai_llm_provider}")


__all__ = [
    "FakeLLMProvider",
    "LLMError",
    "LLMGenerationMetadata",
    "LLMProviderUnavailableError",
    "LLMResponseValidationError",
    "LLMTimeoutError",
    "OllamaLLMProvider",
    "RecordedLLMCall",
    "StructuredLLMProvider",
    "build_llm_provider",
]
