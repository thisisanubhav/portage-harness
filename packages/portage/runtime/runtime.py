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
    from portage.memory import MemoryStore
    from portage.recovery import RecoveryEngine

log = logging.getLogger(__name__)
_ACTION_ADAPTER = TypeAdapter(Action)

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
    reason: str  # "done" | "max_steps" | "max_tokens" | "max_seconds" | "fatal"
    summary: str
    steps: list[StepRecord] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0
    tier_counts: dict[str, int] = field(default_factory=dict)
    resumed_from_step: int | None = None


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


class AgentRuntime:
    def __init__(
        self,
        *,
        provider: Provider,
        executor: BrowserExecutor,
        config: RuntimeConfig | None = None,
        store: MemoryStore | None = None,
        recovery: RecoveryEngine | None = None,
        mode: str = "harness",  # "harness" | "baseline"
    ) -> None:
        self.provider = provider
        self.executor = executor
        self.config = config or RuntimeConfig()
        self.store = store
        self.recovery = recovery
        self.mode = mode
        # Built once from config: the action menu must match what the
        # executor can actually do this run (see build_system_prompt).
        self._system_prompt = build_system_prompt(
            screenshots_enabled=self.config.screenshots
        )

    async def _dispatch(self, action: Action, step_index: int) -> ActionResult:
        if self.recovery is not None:
            return await self.recovery.execute(action, step_index)
        return await self.executor.step(action)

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
        history: list[HistoryEntry] = []
        step_offset = 0

        # ---- lifecycle: start or resume ----
        if is_resume:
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

            if (time.monotonic() - t0) > self.config.max_seconds:
                record.reason = "max_seconds"
                break
            if record.input_tokens + record.output_tokens > self.config.max_tokens:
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
                step.result = ActionResult(ok=True, kind="done", data=action.summary, url=self.executor.page.url)
                record.steps.append(step)
                await self._persist_step(exec_id, step)
                record.success = True
                record.reason = "done"
                record.summary = action.summary
                break

            result = await self._dispatch(action, abs_i)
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

        if self.store:
            # Budget-driven exits are resumable; mark them interrupted rather
            # than failed so a later resume() can pick them up cleanly.
            status = None
            if not record.success and record.reason in {"max_steps", "max_tokens", "max_seconds"}:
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
