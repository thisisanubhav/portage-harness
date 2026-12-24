"""API tests. Exercises the list + detail endpoints against a seeded SQLite."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from apps.api import deps as api_deps
from apps.api.main import app
from portage.db import init_db, make_engine, make_sessionmaker
from portage.memory import MemoryStore


@pytest.fixture
async def seeded_api(tmp_path, monkeypatch):
    db_path = tmp_path / "api.db"
    engine = make_engine(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)
    sf = make_sessionmaker(engine)
    store = MemoryStore(sf)
    # Seed two executions, one with a step.
    await store.start_execution(
        execution_id="exec_01",
        task_id="t01_draft",
        instruction="Open the ticket and save a draft.",
        goals=["Open ticket", "Save draft"],
        start_url="http://x/inbox",
        provider="scripted",
        model="scripted",
    )
    await store.record_step(
        execution_id="exec_01",
        index=0,
        action_kind="click",
        action_json=json.dumps({"kind": "click", "target": {"role": "link", "name": "Open"}}),
        llm_raw="{}",
        parse_error="",
        result_json=json.dumps({"ok": True, "kind": "click", "tier": "role+name"}),
        ok=True, error="", tier="role+name",
        observation_url="http://x/inbox",
        observation_title="Inbox",
        observation_snapshot="…snapshot…",
        reason_ms=50, duration_ms=10, input_tokens=100, output_tokens=5,
    )
    await store.finish_execution(
        execution_id="exec_01",
        success=True, reason="done", summary="ok",
        input_tokens=100, output_tokens=5, duration_ms=200,
        tier_counts={"role+name": 1},
    )
    # Second execution, failed.
    await store.start_execution(
        execution_id="exec_02",
        task_id="t05_lying",
        instruction="Do a thing.",
        goals=[],
        start_url="http://x/",
        provider="scripted",
        model="scripted",
        mode="baseline",
    )
    await store.finish_execution(
        execution_id="exec_02",
        success=True, reason="done", summary="",
        input_tokens=20, output_tokens=5, duration_ms=50,
        tier_counts={},
    )

    # Wire the API's module-level session factory to this seeded one.
    monkeypatch.setattr(api_deps, "_sf", sf)
    try:
        yield TestClient(app)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_list_executions(seeded_api) -> None:
    r = seeded_api.get("/api/executions")
    assert r.status_code == 200
    data = r.json()
    assert len(data["executions"]) == 2
    ids = {e["id"] for e in data["executions"]}
    assert ids == {"exec_01", "exec_02"}
    # Order is most-recent first; exec_02 was created later.
    assert data["executions"][0]["id"] == "exec_02"
    assert data["executions"][0]["mode"] == "baseline"


@pytest.mark.asyncio
async def test_api_execution_detail(seeded_api) -> None:
    r = seeded_api.get("/api/executions/exec_01")
    assert r.status_code == 200
    data = r.json()
    assert data["execution"]["task_id"] == "t01_draft"
    assert data["execution"]["goals"] == ["Open ticket", "Save draft"]
    assert data["execution"]["success"] is True
    assert data["execution"]["tier_counts"] == {"role+name": 1}
    assert len(data["steps"]) == 1
    step = data["steps"][0]
    assert step["action_kind"] == "click"
    assert step["tier"] == "role+name"
    assert step["ok"] is True
    assert step["action"]["target"]["role"] == "link"


@pytest.mark.asyncio
async def test_api_execution_detail_404(seeded_api) -> None:
    r = seeded_api.get("/api/executions/nope")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_api_health(seeded_api) -> None:
    r = seeded_api.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
