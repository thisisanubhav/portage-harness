"""Memory + resume tests.

Proves the store round-trips executions/steps/checkpoints, and that a
runtime can resume from the last checkpoint without re-executing finished
work.
"""
from __future__ import annotations

import json
from urllib.request import urlopen

import pytest

from benchmarks.tasks.t01_draft_urgent_shipment import build as build_t01
from portage.db import init_db, make_engine, make_sessionmaker
from portage.executor import BrowserExecutor
from portage.memory import MemoryStore
from portage.planner import plan as make_plan
from portage.providers import ScriptedProvider
from portage.runtime import AgentRuntime, RuntimeConfig


@pytest.fixture
async def store(tmp_path):
    db_path = tmp_path / "test.db"
    engine = make_engine(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)
    sf = make_sessionmaker(engine)
    yield MemoryStore(sf)
    await engine.dispose()


def _fetch_state(base: str) -> dict:
    with urlopen(base + "/__state", timeout=2) as r:
        return json.load(r)


@pytest.mark.asyncio
async def test_store_persists_full_run(reset_mock: str, store: MemoryStore) -> None:
    task = build_t01(reset_mock)
    script = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "Hi Priya — ETA 15 minutes.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        json.dumps({"kind": "done", "summary": "Saved"}),
    ]
    provider = ScriptedProvider(script, model="scripted-v1")

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10),
            store=store,
        )
        record = await runtime.run(await make_plan(task))

    assert record.success

    # Round-trip: the execution should be queryable from the store.
    e = await store.get_execution(record.execution_id)
    assert e is not None
    assert e.status == "completed"
    assert e.success is True
    assert e.reason == "done"
    assert e.provider == "scripted"
    assert e.model == "scripted-v1"
    assert e.task_id == task.id

    steps = await store.list_steps(record.execution_id)
    # 4 scripted actions should have produced 4 persisted steps.
    assert len(steps) == 4
    assert steps[0].action_kind == "click"
    assert steps[1].action_kind == "type"
    assert steps[2].action_kind == "click"
    assert steps[3].action_kind == "done"

    # A checkpoint lands after each successful non-done step.
    cp = await store.latest_checkpoint(record.execution_id)
    assert cp is not None
    # The last checkpoint is after the "save draft" click.
    assert cp.step_index == 2


@pytest.mark.asyncio
async def test_resume_from_checkpoint_does_not_resend_save(reset_mock: str, store: MemoryStore) -> None:
    """Interrupt mid-run after the draft is saved, then resume.

    What this test actually proves (and what it does NOT):

    PROVES — the harness does not itself replay completed steps. Step indices
    continue from the checkpoint rather than restarting at 0, no prior step is
    re-dispatched to the browser, and the mock's draft count stays at 1.

    PROVES — the resumed agent is TOLD what already happened. The first prompt
    of the resumed run contains the prior actions and an explicit "already
    happened — do not repeat them" marker. This is the mechanism that keeps a
    real LLM from redoing consequential work; restoring the URL alone would
    not.

    Does NOT prove — that an arbitrary LLM will choose not to redo the work.
    That remains a model judgment. The harness's job is to make the prior
    actions unmissable in context, and that is what is asserted here.
    """
    task = build_t01(reset_mock)

    # Half 1: click, type, save. Deliberately exclude "done" so the loop hits
    # max_steps at 3. Store marks it interrupted after we call that explicitly.
    first_half = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "Hi Priya — ETA 15 minutes.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
    ]
    p1 = ScriptedProvider(first_half)
    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=p1, executor=ex,
            config=RuntimeConfig(max_steps=3),
            store=store,
        )
        rec1 = await runtime.run(await make_plan(task))
    assert not rec1.success  # ran out of steps before calling done
    assert rec1.reason == "max_steps"

    # Confirm the mutation DID land (critical for the resume semantics).
    assert _fetch_state(reset_mock)["counts"]["drafts"] == 1

    # Budget exits are automatically recorded as "interrupted" (not "failed"),
    # so resume can pick them up cleanly.
    interrupted = await store.get_execution(rec1.execution_id)
    assert interrupted.status == "interrupted"

    # Half 2: resume from the last checkpoint with a FRESH provider that only
    # emits one action — done. If the harness re-executed anything, this script
    # would run out before completing. It must succeed in one scripted step.
    p2 = ScriptedProvider([
        json.dumps({"kind": "done", "summary": "Draft was already saved; confirmed on page."}),
    ])
    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=p2, executor=ex,
            config=RuntimeConfig(max_steps=5),
            store=store,
        )
        rec2 = await runtime.run(await make_plan(task), resume_execution_id=rec1.execution_id)

    assert rec2.success, f"resumed run failed: reason={rec2.reason} summary={rec2.summary}"
    assert rec2.execution_id == rec1.execution_id
    assert rec2.resumed_from_step == 3  # step after the last checkpoint

    # Only one additional LLM call should have been needed in the second half.
    assert len(p2.calls) == 1

    # The resumed agent must have been TOLD what already happened. This is the
    # mechanism that prevents duplicate consequential work — assert on the
    # actual prompt the provider received, not just on the outcome.
    first_prompt = p2.calls[0][-1].content
    assert "already happened" in first_prompt.lower(), (
        "resumed prompt must flag prior actions as already done"
    )
    assert "Save draft" in first_prompt, (
        "resumed prompt must name the consequential action that already ran"
    )
    assert "after 3 prior steps" in first_prompt

    # Still exactly one draft — not two — proving nothing was re-dispatched.
    assert _fetch_state(reset_mock)["counts"]["drafts"] == 1

    # The persisted execution should now be completed; steps span both halves
    # with contiguous, non-repeating indices (no step was executed twice).
    final = await store.get_execution(rec1.execution_id)
    assert final.status == "completed"
    assert final.success is True
    steps = await store.list_steps(rec1.execution_id)
    # 3 from the first half + 1 (done) from the second.
    assert len(steps) == 4
    assert [s.index for s in steps] == [0, 1, 2, 3]
    # Exactly one "save draft" click across the whole execution.
    saves = [s for s in steps if s.action_kind == "click" and "Save draft" in (s.action_json or "")]
    assert len(saves) == 1


