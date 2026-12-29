"""Task definition and plan. A benchmark task is both the instruction the
agent gets AND the oracle assertions used to score it. The two live in the
same file so a reviewer sees both at once."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from portage.verifier.checks import VerifierCheck


@dataclass
class OracleAssertion:
    """A deterministic check run against the mock's /__state after execution.

    `check(state) -> (ok, detail)`. The runtime verifier does NOT see these;
    they belong to the benchmark oracle only.
    """
    name: str
    check: Callable[[dict], tuple[bool, str]]


@dataclass
class Task:
    id: str
    title: str
    instruction: str
    start_url: str
    # Short list of expectations the agent should satisfy. Used by the model
    # judge fallback AND surfaced to the LLM-based planner for sub-goal shape.
    verifier_hints: list[str] = field(default_factory=list)
    # Deterministic verifier checks: DOM / URL / text-presence only. NEVER
    # reads /__state. This is what makes the pitch's "we don't trust the LLM's
    # 'done'" claim real.
    verifier_checks: list[VerifierCheck] = field(default_factory=list)
    # Deterministic oracle assertions (benchmark-side only, reads /__state).
    oracle: list[OracleAssertion] = field(default_factory=list)
    # Chaos profile to apply before the run. None = no chaos.
    chaos: dict | None = None
    # Opt-in: verify a `Done` claim against verifier_checks mid-run, before
    # accepting it (the runtime reads this via RuntimeConfig.verify_on_done; the
    # benchmark runner maps it onto the harness arm). Off by default so the
    # standard ALL_TASKS sweep and its published numbers are unchanged; only the
    # dedicated proof task turns it on.
    verify_on_done: bool = False


@dataclass
class ExecutionPlan:
    """What the planner produces. For v1 this is a thin wrapper around the
    task; later phases will let the planner emit named sub-goals."""
    task: Task
    goals: list[str]
