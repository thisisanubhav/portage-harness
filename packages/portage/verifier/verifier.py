"""Task verifier. Deterministic DOM/URL assertions primary; model-based
secondary and clearly labeled as a weaker signal."""
from __future__ import annotations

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
) -> VerificationResult:
    """Run every deterministic check; then, if a provider is given, ask the
    model for a corroborating pass/fail from the final page state.

    Deterministic result is primary. Model result is informational — it raises
    confidence when it agrees and lowers it when it disagrees, but a passing
    deterministic set already passes the verification.
    """
    t0 = time.monotonic()
    evidence: list[Evidence] = []

    for check in checks:
        ev = await _run_one(executor, check)
        evidence.append(ev)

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


async def _run_one(executor: BrowserExecutor, check: VerifierCheck) -> Evidence:
    try:
        if check.navigate_to:
            result = await executor.step(Navigate(url=check.navigate_to))
            if not result.ok:
                return Evidence(check.kind, check.name, False, f"navigation failed: {result.error}")
        match check:
            case DomCheck():
                return await _check_dom(executor, check)
            case UrlCheck():
                return _check_url(executor, check)
            case TextPresentCheck():
                return await _check_text_present(executor, check)
            case _:
                return Evidence(kind="dom", name=check.name, ok=False, detail="unknown check kind")
    except ResolutionFailure as e:
        return Evidence(kind="dom", name=check.name, ok=False, detail=f"resolve: {e}")
    except Exception as e:
        return Evidence(
            kind=getattr(check, "kind", "dom"),
            name=check.name, ok=False, detail=f"{type(e).__name__}: {e}",
        )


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
    return Evidence(kind="dom", name=check.name, ok=ok, detail=detail)


def _check_url(executor: BrowserExecutor, check: UrlCheck) -> Evidence:
    actual = executor.page.url
    ok, detail = apply_predicate(actual, check.predicate, check.expected)
    return Evidence(kind="url", name=check.name, ok=ok, detail=detail)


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
