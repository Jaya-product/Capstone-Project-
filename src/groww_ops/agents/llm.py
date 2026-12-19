"""LLMPort implementations for LLM_MODE=fake and LLM_MODE=real (Groq)."""

from __future__ import annotations

import json
import time
from typing import TypeVar

import httpx
from pydantic import BaseModel

from groww_ops.config import Settings, get_settings
from groww_ops.domain.ports import LLMPort

TModel = TypeVar("TModel", bound=BaseModel)


class OfflineRuleLLM:
    """Deterministic offline LLMPort used when LLM_MODE=fake / unit tests."""

    def generate(
        self,
        prompt: str,  # noqa: ARG002
        *,
        system: str | None = None,  # noqa: ARG002
        temperature: float = 0.0,  # noqa: ARG002
    ) -> str:
        return ""

    def generate_structured(
        self,
        prompt: str,  # noqa: ARG002
        schema: type[TModel],
        *,
        system: str | None = None,  # noqa: ARG002
        temperature: float = 0.0,  # noqa: ARG002
    ) -> TModel:
        return schema.model_validate({})


class GroqLLMAdapter:
    """Groq OpenAI-compatible REST adapter with native structured outputs (LLM_MODE=real)."""

    ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"

    def __init__(
        self,
        api_key: str,
        model: str = "openai/gpt-oss-20b",
        *,
        timeout: float = 30.0,
    ) -> None:
        if not api_key:
            raise ValueError("GROQ_API_KEY must be provided for GroqLLMAdapter")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout

    def _post(self, payload: dict[str, object]) -> dict[str, object]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        max_attempts = 6
        for attempt in range(max_attempts):
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(self.ENDPOINT, headers=headers, json=payload)
            if resp.status_code == 429:
                body_lower = resp.text.lower()
                if "requests per day" in body_lower or "(rpd)" in body_lower:
                    resp.raise_for_status()
            if resp.status_code in {429, 503} and attempt < max_attempts - 1:
                retry_after = resp.headers.get("Retry-After")
                try:
                    wait_s = max(float(retry_after) + 0.5, 2.0) if retry_after else (2.0**attempt)
                except ValueError:
                    wait_s = 2.0**attempt
                time.sleep(min(wait_s, 65.0))
                continue
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError("Groq API retry loop exhausted")

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, object] = {
            "model": self._model,
            "messages": messages,
            "temperature": temperature,
        }
        data = self._post(payload)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        msg = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
        return str(msg.get("content", "") or "").strip()

    def generate_structured(
        self,
        prompt: str,
        schema: type[TModel],
        *,
        system: str | None = None,
        temperature: float = 0.0,
    ) -> TModel:
        json_schema = schema.model_json_schema()
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, object] = {
            "model": self._model,
            "messages": messages,
            "temperature": temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "strict": False,
                    "schema": json_schema,
                },
            },
        }
        try:
            data = self._post(payload)
        except httpx.HTTPStatusError as exc:
            # Fallback to json_object mode if a configured model rejects json_schema.
            if exc.response.status_code != 400:
                raise
            schema_text = json.dumps(json_schema)
            fallback_messages = list(messages)
            fallback_messages[-1] = {
                "role": "user",
                "content": (
                    f"{prompt}\n\nRespond with a valid JSON object matching this schema:\n"
                    f"{schema_text}"
                ),
            }
            data = self._post(
                {
                    "model": self._model,
                    "messages": fallback_messages,
                    "temperature": temperature,
                    "response_format": {"type": "json_object"},
                }
            )

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return schema.model_validate({})
        msg = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
        raw = str(msg.get("content", "") or "").strip()
        if raw.startswith("```"):
            lines = raw.splitlines()
            raw = "\n".join(ln for ln in lines if not ln.strip().startswith("```")).strip()
        try:
            return schema.model_validate_json(raw)
        except Exception:
            return schema.model_validate({})


def build_llm(settings: Settings | None = None) -> LLMPort:
    """Build LLMPort according to Settings.LLM_MODE."""
    cfg = settings or get_settings()
    if cfg.LLM_MODE == "real":
        if not cfg.GROQ_API_KEY:
            raise RuntimeError("GROQ_API_KEY is required when LLM_MODE=real")
        return GroqLLMAdapter(api_key=cfg.GROQ_API_KEY, model=cfg.GROQ_MODEL)
    return OfflineRuleLLM()
