"""Prompts for the agent runtime. Short, strict, no decorative prose."""
from __future__ import annotations

SYSTEM_PROMPT = """You are a browser agent. Each step you receive a page observation and reply with EXACTLY ONE action as a bare JSON object. No prose. No code fences.

Action shapes (choose exactly one):
- {"kind": "navigate", "url": "https://..."}
- {"kind": "click", "target": {"role": "button|link|textbox|...", "name": "accessible name"}}
- {"kind": "type",   "target": {"role": "textbox", "name": "..."}, "text": "...", "clear": true}
- {"kind": "extract","target": {"role": "...", "name": "..."}, "attr": "text|value|href|aria-label"}
- {"kind": "wait",   "ms": 300}
- {"kind": "screenshot"}
- {"kind": "done",   "summary": "what you accomplished and how you confirmed it"}

Rules:
1. Use semantic targets. role + accessible name is the primary anchor. "name" matches substring by default.
2. Observations list interactive elements with an index, role, and accessible name. Use the role and name you see — do not invent new ones.
3. Emit ONE action per reply, as bare JSON (no markdown, no prose).
4. Call "done" only after you have taken the actions the task requires AND you can point to an on-page signal that confirms it (e.g. a "Draft saved." status, a success flash, or the URL changed). Never call done speculatively.
5. If an action fails, read the error in the previous step and try a different target or strategy.
6. Keep the number of steps minimal. Do not re-navigate or re-click if nothing has changed."""


def format_task(task_instruction: str, goals: list[str]) -> str:
    bullet = "\n".join(f"- {g}" for g in goals)
    return (
        f"Task:\n{task_instruction}\n\n"
        f"Sub-goals (satisfy these):\n{bullet}"
    )


def format_history(entries: list[dict], keep_last: int = 6) -> str:
    """entries: a list of {action_json, result_summary}. We keep the last N verbatim
    and compress older ones into a single line each."""
    if not entries:
        return "(no prior actions)"
    recent = entries[-keep_last:]
    older = entries[:-keep_last]
    lines: list[str] = []
    if older:
        for i, e in enumerate(older, start=1):
            lines.append(f"{i:>2}. {e['short']}")
    offset = len(older) + 1
    for i, e in enumerate(recent, start=offset):
        lines.append(f"{i:>2}. action={e['action_json']} -> result={e['result_summary']}")
    return "\n".join(lines)


def format_step_user_message(
    task_instruction: str,
    goals: list[str],
    observation_text: str,
    history: list[dict],
) -> str:
    return (
        format_task(task_instruction, goals)
        + "\n\nCurrent observation:\n"
        + observation_text
        + "\n\nAction history:\n"
        + format_history(history)
        + "\n\nEmit the next action as JSON."
    )
