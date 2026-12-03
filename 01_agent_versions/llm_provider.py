"""Pick the chat model used by every version of the inventory planner.

The scripts were first written for OpenAI's gpt-3.5-turbo. This helper lets the
same code run on any OpenAI-compatible provider that has a key in `.env`:

    CEREBRAS_API_KEY  -> Cerebras, gpt-oss-120b         (tried first)
    GROQ_API_KEY      -> Groq, openai/gpt-oss-120b
    OPENAI_API_KEY    -> OpenAI, gpt-3.5-turbo          (the original setup)

Optional settings:
    LLM_PROVIDER   force one provider: cerebras | groq | openai
    LLM_MODEL      use another model name on the chosen provider

Importing this module also loads `.env` and switches stdout to UTF-8, so the
emoji in tool outputs don't crash on Windows when output is piped.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

load_dotenv()

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


@dataclass(frozen=True)
class Provider:
    name: str
    key_env: str
    base_url: str | None
    default_model: str


PROVIDERS: dict[str, Provider] = {
    "cerebras": Provider("cerebras", "CEREBRAS_API_KEY", "https://api.cerebras.ai/v1", "gpt-oss-120b"),
    "groq": Provider("groq", "GROQ_API_KEY", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    "openai": Provider("openai", "OPENAI_API_KEY", None, "gpt-3.5-turbo"),
}


def available_providers() -> list[str]:
    """Providers that have an API key set, in order of preference."""
    return [name for name, p in PROVIDERS.items() if os.getenv(p.key_env)]


def pick_provider(name: str | None = None) -> Provider:
    """Return the requested provider, or the first one with a key."""
    name = (name or os.getenv("LLM_PROVIDER") or "").strip().lower()
    if name:
        if name not in PROVIDERS:
            sys.exit(f"Unknown LLM_PROVIDER '{name}'. Use one of: {', '.join(PROVIDERS)}.")
        if not os.getenv(PROVIDERS[name].key_env):
            sys.exit(f"LLM_PROVIDER is '{name}' but {PROVIDERS[name].key_env} is not set in .env.")
        return PROVIDERS[name]
    found = available_providers()
    if not found:
        keys = ", ".join(p.key_env for p in PROVIDERS.values())
        sys.exit(f"No LLM API key found. Add one of these to your .env file: {keys}.")
    return PROVIDERS[found[0]]


def get_llm(
    provider: str | None = None,
    model: str | None = None,
    temperature: float = 0.1,
    max_tokens: int = 2048,
    max_retries: int = 5,
) -> ChatOpenAI:
    """Build a LangChain chat model for the chosen provider.

    max_tokens is always set: gpt-oss models count their hidden reasoning
    against it, and without a limit some providers cut answers off silently.
    stream_usage makes streamed calls (the agent streams) report token counts.
    """
    p = pick_provider(provider)
    model_name = model or (os.getenv("LLM_MODEL") if provider is None else None) or p.default_model
    kwargs: dict = {
        "model": model_name,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "api_key": os.environ[p.key_env],
        "max_retries": max_retries,
        "timeout": 60,
        "stream_usage": True,
    }
    if p.base_url:
        kwargs["base_url"] = p.base_url
    if "gpt-oss" in model_name:
        kwargs["reasoning_effort"] = "low"  # short answers, fewer hidden reasoning tokens
    return ChatOpenAI(**kwargs)


def describe(llm: ChatOpenAI) -> str:
    """Short label such as 'gpt-oss-120b via api.cerebras.ai' for logs and the UI."""
    base = str(getattr(llm, "openai_api_base", None) or "api.openai.com")
    host = base.split("//")[-1].split("/")[0]
    return f"{llm.model_name} via {host}"
