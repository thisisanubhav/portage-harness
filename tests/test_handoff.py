"""Human-in-the-loop handoff: the agent pauses before a consequential action,
holds the live page, and does only what the human approves.

Every claim here is mechanism, not model behaviour: a ScriptedProvider supplies
the actions and a gate supplies the decisions, so the harness is what is on
trial.
"""
from __future__ import annotations

import asyncio
import json
from urllib.request import urlopen

import pytest

from benchmarks.tasks.t01_draft_urgent_shipment import build as build_t01
from portage.db import init_db, make_engine, make_sessionmaker
from portage.executor import BrowserExecutor
from portage.handoff import (
    ApprovalDecision,
    DbPollingGate,
    ScriptedGate,
)
from portage.memory import MemoryStore
from portage.planner import plan as make_plan
from portage.policy import PolicyConfig
from portage.providers import ScriptedProvider
from portage.recovery import RecoveryConfig, RecoveryEngine
from portage.runtime import AgentRuntime, RuntimeConfig


@pytest.fixture
async def store(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await init_db(engine)
    yield MemoryStore(make_sessionmaker(engine))
    await engine.dispose()


def _state(base: str) -> dict:
    with urlopen(base + "/__state", timeout=2) as r:
        return json.load(r)


def _draft_then_send_script(text: str = "On it — ETA 15 minutes, Priya.") -> list[str]:
    return [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": text, "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Send reply"}}),
        json.dumps({"kind": "done", "summary": "Reply sent."}),
    ]


def _runtime(provider, ex, store, gate):
    return AgentRuntime(
        provider=provider, executor=ex,
        config=RuntimeConfig(max_steps=10, max_seconds=30),
        store=store,
        recovery=RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=2, initial_backoff_ms=10)),
        gate=gate,
    )


# ---- end to end: the agent polls, a separate session approves ----

@pytest.mark.asyncio
async def test_db_gate_approve_from_a_separate_session(reset_mock: str, tmp_path) -> None:
    """The real mechanism: the agent holds on a DbPollingGate while a different
    store session (standing in for the dashboard/API) writes the approval. The
    send then happens exactly once."""
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'e2e.db'}")
    await init_db(engine)
    sf = make_sessionmaker(engine)
    agent_store = MemoryStore(sf)
    human_store = MemoryStore(sf)  # a different session on the same database

    async def human() -> None:
        for _ in range(200):  # up to ~10s
            pending = await human_store.list_pending_approvals()
            if pending:
                await human_store.resolve_approval(
                    pending[0].id, approved=True, decided_by="reviewer", note="looks good"
                )
                return
            await asyncio.sleep(0.05)

    try:
        async with BrowserExecutor(headless=True) as ex:
            runtime = _runtime(
                ScriptedProvider(_draft_then_send_script()), ex, agent_store,
                DbPollingGate(agent_store, poll_interval_s=0.05, timeout_s=10),
            )
            rec, _ = await asyncio.gather(
                runtime.run(await make_plan(build_t01(reset_mock))), human()
            )
        assert rec.success, rec.summary
        assert _state(reset_mock)["counts"]["sent"] == 1
        approvals = await agent_store.list_approvals(rec.execution_id)
        assert len(approvals) == 1 and approvals[0].status == "approved"
        assert approvals[0].decided_by == "reviewer"
    finally:
        await engine.dispose()


# ---- the two headline behaviours ----

@pytest.mark.asyncio
async def test_pause_then_approve_sends_exactly_once(reset_mock: str, store: MemoryStore) -> None:
    """The agent pauses on 'Send reply'; once the human approves, the reply goes
    out — and the oracle shows exactly one send, no double submit."""
    gate = ScriptedGate([ApprovalDecision(approved=True, decided_by="tester")])
    async with BrowserExecutor(headless=True) as ex:
        rec = await _runtime(ScriptedProvider(_draft_then_send_script()), ex, store, gate).run(
            await make_plan(build_t01(reset_mock))
        )

    assert rec.success, rec.summary
    assert len(gate.requests) == 1
    req = gate.requests[0]
    assert req.action_kind == "click" and "Send reply" in req.target_label
    st = _state(reset_mock)
    assert st["counts"]["sent"] == 1
    assert st["tickets"]["tkt_01"]["sent_reply"]


