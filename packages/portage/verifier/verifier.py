"""Task verifier. Deterministic DOM/URL assertions primary; model-based
secondary and clearly labeled as a weaker signal."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from portage.executor.observation import snapshot_page
from portage.executor.resolver import ResolutionFailure, resolve
from portage.schemas.actions import Navigate
from portage.verifier.checks import (
    DomCheck,
    TextPresentCheck,
    UrlCheck,
    VerifierCheck,
    apply_predicate,
)

if TYPE_CHECKING:
    from portage.executor import BrowserExecutor
    from portage.providers import Provider


@dataclass
class Evidence:
    kind: Literal["dom", "url", "text_present", "model"]
    name: str
    ok: bool
    detail: str
    # The page state actually seen. Safe to show the agent on a mid-run rejection
    # (it is what the page shows, never the task's expected answer). `detail` may
    # contain the expected value and must NOT be fed back to the agent.
    observed: str = ""
    # The check could not be evaluated (its own navigation/read errored), which is
    # NOT the same as a real end-state miss. A transient 503 on the verifier's page
    # load must not read as "the agent failed". A resolution failure stays a real
    # failure (the element genuinely isn't there).
    inconclusive: bool = False
    # The observed value came from a fresh page load (the check navigated), so it
    # reflects persisted state, which can differ from what the agent sees on its
    # live page (e.g. typed-but-unsaved text). The rejection feedback says so, so
    # "not present" doesn't contradict text the agent can still see.
    from_reload: bool = False


@dataclass
class VerificationResult:
    task_id: str
    execution_id: str
    passed: bool  # == deterministic_passed. Deterministic is always primary.
    deterministic_passed: bool
    # How many deterministic checks actually ran. Zero means the task declared
    # none — which is NOT the same as failing, and callers must not read a
    # False `deterministic_passed` as evidence the task didn't land.
    deterministic_checks_run: int
    model_passed: bool | None  # None = not run
    confidence: Literal["high", "medium", "low", "not_checked"]
    evidence: list[Evidence] = field(default_factory=list)
    duration_ms: int = 0

    @property
    def deterministic_ran(self) -> bool:
        return self.deterministic_checks_run > 0

    @property
    def inconclusive_only(self) -> bool:
        """Deterministic checks ran, none made it a pass, and every non-passing
        one was inconclusive (couldn't be evaluated) rather than a real miss.

        The runtime uses this to tell "we couldn't check the completion" apart
        from "the completion is genuinely incomplete": the first must not be fed
        back to the agent as a failure to fix."""
        if self.deterministic_passed or self.deterministic_checks_run == 0:
            return False
        return all(
            e.inconclusive
            for e in self.evidence
            if e.kind != "model" and not e.ok
        )

    def summary(self) -> str:
        if not self.deterministic_ran:
            det = "NOT-CHECKED"
        else:
            det = "PASS" if self.deterministic_passed else "FAIL"
        parts = [f"deterministic={det}"]
        if self.model_passed is not None:
            parts.append(f"model={'PASS' if self.model_passed else 'FAIL'}")
        parts.append(f"confidence={self.confidence}")
        return " ".join(parts)


async def verify(
    *,
    executor: BrowserExecutor,
    task_id: str,
    execution_id: str,
    checks: list[VerifierCheck],
    model_provider: Provider | None = None,
    instruction: str = "",
    verifier_hints: list[str] | None = None,
    page_safe: bool = False,
) -> VerificationResult:
    """Run every deterministic check; then, if a provider is given, ask the
    model for a corroborating pass/fail from the final page state.

    Deterministic result is primary. Model result is informational — it raises
    confidence when it agrees and lowers it when it disagrees, but a passing
    deterministic set already passes the verification.

    `page_safe` is for mid-run verification on a live agent page: any check that
    navigates runs on a throwaway page in the same browser context instead of the
    agent's page, so a `Done` that gets rejected leaves the agent's typed-but-
    unsaved text and URL untouched. The end-of-task benchmark call leaves it off.
    """
    t0 = time.monotonic()
    evidence = await _run_checks(executor, checks, page_safe=page_safe)

    checks_run = len(evidence)
    # A task that declared no checks has NOT passed and has NOT failed. We
    # report False here but callers must consult `deterministic_ran` before
    # treating that as evidence of anything.
    deterministic_passed = checks_run > 0 and all(e.ok for e in evidence)

    model_passed: bool | None = None
    confidence: Literal["high", "medium", "low", "not_checked"]

    if model_provider is not None:
        model_ok, detail = await _model_judge(
            executor=executor,
            provider=model_provider,
            instruction=instruction,
            hints=verifier_hints or [],
        )
        evidence.append(Evidence(kind="model", name="model-judge", ok=model_ok, detail=detail))
        model_passed = model_ok

    if checks_run == 0 and model_passed is None:
        confidence = "not_checked"
    elif checks_run == 0:
        # Model-only verification. Weakest meaningful signal we emit.
        confidence = "low"
    elif model_passed is None:
        confidence = "medium" if deterministic_passed else "low"
    elif deterministic_passed and model_passed:
        confidence = "high"
    elif deterministic_passed and not model_passed:
        confidence = "medium"  # det passes, model disagrees — still a signal
    else:
        confidence = "low"

    return VerificationResult(
        task_id=task_id,
        execution_id=execution_id,
        passed=deterministic_passed,
        deterministic_passed=deterministic_passed,
        deterministic_checks_run=checks_run,
        model_passed=model_passed,
        confidence=confidence,
        evidence=evidence,
        duration_ms=int((time.monotonic() - t0) * 1000),
    )


async def _run_checks(
    executor: BrowserExecutor, checks: list[VerifierCheck], *, page_safe: bool,
) -> list[Evidence]:
    """Run checks in order. In `page_safe` mode, the checks up to the first one
    that navigates run on the live page; that one and everything after it run on a
    throwaway page in the same context, so the agent's live page is never driven
    by a verification. Order is preserved because later checks may depend on where
    an earlier `navigate_to` landed."""
    if not page_safe:
        # End-of-task benchmark path: one attempt per check, no retry, no scratch
        # page — exactly as before this feature existed.
        return [await _run_one(executor, c, retry_nav=False) for c in checks]

    split = next((i for i, c in enumerate(checks) if c.navigate_to), len(checks))
    evidence = [await _run_one(executor, c, retry_nav=True) for c in checks[:split]]
    if split < len(checks):
        async with executor.scratch_page():
            # Once a verification navigation fails, every later check that does not
            # navigate itself would run against the blank/error scratch page and
            # fail as a *real* miss — which would reject a correct Done. Mark those
            # inconclusive until another navigate_to lands the scratch page somewhere
            # readable again.
            scratch_ready = True
            for c in checks[split:]:
                if c.navigate_to:
                    ev = await _run_one(executor, c, retry_nav=True)
                    scratch_ready = not ev.inconclusive
                    evidence.append(ev)
                elif not scratch_ready:
                    evidence.append(Evidence(
                        c.kind, c.name, False,
                        "skipped: an earlier verification navigation failed",
                        inconclusive=True,
                    ))
                else:
                    evidence.append(await _run_one(executor, c, retry_nav=True))
    return evidence


async def _run_one(
    executor: BrowserExecutor, check: VerifierCheck, *, retry_nav: bool = False,
) -> Evidence:
    """One attempt, unless the check opted into a settle window.

    With `settle_ms` set, a failing read is retried until it passes or the
    window closes. If it is still failing at the deadline we cannot tell a write
    that never landed from one we cannot see yet, so the result is reported
    inconclusive. That is the honest answer, and it is NOT a miss: the runtime
    must not feed it back to the agent as something to fix, because the fix for
    an invisible-but-committed write is another write.
    """
    ev = await _attempt_one(executor, check, retry_nav=retry_nav)
    settle_ms = getattr(check, "settle_ms", 0) or 0
    if ev.ok or ev.inconclusive or settle_ms <= 0:
        return ev

    interval = max(1, getattr(check, "poll_interval_ms", 50) or 50)
    deadline = time.monotonic() + settle_ms / 1000.0
    while time.monotonic() < deadline:
        await asyncio.sleep(interval / 1000.0)
        ev = await _attempt_one(executor, check, retry_nav=retry_nav)
        # An inconclusive read (the verifier's own page load failed) already
        # means "couldn't tell", so stop rather than burning the window on it.
        if ev.ok or ev.inconclusive:
            return ev

    ev.inconclusive = True
    ev.detail = f"{ev.detail} (still absent {settle_ms}ms after first read)"
    return ev


async def _attempt_one(
    executor: BrowserExecutor, check: VerifierCheck, *, retry_nav: bool = False,
) -> Evidence:
    try:
        if check.navigate_to:
            # Verification navigation is a read. In the mid-run (page_safe) path one
            # retry absorbs a transient failure (a 503 on the verifier's own page
            # load) so it is reported as inconclusive, not as the agent failing. The
            # end-of-task path does NOT retry — its behaviour is unchanged.
            result = await executor.step(Navigate(url=check.navigate_to))
            if not result.ok and retry_nav:
                result = await executor.step(Navigate(url=check.navigate_to))
            if not result.ok:
                return Evidence(
                    check.kind, check.name, False,
                    f"navigation failed: {result.error}", inconclusive=True,
                )
        match check:
            case DomCheck():
                ev = await _check_dom(executor, check)
            case UrlCheck():
                ev = _check_url(executor, check)
            case TextPresentCheck():
                ev = await _check_text_present(executor, check)
            case _:
                return Evidence(kind="dom", name=check.name, ok=False, detail="unknown check kind")
        if check.navigate_to:
            ev.from_reload = True
        return ev
    except ResolutionFailure as e:
        # The element genuinely isn't on the page — a real miss, not inconclusive.
        return Evidence(kind="dom", name=check.name, ok=False, detail=f"resolve: {e}")
    except Exception as e:
        return Evidence(
            kind=getattr(check, "kind", "dom"),
            name=check.name, ok=False, detail=f"{type(e).__name__}: {e}",
            inconclusive=True,
        )


def _observed(actual: str) -> str:
    """A short, agent-safe rendering of the page state a check saw. This is the
    live page's own content, never the task's expected value, so it is safe to
    feed back on a mid-run rejection. (text_present checks set no `observed`: the
    expected substring is the answer, so those feed back the check name alone.)"""
    actual = (actual or "").strip()
    return actual[:160]


async def _check_dom(executor: BrowserExecutor, check: DomCheck) -> Evidence:
    resolved = await resolve(executor.page, check.target)
    loc = resolved.locator
    if check.attr == "text":
        actual = (await loc.inner_text()).strip()
    elif check.attr == "value":
        actual = (await loc.input_value()).strip()
    elif check.attr == "href":
        actual = (await loc.get_attribute("href") or "").strip()
    elif check.attr == "aria-label":
        actual = (await loc.get_attribute("aria-label") or "").strip()
    else:
        actual = ""
    ok, detail = apply_predicate(actual, check.predicate, check.expected)
    return Evidence(kind="dom", name=check.name, ok=ok, detail=detail, observed=_observed(actual))


def _check_url(executor: BrowserExecutor, check: UrlCheck) -> Evidence:
    actual = executor.page.url
    ok, detail = apply_predicate(actual, check.predicate, check.expected)
    return Evidence(kind="url", name=check.name, ok=ok, detail=detail, observed=_observed(actual))


async def _check_text_present(executor: BrowserExecutor, check: TextPresentCheck) -> Evidence:
    # Use the full rendered body text, not the compact interactive snapshot:
    # we want to find status lines, flash messages and other non-interactive
    # copy that the snapshot deliberately omits to keep LLM context small.
    body_text = await executor.page.locator("body").inner_text()
    ok = check.text in body_text
    detail = f"'{check.text}' present" if ok else f"'{check.text}' not on page"
    return Evidence(kind="text_present", name=check.name, ok=ok, detail=detail)


_MODEL_SYS = (
    "You are a verification oracle. You are given a task instruction, a list of "
    "sub-goals, and a compact snapshot of the FINAL page the agent produced. "
    "You MUST reply with a bare JSON object: "
    '{"passed": true|false, "detail": "...one short sentence of evidence from the snapshot..."}'
    " Do NOT trust the agent's self-report. Trust ONLY the snapshot contents."
)


async def _model_judge(
    *, executor: BrowserExecutor, provider: Provider, instruction: str, hints: list[str]
) -> tuple[bool, str]:
    from portage.providers.base import Message

    text, _ = await snapshot_page(executor.page)
    bullets = "\n".join(f"- {h}" for h in hints) if hints else "(none)"
    user = (
        f"Task:\n{instruction}\n\nSub-goals to verify:\n{bullets}\n\n"
        f"Final page snapshot:\n{text}"
    )
    try:
        r = await provider.complete(
            [Message(role="system", content=_MODEL_SYS), Message(role="user", content=user)],
            json=True, temperature=0.0,
        )
    except Exception as e:
        return False, f"model-judge-error: {e}"

    import json as _json

    try:
        parsed = _json.loads(r.content)
        return bool(parsed.get("passed")), str(parsed.get("detail", ""))[:300]
    except Exception:
        return False, f"unparseable: {r.content[:200]}"
