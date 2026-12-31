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
    # Third execution, paused on a human approval.
    await store.start_execution(
        execution_id="exec_03",
        task_id="t01_send",
        instruction="Send the reply.",
        goals=[],
        start_url="http://x/inbox",
        provider="scripted",
        model="scripted",
    )
    approval_id = await store.create_approval(
        execution_id="exec_03",
        step_index=3,
        action_kind="click",
        action_json=json.dumps({"kind": "click", "target": {"role": "button", "name": "Send reply"}}),
        target_label="button 'Send reply'",
        reason="consequential action requires approval",
        url="http://x/inbox/tkt_01",
        snapshot="[1] button 'Send reply'",
    )

    # Wire the API's module-level session factory to this seeded one.
    monkeypatch.setattr(api_deps, "_sf", sf)
    try:
        client = TestClient(app)
        client.approval_id = approval_id  # type: ignore[attr-defined]
        yield client
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_list_executions(seeded_api) -> None:
    r = seeded_api.get("/api/executions")
    assert r.status_code == 200
    data = r.json()
    assert len(data["executions"]) == 3
    ids = {e["id"] for e in data["executions"]}
    assert ids == {"exec_01", "exec_02", "exec_03"}
    # Order is most-recent first; exec_03 (the paused one) was created last.
    assert data["executions"][0]["id"] == "exec_03"
    assert data["executions"][1]["mode"] == "baseline"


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


@pytest.mark.asyncio
async def test_api_lists_and_surfaces_pending_approval(seeded_api) -> None:
    pending = seeded_api.get("/api/approvals").json()["approvals"]
    assert len(pending) == 1 and pending[0]["execution_id"] == "exec_03"
    # The paused execution carries its awaiting request and the right status.
    listed = {e["id"]: e for e in seeded_api.get("/api/executions").json()["executions"]}
    assert listed["exec_03"]["status"] == "awaiting_approval"
    assert listed["exec_03"]["awaiting"]["target_label"] == "button 'Send reply'"
    detail = seeded_api.get("/api/executions/exec_03").json()
    assert detail["awaiting"] is not None


@pytest.mark.asyncio
async def test_api_approve_then_second_decision_conflicts(seeded_api) -> None:
    aid = seeded_api.approval_id
    ok = seeded_api.post(f"/api/executions/exec_03/approvals/{aid}", json={"decision": "approve"})
    assert ok.status_code == 200 and ok.json()["approval"]["status"] == "approved"
    # Execution is back to running; no more pending approvals.
    assert seeded_api.get("/api/approvals").json()["approvals"] == []
    # A second decision on the same request is refused.
    again = seeded_api.post(f"/api/executions/exec_03/approvals/{aid}", json={"decision": "reject"})
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_api_decision_validation_and_404(seeded_api) -> None:
    aid = seeded_api.approval_id
    bad = seeded_api.post(f"/api/executions/exec_03/approvals/{aid}", json={"decision": "maybe"})
    assert bad.status_code == 400
    # Right approval id, wrong execution → not found.
    mismatched = seeded_api.post(f"/api/executions/exec_01/approvals/{aid}", json={"decision": "approve"})
    assert mismatched.status_code == 404
    missing = seeded_api.post("/api/executions/exec_03/approvals/999999", json={"decision": "approve"})
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_api_surfaces_low_confidence_completion_kind(tmp_path, monkeypatch) -> None:
    """A low-confidence completion request reaches the dashboard with its own
    kind, so the UI can show completion-review copy instead of consequential-
    action copy."""
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'lc.db'}")
    await init_db(engine)
    sf = make_sessionmaker(engine)
    store = MemoryStore(sf)
    await store.start_execution(
        execution_id="exec_lc", task_id="t_lc", instruction="finish it",
        goals=[], start_url="http://x/", provider="scripted", model="scripted",
    )
    await store.create_approval(
        execution_id="exec_lc", step_index=2, action_kind="done",
        action_json=json.dumps({"kind": "done", "summary": "all set"}),
        target_label="completion",
        reason="completion could not be verified automatically",
        url="http://x/inbox/tkt_02", snapshot="Agent reported done: all set",
        kind="low_confidence_completion",
    )
    monkeypatch.setattr(api_deps, "_sf", sf)
    try:
        client = TestClient(app)
        pending = client.get("/api/approvals").json()["approvals"]
        assert len(pending) == 1
        assert pending[0]["kind"] == "low_confidence_completion"
        assert pending[0]["action_kind"] == "done"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_reports_verifier_ran_so_unchecked_never_reads_as_failed(seeded_api) -> None:
    """A verification record with no checks must not look like a failed check.

    `verified` is False both when checks ran and failed and when nothing was
    ever evaluated. The dashboard decides "the checks disagreed" from this
    field, so the API has to disambiguate; conflating the two is the mistake
    the benchmark runner warns about at the top of its module docstring.
    """
    store = MemoryStore(api_deps._sf)

    # A record the verifier genuinely evaluated, and which genuinely failed.
    await store.save_evidence(
        "exec_01",
        verification={"passed": False, "checks": [
            {"kind": "dom", "name": "draft", "ok": False, "detail": "value=''"},
        ]},
        recovery=[],
    )
    # A record that exists but evaluated nothing (a task declaring no checks).
    await store.save_evidence(
        "exec_02", verification={"passed": False, "checks": []}, recovery=[],
    )

    rows = {e["id"]: e for e in seeded_api.get("/api/executions").json()["executions"]}

    assert rows["exec_01"]["verified"] is False
    assert rows["exec_01"]["verifier_ran"] is True

    # Same `verified`, but nothing was checked - the caller must be able to tell.
    assert rows["exec_02"]["verified"] is False
    assert rows["exec_02"]["verifier_ran"] is False

    # And an execution with no verification record at all.
    assert rows["exec_03"]["verified"] is None
    assert rows["exec_03"]["verifier_ran"] is False


@pytest.mark.asyncio
async def test_api_separates_inconclusive_checks_from_real_disagreement(
    seeded_api,
) -> None:
    """A check that could not be evaluated is a third state, not a failure.

    `verified` is False for a stale read and for a genuine miss alike, so the
    API has to say which. Without this the dashboard paints "Checks disagreed"
    over a run where nothing disagreed with anything, and the benchmark's
    `caught` column takes credit for a read it never resolved.
    """
    store = MemoryStore(api_deps._sf)

    # Genuinely missing: the element simply isn't there.
    await store.save_evidence(
        "exec_01",
        verification={"passed": False, "checks": [
            {"kind": "dom", "name": "draft", "ok": False, "detail": "value=''"},
        ]},
        recovery=[],
    )
    # Could not be evaluated: every failing check is inconclusive.
    await store.save_evidence(
        "exec_02",
        verification={"passed": False, "checks": [
            {"kind": "dom", "name": "draft", "ok": False,
             "detail": "still absent 300ms after first read", "inconclusive": True},
        ]},
        recovery=[],
    )

    rows = {e["id"]: e for e in seeded_api.get("/api/executions").json()["executions"]}

    # Identical `verified`; only the new field tells them apart.
    assert rows["exec_01"]["verified"] is False
    assert rows["exec_02"]["verified"] is False
    assert rows["exec_01"]["verifier_ran"] is True
    assert rows["exec_02"]["verifier_ran"] is True

    assert rows["exec_01"]["verifier_inconclusive"] is False, "a real miss"
    assert rows["exec_02"]["verifier_inconclusive"] is True, "could not tell"

    # A record with nothing evaluated is still not inconclusive: nobody looked.
    assert rows["exec_03"]["verifier_inconclusive"] is False
