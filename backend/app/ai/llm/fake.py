"""Deterministic fake structured LLM provider strictly for offline automated testing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.ai.llm.base import LLMGenerationMetadata, LLMResponseValidationError

TModel = TypeVar("TModel", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class RecordedLLMCall:
    """Captured prompt and schema invocation metadata for deterministic test assertions."""

    agent_name: str
    step_index: int
    system_prompt: str
    user_prompt: str
    response_schema_name: str


ResponseScriptValue = (
    BaseModel
    | dict[str, Any]
    | str
    | Exception
    | Callable[[str, int, str, str, type[BaseModel]], Any]
)


class FakeLLMProvider:
    """Scriptable test-only StructuredLLMProvider (never silently enabled in production)."""

    def __init__(
        self,
        *,
        responses_by_agent: dict[str, list[ResponseScriptValue] | ResponseScriptValue]
        | None = None,
        fallback_handler: Callable[[str, int, str, str, type[BaseModel]], Any] | None = None,
        available: bool = True,
        model_name: str = "fake-qwen3:4b-test",
        context_window: int = 4096,
    ) -> None:
        self._responses: dict[str, list[ResponseScriptValue]] = {}
        for agent, spec in (responses_by_agent or {}).items():
            self._responses[agent] = list(spec) if isinstance(spec, list) else [spec]
        self._fallback_handler = fallback_handler
        self._available = available
        self._model_name = model_name
        self._context_window = context_window
        self.recorded_calls: list[RecordedLLMCall] = []

    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def context_window(self) -> int:
        return self._context_window

    def is_available(self) -> bool:
        return self._available

    def close(self) -> None:
        return None

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[TModel],
        agent_name: str,
        step_index: int = 0,
    ) -> tuple[TModel, LLMGenerationMetadata]:
        self.recorded_calls.append(
            RecordedLLMCall(
                agent_name=agent_name,
                step_index=step_index,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_schema_name=response_schema.__name__,
            )
        )

        queue = self._responses.get(agent_name)
        raw_result: Any
        if queue:
            raw_result = queue.pop(0) if len(queue) > 1 else queue[0]
        elif self._fallback_handler is not None:
            raw_result = self._fallback_handler(
                agent_name, step_index, system_prompt, user_prompt, response_schema
            )
        else:
            raise LLMResponseValidationError(
                f"FakeLLMProvider had no scripted response for agent '{agent_name}'."
            )

        if callable(raw_result) and not isinstance(raw_result, BaseModel):
            raw_result = raw_result(
                agent_name, step_index, system_prompt, user_prompt, response_schema
            )

        if isinstance(raw_result, Exception):
            raise raw_result

        try:
            if isinstance(raw_result, response_schema):
                validated = raw_result
            elif isinstance(raw_result, BaseModel):
                validated = response_schema.model_validate(raw_result.model_dump())
            elif isinstance(raw_result, str):
                validated = response_schema.model_validate_json(raw_result)
            elif isinstance(raw_result, dict):
                validated = response_schema.model_validate(raw_result)
            else:
                raise TypeError(f"Unsupported scripted value type: {type(raw_result).__name__}")
        except (ValidationError, ValueError, TypeError) as exc:
            raise LLMResponseValidationError(
                f"Malformed fake structured output for agent '{agent_name}': {exc}"
            ) from exc

        prompt_toks = max(1, (len(system_prompt) + len(user_prompt)) // 4)
        completion_toks = max(1, len(validated.model_dump_json()) // 4)
        return validated, LLMGenerationMetadata(
            provider_name=self.provider_name,
            model_name=self._model_name,
            context_window=self._context_window,
            prompt_tokens=prompt_toks,
            completion_tokens=completion_toks,
            duration_ms=2,
        )
