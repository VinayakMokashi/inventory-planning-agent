"""Model gateway: which chat model answers, and what happens when it fails.

Groq's gpt-oss-120b is the primary model. When CEREBRAS_API_KEY is set, Cerebras' gpt-oss-120b takes over if a Groq call fails, for example on
the free tier's per-minute token limit. Both providers speak the OpenAI API,
so one client class covers both.

Settings: LLM_PROVIDER (groq or cerebras: which one goes first),
GROQ_MODEL and CEREBRAS_MODEL (other model names on the same provider).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from langchain_core.messages import AIMessage, BaseMessage
from langchain_openai import ChatOpenAI


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    key_env: str
    default_model: str

    @property
    def model(self) -> str:
        return os.getenv(f"{self.name.upper()}_MODEL") or self.default_model


PROVIDERS = {
    "groq": Provider("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-120b"),
    "cerebras": Provider("cerebras", "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY", "gpt-oss-120b"),
}


def providers() -> list[Provider]:
    """Providers that have a key, the preferred one first."""
    first = os.getenv("LLM_PROVIDER", "groq").strip().lower()
    order = [first] + [name for name in PROVIDERS if name != first]
    return [PROVIDERS[n] for n in order if n in PROVIDERS and os.getenv(PROVIDERS[n].key_env)]


def chat_models(max_tokens: int = 2048) -> list[ChatOpenAI]:
    """One client per available provider. The first one fails fast when a
    fallback exists; the last one retries a little before giving up."""
    found = providers()
    models = []
    for i, p in enumerate(found):
        last = i == len(found) - 1
        models.append(ChatOpenAI(
            model=p.model,
            base_url=p.base_url,
            api_key=os.environ[p.key_env],
            temperature=0,
            max_tokens=max_tokens,  # gpt-oss counts its hidden reasoning here; never leave it unset
            reasoning_effort="low",
            timeout=30,
            max_retries=2 if last else 0,
        ))
    return models


def provider_of(model_name: str | None) -> str | None:
    """'openai/gpt-oss-120b' -> 'groq', 'gpt-oss-120b' -> 'cerebras' (by configured model id)."""
    for p in providers():
        if model_name and model_name == p.model:
            return p.name
    return None


def describe() -> str:
    found = providers()
    return " -> fallback ".join(f"{p.model} on {p.name}" for p in found) if found else "no model key configured"


def invoke_with_fallback(messages: list[BaseMessage], max_tokens: int = 512) -> AIMessage:
    """A plain call (no tools) that tries each provider in turn."""
    error: Exception | None = None
    for model in chat_models(max_tokens):
        try:
            return model.invoke(messages)
        except Exception as exc:  # noqa: BLE001 - try the next provider
            error = exc
    raise error or RuntimeError("no model key configured")
