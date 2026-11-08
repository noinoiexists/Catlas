"""LLM client (PLAN §11). Never called by tests: conftest installs FakeLLM."""

from __future__ import annotations

import json
import re
import sys

import openai
from pydantic import BaseModel, ValidationError

from . import config as config_mod


class LLMError(RuntimeError):
    pass


def _parse_json(text: str, schema: type[BaseModel]) -> BaseModel:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[A-Za-z]*\s*", "", cleaned)
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end < start:
        raise ValueError("response contains no JSON object")
    return schema.model_validate(json.loads(cleaned[start : end + 1]))


def _rejects_json_mode(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    return status in (400, 404, 422) and (
        "response_format" in text or "json_object" in text
    )


class LLM:
    def __init__(self) -> None:
        cfg = config_mod.load()
        if not cfg.llm_base_url or not cfg.llm_api_key:
            raise LLMError("COG_LLM_BASE_URL and COG_LLM_API_KEY must be set to call the LLM.")
        if not cfg.llm_model:
            # Without this the proxy answers 400 "Invalid model name passed in model=None"
            # for every item; fail before spending a single request.
            raise LLMError("COG_LLM_MODEL is not set.")
        self.client = openai.OpenAI(base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)
        self.model = cfg.llm_model
        self.embed_model = cfg.embed_model
        self._json_mode = True

    def _chat(self, messages: list[dict]) -> object:
        kwargs = dict(model=self.model, messages=messages, temperature=0)
        if self._json_mode:
            try:
                return self.client.chat.completions.create(
                    **kwargs, response_format={"type": "json_object"}
                )
            except Exception as exc:  # server may not support response_format
                if not _rejects_json_mode(exc):
                    raise
                self._json_mode = False
                print(
                    "LLM server rejected response_format; continuing without it for this process.",
                    file=sys.stderr,
                )
        return self.client.chat.completions.create(**kwargs)

    def chat_json(
        self,
        system: str,
        user: str,
        schema: type[BaseModel],
        agent: str | None = None,
    ) -> tuple[BaseModel, dict]:
        """Return (validated object, usage). `agent` is a routing label for FakeLLM only."""
        messages: list[dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        failures = 0
        while True:
            response = self._chat(messages)
            raw = response.choices[0].message.content or ""
            usage = {
                "prompt_tokens": getattr(response.usage, "prompt_tokens", 0),
                "completion_tokens": getattr(response.usage, "completion_tokens", 0),
                "total_tokens": getattr(response.usage, "total_tokens", 0),
                "calls": 1,
                "response_format": self._json_mode,  # A20: false once the fallback is used
            }
            try:
                return _parse_json(raw, schema), usage
            except (ValueError, ValidationError) as exc:
                failures += 1
                if failures > 2:
                    raise LLMError(f"LLM did not return valid {schema.__name__}: {exc}") from exc
                messages.append({"role": "assistant", "content": raw})
                messages.append(
                    {
                        "role": "user",
                        "content": f"That response was invalid: {exc}. "
                        "Return only valid JSON matching the requested schema.",
                    }
                )

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not self.embed_model:
            raise LLMError("COG_EMBED_MODEL is not set.")
        response = self.client.embeddings.create(model=self.embed_model, input=texts)
        return [item.embedding for item in response.data]


_fake: object | None = None


def install_fake(fake: object) -> None:
    """A8: tests install FakeLLM once; production never calls this."""
    global _fake
    _fake = fake


def get_llm():
    return _fake if _fake is not None else LLM()
