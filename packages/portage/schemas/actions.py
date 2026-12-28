"""Structured action schema. The LLM emits these; the executor runs them.

Keep the shape narrow: fewer ways to say the same thing = fewer ways for the
LLM to go off-script. Targets are *semantic* descriptors, not CSS selectors.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator

Role = Literal[
    "button", "link", "textbox", "checkbox", "combobox", "radio",
    "cell", "row", "heading", "dialog", "tab", "listitem", "none",
]

ExtractAttr = Literal["text", "value", "href", "aria-label"]


class Target(BaseModel):
    """Semantic locator. Role + accessible name is the primary anchor."""

    role: Role = "none"
    name: str = ""
    exact: bool = False
    nth: int = Field(default=0, ge=0)
    # Escape hatch for cases the LLM cannot describe semantically. Discouraged;
    # the executor logs tier-usage so we can see when it gets reached.
    css: str | None = None

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        return v.strip()


# ---- individual actions (discriminated union) ----

class Navigate(BaseModel):
    kind: Literal["navigate"] = "navigate"
    url: str


class Click(BaseModel):
    kind: Literal["click"] = "click"
    target: Target


class Type(BaseModel):
    kind: Literal["type"] = "type"
    target: Target
    text: str
    clear: bool = True


class Extract(BaseModel):
    kind: Literal["extract"] = "extract"
    target: Target | None = None  # None = extract page summary
    attr: ExtractAttr = "text"


class Wait(BaseModel):
    kind: Literal["wait"] = "wait"
    ms: int = Field(default=250, ge=0, le=5000)


class Screenshot(BaseModel):
    kind: Literal["screenshot"] = "screenshot"


class Done(BaseModel):
    kind: Literal["done"] = "done"
    summary: str = ""


Action = Annotated[
    Navigate | Click | Type | Extract | Wait | Screenshot | Done,
    Field(discriminator="kind"),
]


class ActionResult(BaseModel):
    ok: bool
    kind: str
    target: Target | None = None
    tier: str | None = None  # which selector tier won (role+name|label|text|placeholder|css)
    data: Any = None
    error: str | None = None
    duration_ms: int = 0
    url: str = ""
    screenshot_path: str | None = None
    # True when the failure was specifically "the DOM resolver found no element"
    # (not a timeout, not an HTTP error). The recovery engine reads this flag —
    # rather than matching the error string — to decide whether to try the vision
    # fallback, which only makes sense when DOM resolution itself came up empty.
    resolution_failed: bool = False
    # True when a click/type RESOLVED but then timed out, so the action may have
    # taken effect on the server even though the browser never saw the response.
    # Re-issuing it could duplicate a non-idempotent write, so the recovery engine
    # does NOT retry an effect_unknown failure — it stops and tells the agent to
    # verify the page before repeating. (A GET / resolution failure carries no such
    # risk and stays retryable.)
    effect_unknown: bool = False


class Observation(BaseModel):
    """What the agent sees after an action."""

    url: str
    title: str
    snapshot: str  # compact, numbered interactive list
    extracted: str | None = None  # from the previous Extract, if any
    screenshot_path: str | None = None
