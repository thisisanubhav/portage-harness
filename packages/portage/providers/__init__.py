"""Model provider abstraction."""
from __future__ import annotations

from portage.config import Settings
from portage.config import settings as _default_settings
from portage.providers.base import CompletionResult, Message, Provider
from portage.providers.openai_compat import OpenAICompatibleProvider, ProviderError
from portage.providers.scripted import ScriptedProvider, ScriptEnded

__all__ = [
    "CompletionResult",
    "Message",
    "OpenAICompatibleProvider",
    "Provider",
    "ProviderError",
    "ScriptEnded",
    "ScriptedProvider",
    "get_provider",
]


def get_provider(s: Settings | None = None) -> Provider:
    """Factory. Reads Settings. ScriptedProvider must be constructed explicitly."""
    cfg = s or _default_settings
    if cfg.portage_provider == "scripted":
        raise RuntimeError(
            "ScriptedProvider must be constructed directly in tests, not through the factory."
        )
    base_url, api_key, model = cfg.provider_config()
    if cfg.portage_provider == "groq" and not api_key:
        raise RuntimeError("GROQ_API_KEY is empty; set it in .env or switch PORTAGE_PROVIDER.")
    return OpenAICompatibleProvider(
        name=cfg.portage_provider,
        base_url=base_url,
        api_key=api_key,
        model=model,
    )
