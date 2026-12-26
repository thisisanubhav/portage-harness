"""Write-through persistence for executions, steps, and checkpoints.

The runtime calls into this store at each lifecycle point; an in-memory run
simply passes None where a store is expected and keeps going.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from portage.db.engine import session_scope
from portage.db.models import BenchmarkEvidence, Checkpoint, Execution, Step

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

    async def mark_interrupted(self, execution_id: str) -> None:
        async with session_scope(self._sf) as s:
            execution = await s.get(Execution, execution_id)
            if execution and execution.status == "running":
                execution.status = "interrupted"
