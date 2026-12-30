"""Deterministic verification checks.

These run against a live browser the task has just finished with. They read
only what a real deployment would have — DOM state, URL, re-navigation — and
NEVER touch /__state. Oracle assertions do that separately in the benchmark
runner.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from portage.schemas.actions import Target

Predicate = Literal["non_empty", "empty", "equals", "contains", "matches"]


class _Common(BaseModel):
    name: str
    # Optional: navigate here before checking. Useful when the agent ends on
    # a redirect page but the evidence lives one URL away.
    navigate_to: str | None = None
    # Opt-in settle window, in ms. When set, a failing check is re-read (with a
    # fresh navigation, if it navigates) until it passes or the window closes.
    # A check still failing at the deadline is reported `inconclusive` rather
    # than as a real miss, because a stale read and an absent write look
    # identical from the page.
    #
    # OFF by default, and deliberately so: for most tasks "missing" really does
    # mean "the agent didn't do it", and t05 (planted false completion) and t11
    # (premature done) both depend on that staying a hard failure. Only set this
    # on a check whose backing store is genuinely eventually consistent.
    settle_ms: int = 0
    # How often to re-read inside the settle window.
    poll_interval_ms: int = 50


class DomCheck(_Common):
    kind: Literal["dom"] = "dom"
    target: Target
    attr: Literal["text", "value", "href", "aria-label"] = "text"
    predicate: Predicate = "non_empty"
    expected: str = ""  # used by equals / contains / matches


class UrlCheck(_Common):
    kind: Literal["url"] = "url"
    predicate: Predicate = "contains"
    expected: str = ""


class TextPresentCheck(_Common):
    """Assert a substring appears somewhere in the page snapshot."""
    kind: Literal["text_present"] = "text_present"
    text: str


VerifierCheck = Annotated[
    DomCheck | UrlCheck | TextPresentCheck,
    Field(discriminator="kind"),
]


def apply_predicate(actual: str, predicate: Predicate, expected: str) -> tuple[bool, str]:
    actual = actual or ""
    if predicate == "non_empty":
        ok = bool(actual.strip())
        return ok, f"value={actual!r}" if not ok else f"len={len(actual.strip())}"
    if predicate == "empty":
        ok = not actual.strip()
        return ok, f"value={actual!r}"
    if predicate == "equals":
        ok = actual == expected
        return ok, f"actual={actual!r} expected={expected!r}"
    if predicate == "contains":
        ok = expected in actual
        return ok, f"'{expected}' in actual={actual!r}" if ok else f"missing {expected!r}"
    if predicate == "matches":
        ok = re.search(expected, actual) is not None
        return ok, f"Observed {actual!r}" if actual else "No value found"
    return False, f"unknown predicate {predicate!r}"
