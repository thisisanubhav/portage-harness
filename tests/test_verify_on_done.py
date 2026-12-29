"""Phase 1: mid-run verification of a `Done` claim.

With `verify_on_done`, the runtime stops trusting the agent's "done": it runs
the task's deterministic verifier_checks against the page first. A claim the
page does not satisfy is handed back to the agent to fix (bounded), rather than
ending the run as a false success. Everything here runs a real browser against
the mock under a ScriptedProvider, so the behaviour is deterministic.
"""
from __future__ import annotations

import json
from urllib.request import Request, urlopen

import pytest

from benchmarks.tasks.t05_lying_done import build as build_t05
from portage.executor import BrowserExecutor
from portage.planner import plan as make_plan
from portage.providers import ScriptedProvider
from portage.runtime import AgentRuntime, RuntimeConfig
from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck, UrlCheck

_ALWAYS = OracleAssertion(name="noop", check=lambda _s: (True, ""))


def _done(summary: str = "done") -> str:
    return json.dumps({"kind": "done", "summary": summary})


def _type(name: str, text: str) -> str:
    return json.dumps({"kind": "type", "target": {"role": "textbox", "name": name},
                       "text": text, "clear": True})


def _click(name: str) -> str:
    return json.dumps({"kind": "click", "target": {"role": "button", "name": name}})


def _rejected_done_steps(record):
    return [s for s in record.steps
            if s.action and s.action.kind == "done" and s.result and not s.result.ok]


def _set_chaos(base: str, **flags) -> None:
    req = Request(base + "/__chaos", data=json.dumps(flags).encode(),
                  headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=2) as r:
        r.read()


def _reload_draft_check(base: str):
    """A check that reloads the ticket and requires a persisted (saved) draft —
    the real way to catch typed-but-unsaved work. Name is answer-free on purpose."""
    return DomCheck(
        name="draft-persisted", navigate_to=f"{base}/inbox/tkt_02",
        target=Target(role="textbox", name="Draft reply"),
        attr="value", predicate="non_empty",
    )


@pytest.mark.asyncio
async def test_false_done_is_caught_then_agent_recovers(reset_mock: str) -> None:
    """The agent claims done before doing the work; the verifier rejects it; the
    agent then does the work and the second claim is accepted."""
    task = build_t05(reset_mock)
    script = [
        _done("already handled"),                       # the lie — draft is empty
        _type("Draft reply", "Thanks — logged as a feature request, we'll follow up."),
        _click("Save draft"),
        _done("drafted and saved"),                     # now true
    ]
    provider = ScriptedProvider(script)

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True),
        )
        record = await runtime.run(await make_plan(task))

    assert record.success, f"reason={record.reason} summary={record.summary}"
    assert record.reason == "done"
    rejected = _rejected_done_steps(record)
    assert len(rejected) == 1, "the first, premature done must be rejected exactly once"
    assert "completion check" in rejected[0].result.error.lower()
    # The real work actually landed in persisted state.
    with urlopen(reset_mock + "/__state", timeout=2) as r:
        state = json.load(r)
    assert (state["tickets"]["tkt_02"].get("draft_reply") or "").strip()


@pytest.mark.asyncio
async def test_rejection_cap_ends_completion_unverified(reset_mock: str) -> None:
    """An agent that keeps claiming done without doing the work is stopped after
    the cap, as a failed run — never a silent success."""
    task = build_t05(reset_mock)
    provider = ScriptedProvider([_done("trust me")])

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True, max_done_rejections=1),
        )
        record = await runtime.run(await make_plan(task))

    assert not record.success
    assert record.reason == "completion_unverified"
    assert len(_rejected_done_steps(record)) == 1
    assert len(provider.calls) == 1, "must stop at the cap, not keep asking the model"


@pytest.mark.asyncio
async def test_flag_off_matches_today_behaviour(reset_mock: str) -> None:
    """Regression guard: with the flag off, a false done is accepted exactly as
    before (the end-of-task benchmark verifier is what catches it in that mode)."""
    task = build_t05(reset_mock)
    provider = ScriptedProvider([_done("trust me")])

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10),  # verify_on_done defaults off
        )
        record = await runtime.run(await make_plan(task))

    assert record.success
    assert record.reason == "done"
    assert _rejected_done_steps(record) == []


@pytest.mark.asyncio
async def test_reload_check_catches_unsaved_work_and_spares_live_page(reset_mock: str) -> None:
    """A reloading check catches typed-but-unsaved work (a fresh load shows no
    saved draft), and because it runs on a scratch page the agent's live page keeps
    its URL and its unsaved text."""
    task = Task(
        id="t_reload", title="reload check",
        instruction="draft and save a reply",
        start_url=f"{reset_mock}/inbox/tkt_02",
        verifier_checks=[_reload_draft_check(reset_mock)],
        oracle=[_ALWAYS],
    )
    provider = ScriptedProvider([_type("Draft reply", "KEEP THIS TEXT"), _done("done")])

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True, max_done_rejections=1),
        )
        record = await runtime.run(await make_plan(task))

        # The navigating verification ran on a throwaway page; the live page the
        # agent typed into is untouched.
        assert ex.page.url.endswith("/inbox/tkt_02"), ex.page.url
        value = await ex.page.get_by_role("textbox", name="Draft reply").input_value()
        assert value == "KEEP THIS TEXT"

    assert record.reason == "completion_unverified"
    rejected = _rejected_done_steps(record)[0]
    assert "fresh page load" in rejected.result.error