@pytest.mark.asyncio
async def test_reject_blocks_the_send_and_surfaces_guidance(reset_mock: str, store: MemoryStore) -> None:
    """A rejected send never reaches the site, and the human's note is put back
    into the agent's context (the next prompt) as guidance."""
    note = "Too casual — rewrite before sending."
    gate = ScriptedGate([ApprovalDecision(approved=False, decided_by="tester", note=note)])
    provider = ScriptedProvider(_draft_then_send_script())
    async with BrowserExecutor(headless=True) as ex:
        await _runtime(provider, ex, store, gate).run(await make_plan(build_t01(reset_mock)))

    # No side effect on the mock.
    st = _state(reset_mock)
    assert st["counts"]["sent"] == 0
    assert st["tickets"]["tkt_01"]["sent_reply"] is None
    # The guidance reaches the model: it appears in a later prompt's user text.
    later = "\n".join(m.content for call in provider.calls[3:] for m in call)
    assert note in later


# ---- budget, timeout, single-attempt ----

@pytest.mark.asyncio
async def test_long_wait_is_excluded_from_the_time_budget(reset_mock: str, store: MemoryStore) -> None:
    """A human who takes longer than max_seconds to answer must not cause the run
    to time out once they do approve."""
    class SlowGate:
        async def request(self, req):
            await asyncio.sleep(1.4)
            return ApprovalDecision(approved=True, decided_by="slow")

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=ScriptedProvider(_draft_then_send_script()), executor=ex,
            config=RuntimeConfig(max_steps=10, max_seconds=1),  # shorter than the wait
            store=store,
            recovery=RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=0)),
            gate=SlowGate(),
        )
        rec = await runtime.run(await make_plan(build_t01(reset_mock)))

    assert rec.success, rec.summary
    assert _state(reset_mock)["counts"]["sent"] == 1


@pytest.mark.asyncio
async def test_timeout_interrupts_with_no_side_effect(reset_mock: str, store: MemoryStore) -> None:
    """No human, no decision: the run ends interrupted, the action is not taken,
    and the request is left expired — never silently approved."""
    gate = DbPollingGate(store, poll_interval_s=0.05, timeout_s=0.3)
    async with BrowserExecutor(headless=True) as ex:
        rec = await _runtime(ScriptedProvider(_draft_then_send_script()), ex, store, gate).run(
            await make_plan(build_t01(reset_mock))
        )

    assert not rec.success
    assert rec.reason == "approval_timeout"
    assert _state(reset_mock)["counts"]["sent"] == 0
    execution = await store.get_execution(rec.execution_id)
    assert execution is not None and execution.status == "interrupted"
    approvals = await store.list_approvals(rec.execution_id)
    assert [a.status for a in approvals] == ["expired"]


@pytest.mark.asyncio
async def test_approved_action_is_attempted_once(reset_mock: str, store: MemoryStore) -> None:
    """One approval buys one attempt. An approved click that fails must not be
    retried — a retried write is a double submit waiting to happen."""
    calls: list[str] = []
    gate = ScriptedGate([ApprovalDecision(approved=True, decided_by="tester")])
    script = [
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Send to nowhere"}}),
        json.dumps({"kind": "done", "summary": "tried"}),
    ]
    async with BrowserExecutor(headless=True, default_timeout_ms=500) as ex:
        orig = ex.step

        async def counting(action):
            if getattr(getattr(action, "target", None), "name", "") == "Send to nowhere":
                calls.append(action.kind)
            return await orig(action)

        ex.step = counting  # type: ignore[method-assign]
        runtime = _runtime(ScriptedProvider(script), ex, store, gate)
        await runtime.run(await make_plan(build_t01(reset_mock)))

    assert len(gate.requests) == 1          # asked once
    assert calls == ["click"]               # executed exactly once, no retry


