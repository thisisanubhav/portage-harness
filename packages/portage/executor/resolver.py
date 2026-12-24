"""Semantic selector resolution.

Tiered resolver. Role + accessible name wins first; CSS is a last resort.
Which tier won is a reliability signal — we record it on every action.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from portage.schemas.actions import Target

if TYPE_CHECKING:
    from playwright.async_api import Locator, Page


TIER_ROLE_NAME = "role+name"
TIER_LABEL = "label"
TIER_TEXT = "text"
TIER_PLACEHOLDER = "placeholder"
TIER_CSS = "css"


class ResolutionFailure(RuntimeError):
    def __init__(self, target: Target, tried: list[str]) -> None:
        super().__init__(f"no element matched target {target!r}; tried: {tried}")
        self.target = target
        self.tried = tried


@dataclass
class Resolved:
    locator: Locator
    tier: str
    count: int


async def resolve(page: Page, target: Target) -> Resolved:
    """Return (locator, winning_tier). Raises ResolutionFailure if nothing matched."""
    tried: list[str] = []

    # Tier 0 — if the LLM gave an explicit css escape hatch, honor it but log.
    if target.css:
        loc = page.locator(target.css)
        count = await loc.count()
        tried.append(f"css({target.css!r})={count}")
        if count:
            return Resolved(loc.nth(target.nth), TIER_CSS, count)

    name = target.name or None

    # Tier 1 — role + accessible name. This is the one we want winning most often.
    if target.role and target.role != "none" and name:
        loc = page.get_by_role(target.role, name=name, exact=target.exact)
        count = await loc.count()
        tried.append(f"role({target.role!r}, name={name!r})={count}")
        if count:
            return Resolved(loc.nth(target.nth), TIER_ROLE_NAME, count)

    # Tier 2 — label (form fields often lack a role match the LLM can name).
    if name:
        loc = page.get_by_label(name, exact=target.exact)
        count = await loc.count()
        tried.append(f"label({name!r})={count}")
        if count:
            return Resolved(loc.nth(target.nth), TIER_LABEL, count)

    # Tier 3 — placeholder (empty text inputs).
    if name:
        loc = page.get_by_placeholder(name, exact=target.exact)
        count = await loc.count()
        tried.append(f"placeholder({name!r})={count}")
        if count:
            return Resolved(loc.nth(target.nth), TIER_PLACEHOLDER, count)

    # Tier 4 — bare text. Weak anchor but better than nothing.
    if name:
        loc = page.get_by_text(name, exact=target.exact)
        count = await loc.count()
        tried.append(f"text({name!r})={count}")
        if count:
            return Resolved(loc.nth(target.nth), TIER_TEXT, count)

    raise ResolutionFailure(target, tried)
