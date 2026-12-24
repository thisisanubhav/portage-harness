"""Slice-gate tests. The runtime must drive a real browser against the mock,
one task end to end, under a deterministic scripted provider.
"""
from __future__ import annotations

import json
from urllib.request import urlopen

import pytest

from benchmarks.tasks.t01_draft_urgent_shipment import build as build_t01
from portage.executor import BrowserExecutor
from portage.planner import plan as make_plan
from portage.providers import ScriptedProvider
from portage.runtime import AgentRuntime, RuntimeConfig, parse_action
from portage.schemas.actions import Click, Done, Navigate

# ---------- parse_action unit tests (sync) ----------

def test_parse_action_clean_navigate() -> None:
    a, err = parse_action('{"kind": "navigate", "url": "http://x"}')
    assert err is None
    assert isinstance(a, Navigate)
    assert a.url == "http://x"


def test_parse_action_tolerates_code_fence() -> None:
    raw = "```json\n{\"kind\": \"done\", \"summary\": \"ok\"}\n```"
    a, err = parse_action(raw)
    assert err is None
    assert isinstance(a, Done)


def test_parse_action_tolerates_prose() -> None:
    raw = "Here is the action:\n{\"kind\": \"click\", \"target\": {\"role\": \"button\", \"name\": \"Save\"}}\nDone."
    a, err = parse_action(raw)
    assert err is None
    assert isinstance(a, Click)


def test_parse_action_rejects_invalid_shape() -> None:
    a, err = parse_action('{"kind": "sprint", "name": "x"}')
    assert a is None
    assert err and ("discriminator" in err.lower() or "sprint" in err.lower() or "tag" in err.lower())


def test_parse_action_rejects_empty() -> None:
    a, err = parse_action("")
    assert a is None
    assert err


# ---------- slice-gate: full run under ScriptedProvider ----------


@pytest.mark.asyncio
async def test_t01_passes_under_scripted(reset_mock: str) -> None:
    task = build_t01(reset_mock)

    script = [
        # Step 0: on /inbox — click the urgent ticket.
        json.dumps({
            "kind": "click",
            "target": {"role": "link", "name": "Shipments stuck"},
        }),
        # Step 1: on /inbox/tkt_01 — fill the draft.
        json.dumps({
            "kind": "type",
            "target": {"role": "textbox", "name": "Draft reply"},
            "text": "Hi Priya — we're on this now. Expect an all-clear within 15 minutes.",
            "clear": True,
        }),
        # Step 2: save the draft.
        json.dumps({
            "kind": "click",
            "target": {"role": "button", "name": "Save draft"},
        }),
        # Step 3: confirm we can see the save status, then declare done.
        json.dumps({
            "kind": "done",
            "summary": "Saved draft on tkt_01; page shows the 'Draft saved.' status.",
        }),
    ]
    provider = ScriptedProvider(script)

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider,
            executor=ex,
            config=RuntimeConfig(max_steps=10, screenshots=False),
        )
        plan = await make_plan(task)
        record = await runtime.run(plan)

    assert record.success, f"reason={record.reason} summary={record.summary}"
    assert record.reason == "done"
    assert len(record.steps) == 4

    # The LLM saw 4 messages; each turn should have preceded an executed action.
    assert len(provider.calls) == 4

    # Oracle check: every assertion the task declared must pass.
    with urlopen(reset_mock + "/__state", timeout=2) as r:
        state = json.load(r)
    for assertion in task.oracle:
        ok, detail = assertion.check(state)
        assert ok, f"oracle {assertion.name!r} failed: {detail}"

    # And the semantic-tier counter should dominate.
    assert record.tier_counts.get("role+name", 0) >= 3, record.tier_counts


@pytest.mark.asyncio
async def test_runtime_surfaces_invalid_action_and_recovers(reset_mock: str) -> None:
    """When the scripted LLM emits garbage, the runtime should NOT crash. It
    should record the parse failure and let the next scripted response correct."""
    task = build_t01(reset_mock)

    script = [
        "this is not json at all",  # parse failure
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({
            "kind": "type",
            "target": {"role": "textbox", "name": "Draft reply"},
            "text": "Working on it, ETA 15 minutes.",
            "clear": True,
        }),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        json.dumps({"kind": "done", "summary": "ok"}),
    ]
    provider = ScriptedProvider(script)

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(provider=provider, executor=ex, config=RuntimeConfig(max_steps=10))
        record = await runtime.run(await make_plan(task))

    assert record.success
    # First step must be the parse failure.
    assert record.steps[0].action is None
    assert record.steps[0].parse_error


@pytest.mark.asyncio
async def test_runtime_respects_max_steps(reset_mock: str) -> None:
    """A model that never calls done should hit max_steps and stop cleanly."""
    task = build_t01(reset_mock)
    # Infinite stream of screenshots — never done.
    def forever(_msgs):
        return json.dumps({"kind": "screenshot"})

    provider = ScriptedProvider(forever)
    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(provider=provider, executor=ex, config=RuntimeConfig(max_steps=3))
        record = await runtime.run(await make_plan(task))

    assert record.reason == "max_steps"
    assert not record.success
    assert len(record.steps) == 3


# ---------- planner ----------

@pytest.mark.asyncio
async def test_planner_falls_back_to_naive_without_provider() -> None:
    task = build_t01("http://127.0.0.1:9999")
    plan = await make_plan(task)
    assert plan.goals  # produced something
    assert plan.task is task
