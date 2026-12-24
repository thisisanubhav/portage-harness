"""The headline demo.

Runs t09 — triage the top 3 inbox tickets, save a referenced draft on each,
then create a follow-up calendar event for each — end to end against the
real mock. Mid-run we flip selector_drift on. A CSS-coupled agent would
break; this harness keeps going because every target is role + name.

The same scripted driver also runs WITHOUT the harness guardrails (bare
executor, no recovery, no verifier) as the baseline comparison in Phase 11.
Here we just prove the harness case.
"""
from __future__ import annotations

import json
from urllib.request import Request, urlopen

import pytest

from benchmarks.tasks.t09_cross_app_followup import build as build_t09
from portage.executor import BrowserExecutor
from portage.planner import plan as make_plan
from portage.policy import PolicyConfig
from portage.providers import ScriptedProvider
from portage.recovery import RecoveryConfig, RecoveryEngine
from portage.runtime import AgentRuntime, RuntimeConfig
from portage.verifier import verify


def _set_chaos(base: str, **flags) -> None:
    body = json.dumps(flags).encode()
    req = Request(base + "/__chaos", data=body, method="POST",
                  headers={"content-type": "application/json"})
    with urlopen(req, timeout=2):
        pass


def _fetch_state(base: str) -> dict:
    with urlopen(base + "/__state", timeout=2) as r:
        return json.load(r)


class _DemoDriver:
    """State-machine provider that plays the demo in 8 steps per ticket.

    Step order per ticket:
      0. navigate /inbox/<tid>
      1. type draft text into the Draft reply textbox
      2. click Save draft
      3. navigate /calendar
      4. type title into Event title
      5. type attendee into Attendee email
      6. type date into Event date
      7. click Create event

    After all three tickets, emits a "done" action.

    `fire_chaos_at` lets the test flip selector_drift on at a specified
    global step index to prove the semantic path holds.
    """

    def __init__(self, base: str, *, mock_base: str, fire_chaos_at: int | None = None) -> None:
        self.base = base
        self.mock_base = mock_base
        self.i = 0
        self.fire_chaos_at = fire_chaos_at
        self.chaos_fired = False
        self.calls = 0
        self.tickets = (
            (
                "tkt_01", "priya@northwind.test",
                "Hi Priya — we're actively working the shipment outage at Northwind. ETA 15 min.",
                "Follow-up: Northwind shipments outage",
            ),
            (
                "tkt_03", "marcus@helix-bio.test",
                "Hi Marcus — we've opened an incident on the REDCap sync at Helix. Restore ETA 30 min; we'll keep you posted.",
                "Follow-up: Helix REDCap sync",
            ),
            (
                "tkt_04", "alex@drift-labs.test",
                "Hi Alex — your Drift Labs plan tier was out of date. Fixed on our side. Please retry and let us know if 429s persist.",
                "Follow-up: Drift Labs rate limits",
            ),
        )

    def __call__(self, _msgs) -> str:
        self.calls += 1
        if self.fire_chaos_at is not None and not self.chaos_fired and self.i >= self.fire_chaos_at:
            _set_chaos(self.mock_base, selector_drift=True)
            self.chaos_fired = True

        if self.i >= 3 * 8:
            self.i += 1
            return json.dumps({"kind": "done", "summary": "3 drafts saved, 3 follow-up events created."})

        t_idx, sub = divmod(self.i, 8)
        tid, email, draft, title = self.tickets[t_idx]
        self.i += 1

        match sub:
            case 0:
                return json.dumps({"kind": "navigate", "url": f"{self.mock_base}/inbox/{tid}"})
            case 1:
                return json.dumps({
                    "kind": "type",
                    "target": {"role": "textbox", "name": "Draft reply"},
                    "text": draft, "clear": True,
                })
            case 2:
                return json.dumps({
                    "kind": "click",
                    "target": {"role": "button", "name": "Save draft"},
                })
            case 3:
                return json.dumps({"kind": "navigate", "url": f"{self.mock_base}/calendar"})
            case 4:
                return json.dumps({
                    "kind": "type",
                    "target": {"role": "textbox", "name": "Event title"},
                    "text": title, "clear": True,
                })
            case 5:
                return json.dumps({
                    "kind": "type",
                    "target": {"role": "textbox", "name": "Attendee email"},
                    "text": email, "clear": True,
                })
            case 6:
                return json.dumps({
                    "kind": "type",
                    "target": {"role": "textbox", "name": "Event date"},
                    "text": "2026-12-29", "clear": True,
                })
            case 7:
                return json.dumps({
                    "kind": "click",
                    "target": {"role": "button", "name": "Create event"},
                })
            case _:
                return json.dumps({"kind": "done", "summary": "ok"})


