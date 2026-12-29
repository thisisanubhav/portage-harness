"""Agent runtime: the observe → reason → act → verify loop.

The LLM decides the next action from the observation. The harness owns
everything else: budgets, parsing, dispatch, telemetry, done-check, and
(optionally) write-through persistence + resume.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pydantic import BaseModel, TypeAdapter, ValidationError

from portage.handoff import ApprovalDecision, ApprovalRequest, ApprovalTimeout
from portage.providers import Message, Provider
from portage.providers.openai_compat import ProviderError
from portage.runtime.prompts import build_system_prompt, format_step_user_message
from portage.schemas.actions import (
    Action,
    ActionResult,
    Done,
    Navigate,
    Observation,
)
from portage.schemas.task import ExecutionPlan

if TYPE_CHECKING:
    from portage.executor import BrowserExecutor
    from portage.handoff import HumanGate
    from portage.memory import MemoryStore
    from portage.recovery import RecoveryEngine

log = logging.getLogger(__name__)
_ACTION_ADAPTER = TypeAdapter(Action)
# Separates the field values a human is approving from the page's element list in
# an approval snapshot. The dashboard splits on it. Keep in sync with App.tsx.
_PAGE_ELEMENTS_DELIM = "===PAGE ELEMENTS==="

# One entry per prior action, as consumed by prompts.format_history.
# Keys: "action_json", "result_summary", "short".
HistoryEntry = dict[str, str]


class RuntimeConfig(BaseModel):
    max_steps: int = 40
    max_tokens: int = 200_000
    max_seconds: int = 300
    screenshots: bool = False
    temperature: float = 0.1
    # Phase 6: persistence. When a MemoryStore is provided, each step is
    # written through; a checkpoint is saved after every successful step so
    # a run can be resumed from the last known-good page.
    checkpoint_every_step: bool = True
    # Mid-run verification. When on, a `Done` claim is checked against the task's
    # deterministic verifier_checks before being accepted: a claim the page does
    # not yet satisfy is handed back to the agent to fix, up to max_done_rejections
    # times, instead of ending the run as a (false) success. Off by default so
    # existing runs and scripted benchmarks are unchanged.
    verify_on_done: bool = False
    max_done_rejections: int = 3
    # Low-confidence completion gate (Phase 2). When on AND a human gate is
    # attached, a `Done` whose checks all came back INCONCLUSIVE (the verifier
    # could not evaluate the end state — not a genuine miss) is handed to a
    # human to accept-as-complete or send back, instead of silently ending
    # `completion_unverified`. A real check failure is never gated: a human
    # should not get to override a deterministic "no". Tasks that declare no
    # checks are unaffected. Off by default; does nothing without both
    # verify_on_done and a gate.
    gate_unverified_done: bool = False


@dataclass
class StepRecord:
    index: int
    llm_raw: str
    action: Action | None
    result: ActionResult | None
    observation: Observation
    parse_error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    reason_ms: int = 0


@dataclass
class ExecutionRecord:
    execution_id: str
    task_id: str
    instruction: str
    goals: list[str]
    success: bool
    reason: str  # done|human_accepted|max_steps|max_tokens|max_seconds|approval_timeout|completion_unverified|provider_error|fatal
    summary: str
    steps: list[StepRecord] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0
    tier_counts: dict[str, int] = field(default_factory=dict)
    resumed_from_step: int | None = None
    # How many times a `Done` was rejected mid-run (verifier said the claim was
    # premature, or a human sent it back). Counts only genuine send-backs, never
    # an inconclusive or timeout ending. The benchmark reports this.
    done_rejections: int = 0


_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_action(raw: str) -> tuple[Action | None, str | None]:
    """Parse an LLM response into a validated Action.

    Tolerates: code fences, leading/trailing prose. Does NOT invent fields.
    """
    if not raw.strip():
        return None, "empty response"
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.MULTILINE).strip()
    if not text.startswith("{"):
        m = _JSON_OBJECT_RE.search(text)
        if not m:
            return None, "no JSON object in response"
        text = m.group(0)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"invalid JSON: {e.msg}"
    try:
        action = _ACTION_ADAPTER.validate_python(payload)
    except ValidationError as e:
        return None, f"schema: {e.errors()[0]['msg']} at {'.'.join(str(x) for x in e.errors()[0]['loc'])}"
    return action, None


def _target_label(action: Action | None) -> str:
    """Human-readable target for one-line history summaries.

    format_history() compresses all but the last 6 entries down to the "short"
    field, so "short" is the ONLY thing an agent sees about older actions. A
    bare "click -> ok" is useless on a long task: on the 24-action cross-app
    demo a resumed agent could not tell which tickets it had already drafted.
    The accessible name has to survive the compression.
    """
    tgt = getattr(action, "target", None)
    if tgt is not None and getattr(tgt, "name", None):
        return f"{tgt.role or 'element'} {tgt.name!r}"
    if action is not None and action.kind == "navigate":
        return getattr(action, "url", "")
    return ""


def _short_line(action: Action | None, r: ActionResult | None) -> str:
    """One compressed line for an older history entry. Must name the target."""
    kind = action.kind if action else "invalid-action"
    label = _target_label(action)
    outcome = "ok" if (r and r.ok) else f"FAIL {r.error if r else 'no-result'}"
    return f"{kind}({label}) -> {outcome}" if label else f"{kind} -> {outcome}"


def _short_line_from_json(kind: str, action_json: str, ok: bool) -> str:
    """Same as _short_line but rebuilt from a persisted step (resume path)."""
    label = ""
    try:
        payload = json.loads(action_json) if action_json else {}
        tgt = payload.get("target") or {}
        if tgt.get("name"):
            label = f"{tgt.get('role') or 'element'} {tgt['name']!r}"
        elif payload.get("url"):
            label = str(payload["url"])
    except (json.JSONDecodeError, AttributeError, TypeError):
        label = ""
    outcome = "ok" if ok else "FAIL"
    base = kind or "invalid-action"
    return f"{base}({label}) -> {outcome}" if label else f"{base} -> {outcome}"


def _short_result(r: ActionResult | None) -> str:
    if r is None:
        return "no-result"
    if r.ok:
        extra = f" tier={r.tier}" if r.tier else ""
        if r.kind == "extract" and r.data:
            data_str = str(r.data).replace("\n", " ")
            return f"ok{extra} data={data_str[:80]!r}"
        return f"ok{extra} @ {r.url}"
    return f"FAIL {r.error}"


def _done_real_failures(verdict) -> list:
    """Deterministic checks a `Done` claim genuinely missed — excludes the model
    judge and inconclusive (couldn't-evaluate) checks."""
    return [
        e for e in verdict.evidence
        if e.kind != "model" and not e.ok and not e.inconclusive
    ]


def _done_feedback(verdict) -> str:
    """The message handed back to the agent when its `Done` is rejected.

    Deliberately carries only each failing check's NAME and the page state
    OBSERVED — never the task's expected value, which lives in the evidence
    `detail` and would hand the harness arm the answer (breaking the A/B). It also
    tells the agent to look before redoing a write, so a rejected `Done` doesn't
    cause the duplicate the timed-out-write guard is there to prevent.

    Note for task authors: the check NAME is surfaced to the agent here, so a task
    that enables verify_on_done must keep its check names answer-free (prefer
    "saved-eta-non-empty" over "saved-eta-15-minutes")."""
    lines = []
    for e in _done_real_failures(verdict):
        obs = (e.observed or "").strip()
        src = " on a fresh page load" if getattr(e, "from_reload", False) else ""
        lines.append(
            f"- {e.name}: observed {obs!r}{src}" if obs
            else f"- {e.name}: required content is not present{src}"
        )
    body = "\n".join(lines) if lines else "- the required end state is not satisfied"
    return (
        "You reported done, but a completion check against the page failed. These "
        "required end-state conditions are not satisfied yet:\n" + body +
        "\nInspect the current page before redoing any write — an earlier save may "
        "have partially applied — then finish the remaining work and report done "
        "again."
    )


def _done_failure_names(verdict) -> str:
    return ", ".join(e.name for e in _done_real_failures(verdict)) or "unmet checks"


def _done_evidence_lead(verdict, checks, claim: str) -> str:
    """Human-facing evidence shown when an unverifiable `Done` is handed to a
    person. Unlike the agent-facing `_done_feedback`, this is for a human
    deciding whether the work is truly complete, so it CAN name the checks, show
    the expected/observed `detail`, and link the page a check looked at — none of
    it reaches the model, so there is no A/B leak. Checks are reported in order,
    zipped with the task's checks for the per-check page link."""
    lines = [
        f"Agent reported done: {claim.strip() or '(no summary given)'}",
        "",
        "Completion checks — the verifier could not confirm these automatically:",
    ]
    det = [e for e in verdict.evidence if e.kind != "model"]
    for e, chk in zip(det, checks, strict=False):
        if e.ok:
            state = "PASS"
        elif getattr(e, "inconclusive", False):
            state = "COULD NOT CHECK"
        else:
            state = "FAIL"
        why = (e.observed or "").strip() or (getattr(e, "detail", "") or "").strip()
        line = f"- [{state}] {e.name}"
        if why:
            line += f" — {why}"
        nav = getattr(chk, "navigate_to", None)
        if nav:
            line += f"  (check page: {nav})"
        lines.append(line)
    return "\n".join(lines)


def _human_reject_feedback(note: str) -> str:
    """Feedback to the agent when a human reviews an unverifiable `Done` and
    decides it is NOT complete. Carries the reviewer's own note (never evidence
    `detail`, which can hold an expected value) plus the look-before-you-redo
    guard that keeps a sent-back `Done` from causing a duplicate write."""
    note = (note or "").strip()
    verdict = (
        f'A reviewer said this is not complete: "{note}".' if note
        else "A reviewer said this is not complete."
    )
    return (
        "You reported done, but it could not be verified automatically and a "
        f"human reviewed it. {verdict}\nInspect the current page before redoing "
        "any write — an earlier save may have partially applied — then finish "
        "the remaining work and report done again."
    )


class AgentRuntime:
    def __init__(
        self,
        *,
        provider: Provider,
        executor: BrowserExecutor,
        config: RuntimeConfig | None = None,
        store: MemoryStore | None = None,
        recovery: RecoveryEngine | None = None,
        gate: HumanGate | None = None,
        mode: str = "harness",  # "harness" | "baseline"
    ) -> None:
        self.provider = provider
        self.executor = executor
        self.config = config or RuntimeConfig()
        self.store = store
        self.recovery = recovery
        self.gate = gate
        self.mode = mode
        # Seconds spent blocked on a human decision. Excluded from the
        # wall-clock budget so a slow approval never kills a run that the human
        # then approved. Reset per run().
        self._approval_wait_s = 0.0
        if gate is not None and (store is None or recovery is None):
            # The gate persists its request through the store and runs through
            # the recovery engine's consequential path. Without both, a pause
            # would be invisible and ungated. Fail at construction, not mid-run.
            raise ValueError("a human gate requires both a store and a recovery engine")
        # Built once from config: the action menu must match what the
        # executor can actually do this run (see build_system_prompt).
        vision_enabled = recovery is not None and getattr(recovery, "locator", None) is not None
        self._system_prompt = build_system_prompt(
            screenshots_enabled=self.config.screenshots,
            vision_enabled=vision_enabled,
        )

    async def _dispatch(
        self, action: Action, step_index: int, exec_id: str, last_obs: Observation,
    ) -> ActionResult:
        if self.recovery is not None:
            approve = self._make_approver(exec_id, last_obs) if self.gate else None
            return await self.recovery.execute(action, step_index, approve=approve)
        return await self.executor.step(action)

    _FIELD_VALUES_JS = r"""
    () => Array.from(document.querySelectorAll('input, textarea'))
      .filter(e => e.type !== 'password' && e.type !== 'hidden')
      .map(e => ({
        name: e.getAttribute('aria-label') || e.getAttribute('name') || e.id || '(field)',
        value: e.value || '',
      }))
      .filter(f => f.value)
    """

    async def _full_field_values(self) -> str:
        """Untruncated, non-secret text field values from the live page, for the
        human to review before approving. Best-effort: never block the gate on a
        page-eval error."""
        try:
            rows = await self.executor.page.evaluate(self._FIELD_VALUES_JS)
        except Exception:
            return ""
        return "\n".join(f"- {r.get('name', '(field)')}: {r.get('value', '')}" for r in rows)

    async def _approval_snapshot(self, last_obs: Observation, *, lead: str = "") -> str:
        """Package the page state a human reviews before deciding. An optional
        `lead` (e.g. completion evidence) goes FIRST, so it stays expanded and
        survives truncation; then the full, non-password field values — the
        compact snapshot truncates those to 80 chars, which could hide the tail
        of a message being approved; then the longer element list behind the
        delimiter so the dashboard can split without guessing where one ends. The
        delimiter is neutralized inside the lead and field values so page content
        can't fake the split."""
        max_len = 8000
        parts: list[str] = []
        if lead:
            parts.append(lead.replace(_PAGE_ELEMENTS_DELIM, "===page elements==="))
        fields = await self._full_field_values()
        if fields:
            fields = fields.replace(_PAGE_ELEMENTS_DELIM, "===page elements===")
            parts.append("Field values (full, non-secret):\n" + fields)
        parts.append(_PAGE_ELEMENTS_DELIM + "\n" + last_obs.snapshot)
        snapshot = "\n".join(parts)
        marker = "\n…[snapshot truncated]"
        if len(snapshot) > max_len:
            snapshot = snapshot[: max_len - len(marker)] + marker
        return snapshot

    async def _request_decision(self, req: ApprovalRequest) -> ApprovalDecision:
        """Send one request to the gate and charge the human's thinking time to
        the approval-wait clock, so a slow decision never trips the wall-clock
        budget on the next step."""
        assert self.gate is not None
        t_wait = time.monotonic()
        try:
            return await self.gate.request(req)
        finally:
            self._approval_wait_s += time.monotonic() - t_wait

    def _make_approver(self, exec_id: str, last_obs: Observation):
        """Build the per-step approval callback the recovery engine calls before
        a consequential action. It packages the request from what the runtime
        knows (execution, page state) and accounts the human's thinking time so
        it does not count against the wall-clock budget."""
        async def approve(action: Action, step_index: int):
            snapshot = await self._approval_snapshot(last_obs)
            req = ApprovalRequest(
                execution_id=exec_id,
                step_index=step_index,
                action_kind=action.kind,
                action_json=action.model_dump_json(),
                target_label=_target_label(action) or action.kind,
                reason="consequential action requires approval",
                url=last_obs.url,
                snapshot=snapshot,
            )
            return await self._request_decision(req)

        return approve

    async def run(
        self,
        plan: ExecutionPlan,
        *,
        resume_execution_id: str | None = None,
    ) -> ExecutionRecord:
        is_resume = resume_execution_id is not None
        exec_id = resume_execution_id or uuid.uuid4().hex[:12]
        record = ExecutionRecord(
            execution_id=exec_id,
            task_id=plan.task.id,
            instruction=plan.task.instruction,
            goals=list(plan.goals),
            success=False,
            reason="",
            summary="",
        )
        t0 = time.monotonic()
        self._approval_wait_s = 0.0
        history: list[HistoryEntry] = []
        step_offset = 0
        done_rejections = 0

        # ---- lifecycle: start or resume ----
        if is_resume:
            if self.store:
                # The run is live again: reset status so a new approval can flip
                # it to awaiting, and expire any pending request from the prior
                # run so it can't be reused as a decision for this one.
                await self.store.mark_running(exec_id)
                await self.store.expire_pending_approvals(exec_id)
            step_offset, history = await self._resume_to_checkpoint(exec_id, plan, record)
        else:
            if self.store:
                await self.store.start_execution(
                    execution_id=exec_id,
                    task_id=plan.task.id,
                    instruction=plan.task.instruction,
                    goals=list(plan.goals),
                    start_url=plan.task.start_url,
                    provider=self.provider.name,
                    model=self.provider.model,
                    mode=self.mode,
                )
            nav_result = await self.executor.step(Navigate(url=plan.task.start_url))
            history.append(
                {
                    "action_json": json.dumps({"kind": "navigate", "url": plan.task.start_url}),
                    "result_summary": _short_result(nav_result),
                    "short": f"navigate({plan.task.start_url}) -> {_short_result(nav_result)}",
                }
            )

        last_obs = await self.executor.observe(screenshot=self.config.screenshots)

        # ---- main loop ----
        for rel_i in range(self.config.max_steps):
            abs_i = step_offset + rel_i

            # Exclude time blocked on a human: a 5-minute wait the person then
            # approves must not trip the budget on the very next check.
            if (time.monotonic() - t0 - self._approval_wait_s) > self.config.max_seconds:
                record.reason = "max_seconds"
                break
            # Include vision-locate tokens spent so far: they are folded into the
            # record only at loop end, so the budget check must add them explicitly
            # or a run leaning on vision could overrun max_tokens unnoticed.
            vis = (self.recovery.vision_input_tokens + self.recovery.vision_output_tokens
                   if self.recovery is not None else 0)
            if record.input_tokens + record.output_tokens + vis > self.config.max_tokens:
                record.reason = "max_tokens"
                break

            user_msg = format_step_user_message(
                plan.task.instruction, plan.goals, last_obs.snapshot, history
            )
            messages = [
                Message(role="system", content=self._system_prompt),
                Message(role="user", content=user_msg),
            ]
            t_reason = time.monotonic()
            try:
                completion = await self.provider.complete(
                    messages, json=True, temperature=self.config.temperature
                )
            except ProviderError as e:
                # Infrastructure, not the agent's doing: the client already
                # retried/backed off and still could not reach the model. Mark
                # it distinctly so the benchmark scorer counts it as infra, not
                # as a task the agent failed.
                record.reason = "provider_error"
                record.summary = f"provider error: {e}"
                break
            except Exception as e:
                record.reason = "fatal"
                record.summary = f"error: {e}"
                break
            reason_ms = int((time.monotonic() - t_reason) * 1000)
            record.input_tokens += completion.input_tokens
            record.output_tokens += completion.output_tokens

            action, parse_err = parse_action(completion.content)

            step = StepRecord(
                index=abs_i,
                llm_raw=completion.content,
                action=action,
                result=None,
                observation=last_obs,
                parse_error=parse_err,
                input_tokens=completion.input_tokens,
                output_tokens=completion.output_tokens,
                reason_ms=reason_ms,
            )

            if action is None:
                record.steps.append(step)
                await self._persist_step(exec_id, step)
                history.append(
                    {
                        "action_json": completion.content[:200],
                        "result_summary": f"PARSE-FAIL {parse_err}",
                        "short": f"invalid-action -> {parse_err}",
                    }
                )
                continue

            if isinstance(action, Done):
                verdict = None
                if self.config.verify_on_done and plan.task.verifier_checks:
                    from portage.verifier import verify as _verify

                    verdict = await _verify(
                        executor=self.executor,
                        task_id=plan.task.id,
                        execution_id=exec_id,
                        checks=plan.task.verifier_checks,
                        page_safe=True,
                    )
                if verdict is not None and not verdict.deterministic_passed:
                    if verdict.inconclusive_only:
                        # The verifier could not evaluate the end state (e.g. its
                        # own page load kept failing). We can't confirm the claim,
                        # but it isn't a genuine miss either — so never blame the
                        # agent for infra.
                        if self.config.gate_unverified_done and self.gate is not None:
                            # Phase 2: hand the claim to a human — accept as
                            # complete, or send back — rather than silently ending.
                            lead = _done_evidence_lead(
                                verdict, plan.task.verifier_checks, action.summary,
                            )
                            req = ApprovalRequest(
                                execution_id=exec_id,
                                step_index=abs_i,
                                action_kind="done",
                                action_json=action.model_dump_json(),
                                target_label="completion",
                                reason="completion could not be verified automatically",
                                url=self.executor.page.url,
                                snapshot=await self._approval_snapshot(last_obs, lead=lead),
                                kind="low_confidence_completion",
                            )
                            try:
                                decision = await self._request_decision(req)
                            except ApprovalTimeout as e:
                                # Nobody decided in time. The run did nothing
                                # irreversible — end interrupted (resumable), not
                                # failed, exactly like the consequential path.
                                step.result = ActionResult(
                                    ok=False, kind="done",
                                    error=f"approval timeout: {e}",
                                    url=self.executor.page.url,
                                )
                                record.steps.append(step)
                                await self._persist_step(exec_id, step)
                                record.reason = "approval_timeout"
                                record.summary = f"completion review timed out: {e}"
                                break
                            if decision.approved:
                                # A human vouches for the work. Accept it — but as
                                # human_accepted, NOT done, and we record no passing
                                # verification: a person's judgment is not a
                                # machine-checked pass, and verified_rate must not
                                # count it.
                                step.result = ActionResult(
                                    ok=True, kind="done", data=action.summary,
                                    url=self.executor.page.url,
                                )
                                record.steps.append(step)
                                await self._persist_step(exec_id, step)
                                record.success = True
                                record.reason = "human_accepted"
                                record.summary = action.summary
                                break
                            if decision.decided_by == "auto":
                                # A fail-closed automated "no" (nobody watching) is
                                # not a judgment on the work — don't send the agent
                                # back to redo writes on the strength of it.
                                step.result = ActionResult(
                                    ok=False, kind="done",
                                    error="completion could not be verified (no human available)",
                                    url=self.executor.page.url,
                                )
                                record.steps.append(step)
                                await self._persist_step(exec_id, step)
                                record.reason = "completion_unverified"
                                record.summary = "completion could not be verified"
                                break
                            # A person reviewed and said "not done". Treat it like a
                            # verifier rejection: count it against the cap, hand back
                            # their note (never evidence detail), and let the agent
                            # finish the work.
                            done_rejections += 1
                            feedback = _human_reject_feedback(decision.note)
                            step.result = ActionResult(
                                ok=False, kind="done", error=feedback,
                                url=self.executor.page.url,
                            )
                            record.steps.append(step)
                            history.append(
                                {
                                    "action_json": action.model_dump_json(),
                                    "result_summary": f"SENT-BACK {feedback}",
                                    "short": f"done -> sent back by {decision.decided_by or 'reviewer'}",
                                }
                            )
                            await self._persist_step(exec_id, step)
                            if done_rejections >= self.config.max_done_rejections:
                                record.reason = "completion_unverified"
                                record.summary = (
                                    f"completion sent back {done_rejections}x by a reviewer"
                                )
                                break
                            last_obs = await self.executor.observe(
                                screenshot=self.config.screenshots
                            )
                            continue
                        # Not gated: don't accept a claim we can't check — end
                        # unverified (Phase 1 behaviour).
                        step.result = ActionResult(
                            ok=False, kind="done",
                            error="completion could not be verified (checks inconclusive)",
                            url=self.executor.page.url,
                        )
                        record.steps.append(step)
                        await self._persist_step(exec_id, step)
                        record.reason = "completion_unverified"
                        record.summary = "completion could not be verified"
                        break
                    done_rejections += 1
                    feedback = _done_feedback(verdict)
                    step.result = ActionResult(
                        ok=False, kind="done", error=feedback, url=self.executor.page.url,
                    )
                    record.steps.append(step)
                    history.append(
                        {
                            "action_json": action.model_dump_json(),
                            "result_summary": f"REJECTED {feedback}",
                            "short": f"done -> REJECTED by verifier ({_done_failure_names(verdict)})",
                        }
                    )
                    await self._persist_step(exec_id, step)
                    if done_rejections >= self.config.max_done_rejections:
                        record.reason = "completion_unverified"
                        record.summary = (
                            f"completion rejected {done_rejections}x by the verifier; "
                            f"unmet: {_done_failure_names(verdict)}"
                        )
                        break
                    # The live page is untouched (verify used a scratch page for any
                    # navigation), but re-observe so the next turn reflects current
                    # state after the agent's own prior actions.
                    last_obs = await self.executor.observe(screenshot=self.config.screenshots)
                    continue

                step.result = ActionResult(ok=True, kind="done", data=action.summary, url=self.executor.page.url)
                record.steps.append(step)
                await self._persist_step(exec_id, step)
                record.success = True
                record.reason = "done"
                record.summary = action.summary
                break

            try:
                result = await self._dispatch(action, abs_i, exec_id, last_obs)
            except ApprovalTimeout as e:
                # No human decided in time. The action was NOT taken. End the run
                # as interrupted (resumable) rather than failed — nobody said no,
                # they just weren't there. Persist the attempted step first.
                step.result = ActionResult(
                    ok=False, kind=action.kind,
                    error=f"approval timeout: {e}", url=self.executor.page.url,
                )
                record.steps.append(step)
                await self._persist_step(exec_id, step)
                record.reason = "approval_timeout"
                record.summary = f"awaiting human approval timed out: {e}"
                break
            step.result = result
            record.steps.append(step)
            history.append(
                {
                    "action_json": action.model_dump_json(),
                    "result_summary": _short_result(result),
                    "short": _short_line(action, result),
                }
            )
            await self._persist_step(exec_id, step)
            if result.ok and self.store and self.config.checkpoint_every_step:
                await self.store.save_checkpoint(
                    execution_id=exec_id,
                    step_index=abs_i,
                    label=f"after step {abs_i} ({action.kind})",
                    url=self.executor.page.url,
                    page_title=last_obs.title,
                )

            last_obs = await self.executor.observe(screenshot=self.config.screenshots)
        else:
            record.reason = "max_steps"

        record.duration_ms = int((time.monotonic() - t0) * 1000)
        record.tier_counts = self.executor.tier_counts
        record.done_rejections = done_rejections
        # Vision-locate calls spend tokens too; count them in the run's totals.
        if self.recovery is not None:
            record.input_tokens += self.recovery.vision_input_tokens
            record.output_tokens += self.recovery.vision_output_tokens

        if self.store:
            # Budget-driven exits are resumable; mark them interrupted rather
            # than failed so a later resume() can pick them up cleanly.
            status = None
            if not record.success and record.reason in {
                "max_steps", "max_tokens", "max_seconds", "approval_timeout",
            }:
                status = "interrupted"
            await self.store.finish_execution(
                execution_id=exec_id,
                success=record.success,
                reason=record.reason,
                summary=record.summary,
                input_tokens=record.input_tokens,
                output_tokens=record.output_tokens,
                duration_ms=record.duration_ms,
                tier_counts=record.tier_counts,
                status=status,
            )

        return record

    # ---- helpers ----

    async def _resume_to_checkpoint(
        self, exec_id: str, plan: ExecutionPlan, record: ExecutionRecord
    ) -> tuple[int, list[HistoryEntry]]:
        """Restore a prior execution: navigate to its last checkpoint AND rebuild
        the action history so the agent knows what it already did.

        Returns (next_step_index, seeded_history).

        Seeding the history is what actually prevents duplicate consequential
        actions. Restoring the URL alone is not enough: an agent resuming with
        an empty context would have to re-derive everything from page state,
        and on a page where the prior work isn't visible it would redo it.
        """
        if not self.store:
            raise RuntimeError("cannot resume without a MemoryStore")

        prior_steps = await self.store.list_steps(exec_id)
        history = [
            {
                "action_json": s.action_json or s.llm_raw[:200],
                "result_summary": ("ok" if s.ok else f"FAIL {s.error}")
                + (f" tier={s.tier}" if s.tier else ""),
                # Name the target here too. Past the 6-entry verbatim window
                # this line is all the agent gets, and "click -> ok" would not
                # tell it WHICH ticket it already drafted.
                "short": _short_line_from_json(s.action_kind, s.action_json, s.ok),
            }
            for s in prior_steps
        ]
        if history:
            history.append(
                {
                    "action_json": "(resumed)",
                    "result_summary": (
                        f"execution resumed from checkpoint after {len(prior_steps)} prior steps; "
                        "the actions above ALREADY HAPPENED — do not repeat them"
                    ),
                    "short": f"resumed after {len(prior_steps)} prior steps",
                }
            )

        cp = await self.store.latest_checkpoint(exec_id)
        if cp is None:
            # No checkpoint — fall back to start URL as if fresh.
            await self.executor.step(Navigate(url=plan.task.start_url))
            record.resumed_from_step = 0
            return 0, history
        await self.executor.step(Navigate(url=cp.url))
        record.resumed_from_step = cp.step_index + 1
        return cp.step_index + 1, history

    async def _persist_step(self, exec_id: str, step: StepRecord) -> None:
        if not self.store:
            return
        r = step.result
        await self.store.record_step(
            execution_id=exec_id,
            index=step.index,
            action_kind=step.action.kind if step.action else "",
            action_json=step.action.model_dump_json() if step.action else "",
            llm_raw=step.llm_raw,
            parse_error=step.parse_error or "",
            result_json=r.model_dump_json() if r else "",
            ok=bool(r and r.ok),
            error=(r.error or "") if r else "",
            tier=(r.tier or "") if r else "",
            observation_url=step.observation.url,
            observation_title=step.observation.title,
            observation_snapshot=step.observation.snapshot[:8000],
            reason_ms=step.reason_ms,
            duration_ms=(r.duration_ms if r else 0),
            input_tokens=step.input_tokens,
            output_tokens=step.output_tokens,
        )