# ---- gate coexists with the navigate allowlist ----

@pytest.mark.asyncio
async def test_gate_with_host_allowlist_does_not_crash_and_still_denies_offsite(
    reset_mock: str, store: MemoryStore
) -> None:
    """A gated run with an allowlist must still enforce it (and not crash when a
    Click reaches the navigate check). The off-site Navigate is denied; the
    approved send still goes through."""
    gate = ScriptedGate([ApprovalDecision(approved=True, decided_by="tester")])
    script = [
        json.dumps({"kind": "navigate", "url": "https://evil.test/"}),  # must be denied
        *_draft_then_send_script(),
    ]
    async with BrowserExecutor(headless=True) as ex:
        policy = PolicyConfig(allowed_hosts=frozenset({"127.0.0.1"}))
        recovery = RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=0, policy=policy))
        runtime = AgentRuntime(
            provider=ScriptedProvider(script), executor=ex,
            config=RuntimeConfig(max_steps=12, max_seconds=30),
            store=store, recovery=recovery, gate=gate,
        )
        rec = await runtime.run(await make_plan(build_t01(reset_mock)))

    assert rec.success, rec.summary
    assert rec.steps[0].action.kind == "navigate"
    assert not rec.steps[0].result.ok and "policy" in rec.steps[0].result.error
    assert _state(reset_mock)["counts"]["sent"] == 1


@pytest.mark.asyncio
async def test_approval_snapshot_shows_the_full_field_value(reset_mock: str, store: MemoryStore) -> None:
    """The compact page snapshot truncates field values to 80 chars. The human
    must still see the whole message they are approving."""
    long_reply = (
        "Hi Priya — we've found the root cause in the EU warehouse queue and are "
        "clearing the backlog now; expect every stuck shipment to move within 15 minutes."
    )
    assert len(long_reply) > 80
    gate = ScriptedGate([ApprovalDecision(approved=True, decided_by="tester")])
    async with BrowserExecutor(headless=True) as ex:
        await _runtime(ScriptedProvider(_draft_then_send_script(long_reply)), ex, store, gate).run(
            await make_plan(build_t01(reset_mock))
        )

    assert len(gate.requests) == 1
    snap = gate.requests[0].snapshot
    assert long_reply in snap  # full value, not truncated at 80
    # Field values come FIRST, so the thing being approved is never the part cut.
    assert snap.startswith("Field values")
    assert snap.index(long_reply) < snap.index("url=")


# ---- gate off: nothing changes for existing runs ----

@pytest.mark.asyncio
async def test_without_a_gate_behaviour_is_unchanged(reset_mock: str, store: MemoryStore) -> None:
    """With no gate configured, a consequential action with no approver is
    denied by the sync policy, exactly as before this feature."""
    async with BrowserExecutor(headless=True) as ex:
        recovery = RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=0))
        runtime = AgentRuntime(
            provider=ScriptedProvider(_draft_then_send_script()), executor=ex,
            config=RuntimeConfig(max_steps=10), store=store, recovery=recovery,
        )
        await runtime.run(await make_plan(build_t01(reset_mock)))

    assert _state(reset_mock)["counts"]["sent"] == 0
    assert any(e.kind == "policy" for e in recovery.events)


def test_gate_requires_store_and_recovery() -> None:
    """Misconfiguration fails loudly at construction, not silently at runtime."""
    gate = ScriptedGate([])
    with pytest.raises(ValueError):
        AgentRuntime(
            provider=ScriptedProvider([]), executor=object(),  # type: ignore[arg-type]
            gate=gate,  # no store, no recovery
        )


# ---- store-level compare-and-set ----