@pytest.mark.asyncio
async def test_demo_passes_clean_run(reset_mock: str) -> None:
    task = build_t09(reset_mock)
    driver = _DemoDriver(reset_mock, mock_base=reset_mock)
    provider = ScriptedProvider(driver)

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=40),
        )
        record = await runtime.run(await make_plan(task))
        assert record.success, f"reason={record.reason} summary={record.summary}"

        v = await verify(
            executor=ex, task_id=task.id, execution_id=record.execution_id,
            checks=task.verifier_checks,
        )

    # 3 tickets x 8 sub-steps + 1 done = 25 LLM calls.
    assert driver.calls == 25
    assert v.deterministic_passed

    state = _fetch_state(reset_mock)
    for assertion in task.oracle:
        ok, detail = assertion.check(state)
        assert ok, f"{assertion.name!r} failed: {detail}"

    # Semantic path dominates.
    assert record.tier_counts.get("role+name", 0) >= 15, record.tier_counts


@pytest.mark.asyncio
async def test_demo_survives_mid_run_selector_drift(reset_mock: str) -> None:
    """Flip selector_drift on after the first ticket's draft is saved
    (global step 2 is 'Save draft' on tkt_01; fire chaos just after, at step 3).
    From ticket 2 onwards, the Save Draft button's CSS id has churned —
    the semantic path must still resolve by role + name."""
    task = build_t09(reset_mock)
    driver = _DemoDriver(reset_mock, mock_base=reset_mock, fire_chaos_at=3)
    provider = ScriptedProvider(driver)

    async with BrowserExecutor(headless=True) as ex:
        recovery = RecoveryEngine(
            ex, RecoveryConfig(max_retries_per_step=1, initial_backoff_ms=50, policy=PolicyConfig()),
        )
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=40),
            recovery=recovery,
        )
        record = await runtime.run(await make_plan(task))
        assert record.success, f"reason={record.reason} summary={record.summary}"

        # Confirm chaos actually fired during the run.
        assert driver.chaos_fired, "chaos should have fired mid-run"

        v = await verify(
            executor=ex, task_id=task.id, execution_id=record.execution_id,
            checks=task.verifier_checks,
        )

    assert v.deterministic_passed
    state = _fetch_state(reset_mock)
    for assertion in task.oracle:
        ok, detail = assertion.check(state)
        assert ok, f"{assertion.name!r} failed under chaos: {detail}"


@pytest.mark.asyncio
async def test_baseline_without_harness_breaks_the_same_scenario_under_chaos(
    reset_mock: str,
) -> None:
    """Baseline = bare executor driving CSS targets, no recovery, no verifier.
    With selector_drift on, this MUST fail — otherwise the harness comparison
    is pointless. We explicitly use CSS targets for the Save draft click to
    simulate a non-semantic agent."""
    _set_chaos(reset_mock, selector_drift=True)

    # Baseline "agent" — fixed sequence of actions with CSS selectors on the
    # consequential button. Mirrors a naive automation that treats role+name
    # as optional.
    from portage.schemas.actions import Click, Navigate, Target, Type

    async with BrowserExecutor(headless=True) as ex:
        await ex.step(Navigate(url=f"{reset_mock}/inbox/tkt_01"))
        await ex.step(Type(
            target=Target(role="textbox", name="Draft reply"),
            text="Hi Priya — ETA 15 min.", clear=True,
        ))
        # This is the baseline's failure mode: CSS id. Selector drift renamed it.
        r = await ex.step(Click(target=Target(css="#btn-save-draft")))
        assert not r.ok, "baseline should break under selector drift"

    # And no draft should have been saved.
    assert _fetch_state(reset_mock)["counts"]["drafts"] == 0
