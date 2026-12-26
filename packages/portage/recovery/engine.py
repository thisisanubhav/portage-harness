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
)
from portage.schemas.actions import Action, ActionResult, Navigate

if TYPE_CHECKING:
    from portage.executor import BrowserExecutor
    from portage.handoff import ApprovalDecision

# Called before a consequential action runs. Returns the human's decision.
# Raising (e.g. ApprovalTimeout) propagates to the runtime, which ends the run
# without taking the action.
ApproveFn = Callable[[Action, int], Awaitable["ApprovalDecision"]]

log = logging.getLogger(__name__)


@dataclass
class RecoveryConfig:
    max_retries_per_step: int = 2        # total attempts = 1 + max_retries
    initial_backoff_ms: int = 200
    backoff_factor: float = 2.0
    loop_window: int = 4                  # how many prior results to inspect
    loop_fail_threshold: int = 3          # identical failures in that window
    policy: PolicyConfig = field(default_factory=PolicyConfig)


@dataclass
class RecoveryEvent:
    step_index: int
    kind: str  # "retry" | "loop" | "policy" | "approval"
    detail: str
    recovered: bool = False


class RecoveryEngine:
    """Thin wrapper around BrowserExecutor. Call `execute(action, step_index)`."""

    def __init__(self, executor: BrowserExecutor, config: RecoveryConfig | None = None) -> None:
        self.executor = executor
        self.config = config or RecoveryConfig()
        self._history: deque[tuple[str, bool]] = deque(maxlen=self.config.loop_window)
        self.events: list[RecoveryEvent] = []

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
            if attempts > self.config.max_retries_per_step:
                self._record_outcome(sig, ok=False)
                self.events.append(RecoveryEvent(
                    step_index, "retry",
                    f"gave up after {attempts} attempts: {result.error}",
                ))
                return result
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
        result = await self.executor.step(action)
        self._record_outcome(sig, ok=result.ok)
        return result

    def _record_outcome(self, sig: str, *, ok: bool) -> None:
        """Record exactly ONE entry per execute() call — the final outcome.

        Retries within a single step must NOT fill the loop window. Otherwise
        one exhausted step (3 attempts at the default config) would alone meet
        loop_fail_threshold and short-circuit the NEXT step before the LLM has
        had a single chance to try a different target.
        """
        self._history.append((sig, ok))
