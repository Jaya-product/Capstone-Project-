"""Deterministic FakeLLM implementing LLMPort for offline tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from pydantic import BaseModel

TModel = TypeVar("TModel", bound=BaseModel)


class FakeLLM:
    """Scriptable deterministic fake for LLMPort."""

    def __init__(
        self,
        *,
        default_text: str = "Fake LLM response.",
        text_responses: dict[str, str] | None = None,
        structured_responder: Callable[[str, type[BaseModel]], BaseModel] | None = None,
    ) -> None:
        self.default_text = default_text
        self.text_responses = text_responses or {}
        self.structured_responder = structured_responder
        self.calls: list[dict[str, object]] = []

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        self.calls.append(
            {
                "method": "generate",
                "prompt": prompt,
                "system": system,
                "temperature": temperature,
            }
        )
        for needle, reply in self.text_responses.items():
            if needle.lower() in prompt.lower():
                return reply
        return self.default_text

    def generate_structured(
        self,
        prompt: str,
        schema: type[TModel],
        *,
        system: str | None = None,
        temperature: float = 0.0,
    ) -> TModel:
        self.calls.append(
            {
                "method": "generate_structured",
                "prompt": prompt,
                "schema": schema.__name__,
                "system": system,
                "temperature": temperature,
            }
        )
        if self.structured_responder is not None:
            result = self.structured_responder(prompt, schema)
            if isinstance(result, schema):
                return result
        return schema.model_validate({})
