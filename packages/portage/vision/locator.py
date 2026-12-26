"""Vision fallback locator.

When the semantic DOM resolver cannot find a target (a control drawn on a
canvas, an icon with no accessible name), the harness can fall back to locating
it from a screenshot. DOM when it's there, pixels when it isn't.

This module is the seam, mirroring the provider pattern: a `VisionLocator`
protocol with a deterministic `ScriptedVisionLocator` for tests/demos and a
`ModelVisionLocator` that asks a vision-capable model. Coordinates are
*normalized* to [0, 1] so they are independent of viewport size and of any one
model's pixel convention; the caller maps them to pixels.

The locator only *locates*. It never clicks, never touches policy, and never
decides whether an action is allowed — those stay in the recovery engine and
the policy module, so a model is never in the trust path for a decision.
"""
from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from portage.providers import Provider
    from portage.schemas.actions import Target

log = logging.getLogger(__name__)


@dataclass
class Located:
    """A vision locate result. Coordinates are normalized to [0, 1], origin
    top-left. `found` is explicit: a model that isn't sure must say so rather
    than guess a point."""

    found: bool
    nx: float = 0.0
    ny: float = 0.0
    label: str = ""
    confidence: float = 0.0
    detail: str = ""
    input_tokens: int = 0
    output_tokens: int = 0

    def in_viewport(self) -> bool:
        return self.found and 0.0 <= self.nx <= 1.0 and 0.0 <= self.ny <= 1.0


class VisionLocator(Protocol):
    async def locate(self, *, screenshot_png: bytes, target: Target) -> Located: ...


class ScriptedVisionLocator:
    """Deterministic locator for tests and the demo. Returns the normalized
    point mapped to a target's accessible name; anything else is not-found."""

    def __init__(self, by_name: dict[str, tuple[float, float]]) -> None:
        self._by_name = dict(by_name)
        self.calls: list[str] = []

    async def locate(self, *, screenshot_png: bytes, target: Target) -> Located:
        name = (target.name or "").strip()
        self.calls.append(name)
        if name in self._by_name:
            nx, ny = self._by_name[name]
            return Located(found=True, nx=nx, ny=ny, label=name, confidence=1.0,
                           detail="scripted")
        return Located(found=False, detail=f"no scripted point for {name!r}")


_VISION_SYS = (
    "You locate one UI control in a screenshot. You are given the control's role "
    "and visible label. Reply with ONLY a JSON object: "
    '{"found": true|false, "x": <0..1>, "y": <0..1>, "label": "<text you see on it>", '
    '"confidence": <0..1>}. x and y are the control\'s CENTER as a fraction of the '
    "image width and height, origin top-left. If the control is not visible, reply "
    '{"found": false}. Do not guess a point for a control you cannot see.'
)

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


class ModelVisionLocator:
    """Asks a vision-capable, OpenAI-compatible model for the target's center.

    Model-quality-dependent and clearly labeled as such (like the verifier's
    model judge). Provider errors are swallowed into a not-found result so a flaky
    vision endpoint degrades cleanly to "DOM couldn't find it either".
    """

    def __init__(self, provider: Provider) -> None:
        self._provider = provider

    async def locate(self, *, screenshot_png: bytes, target: Target) -> Located:
        from portage.providers.base import Message

        data_url = "data:image/png;base64," + base64.b64encode(screenshot_png).decode()
        user = Message(
            role="user",
            content=(
                f"Role: {target.role or 'control'}\n"
                f"Visible label: {target.name or '(unknown)'}\n"
                "Find this control's center."
            ),
            images=[data_url],
        )
        try:
            r = await self._provider.complete(
                [Message(role="system", content=_VISION_SYS), user],
                json=True, temperature=0.0,
            )
        except Exception as e:  # provider/transport error — degrade, don't crash
            log.warning("vision locate failed: %s", e)
            return Located(found=False, detail=f"vision-error: {e}")

        parsed = _parse(r.content)
        parsed.input_tokens = r.input_tokens
        parsed.output_tokens = r.output_tokens
        return parsed


def _parse(raw: str) -> Located:
    text = (raw or "").strip()
    m = _JSON_RE.search(text)
    if not m:
        return Located(found=False, detail=f"unparseable: {text[:120]}")
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        return Located(found=False, detail=f"bad json: {e.msg}")
    if not data.get("found"):
        return Located(found=False, detail="model: not found")
    try:
        nx, ny = float(data.get("x")), float(data.get("y"))
    except (TypeError, ValueError):
        return Located(found=False, detail="model: missing/invalid coordinates")
    return Located(
        found=True, nx=nx, ny=ny,
        label=str(data.get("label", "")), confidence=_as_float(data.get("confidence")),
        detail="model",
    )


def _as_float(v: object) -> float:
    """A confidence the model may send as a number, a numeric string, or a word
    like "high". Anything unparseable reads as 0.0 — never a crash."""
    try:
        return float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return {"high": 0.9, "medium": 0.6, "low": 0.3}.get(str(v).strip().lower(), 0.0)
