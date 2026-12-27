"""Central configuration. Environment-first, no hardcoded secrets."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]

ProviderName = Literal["groq", "ollama", "openai", "scripted"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Provider selection
    portage_provider: ProviderName = "groq"

    # Groq
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "llama-3.3-70b-versatile"

    # Ollama
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "qwen2.5:14b"

    # OpenAI-compatible
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"

    # Vision fallback (off by default). Needs a vision-capable model on an
    # OpenAI-compatible endpoint. By default it reuses the ACTIVE provider's
    # endpoint (base_url + key) and only the model id differs — fine when that
    # provider is multimodal. To use a DIFFERENT endpoint for vision only (e.g.
    # keep a text provider like Groq for the agent loop and use Gemini's
    # OpenAI-compatible endpoint for vision), set vision_base_url / vision_api_key.
    # The locator degrades to not-found on any error, so a wrong id is loud but
    # not fatal.
    portage_vision_enabled: bool = False
    portage_vision_model: str = ""
    portage_vision_base_url: str = ""   # blank = reuse the active provider's
    portage_vision_api_key: str = ""    # blank = reuse the active provider's
    portage_vision_timeout_s: float = 120.0  # vision models can be slow

    # Runtime
    portage_db_url: str = "sqlite+aiosqlite:///./portage.db"
    portage_mock_url: str = "http://127.0.0.1:8081"
    portage_api_host: str = "127.0.0.1"
    portage_api_port: int = 8080
    portage_headless: bool = True

    # Budgets
    portage_max_steps: int = Field(default=40, ge=1, le=500)
    portage_max_tokens: int = Field(default=200_000, ge=1_000)
    portage_max_seconds: int = Field(default=300, ge=10, le=3600)

    def provider_config(self) -> tuple[str, str, str]:
        """Return (base_url, api_key, model) for the selected provider."""
        match self.portage_provider:
            case "groq":
                return self.groq_base_url, self.groq_api_key, self.groq_model
            case "ollama":
                return self.ollama_base_url, "ollama", self.ollama_model
            case "openai":
                return self.openai_base_url, self.openai_api_key, self.openai_model
            case "scripted":
                return "scripted://", "", "scripted"

    def vision_config(self) -> tuple[str, str, str]:
        """(base_url, api_key, model) for the vision locator. Defaults to the
        active provider's endpoint; vision_base_url / vision_api_key override it,
        so vision can run on a multimodal endpoint (e.g. Gemini) while the agent
        loop stays on a text provider.

        A DISTINCT vision_base_url never inherits the active provider's key: that
        would POST one vendor's secret to another vendor's endpoint. With a
        separate endpoint you must supply its own key (blank → no key sent, and
        auth fails loudly rather than leaking a credential)."""
        base, key, _ = self.provider_config()
        if self.portage_vision_base_url:
            # Separate endpoint: use only its own key, never the active one.
            base = self.portage_vision_base_url
            key = self.portage_vision_api_key
        elif self.portage_vision_api_key:
            # Same endpoint as the active provider; an explicit key may override.
            key = self.portage_vision_api_key
        return base, key, self.portage_vision_model


settings = Settings()
