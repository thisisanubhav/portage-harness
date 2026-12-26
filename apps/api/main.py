"""Portage orchestrator API. Thin — reads from the shared SQLite store."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from apps.api.deps import get_store, shutdown, startup
from portage import __version__
from portage.config import settings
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


@app.get("/api/executions")
async def list_executions(store: MemoryStore = Depends(get_store)) -> dict:
    rows = await store.list_executions(limit=50)
    return {
        "executions": [
            {
                "id": r.id,
                "verified": (
                    r.evidence.verification["passed"]
                    if r.evidence and r.evidence.verification else None
                ),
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
    evidence = row.evidence
    return {
        "verification": evidence.verification if evidence else None,
        "recovery": evidence.recovery if evidence else [],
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
