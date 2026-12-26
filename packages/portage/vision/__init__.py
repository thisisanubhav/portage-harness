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
            "Set it to a vision-capable model id on your provider, or disable vision."
        )
    if cfg.portage_provider == "scripted":
        raise RuntimeError("Vision fallback needs a real provider, not the scripted one.")

    from portage.providers import OpenAICompatibleProvider

    base_url, api_key, _ = cfg.provider_config()
    provider = OpenAICompatibleProvider(
        name=f"{cfg.portage_provider}-vision",
        base_url=base_url,
        api_key=api_key,
        model=cfg.portage_vision_model,
    )
    return ModelVisionLocator(provider)
