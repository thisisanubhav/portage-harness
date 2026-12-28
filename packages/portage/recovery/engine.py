"""Recovery engine.

Sits between the agent runtime and the raw executor. On a failed step it:

1. Retries up to N times with exponential backoff (for transient failures).
2. Detects tight loops (same action failing 3 times in a row).
3. Produces structured recovery evidence for the dashboard and the oracle.

Deliberate non-goals here: the engine does NOT reinterpret the LLM's intent
or synthesize new actions. It only re-executes what it was given, with
timing adjustments. Alt-strategy generation is the LLM's job in the next
step — the engine surfaces the failure in the observation history so the
LLM can retry differently.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from portage.policy import (
    PolicyConfig,
    PolicyDenied,
    check_action,
    check_navigate,
    is_consequential,
    name_is_consequential,
)
from portage.schemas.actions import Action, ActionResult, Click, Navigate

if TYPE_CHECKING:
    from portage.executor import BrowserExecutor
    from portage.handoff import ApprovalDecision
    from portage.vision import VisionLocator

# Called before a consequential action runs. Returns the human's decision.
# Raising (e.g. ApprovalTimeout) propagates to the runtime, which ends the run
# without taking the action.
ApproveFn = Callable[[Action, int], Awaitable["ApprovalDecision"]]

log = logging.getLogger(__name__)


def _label_ok(located: str, requested: str, *, strict: bool) -> bool:
    """Does a vision-read label match the requested name well enough to click?

    Guards against clicking the wrong control when the model located *something*,
    just not the right thing. For a consequential target the match is EXACT
    (normalized): approving "Send" must not also permit "Send all invoices". For a
    benign target a substring overlap in either direction is enough — real labels
    carry extra words ("Compose" vs "Compose message")."""
    a = (located or "").strip().lower()
    b = (requested or "").strip().lower()
    if not a or not b:
        return False
    if strict:
        return a == b
    return a == b or a in b or b in a


@dataclass
class RecoveryConfig:
    max_retries_per_step: int = 2        # total attempts = 1 + max_retries
    initial_backoff_ms: int = 200
    backoff_factor: float = 2.0
    loop_window: int = 4                  # how many prior results to inspect
    loop_fail_threshold: int = 3          # identical failures in that window
    policy: PolicyConfig = field(default_factory=PolicyConfig)
    max_vision_calls: int = 3             # cap vision-locate calls per run (cost)
    vision_min_confidence: float = 0.0    # reject a located point below this
    vision_effect_timeout_s: float = 3.0  # poll this long for a visible effect


@dataclass
class RecoveryEvent:
    step_index: int
    kind: str  # "retry" | "loop" | "policy" | "approval" | "vision"
    detail: str
    recovered: bool = False


class RecoveryEngine:
    """Thin wrapper around BrowserExecutor. Call `execute(action, step_index)`."""

    def __init__(
        self,
        executor: BrowserExecutor,
        config: RecoveryConfig | None = None,
        *,
        locator: VisionLocator | None = None,
    ) -> None:
        self.executor = executor
        self.config = config or RecoveryConfig()
        self.locator = locator
        self._history: deque[tuple[str, bool]] = deque(maxlen=self.config.loop_window)
        self.events: list[RecoveryEvent] = []
        self._vision_calls = 0
        # Vision-locate token usage, surfaced so the runtime can fold it into the
        # execution's token budget and the dashboard's totals.
        self.vision_input_tokens = 0
        self.vision_output_tokens = 0

    def _sig(self, action: Action) -> str:
        """Stable signature for loop detection: action kind + target role+name."""
        tgt = getattr(action, "target", None)
        if tgt is not None:
            return f"{action.kind}:{tgt.role}:{tgt.name}"
        if action.kind == "navigate":
            return f"navigate:{action.url}"
        return action.kind

    def _detect_loop(self, sig: str) -> bool:
        fails = sum(1 for s, ok in self._history if s == sig and not ok)
        return fails >= self.config.loop_fail_threshold

    async def execute(
        self, action: Action, step_index: int, *, approve: ApproveFn | None = None,
    ) -> ActionResult:
        # Policy first — fail closed before anything touches the browser.
        # Without an async approval callback this is the original path: the sync
        # `check_action` handles both the navigate allowlist and (if configured)
        # the sync consequential approver. With a callback, the consequential
        # decision moves to the human gate below, so here we only enforce the
        # navigate allowlist and leave the write for the gate.
        try:
            if approve is None:
                check_action(action, self.config.policy)
            elif isinstance(action, Navigate):
                # With a gate, the consequential decision moves to the human
                # below; here we still enforce the navigate allowlist. Guard the
                # isinstance so a Click/Type (no .url) can't reach check_navigate.
                check_navigate(action, self.config.policy)
        except PolicyDenied as e:
            self.events.append(RecoveryEvent(step_index, "policy", e.reason))
            return ActionResult(
                ok=False, kind=action.kind, error=f"policy: {e.reason}",
                url=self.executor.page.url,
            )

        # Pre-execution loop check. Done BEFORE asking a human, so a repeatedly
        # failing action is stopped rather than put in front of a person again.
        sig = self._sig(action)
        if self._detect_loop(sig):
            self.events.append(RecoveryEvent(
                step_index, "loop",
                f"same action failed {self.config.loop_fail_threshold}x in last {self.config.loop_window}: {sig}",
            ))
            return ActionResult(
                ok=False, kind=action.kind, error=f"loop: {sig} failing repeatedly",
                url=self.executor.page.url,
            )

        # Human-in-the-loop gate for consequential writes.
        if approve is not None and is_consequential(action, self.config.policy):
            return await self._run_with_approval(action, step_index, sig, approve)

        attempts = 0
        backoff_ms = self.config.initial_backoff_ms
        while True:
            attempts += 1
            result = await self.executor.step(action)
            if result.ok:
                self._record_outcome(sig, ok=True)
                if attempts > 1:
                    self.events.append(RecoveryEvent(
                        step_index, "retry",
                        f"recovered after {attempts} attempts",
                        recovered=True,
                    ))
                return result
            if result.effect_unknown:
                # The click/type resolved but timed out: it may have already
                # landed on the server. Blind-retrying could duplicate a
                # non-idempotent write (e.g. creating a calendar event), so stop
                # and hand the agent an explicit "verify before repeating" rather
                # than a bare failure it will try again. True exactly-once needs
                # an idempotency key the server honors; the harness can only
                # refuse to make the duplicate itself.
                self._record_outcome(sig, ok=False)
                self.events.append(RecoveryEvent(
                    step_index, "retry",
                    f"outcome unknown ({result.error}); not retrying — the action "
                    f"may have taken effect, so verify the page before repeating it",
                ))
                return result.model_copy(update={"error": (
                    f"{result.error} — the action may have taken effect; verify the "
                    f"page state before repeating it (not retried, to avoid a duplicate)"
                )})
            if attempts > self.config.max_retries_per_step:
                # DOM retries are exhausted. If the failure was specifically "no
                # element matched", the semantic path is broken for this target —
                # try the vision fallback once before giving up.
                vision = await self._maybe_vision(action, step_index, result)
                self._record_outcome(sig, ok=vision.ok)
                if not vision.ok:
                    self.events.append(RecoveryEvent(
                        step_index, "retry",
                        f"gave up after {attempts} attempts: {result.error}",
                    ))
                return vision
            self.events.append(RecoveryEvent(
                step_index, "retry",
                f"attempt {attempts} failed ({result.error}); backoff {backoff_ms}ms",
            ))
            await asyncio.sleep(backoff_ms / 1000.0)
            backoff_ms = int(backoff_ms * self.config.backoff_factor)

    async def _run_with_approval(
        self, action: Action, step_index: int, sig: str, approve: ApproveFn,
    ) -> ActionResult:
        """Ask the human, then act on the answer.

        Two deliberate rules:

        * **One approval, one attempt.** An approved write is executed exactly
          once with no retry. A retry here could submit twice if the first click
          landed but reported failure — the opposite of what review is for.
        * **A rejection is a failed outcome.** It is recorded in the loop window
          and returned as a failed result carrying the human's note, so the
          agent sees the guidance; an agent that keeps re-proposing the same
          rejected action is eventually stopped by loop detection.
        """
        decision = await approve(action, step_index)  # may raise ApprovalTimeout
        if not decision.approved:
            who = decision.decided_by or "human"
            detail = f"rejected by {who}" + (f": {decision.note}" if decision.note else "")
            self.events.append(RecoveryEvent(step_index, "approval", detail))
            self._record_outcome(sig, ok=False)
            return ActionResult(
                ok=False, kind=action.kind,
                error=f"approval: {detail}", url=self.executor.page.url,
            )

        who = decision.decided_by or "human"
        self.events.append(RecoveryEvent(
            step_index, "approval", f"approved by {who}"
            + (f": {decision.note}" if decision.note else ""),
            recovered=True,
        ))
        # Deliberately NO vision fallback here. Vision locates a target from pixels
        # and the model names what it sees; for a consequential write there is no
        # trustworthy ground truth that the point is the approved control (a canvas
        # control has no DOM name to verify against). Rather than build an elaborate
        # model-checks-model flow, a consequential action is DOM-only: if the DOM
        # can't resolve it, it fails honestly instead of being blind-clicked.
        result = await self.executor.step(action)
        self._record_outcome(sig, ok=result.ok)
        return result

    async def _maybe_vision(
        self, action: Action, step_index: int, dom_result: ActionResult,
    ) -> ActionResult:
        """Vision fallback, BENIGN clicks only. When DOM resolution found nothing,
        locate the target in a screenshot and click by coordinate. Returns the DOM
        failure unchanged if vision is off, ineligible, or can't find/validate it.

        Deliberately not used for consequential actions (those are DOM-only, see
        `_run_with_approval`): a pixel click on a control with no DOM name has no
        trustworthy ground truth, so vision is never allowed to perform a write.
        Guards layered here:

        * eligibility: a Click, an actual resolution failure, a named (not
          css-only) target, under the per-run call cap;
        * the located point is in the viewport and clears the confidence floor;
        * the located label matches the requested (benign) name;
        * if the model reads the control as consequential, refuse — this is what
          stops a benign request being steered onto a canvas Send;
        * if a *named* DOM control sits under the point, its real name must match
          the request and must not be consequential;
        * the page must be readable before the click, and must visibly change
          after it (a coordinate click always 'succeeds' mechanically)."""
        if self.locator is None or not isinstance(action, Click):
            return dom_result
        if not dom_result.resolution_failed:
            return dom_result
        tgt = action.target
        if not tgt.name or tgt.css:  # css-only or unnamed targets are ineligible
            return dom_result
        # Consequential targets never use vision; they are refused before we spend
        # a call. (With the gate they are DOM-only in _run_with_approval; without a
        # gate they were already denied by policy before reaching here.)
        if name_is_consequential(tgt.name, self.config.policy):
            self.events.append(RecoveryEvent(
                step_index, "vision",
                f"consequential target {tgt.name!r} is DOM-only; vision not used"))
            return dom_result
        if self._vision_calls >= self.config.max_vision_calls:
            self.events.append(RecoveryEvent(
                step_index, "vision", f"vision-call cap ({self.config.max_vision_calls}) reached"))
            return dom_result

        self._vision_calls += 1
        try:
            png = await self.executor.screenshot_bytes()
            located = await self.locator.locate(screenshot_png=png, target=tgt)
            self.vision_input_tokens += located.input_tokens
            self.vision_output_tokens += located.output_tokens

            if not located.in_viewport():
                self.events.append(RecoveryEvent(
                    step_index, "vision", f"not located: {located.detail}"))
                return dom_result
            if located.confidence < self.config.vision_min_confidence:
                self.events.append(RecoveryEvent(
                    step_index, "vision", f"below confidence {located.confidence:.2f}"))
                return dom_result
            if not _label_ok(located.label, tgt.name, strict=False):
                self.events.append(RecoveryEvent(
                    step_index, "vision",
                    f"label mismatch: located {located.label!r} vs requested {tgt.name!r}"))
                return dom_result
            # If the model reads the control it found as consequential, refuse:
            # this catches a benign request that was steered onto a Send/Pay/etc.
            if name_is_consequential(located.label, self.config.policy):
                self.events.append(RecoveryEvent(
                    step_index, "vision",
                    f"located a consequential control {located.label!r}; vision will not click it"))
                return dom_result

            # Check the REAL element under the point, not the label the model
            # reported. A *named* DOM control there must match the request and must
            # not be consequential. (A nameless canvas control yields no name — the
            # model-label refusal above is the only guard there, a known limit.)
            info = await self.executor.element_at(located.nx, located.ny)
            if not info.get("hit"):
                self.events.append(RecoveryEvent(step_index, "vision", "no element under located point"))
                return dom_result
            actual = (info.get("name") or "").strip()
            if info.get("interactive") and actual:
                if not _label_ok(actual, tgt.name, strict=False):
                    self.events.append(RecoveryEvent(
                        step_index, "vision",
                        f"located point is on {actual!r}, not the requested {tgt.name!r}; refusing"))
                    return dom_result
                if name_is_consequential(actual, self.config.policy):
                    self.events.append(RecoveryEvent(
                        step_index, "vision",
                        f"located point is on a consequential control {actual!r}; refusing"))
                    return dom_result

            # The page must be readable BEFORE the click; if it isn't (mid-
            # navigation), don't click into the unknown.
            try:
                before = await self.executor.page_signature()
            except Exception as e:
                self.events.append(RecoveryEvent(
                    step_index, "vision", f"page unreadable before click; not clicking: {e}"))
                return dom_result

            click = await self.executor.click_at(located.nx, located.ny)
            if not click.ok:
                self.events.append(RecoveryEvent(step_index, "vision", f"click_at failed: {click.error}"))
                return click

            if not await self._await_change(before):
                self.events.append(RecoveryEvent(
                    step_index, "vision", "clicked located point but the page did not change"))
                return ActionResult(
                    ok=False, kind=action.kind, tier="vision",
                    error="vision: click was issued but produced no visible page change",
                    url=self.executor.page.url)
            # Count the vision tier only now that the click is confirmed to have
            # had an effect, so the dashboard never shows a no-op as a vision win.
            self.executor._record_tier("vision")
            self.events.append(RecoveryEvent(
                step_index, "vision",
                f"located {located.label!r} by vision and clicked ({located.detail})",
                recovered=True))
            return click
        except Exception as e:  # a screenshot/locate error must not kill the run
            self.events.append(RecoveryEvent(step_index, "vision", f"vision fallback error: {e}"))
            return dom_result

    async def _await_change(self, before: tuple) -> bool:
        """Poll the page fingerprint until it differs from `before`, up to a few
        seconds — a click may navigate or re-render after a stall. A read error is
        treated as 'not yet changed', never as a change."""
        deadline = time.monotonic() + self.config.vision_effect_timeout_s
        while time.monotonic() < deadline:
            await asyncio.sleep(0.15)
            try:
                if await self.executor.page_signature() != before:
                    return True
            except Exception:
                continue
        return False

    def _record_outcome(self, sig: str, *, ok: bool) -> None:
        """Record exactly ONE entry per execute() call — the final outcome.

        Retries within a single step must NOT fill the loop window. Otherwise
        one exhausted step (3 attempts at the default config) would alone meet
        loop_fail_threshold and short-circuit the NEXT step before the LLM has
        had a single chance to try a different target.
        """
        self._history.append((sig, ok))
