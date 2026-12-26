"""Execution history and optional post-run benchmark evidence."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import JSON


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Execution(Base):
    __tablename__ = "executions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(128), index=True)
    instruction: Mapped[str] = mapped_column(Text)
    goals: Mapped[list[str]] = mapped_column(JSON, default=list)
    start_url: Mapped[str] = mapped_column(String(1024))

    # Lifecycle: running | completed | failed | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(32), default="running", index=True)
    success: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(String(64), default="")
    summary: Mapped[str] = mapped_column(Text, default="")

    provider: Mapped[str] = mapped_column(String(32), default="")
    model: Mapped[str] = mapped_column(String(128), default="")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    tier_counts: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)
    mode: Mapped[str] = mapped_column(String(32), default="harness")  # harness | baseline

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    evidence: Mapped[BenchmarkEvidence | None] = relationship(
        cascade="all, delete-orphan", lazy="joined",
    )
    steps: Mapped[list[Step]] = relationship(
        back_populates="execution", cascade="all, delete-orphan", order_by="Step.index"
    )
    checkpoints: Mapped[list[Checkpoint]] = relationship(
        back_populates="execution", cascade="all, delete-orphan", order_by="Checkpoint.step_index"
    )
    approvals: Mapped[list[Approval]] = relationship(
        back_populates="execution", cascade="all, delete-orphan", order_by="Approval.id"
    )


class BenchmarkEvidence(Base):
    __tablename__ = "benchmark_evidence"

    execution_id: Mapped[str] = mapped_column(ForeignKey("executions.id"), primary_key=True)
    verification: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    recovery: Mapped[list[dict]] = mapped_column(JSON)


class Step(Base):
    __tablename__ = "steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("executions.id", ondelete="CASCADE"), index=True
    )
    index: Mapped[int] = mapped_column(Integer)
    action_kind: Mapped[str] = mapped_column(String(32), default="")
    action_json: Mapped[str] = mapped_column(Text, default="")
    llm_raw: Mapped[str] = mapped_column(Text, default="")
    parse_error: Mapped[str] = mapped_column(Text, default="")
    result_json: Mapped[str] = mapped_column(Text, default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str] = mapped_column(Text, default="")
    tier: Mapped[str] = mapped_column(String(32), default="")
    observation_url: Mapped[str] = mapped_column(String(1024), default="")
    observation_title: Mapped[str] = mapped_column(String(256), default="")
    observation_snapshot: Mapped[str] = mapped_column(Text, default="")
    reason_ms: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    execution: Mapped[Execution] = relationship(back_populates="steps")


class Approval(Base):
    """One human-in-the-loop approval request for a consequential action.

    A separate table on purpose: the engine only ever runs `create_all`, which
    creates missing tables but never alters existing ones. Adding columns to
    `executions` would silently not apply to an existing `.db`; a new table does
    apply cleanly. The execution's own lifecycle is tracked by reusing its
    `status` column (`awaiting_approval`), not by a new column here.
    """

    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("executions.id", ondelete="CASCADE"), index=True
    )
    step_index: Mapped[int] = mapped_column(Integer)
    # Why the agent paused: "consequential_action" today. The low-confidence
    # completion trigger is deliberately not shipped in this version.
    kind: Mapped[str] = mapped_column(String(32), default="consequential_action")
    action_kind: Mapped[str] = mapped_column(String(32), default="")
    action_json: Mapped[str] = mapped_column(Text, default="")
    target_label: Mapped[str] = mapped_column(String(256), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    url: Mapped[str] = mapped_column(String(1024), default="")
    # Compact page snapshot captured at pause time, so the human sees what the
    # agent would act on (e.g. the exact draft text about to be sent).
    snapshot: Mapped[str] = mapped_column(Text, default="")

    # pending | approved | rejected | expired
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    decided_by: Mapped[str] = mapped_column(String(128), default="")
    note: Mapped[str] = mapped_column(Text, default="")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    execution: Mapped[Execution] = relationship(back_populates="approvals")


class Checkpoint(Base):
    __tablename__ = "checkpoints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("executions.id", ondelete="CASCADE"), index=True
    )
    step_index: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(128), default="")
    url: Mapped[str] = mapped_column(String(1024), default="")
    page_title: Mapped[str] = mapped_column(String(256), default="")
    cookies: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    execution: Mapped[Execution] = relationship(back_populates="checkpoints")
