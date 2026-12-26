"""Human-in-the-loop approval gate.

When the agent is about to take a consequential action (send, submit, pay,
delete, post), the runtime pauses and asks a human: approve, or reject with
guidance. This is the "step in anytime" seam. The browser stays open and live
the whole time — the gate does not exit and resume from a checkpoint, because a
checkpoint restore only restores the URL and would lose anything the agent has
typed but not yet submitted.

A `HumanGate` is the abstraction. Three implementations:

- `ScriptedGate`   — a fixed queue of decisions. Deterministic, for tests.
- `AutoRejectGate` — always rejects. A safe default when nobody is watching.
- `DbPollingGate`  — writes a pending row to the store and polls until a human
                     decides through the dashboard/API, or a timeout fires.

Keep this module free of web/DB specifics except `DbPollingGate`, which depends
only on the `MemoryStore` surface.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from portage.memory import MemoryStore


@dataclass
class ApprovalRequest:
    """What the human is being asked to decide on."""

    execution_id: str
    step_index: int
    action_kind: str
    action_json: str
    target_label: str
    reason: str
    url: str
    snapshot: str
    kind: str = "consequential_action"


@dataclass
class ApprovalDecision:
    approved: bool
    decided_by: str = ""
    note: str = ""


class ApprovalTimeout(RuntimeError):
    """No human decided within the gate's timeout. The runtime must NOT treat
    this as approval; it ends the run as interrupted with no side effect."""


class HumanGate(Protocol):
    async def request(self, req: ApprovalRequest) -> ApprovalDecision: ...


class ScriptedGate:
    """Pops decisions in order. Raises if asked more times than scripted."""

    def __init__(self, decisions: list[ApprovalDecision]) -> None:
        self._decisions = list(decisions)
        self.requests: list[ApprovalRequest] = []

    async def request(self, req: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(req)
        if not self._decisions:
            raise AssertionError("ScriptedGate asked for more decisions than scripted")
        return self._decisions.pop(0)


class AutoRejectGate:
    """Always rejects. Fail-closed default for an unattended run."""

    def __init__(self, note: str = "no human available; rejected by default") -> None:
        self._note = note

    async def request(self, req: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(approved=False, decided_by="auto", note=self._note)


class DbPollingGate:
    """Persist the request, then poll the store until a human decides.

    The agent process and the API process share one SQLite file. This gate
    (agent side) writes the pending row and watches it; the API (human side)
    flips it to approved/rejected. On timeout the gate marks the row expired and
    raises `ApprovalTimeout` — it never self-approves.
    """

    def __init__(
        self,
        store: MemoryStore,
        *,
        poll_interval_s: float = 1.0,
        timeout_s: float = 600.0,
    ) -> None:
        self._store = store
        self._poll = poll_interval_s
        self._timeout = timeout_s

    async def request(self, req: ApprovalRequest) -> ApprovalDecision:
        approval_id = await self._store.create_approval(
            execution_id=req.execution_id,
            step_index=req.step_index,
            action_kind=req.action_kind,
            action_json=req.action_json,
            target_label=req.target_label,
            reason=req.reason,
            url=req.url,
            snapshot=req.snapshot,
            kind=req.kind,
        )
        deadline = time.monotonic() + self._timeout
        while time.monotonic() < deadline:
            row = await self._store.get_approval(approval_id)
            if row is None:
                raise ApprovalTimeout(f"approval {approval_id} disappeared")
            if row.status == "approved":
                return ApprovalDecision(True, decided_by=row.decided_by, note=row.note)
            if row.status == "rejected":
                return ApprovalDecision(False, decided_by=row.decided_by, note=row.note)
            if row.status == "expired":
                raise ApprovalTimeout(f"approval {approval_id} expired")
            await asyncio.sleep(self._poll)
        # Timed out. Try to expire it — but a human may have decided in the window
        # between our last poll and now. If the expire didn't win, the row was
        # already decided: honour that decision instead of a false timeout.
        if not await self._store.expire_approval(approval_id):
            row = await self._store.get_approval(approval_id)
            if row is not None and row.status == "approved":
                return ApprovalDecision(True, decided_by=row.decided_by, note=row.note)
            if row is not None and row.status == "rejected":
                return ApprovalDecision(False, decided_by=row.decided_by, note=row.note)
        raise ApprovalTimeout(f"no decision on approval {approval_id} within {self._timeout}s")
