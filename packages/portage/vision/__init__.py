"""Vision fallback subpackage."""
from __future__ import annotations

from typing import TYPE_CHECKING

from portage.vision.locator import (
    Located,
    ModelVisionLocator,
    ScriptedVisionLocator,
    VisionLocator,
)

if TYPE_CHECKING:
    from portage.config import Settings

__all__ = [
    "Located",
    "ModelVisionLocator",
    "ScriptedVisionLocator",
    "VisionLocator",
    "build_vision_locator",
]


def build_vision_locator(s: Settings | None = None) -> VisionLocator | None:
    """Construct the real (model-backed) locator from settings, or None when the
    fallback is off. Raises if it is enabled without a model id — a silent no-op
    switch is worse than a loud misconfiguration.

    The vision model is served by the SAME OpenAI-compatible endpoint as the
    active provider (same base_url and key), only the model id differs. Scripted
    providers have no vision model, so vision is unavailable with them.
    """
    from portage.config import settings as _default_settings

    cfg = s or _default_settings
    if not cfg.portage_vision_enabled:
        return None
    if not cfg.portage_vision_model:
        raise RuntimeError(
            "PORTAGE_VISION_ENABLED is set but PORTAGE_VISION_MODEL is empty. "
            "Set it to a vision-capable model id, or disable vision."
        )

    base_url, api_key, model = cfg.vision_config()
    if not base_url or base_url.startswith("scripted"):
        raise RuntimeError(
            "Vision fallback needs a real endpoint. Either select a non-scripted "
            "provider, or set PORTAGE_VISION_BASE_URL (and PORTAGE_VISION_API_KEY) "
            "to a multimodal OpenAI-compatible endpoint such as Gemini's."
        )

    from portage.providers import OpenAICompatibleProvider

    provider = OpenAICompatibleProvider(
        name=f"{cfg.portage_provider}-vision",
        base_url=base_url,
        api_key=api_key,
        model=model,
        # Vision models are often slower (thinking-style) than text ones; the
        # default 60s HTTP timeout can drop a legitimate call mid-generation.
        timeout_s=cfg.portage_vision_timeout_s,
    )
    return ModelVisionLocator(provider)
