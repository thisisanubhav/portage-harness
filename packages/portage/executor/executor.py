"""Playwright-backed browser executor.

One primitive action per method, each returning a structured ActionResult.
The agent runtime (Phase 5) calls `step()` with an Action; the executor
dispatches and records timing + selector tier.
"""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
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

# Finds the interactive control under a normalized point. Climbs from the hit
# node to the nearest interactive ancestor; reports its accessible name so the
# recovery engine can verify a vision click lands on the requested control. A
# canvas is 'interactive' here but carries no accessible name — exactly the case
# vision exists for.
_ELEMENT_AT_JS = """
([nx, ny, w, h]) => {
  const x = Math.round(nx * w), y = Math.round(ny * h);
  const hit = document.elementFromPoint(x, y);
  if (!hit) return { hit: false };
  const sel = 'a,button,input,select,textarea,summary,canvas,[role=button],[role=link],[onclick]';
  const isInteractive = (e) => !!(e && e.matches && e.matches(sel));
  let cur = hit;
  while (cur && cur !== document.body && !isInteractive(cur)) cur = cur.parentElement;
  const el = isInteractive(cur) ? cur : hit;
  const name = (
    (el.getAttribute && el.getAttribute('aria-label')) ||
    el.innerText || el.value ||
    (el.getAttribute && el.getAttribute('alt')) || ''
  );
  return {
    hit: true,
    tag: (el.tagName || '').toLowerCase(),
    role: (el.getAttribute && el.getAttribute('role')) || '',
    name: (name || '').trim().slice(0, 200),
    interactive: isInteractive(el),
  };
}
"""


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

    @asynccontextmanager
    async def scratch_page(self):
        """Run temporarily on a throwaway page in the SAME browser context (same
        cookies and session) so a verification can navigate without disturbing the
        agent's live page — its typed-but-unsaved text, scroll and URL all survive.
        `self.page` points at the scratch page inside the block and is restored on
        exit, and the scratch page is closed.
        """
        assert self._context is not None, "BrowserExecutor not entered"
        saved = self._page
        scratch = await self._context.new_page()
        self._page = scratch
        try:
            yield scratch
        finally:
            self._page = saved
            try:
                await scratch.close()
            except Exception:  # a close error must never mask the verification result
                log.debug("scratch page close failed", exc_info=True)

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

    # ---- vision-fallback primitives ----

    async def screenshot_bytes(self) -> bytes:
        """Viewport PNG as bytes, for the vision locator. `scale="css"` keeps the
        pixel grid aligned with CSS coordinates so a normalized point maps back to
        a real click position regardless of device pixel ratio."""
        return await self.page.screenshot(scale="css")

    async def page_signature(self) -> tuple[str, int]:
        """Fingerprint of the current page: (url, hash of the full visible body
        text). Used to tell whether a coordinate click actually did anything — a
        pixel click always 'succeeds' mechanically, so effect must be checked.

        Full body text, not the interactive snapshot: a status span or flash
        ('Draft saved.', an 'open' -> 'replied' badge) that the interactive
        snapshot omits is exactly the kind of change a click produces; using the
        snapshot would make a real change look like none.

        Raises if the body can't be read (e.g. mid-navigation). The caller decides
        what that means — never silently treat an unreadable page as 'changed',
        which would report a click that did nothing as a success."""
        body = await self.page.inner_text("body", timeout=2000)
        return self.page.url, hash(body)

    async def element_at(self, nx: float, ny: float) -> dict:
        """What interactive control, if any, sits under a normalized point. The
        recovery engine uses the REAL element's accessible name — not the label a
        model reports — to refuse a vision click that lands on a control other than
        the one requested, or on a consequential one that wasn't approved."""
        w, h = self.viewport
        return await self.page.evaluate(_ELEMENT_AT_JS, [nx, ny, w, h])

    async def click_at(self, nx: float, ny: float) -> ActionResult:
        """Click a normalized ([0,1]) point, mapped to viewport pixels. Does NOT
        record the `vision` tier here — a coordinate click always 'succeeds'
        mechanically, so the recovery engine counts the tier only after its
        effect check confirms the click actually did something."""
        t0 = time.monotonic()
        w, h = self.viewport
        x, y = int(nx * w), int(ny * h)
        try:
            await self.page.mouse.click(x, y)
            return self._ok("click", tier="vision", duration_ms=self._ms(t0))
        except Exception as e:
            return self._err("click", f"click_at: {type(e).__name__}: {e}", self._ms(t0))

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
            return self._err(
                action.kind, f"resolve: {e}", self._ms(t0),
                target=getattr(action, "target", None), resolution_failed=True,
            )
        except PWTimeoutError as e:
            # A click/type that timed out may have already fired on the server
            # (the click dispatched, the response never arrived). Flag it so the
            # recovery engine does not blind-retry a possibly-landed write. A
            # navigate is an idempotent GET, so it carries no such risk.
            return self._err(
                action.kind, f"timeout: {e}", self._ms(t0),
                target=getattr(action, "target", None),
                effect_unknown=isinstance(action, (Click, Type)),
            )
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

    def _err(
        self, kind: str, msg: str, duration_ms: int, target=None,
        resolution_failed: bool = False, effect_unknown: bool = False,
    ) -> ActionResult:
        return ActionResult(
            ok=False, kind=kind, error=msg, duration_ms=duration_ms,
            url=self.page.url if self._page else "", target=target,
            resolution_failed=resolution_failed, effect_unknown=effect_unknown,
        )

    def _ms(self, t0: float) -> int:
        return int((time.monotonic() - t0) * 1000)

    def _record_tier(self, tier: str) -> None:
        self._tier_counts[tier] = self._tier_counts.get(tier, 0) + 1