@pytest.mark.asyncio
async def test_a_decision_cannot_be_flipped_twice(store: MemoryStore) -> None:
    await store.start_execution(
        execution_id="e1", task_id="t", instruction="i", goals=[],
        start_url="http://x", provider="scripted", model="scripted",
    )
    aid = await store.create_approval(
        execution_id="e1", step_index=2, action_kind="click", action_json="{}",
        target_label="button 'Send reply'", reason="consequential", url="http://x", snapshot="",
    )
    # Creating it flips the execution to awaiting_approval.
    ex1 = await store.get_execution("e1")
    assert ex1 is not None and ex1.status == "awaiting_approval"

    assert await store.resolve_approval(aid, approved=True, decided_by="a") is True
    # A second decision is refused.
    assert await store.resolve_approval(aid, approved=False, decided_by="b") is False
    row = await store.get_approval(aid)
    assert row is not None and row.status == "approved" and row.decided_by == "a"
    ex2 = await store.get_execution("e1")
    assert ex2 is not None and ex2.status == "running"


@pytest.mark.asyncio
async def test_resumed_run_pauses_again_and_shows_as_awaiting(reset_mock: str, tmp_path) -> None:
    """A real resume reaching the gate. Run #1 times out at the send (interrupted,
    nothing sent, the stale request expired). Run #2 resumes, pauses again, and —
    because resume resets the status to running — the paused run is visible as
    awaiting_approval to the session that decides. Approving it sends once."""
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'resume.db'}")
    await init_db(engine)
    sf = make_sessionmaker(engine)
    agent_store = MemoryStore(sf)
    human_store = MemoryStore(sf)

    # Run #1: no human → timeout at the send.
    async with BrowserExecutor(headless=True) as ex:
        rec1 = await _runtime(
            ScriptedProvider(_draft_then_send_script()), ex, agent_store,
            DbPollingGate(agent_store, poll_interval_s=0.05, timeout_s=0.3),
        ).run(await make_plan(build_t01(reset_mock)))
    assert rec1.reason == "approval_timeout"
    assert _state(reset_mock)["counts"]["sent"] == 0
    assert [a.status for a in await agent_store.list_approvals(rec1.execution_id)] == ["expired"]

    seen: dict[str, str] = {}

    async def human() -> None:
        for _ in range(200):
            pending = await human_store.list_pending_approvals()
            if pending:
                execution = await human_store.get_execution(pending[0].execution_id)
                seen["status"] = execution.status if execution else ""
                await human_store.resolve_approval(pending[0].id, approved=True, decided_by="r")
                return
            await asyncio.sleep(0.05)

    # Run #2: resume the same execution. The checkpoint restores the URL only, so
    # the resume script re-types before sending.
    resume_script = [
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "On it — ETA 15 minutes, Priya.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Send reply"}}),
        json.dumps({"kind": "done", "summary": "Reply sent on resume."}),
    ]
    try:
        async with BrowserExecutor(headless=True) as ex:
            runtime = _runtime(
                ScriptedProvider(resume_script), ex, agent_store,
                DbPollingGate(agent_store, poll_interval_s=0.05, timeout_s=10),
            )
            rec2, _ = await asyncio.gather(
                runtime.run(await make_plan(build_t01(reset_mock)),
                            resume_execution_id=rec1.execution_id),
                human(),
            )
        assert rec2.success, rec2.summary
        assert rec2.resumed_from_step is not None
        assert seen.get("status") == "awaiting_approval"  # visible as paused, not interrupted
        assert _state(reset_mock)["counts"]["sent"] == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_resume_expires_a_stale_pending_approval(store: MemoryStore) -> None:
    await store.start_execution(
        execution_id="e2", task_id="t", instruction="i", goals=[],
        start_url="http://x", provider="scripted", model="scripted",
    )
    aid = await store.create_approval(
        execution_id="e2", step_index=1, action_kind="click", action_json="{}",
        target_label="button 'Send reply'", reason="consequential", url="http://x", snapshot="",
    )
    await store.expire_pending_approvals("e2")
    row = await store.get_approval(aid)
    assert row is not None and row.status == "expired"
    assert await store.pending_approval("e2") is None
