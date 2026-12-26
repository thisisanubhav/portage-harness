"""Playwright-backed browser executor.

One primitive action per method, each returning a structured ActionResult.
The agent runtime (Phase 5) calls `step()` with an Action; the executor
dispatches and records timing + selector tier.
"""
from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.async_api import TimeoutError as PWTimeoutError
from playwright.async_api import async_playwright

from portage.executor.observation import snapshot_page
from portage.executor.resolver import ResolutionFailure, resolve
from portage.schemas.actions import (
    Action,
    ActionResult,
    Click,
    Done,
    Extract,
    Navigate,
    Observation,
    Screenshot,
    Type,
    Wait,
)

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Page

log = logging.getLogger(__name__)


class BrowserExecutor:
    """Async context manager wrapping a Playwright page."""

    def __init__(
        self,
        *,
        headless: bool = True,
        viewport: tuple[int, int] = (1280, 800),
        screenshots_dir: str | Path | None = None,
        default_timeout_ms: int = 5000,
    ) -> None:
        self.headless = headless
        self.viewport = viewport
        self.default_timeout_ms = default_timeout_ms
        self.screenshots_dir = Path(screenshots_dir) if screenshots_dir else None
        if self.screenshots_dir:
            self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        self._playwright = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._tier_counts: dict[str, int] = {}

    # ---- lifecycle ----

    async def __aenter__(self) -> BrowserExecutor:
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=self.headless)
        self._context = await self._browser.new_context(
            viewport={"width": self.viewport[0], "height": self.viewport[1]},
            ignore_https_errors=True,
        )
        self._context.set_default_timeout(self.default_timeout_ms)
        self._page = await self._context.new_page()
        return self

    async def __aexit__(self, *exc) -> None:
        try:
            if self._context:
                await self._context.close()
            if self._browser:
                await self._browser.close()
        finally:
            if self._playwright:
                await self._playwright.stop()

    @property
    def page(self) -> Page:
        assert self._page is not None, "BrowserExecutor not entered"
        return self._page

    @property
    def tier_counts(self) -> dict[str, int]:
        return dict(self._tier_counts)

    # ---- observation ----

    async def observe(self, *, screenshot: bool = False) -> Observation:
        text, raw = await snapshot_page(self.page)
        shot_path = await self._maybe_shot() if screenshot else None
        return Observation(
            url=raw.get("url", self.page.url),
            title=raw.get("title", ""),
            snapshot=text,
            screenshot_path=shot_path,
        )

    async def _maybe_shot(self) -> str | None:
        if not self.screenshots_dir:
            return None
        path = self.screenshots_dir / f"{uuid.uuid4().hex[:12]}.png"
        await self.page.screenshot(path=str(path), full_page=False)
        return str(path)

    # ---- single step ----

    async def step(self, action: Action) -> ActionResult:
        t0 = time.monotonic()
        try:
            match action:
                case Navigate(url=url):
                    response = await self.page.goto(url, wait_until="domcontentloaded")
                    if response and response.status >= 400:
                        return self._err("navigate", f"HTTP {response.status}", self._ms(t0))
                    return self._ok("navigate", duration_ms=self._ms(t0))
                case Click(target=tgt):
                    resolved = await resolve(self.page, tgt)
                    self._record_tier(resolved.tier)
                    await resolved.locator.click()
                    return self._ok("click", target=tgt, tier=resolved.tier, duration_ms=self._ms(t0))
                case Type(target=tgt, text=text, clear=clear):
                    resolved = await resolve(self.page, tgt)
                    self._record_tier(resolved.tier)
                    if clear:
                        await resolved.locator.fill(text)
                    else:
                        await resolved.locator.type(text)
                    return self._ok("type", target=tgt, tier=resolved.tier, duration_ms=self._ms(t0))
                case Extract(target=tgt, attr=attr):
                    data = await self._extract(tgt, attr)
                    return self._ok(
                        "extract",
                        target=tgt,
                        tier=data.get("tier") if isinstance(data, dict) and "tier" in data else None,
                        data=data.get("value") if isinstance(data, dict) else data,
                        duration_ms=self._ms(t0),
                    )
                case Wait(ms=ms):
                    await self.page.wait_for_timeout(ms)
                    return self._ok("wait", duration_ms=self._ms(t0))
                case Screenshot():
                    if self.screenshots_dir is None:
                        # Not a silent no-op: tell the model so it stops asking.
                        # The observation it already has carries the page state,
                        # and a real failure lets the loop detector catch repeats.
                        return self._err(
                            "screenshot",
                            "screenshots are disabled; the observation already contains the page state",
                            self._ms(t0),
                        )
                    path = await self._maybe_shot()
                    return self._ok("screenshot", screenshot_path=path, duration_ms=self._ms(t0))
                case Done(summary=summary):
                    return self._ok("done", data=summary, duration_ms=self._ms(t0))
                case _:
                    return self._err(action.kind, "unknown action kind", self._ms(t0))
        except ResolutionFailure as e:
            return self._err(action.kind, f"resolve: {e}", self._ms(t0), target=getattr(action, "target", None))
        except PWTimeoutError as e:
            return self._err(action.kind, f"timeout: {e}", self._ms(t0), target=getattr(action, "target", None))
        except Exception as e:
            return self._err(action.kind, f"{type(e).__name__}: {e}", self._ms(t0), target=getattr(action, "target", None))

    async def _extract(self, target, attr):
        if target is None:
            # Page-level extract = full snapshot text.
            text, _ = await snapshot_page(self.page)
            return {"value": text, "tier": None}
        resolved = await resolve(self.page, target)
        self._record_tier(resolved.tier)
        loc = resolved.locator
        if attr == "text":
            value = await loc.inner_text()
        elif attr == "value":
            value = await loc.input_value()
        elif attr == "href":
            value = await loc.get_attribute("href") or ""
        elif attr == "aria-label":
            value = await loc.get_attribute("aria-label") or ""
        else:
            value = ""
        return {"value": value, "tier": resolved.tier}

    # ---- helpers ----

    def _ok(self, kind: str, **kw) -> ActionResult:
        return ActionResult(ok=True, kind=kind, url=self.page.url, **kw)

    def _err(self, kind: str, msg: str, duration_ms: int, target=None) -> ActionResult:
        return ActionResult(
            ok=False, kind=kind, error=msg, duration_ms=duration_ms,
            url=self.page.url if self._page else "", target=target,
        )

    def _ms(self, t0: float) -> int:
        return int((time.monotonic() - t0) * 1000)

    def _record_tier(self, tier: str) -> None:
        self._tier_counts[tier] = self._tier_counts.get(tier, 0) + 1
