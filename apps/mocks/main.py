"""Mock app placeholder. Filled in Phase 2."""
from __future__ import annotations

from fastapi import FastAPI

app = FastAPI(title="Portage Mocks", version="0.1.0")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
