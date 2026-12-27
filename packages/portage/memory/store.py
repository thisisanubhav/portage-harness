"""Write-through persistence for executions, steps, and checkpoints.

The runtime calls into this store at each lifecycle point; an in-memory run
simply passes None where a store is expected and keeps going.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from portage.db.engine import session_scope
from portage.db.models import (
    Approval,
    BenchmarkEvidence,
    Checkpoint,
    Execution,
    Step,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class MemoryStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # ---- executions ----

    async def start_execution(
        self,
        *,
        execution_id: str,
        task_id: str,
        instruction: str,
        goals: list[str],
        start_url: str,
        provider: str,
        model: str,
        mode: str = "harness",
    ) -> None:
        async with session_scope(self._sf) as s:
            s.add(
                Execution(
                    id=execution_id,
                    task_id=task_id,
                    instruction=instruction,
                    goals=list(goals),
                    start_url=start_url,
                    status="running",
                    provider=provider,
                    model=model,
                    mode=mode,
                )
            )

    async def finish_execution(
        self,
        *,
        execution_id: str,
        success: bool,
        reason: str,
        summary: str,
        input_tokens: int,
        output_tokens: int,
        duration_ms: int,
        tier_counts: dict[str, int],
        status: str | None = None,
    ) -> None:
        final_status = status or ("completed" if success else "failed")
        async with session_scope(self._sf) as s:
            execution = await s.get(Execution, execution_id)
            if execution is None:
                return
            execution.success = success
            execution.reason = reason
            execution.summary = summary
            execution.input_tokens = input_tokens
            execution.output_tokens = output_tokens
            execution.duration_ms = duration_ms
            execution.tier_counts = dict(tier_counts)
            execution.status = final_status
            execution.completed_at = datetime.now(UTC)

    async def record_step(
        self,
        *,
        execution_id: str,
        index: int,
        action_kind: str,
        action_json: str,
        llm_raw: str,
        parse_error: str,
        result_json: str,
        ok: bool,
        error: str,
        tier: str,
        observation_url: str,
        observation_title: str,
        observation_snapshot: str,
        reason_ms: int,
        duration_ms: int,
        input_tokens: int,
        output_tokens: int,
    ) -> None:
        async with session_scope(self._sf) as s:
            s.add(
                Step(
                    execution_id=execution_id,
                    index=index,
                    action_kind=action_kind,
                    action_json=action_json,
                    llm_raw=llm_raw,
                    parse_error=parse_error,
                    result_json=result_json,
                    ok=ok,
                    error=error,
                    tier=tier,
                    observation_url=observation_url,
                    observation_title=observation_title,
                    observation_snapshot=observation_snapshot,
                    reason_ms=reason_ms,
                    duration_ms=duration_ms,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
            )

    # ---- checkpoints ----

    async def save_checkpoint(
        self,
        *,
        execution_id: str,
        step_index: int,
        label: str,
        url: str,
        page_title: str,
        cookies: list[dict] | None = None,
    ) -> None:
        async with session_scope(self._sf) as s:
            s.add(
                Checkpoint(
                    execution_id=execution_id,
                    step_index=step_index,
                    label=label,
                    url=url,
                    page_title=page_title,
                    cookies=list(cookies or []),
                )
            )

    async def latest_checkpoint(self, execution_id: str) -> Checkpoint | None:
        async with session_scope(self._sf) as s:
            stmt = (
                select(Checkpoint)
                .where(Checkpoint.execution_id == execution_id)
                .order_by(Checkpoint.step_index.desc())
                .limit(1)
            )
            return (await s.execute(stmt)).scalar_one_or_none()

    # ---- approvals (human-in-the-loop) ----

    async def create_approval(
        self,
        *,
        execution_id: str,
        step_index: int,
        action_kind: str,
        action_json: str,
        target_label: str,
        reason: str,
        url: str,
        snapshot: str,
        kind: str = "consequential_action",
    ) -> int:
        """Record a pending approval AND flip the execution to awaiting_approval
        in one transaction, so the dashboard never sees a running execution that
        is secretly blocked (or a blocked one with no visible request)."""
        async with session_scope(self._sf) as s:
            approval = Approval(
                execution_id=execution_id,
                step_index=step_index,
                kind=kind,
                action_kind=action_kind,
                action_json=action_json,
                target_label=target_label,
                reason=reason,
                url=url,
                snapshot=snapshot[:8000],
                status="pending",
            )
            s.add(approval)
            execution = await s.get(Execution, execution_id)
            if execution is not None and execution.status == "running":
                execution.status = "awaiting_approval"
            await s.flush()
            return approval.id

    async def get_approval(self, approval_id: int) -> Approval | None:
        async with session_scope(self._sf) as s:
            return await s.get(Approval, approval_id)

    async def pending_approval(self, execution_id: str) -> Approval | None:
        async with session_scope(self._sf) as s:
            stmt = (
                select(Approval)
                .where(Approval.execution_id == execution_id, Approval.status == "pending")
                .order_by(Approval.id.desc())
                .limit(1)
            )
            return (await s.execute(stmt)).scalar_one_or_none()

    async def list_approvals(self, execution_id: str) -> list[Approval]:
        async with session_scope(self._sf) as s:
            stmt = (
                select(Approval)
                .where(Approval.execution_id == execution_id)
                .order_by(Approval.id)
            )
            return list((await s.execute(stmt)).scalars())

    async def list_pending_approvals(self, limit: int = 50) -> list[Approval]:
        async with session_scope(self._sf) as s:
            stmt = (
                select(Approval)
                .where(Approval.status == "pending")
                .order_by(Approval.created_at.desc())
                .limit(limit)
            )
            return list((await s.execute(stmt)).scalars())

    async def resolve_approval(
        self, approval_id: int, *, approved: bool, decided_by: str = "", note: str = "",
    ) -> bool:
        """Atomic compare-and-set on status='pending'. Returns True if THIS call
        made the decision; False if the row was missing or already decided (so
        the API can answer 409 and two concurrent clicks can't both win).

        The transition is a single UPDATE ... WHERE status='pending' — not a
        read-then-write — so two sessions racing to decide cannot overwrite each
        other. Only the winner returns the execution to `running`.
        """
        async with session_scope(self._sf) as s:
            result = await s.execute(
                update(Approval)
                .where(Approval.id == approval_id, Approval.status == "pending")
                .values(
                    status="approved" if approved else "rejected",
                    decided_by=decided_by, note=note, decided_at=datetime.now(UTC),
                )
            )
            if result.rowcount != 1:
                return False
            approval = await s.get(Approval, approval_id)
            if approval is not None:
                execution = await s.get(Execution, approval.execution_id)
                if execution is not None and execution.status == "awaiting_approval":
                    execution.status = "running"
            return True

    async def expire_approval(self, approval_id: int) -> bool:
        """Atomically expire a still-pending approval (gate timeout). Returns True
        if THIS call expired it; False if it was already decided — which the gate
        uses to honour a decision that landed in the final race window rather than
        reporting a spurious timeout. No execution status change: the runtime owns
        the terminal execution status."""
        async with session_scope(self._sf) as s:
            result = await s.execute(
                update(Approval)
                .where(Approval.id == approval_id, Approval.status == "pending")
                .values(status="expired", decided_at=datetime.now(UTC))
            )
            return result.rowcount == 1

    async def expire_pending_approvals(self, execution_id: str) -> None:
        """On resume, no stale pending request may linger. Any left pending is
        expired so it is never reused as a decision for the resumed run."""
        async with session_scope(self._sf) as s:
            stmt = select(Approval).where(
                Approval.execution_id == execution_id, Approval.status == "pending"
            )
            for approval in (await s.execute(stmt)).scalars():
                approval.status = "expired"
                approval.decided_at = datetime.now(UTC)

    async def save_evidence(
        self, execution_id: str, verification: dict | None, recovery: list[dict],
    ) -> None:
        async with session_scope(self._sf) as s:
            await s.merge(BenchmarkEvidence(
                execution_id=execution_id, verification=verification, recovery=recovery,
            ))

    # ---- reads ----

    async def get_execution(self, execution_id: str) -> Execution | None:
        async with session_scope(self._sf) as s:
            return await s.get(Execution, execution_id)

    async def list_steps(self, execution_id: str) -> list[Step]:
        async with session_scope(self._sf) as s:
            stmt = select(Step).where(Step.execution_id == execution_id).order_by(Step.index)
            return list((await s.execute(stmt)).scalars())

    async def list_executions(self, limit: int = 50) -> list[Execution]:
        async with session_scope(self._sf) as s:
            stmt = select(Execution).order_by(Execution.created_at.desc()).limit(limit)
            return list((await s.execute(stmt)).scalars())

    async def mark_running(self, execution_id: str) -> None:
        """A resumed run is live again. Reset a terminal/interrupted status to
        'running' so a fresh approval request can flip it to 'awaiting_approval'
        and the dashboard shows the resumed run as paused, not interrupted."""
        async with session_scope(self._sf) as s:
            execution = await s.get(Execution, execution_id)
            if execution is not None:
                execution.status = "running"
                execution.completed_at = None

    async def mark_interrupted(self, execution_id: str) -> None:
        async with session_scope(self._sf) as s:
            execution = await s.get(Execution, execution_id)
            if execution and execution.status in {"running", "awaiting_approval"}:
                execution.status = "interrupted"