@pytest.mark.asyncio
async def test_list_executions_most_recent_first(reset_mock: str, store: MemoryStore) -> None:
    task = build_t01(reset_mock)
    for i in range(3):
        p = ScriptedProvider([
            json.dumps({"kind": "done", "summary": f"run {i}"}),
        ])
        async with BrowserExecutor(headless=True) as ex:
            runtime = AgentRuntime(
                provider=p, executor=ex,
                config=RuntimeConfig(max_steps=1),
                store=store,
            )
            await runtime.run(await make_plan(task))

    rows = await store.list_executions(limit=10)
    assert len(rows) == 3
    # Newest first
    assert rows[0].created_at >= rows[1].created_at >= rows[2].created_at


@pytest.mark.asyncio
async def test_resume_names_targets_beyond_the_verbatim_history_window(
    reset_mock: str, store: MemoryStore
) -> None:
    """Prior actions must stay identifiable past format_history's 6-entry window.

    format_history keeps only the last 6 entries verbatim and compresses older
    ones to their "short" line. If "short" omitted the accessible name, a
    resumed agent on a long task would see a wall of bare `click -> ok` and
    could not tell WHICH ticket it had already drafted — which is exactly the
    case where redoing consequential work does damage.

    This drives >6 steps before the interrupt so at least one consequential
    action falls OUTSIDE the verbatim window, then asserts its target name is
    still in the resumed prompt.
    """
    task = build_t01(reset_mock)

    # 8 actions, none of them `done`, so the run ends on max_steps. The early
    # ones (including the save-draft click) will be pushed out of the verbatim
    # window by the later no-op waits.
    first_half = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "Hi Priya — ETA 15 minutes.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        *[json.dumps({"kind": "wait", "ms": 1}) for _ in range(5)],
    ]
    p1 = ScriptedProvider(first_half)
    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=p1, executor=ex,
            config=RuntimeConfig(max_steps=len(first_half)),
            store=store,
        )
        rec1 = await runtime.run(await make_plan(task))
    assert rec1.reason == "max_steps"
    assert _fetch_state(reset_mock)["counts"]["drafts"] == 1

    steps = await store.list_steps(rec1.execution_id)
    assert len(steps) == 8
    # The save-draft click is step 2 of 8 — with 8 prior entries plus the
    # "resumed" marker, it is comfortably outside the last-6 verbatim window.

    p2 = ScriptedProvider([json.dumps({"kind": "done", "summary": "Already saved."})])
    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=p2, executor=ex,
            config=RuntimeConfig(max_steps=5),
            store=store,
        )
        rec2 = await runtime.run(await make_plan(task), resume_execution_id=rec1.execution_id)

    assert rec2.success
    first_prompt = p2.calls[0][-1].content

    # The compressed line for the save-draft click must still name its target.
    assert "Save draft" in first_prompt, (
        "a consequential action outside the verbatim window lost its target name"
    )
    assert "'Shipments stuck'" in first_prompt or "Shipments stuck" in first_prompt
    assert "already happened" in first_prompt.lower()
    # And still exactly one draft.
    assert _fetch_state(reset_mock)["counts"]["drafts"] == 1