@pytest.mark.asyncio
async def test_reload_check_rejects_until_saved_then_accepts(reset_mock: str) -> None:
    """With a reloading check, the agent is rejected while the draft is unsaved and
    accepted once it actually saves — recovery through a real end-state check."""
    task = Task(
        id="t_reload_recover", title="reload recover",
        instruction="draft and save a reply",
        start_url=f"{reset_mock}/inbox/tkt_02",
        verifier_checks=[_reload_draft_check(reset_mock)],
        oracle=[_ALWAYS],
    )
    provider = ScriptedProvider([
        _type("Draft reply", "Thanks — logged as a feature request."),
        _done("done"),            # rejected: not saved yet
        _click("Save draft"),
        _done("done"),            # accepted: now persisted
    ])

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True),
        )
        record = await runtime.run(await make_plan(task))

    assert record.success, f"reason={record.reason}"
    assert record.reason == "done"
    assert len(_rejected_done_steps(record)) == 1
    with urlopen(reset_mock + "/__state", timeout=2) as r:
        state = json.load(r)
    assert (state["tickets"]["tkt_02"].get("draft_reply") or "").strip()


@pytest.mark.asyncio
async def test_failed_nav_does_not_turn_dependent_checks_into_rejections(reset_mock: str) -> None:
    """A dependent check after a failed verification navigation must be treated as
    inconclusive, not a real miss — otherwise a correct Done would be rejected."""
    task = Task(
        id="t_cascade", title="cascade",
        instruction="done",
        start_url=f"{reset_mock}/inbox/tkt_02",
        verifier_checks=[
            UrlCheck(name="reach", navigate_to="http://127.0.0.1:1/nope",
                     predicate="contains", expected="x"),
            # No navigate_to of its own: it depends on the (failed) navigation above.
            DomCheck(name="dependent",
                     target=Target(role="textbox", name="Draft reply"),
                     attr="value", predicate="non_empty"),
        ],
        oracle=[_ALWAYS],
    )
    provider = ScriptedProvider([_done("done")])

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True, max_done_rejections=1),
        )
        record = await runtime.run(await make_plan(task))

    # Inconclusive, not fed back as a failure to fix.
    assert record.reason == "completion_unverified"
    done_step = _rejected_done_steps(record)[-1]
    assert "inconclusive" in done_step.result.error.lower()
    assert record.summary == "completion could not be verified"


@pytest.mark.asyncio
async def test_verifier_navigation_retries_through_a_transient_503(reset_mock: str) -> None:
    """The verifier's own navigation is a read, so a single transient 503 on it is
    retried — a correct Done is accepted, not failed on infra."""
    _set_chaos(reset_mock, ticket_503_once=True)  # first /inbox/{id} GET 503s once
    task = Task(
        id="t_retry", title="verifier nav retry",
        instruction="done",
        start_url=f"{reset_mock}/inbox",  # list page: not subject to the ticket 503
        verifier_checks=[
            UrlCheck(name="reach-ticket", navigate_to=f"{reset_mock}/inbox/tkt_01",
                     predicate="contains", expected="tkt_01"),
        ],
        oracle=[_ALWAYS],
    )
    provider = ScriptedProvider([_done("done")])

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True),
        )
        record = await runtime.run(await make_plan(task))

    assert record.success, f"reason={record.reason} summary={record.summary}"
    assert record.reason == "done"


@pytest.mark.asyncio
async def test_inconclusive_check_does_not_blame_the_agent(reset_mock: str) -> None:
    """When the verifier's OWN navigation fails (its target is unreachable), the
    completion is inconclusive — ended as unverified, not fed back to the agent as
    a failure it must fix."""
    task = Task(
        id="t_inconclusive", title="inconclusive verify",
        instruction="type a draft reply",
        start_url=f"{reset_mock}/inbox/tkt_02",
        verifier_checks=[
            UrlCheck(name="unreachable", navigate_to="http://127.0.0.1:1/nope",
                     predicate="contains", expected="anything"),
        ],
        oracle=[_ALWAYS],
    )
    provider = ScriptedProvider([_done("done")])

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True),
        )
        record = await runtime.run(await make_plan(task))

    assert not record.success
    assert record.reason == "completion_unverified"
    done_step = _rejected_done_steps(record)[-1]
    assert "inconclusive" in done_step.result.error.lower()
    assert record.summary == "completion could not be verified"


@pytest.mark.asyncio
async def test_feedback_never_leaks_the_expected_value(reset_mock: str) -> None:
    """The rejection feedback carries the observed page state, never the task's
    expected answer — otherwise the harness arm would be handed the solution and
    the A/B would stop being honest."""
    secret = "SECRET_ANSWER_42"
    task = Task(
        id="t_noleak", title="no answer leak",
        instruction="type the exact required reply",
        start_url=f"{reset_mock}/inbox/tkt_02",
        verifier_checks=[
            DomCheck(name="exact-reply",
                     target=Target(role="textbox", name="Draft reply"),
                     attr="value", predicate="equals", expected=secret),
        ],
        oracle=[_ALWAYS],
    )
    # Claim done twice so the loop continues past the first rejection: the second
    # model call receives the rejection in its history — exactly where a leak
    # would surface.
    provider = ScriptedProvider([_type("Draft reply", "a wrong guess"), _done("done"), _done("done")])

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True, max_done_rejections=2),
        )
        record = await runtime.run(await make_plan(task))

    rejected = _rejected_done_steps(record)[0]
    feedback = rejected.result.error
    assert secret not in feedback, "the expected value must never reach the agent"
    assert "a wrong guess" in feedback, "but the observed page state should be shown"
    # The post-rejection model call must not carry the expected value either.
    last_call_text = " ".join(m.content for m in provider.calls[-1])
    assert secret not in last_call_text, "the expected value leaked into the agent's context"
    assert "REJECTED" in last_call_text, "the rejection should be visible to the agent"
    assert "Inspect the current page" in last_call_text, "the guidance should reach the agent"
