"""Task definition and plan. A benchmark task is both the instruction the
agent gets AND the oracle assertions used to score it. The two live in the
same file so a reviewer sees both at once."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field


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
    # Short list of expectations the agent should satisfy. Used by the runtime
    # verifier (which only sees page state) AND surfaced to the benchmark
    # oracle for cross-checking.
    verifier_hints: list[str] = field(default_factory=list)
    # Deterministic oracle assertions (benchmark-side only).
    oracle: list[OracleAssertion] = field(default_factory=list)
    # Chaos profile to apply before the run. None = no chaos.
    chaos: dict | None = None


@dataclass
class ExecutionPlan:
    """What the planner produces. For v1 this is a thin wrapper around the
    task; later phases will let the planner emit named sub-goals."""
    task: Task
    goals: list[str]
