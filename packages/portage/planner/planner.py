"""Planner. Minimal in v1 — the agent runtime already decides one action per
step; the planner's job is to extract sub-goals the dashboard can render and
the verifier can key off."""
from __future__ import annotations

import json
import re

from portage.providers import Message, Provider
from portage.schemas.task import ExecutionPlan, Task

_SYS = """You convert a natural-language task into a short, numbered plan of SUB-GOALS.
Sub-goals describe WHAT must be true when they complete, not HOW. The agent will
decide concrete actions on its own.

Rules:
- Produce 2 to 6 sub-goals.
- Each sub-goal is one short sentence, verifiable against the page or the system state.
- Return ONLY JSON: {"goals": ["...", "..."]}. No prose, no code fences.
"""


def _naive_split(instruction: str) -> list[str]:
    """Fallback when no provider is given: split on connectives."""
    parts = re.split(r"(?i)\s+(?:and then|then|and|,)\s+", instruction.strip(" ."))
    goals = [p.strip() for p in parts if p.strip()]
    return goals[:6] or [instruction.strip()]


async def plan(task: Task, provider: Provider | None = None) -> ExecutionPlan:
    if provider is None:
        return ExecutionPlan(task=task, goals=_naive_split(task.instruction))

    r = await provider.complete(
        [
            Message(role="system", content=_SYS),
            Message(role="user", content=f"Task: {task.instruction}\nStart URL: {task.start_url}"),
        ],
        json=True,
        temperature=0.1,
    )
    try:
        parsed = json.loads(r.content)
        goals = [str(g).strip() for g in parsed.get("goals", []) if str(g).strip()]
    except Exception:
        goals = []
    if not goals:
        goals = _naive_split(task.instruction)
    return ExecutionPlan(task=task, goals=goals[:6])
