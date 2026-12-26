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
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from portage.policy import PolicyConfig, PolicyDenied, check_action
from portage.schemas.actions import Action, ActionResult

if TYPE_CHECKING:
    from portage.executor import BrowserExecutor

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
    kind: str  # "retry" | "loop" | "policy"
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

    async def execute(self, action: Action, step_index: int) -> ActionResult:
        # Policy first — fail closed before anything touches the browser.
        try:
            check_action(action, self.config.policy)
        except PolicyDenied as e:
            self.events.append(RecoveryEvent(step_index, "policy", e.reason))
            return ActionResult(
                ok=False, kind=action.kind, error=f"policy: {e.reason}",
                url=self.executor.page.url,
            )

        # Pre-execution loop check.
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

    def _record_outcome(self, sig: str, *, ok: bool) -> None:
        """Record exactly ONE entry per execute() call — the final outcome.

        Retries within a single step must NOT fill the loop window. Otherwise
        one exhausted step (3 attempts at the default config) would alone meet
        loop_fail_threshold and short-circuit the NEXT step before the LLM has
        had a single chance to try a different target.
        """
        self._history.append((sig, ok))
