"""Portage orchestrator API. Thin — reads from the shared SQLite store."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

from fastapi import Body, Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from apps.api.deps import get_store, shutdown, startup
from portage import __version__
from portage.config import settings
from portage.db.models import Approval
from portage.memory import MemoryStore


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    await startup()
    try:
        yield
    finally:
        await shutdown()


app = FastAPI(title="Portage API", version=__version__, lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__, "provider": settings.portage_provider}


def _approval_dict(a: Approval) -> dict:
    return {
        "id": a.id,
        "execution_id": a.execution_id,
        "step_index": a.step_index,
        "kind": a.kind,
        "action_kind": a.action_kind,
        "action": _safe_json(a.action_json),
        "target_label": a.target_label,
        "reason": a.reason,
        "url": a.url,
        "snapshot": a.snapshot,
        "status": a.status,
        "decided_by": a.decided_by,
        "note": a.note,
        "created_at": a.created_at.isoformat() if a.created_at else "",
        "decided_at": a.decided_at.isoformat() if a.decided_at else "",
    }


@app.get("/api/approvals")
async def list_pending_approvals(store: MemoryStore = Depends(get_store)) -> dict:
    """Every execution currently blocked on a human. Powers the dashboard's
    'waiting for you' banner."""
    rows = await store.list_pending_approvals(limit=50)
    return {"approvals": [_approval_dict(a) for a in rows]}


@app.post("/api/executions/{execution_id}/approvals/{approval_id}")
async def decide_approval(
    execution_id: str,
    approval_id: int,
    body: dict = Body(...),
    store: MemoryStore = Depends(get_store),
) -> dict:
    """Record a human's decision. `decision` is 'approve' or 'reject'.

    404 if the approval does not exist or belongs to another execution.
    409 if it was already decided (or expired) — a second click can't flip it.
    """
    decision = str(body.get("decision", "")).lower()
    if decision not in {"approve", "reject"}:
        raise HTTPException(400, detail="decision must be 'approve' or 'reject'")
    existing = await store.get_approval(approval_id)
    if existing is None or existing.execution_id != execution_id:
        raise HTTPException(404, detail="approval not found for this execution")
    changed = await store.resolve_approval(
        approval_id,
        approved=(decision == "approve"),
        decided_by=str(body.get("decided_by", "") or "dashboard"),
        note=str(body.get("note", "") or ""),
    )
    if not changed:
        raise HTTPException(409, detail=f"approval already {existing.status}")
    return {"ok": True, "approval": _approval_dict(await store.get_approval(approval_id))}


def _inconclusive_only(r) -> bool:
    """Mirror of VerificationResult.inconclusive_only, over the stored report.

    Kept deliberately explicit rather than clever: a wrong answer here is the
    difference between "we could not tell" and "the agent failed".
    """
    report = r.evidence.verification if r.evidence else None
    if not report:
        return False
    checks = report.get("checks") or []
    if not checks or report.get("passed"):
        return False
    failing = [c for c in checks if c.get("kind") != "model" and not c.get("ok")]
    return bool(failing) and all(c.get("inconclusive") for c in failing)


@app.get("/api/executions")
async def list_executions(store: MemoryStore = Depends(get_store)) -> dict:
    rows = await store.list_executions(limit=50)
    pending = {a.execution_id: a for a in await store.list_pending_approvals(limit=50)}
    return {
        "executions": [
            {
                "id": r.id,
                "verified": (
                    r.evidence.verification["passed"]
                    if r.evidence and r.evidence.verification else None
                ),
                # Whether the deterministic verifier actually evaluated anything.
                # `verified` is False both when checks ran and failed AND when a
                # record exists with no checks at all, so any consumer deciding
                # "the checks disagreed" MUST gate on this first — reading a bare
                # False as a failure is the one mistake this codebase keeps
                # warning about (see benchmarks/runner.py).
                "verifier_ran": bool(
                    r.evidence
                    and r.evidence.verification
                    and r.evidence.verification.get("checks")
                ),
                # Checks ran, none of them passed the run, and every failing one
                # was inconclusive (a read that could not be evaluated, e.g. a
                # stale replica) rather than a real miss. This is a THIRD state,
                # not a flavour of failure: `verified` is False here too, so a
                # consumer that reads a bare False would report "the checks
                # disagreed" about a run where nothing disagreed with anything.
                "verifier_inconclusive": _inconclusive_only(r),
                "awaiting": _approval_dict(pending[r.id]) if r.id in pending else None,
                "task_id": r.task_id,
                "instruction": r.instruction[:140],
                "status": r.status,
                "success": r.success,
                "reason": r.reason,
                "provider": r.provider,
                "model": r.model,
                "mode": r.mode,
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "duration_ms": r.duration_ms,
                "tier_counts": r.tier_counts,
                "created_at": r.created_at.isoformat() if r.created_at else "",
                "completed_at": r.completed_at.isoformat() if r.completed_at else "",
            }
            for r in rows
        ]
    }


@app.get("/api/executions/{execution_id}")
async def get_execution(execution_id: str, store: MemoryStore = Depends(get_store)) -> dict:
    row = await store.get_execution(execution_id)
    if not row:
        raise HTTPException(404, detail="not found")
    steps = await store.list_steps(execution_id)
    approvals = await store.list_approvals(execution_id)
    evidence = row.evidence
    return {
        "verification": evidence.verification if evidence else None,
        "recovery": evidence.recovery if evidence else [],
        "approvals": [_approval_dict(a) for a in approvals],
        "awaiting": next(
            (_approval_dict(a) for a in approvals if a.status == "pending"), None
        ),
        "execution": {
            "id": row.id,
            "task_id": row.task_id,
            "instruction": row.instruction,
            "goals": row.goals,
            "start_url": row.start_url,
            "status": row.status,
            "success": row.success,
            "reason": row.reason,
            "summary": row.summary,
            "provider": row.provider,
            "model": row.model,
            "mode": row.mode,
            "input_tokens": row.input_tokens,
            "output_tokens": row.output_tokens,
            "duration_ms": row.duration_ms,
            "tier_counts": row.tier_counts,
            "created_at": row.created_at.isoformat() if row.created_at else "",
            "completed_at": row.completed_at.isoformat() if row.completed_at else "",
        },
        "steps": [
            {
                "index": s.index,
                "action_kind": s.action_kind,
                "action": _safe_json(s.action_json),
                "ok": s.ok,
                "tier": s.tier,
                "error": s.error,
                "parse_error": s.parse_error,
                "observation_url": s.observation_url,
                "observation_title": s.observation_title,
                "reason_ms": s.reason_ms,
                "duration_ms": s.duration_ms,
                "input_tokens": s.input_tokens,
                "output_tokens": s.output_tokens,
            }
            for s in steps
        ],
    }


def _safe_json(s: str) -> dict | None:
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        return {"raw": s[:200]}
