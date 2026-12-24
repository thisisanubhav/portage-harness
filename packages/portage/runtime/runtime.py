"""Agent runtime: the observe → reason → act → verify loop.

The LLM decides the next action from the observation. The harness owns
everything else: budgets, parsing, dispatch, telemetry, and the Done check.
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
from portage.runtime.prompts import SYSTEM_PROMPT, format_step_user_message
from portage.schemas.actions import (
    Action,
    ActionResult,
    Done,
    Observation,
)
from portage.schemas.task import ExecutionPlan

if TYPE_CHECKING:
    from portage.executor import BrowserExecutor

log = logging.getLogger(__name__)
_ACTION_ADAPTER = TypeAdapter(Action)


class RuntimeConfig(BaseModel):
    max_steps: int = 40
    max_tokens: int = 200_000
    max_seconds: int = 300
    screenshots: bool = False
    temperature: float = 0.1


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


_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_action(raw: str) -> tuple[Action | None, str | None]:
    """Parse an LLM response into a validated Action.

    Tolerates: code fences, leading/trailing prose, Pythonic trailing commas.
    Does NOT invent fields.
    """
    if not raw.strip():
        return None, "empty response"
    text = raw.strip()
    # strip common code fences
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.MULTILINE).strip()
    # take the first JSON object if there is surrounding prose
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
    ) -> None:
        self.provider = provider
        self.executor = executor
        self.config = config or RuntimeConfig()

    async def run(self, plan: ExecutionPlan) -> ExecutionRecord:
        exec_id = uuid.uuid4().hex[:12]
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
        history: list[dict] = []

        # Land on the start URL first.
        from portage.schemas.actions import Navigate

        nav_result = await self.executor.step(Navigate(url=plan.task.start_url))
        obs0 = await self.executor.observe(screenshot=self.config.screenshots)
        # Seed step 0 so the LLM sees the starting observation + implicit navigate.
        history.append(
            {
                "action_json": json.dumps({"kind": "navigate", "url": plan.task.start_url}),
                "result_summary": _short_result(nav_result),
                "short": f"navigate({plan.task.start_url}) -> {_short_result(nav_result)}",
            }
        )

        last_obs = obs0
        for i in range(self.config.max_steps):
            # ---- budget checks ----
            if (time.monotonic() - t0) > self.config.max_seconds:
                record.reason = "max_seconds"
                break
            if record.input_tokens + record.output_tokens > self.config.max_tokens:
                record.reason = "max_tokens"
                break

            # ---- reason ----
            user_msg = format_step_user_message(
                plan.task.instruction, plan.goals, last_obs.snapshot, history
            )
            messages = [
                Message(role="system", content=SYSTEM_PROMPT),
                Message(role="user", content=user_msg),
            ]
            t_reason = time.monotonic()
            try:
                completion = await self.provider.complete(
                    messages, json=True, temperature=self.config.temperature
                )
            except Exception as e:
                record.reason = "fatal"
                record.summary = f"provider error: {e}"
                break
            reason_ms = int((time.monotonic() - t_reason) * 1000)
            record.input_tokens += completion.input_tokens
            record.output_tokens += completion.output_tokens

            action, parse_err = parse_action(completion.content)

            step = StepRecord(
                index=i,
                llm_raw=completion.content,
                action=action,
                result=None,
                observation=last_obs,
                parse_error=parse_err,
                input_tokens=completion.input_tokens,
                output_tokens=completion.output_tokens,
                reason_ms=reason_ms,
            )

            # ---- handle parse failure: let the LLM correct itself next step ----
            if action is None:
                record.steps.append(step)
                history.append(
                    {
                        "action_json": completion.content[:200],
                        "result_summary": f"PARSE-FAIL {parse_err}",
                        "short": f"invalid-action -> {parse_err}",
                    }
                )
                continue

            # ---- done? (no act) ----
            if isinstance(action, Done):
                step.result = ActionResult(ok=True, kind="done", data=action.summary, url=self.executor.page.url)
                record.steps.append(step)
                record.success = True
                record.reason = "done"
                record.summary = action.summary
                break

            # ---- act ----
            result = await self.executor.step(action)
            step.result = result
            record.steps.append(step)
            history.append(
                {
                    "action_json": action.model_dump_json(),
                    "result_summary": _short_result(result),
                    "short": f"{action.kind} -> {_short_result(result)}",
                }
            )

            # ---- observe for next iteration ----
            last_obs = await self.executor.observe(screenshot=self.config.screenshots)
        else:
            record.reason = "max_steps"

        record.duration_ms = int((time.monotonic() - t0) * 1000)
        record.tier_counts = self.executor.tier_counts
        return record
