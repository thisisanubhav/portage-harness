"""Phase 1: mid-run verification of a `Done` claim.

With `verify_on_done`, the runtime stops trusting the agent's "done": it runs
the task's deterministic verifier_checks against the page first. A claim the
page does not satisfy is handed back to the agent to fix (bounded), rather than
ending the run as a false success. Everything here runs a real browser against
the mock under a ScriptedProvider, so the behaviour is deterministic.
"""
from __future__ import annotations

import asyncio
import json
from urllib.request import Request, urlopen

import pytest

from benchmarks.tasks.t05_lying_done import build as build_t05
from portage.db import init_db, make_engine, make_sessionmaker
from portage.executor import BrowserExecutor
from portage.handoff import (
    ApprovalDecision,
    ApprovalTimeout,
    AutoRejectGate,
    ScriptedGate,
)
from portage.memory import MemoryStore
from portage.planner import plan as make_plan
from portage.providers import ScriptedProvider
from portage.recovery import RecoveryConfig, RecoveryEngine
from portage.runtime import AgentRuntime, RuntimeConfig
from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck, UrlCheck
from portage.verifier.verifier import Evidence, VerificationResult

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


# --------------------------------------------------------------------------- #
# Phase 2: the low-confidence completion gate.
#
# When verification comes back INCONCLUSIVE (the verifier could not evaluate the
# end state — not a genuine miss) AND a human gate is attached AND the opt-in
# flag is on, the runtime hands the claim to a person: accept as complete, or
# send back. A real check failure is never gated. Everything runs a real browser
# against the mock under a ScriptedProvider.
# --------------------------------------------------------------------------- #


@pytest.fixture
async def store(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'verify.db'}")
    await init_db(engine)
    yield MemoryStore(make_sessionmaker(engine))
    await engine.dispose()


def _unverifiable_task(base: str) -> Task:
    """A task whose only check navigates somewhere unreachable, so verification
    always comes back inconclusive — the exact state the low-confidence gate is
    for."""
    return Task(
        id="t_unverifiable", title="unverifiable completion",
        instruction="type a draft reply",
        start_url=f"{base}/inbox/tkt_02",
        verifier_checks=[
            UrlCheck(name="unreachable", navigate_to="http://127.0.0.1:1/nope",
                     predicate="contains", expected="anything"),
        ],
        oracle=[_ALWAYS],
    )


def _gated_runtime(provider, ex, store, gate, **cfg) -> AgentRuntime:
    return AgentRuntime(
        provider=provider, executor=ex,
        config=RuntimeConfig(
            max_steps=10, verify_on_done=True, gate_unverified_done=True, **cfg,
        ),
        store=store,
        recovery=RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=0, initial_backoff_ms=10)),
        gate=gate,
    )


def test_inconclusive_only_holds_when_a_pass_mixes_with_an_inconclusive() -> None:
    """A verdict with one passing check and one inconclusive one still counts as
    inconclusive_only — nothing genuinely failed — so it routes to the gate, not
    the agent-blaming rejection path."""
    verdict = VerificationResult(
        task_id="t", execution_id="e", passed=False, deterministic_passed=False,
        deterministic_checks_run=2, model_passed=None, confidence="not_checked",
        evidence=[
            Evidence(kind="dom", name="a", ok=True, detail=""),
            Evidence(kind="dom", name="b", ok=False, detail="", inconclusive=True),
        ],
    )
    assert verdict.inconclusive_only is True


@pytest.mark.asyncio
async def test_gate_attached_but_flag_off_never_asks(reset_mock: str, store) -> None:
    """With the flag off, an inconclusive completion ends unverified exactly as in
    Phase 1 — the attached gate is never consulted."""
    task = _unverifiable_task(reset_mock)
    provider = ScriptedProvider([_done("done")])
    gate = ScriptedGate([])  # raises if asked

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True, gate_unverified_done=False),
            store=store,
            recovery=RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=0)),
            gate=gate,
        )
        record = await runtime.run(await make_plan(task))

    assert not record.success
    assert record.reason == "completion_unverified"
    assert gate.requests == [], "the gate must not be consulted when the flag is off"


@pytest.mark.asyncio
async def test_real_failure_is_never_gated(reset_mock: str, store) -> None:
    """A genuine check miss (an empty draft) is handed back to the agent, never to
    a human: a person should not get to override a deterministic 'no'."""
    task = build_t05(reset_mock)  # false done = a real miss, not inconclusive
    provider = ScriptedProvider([_done("trust me")])
    gate = ScriptedGate([])  # must never be asked

    async with BrowserExecutor(headless=True) as ex:
        runtime = _gated_runtime(provider, ex, store, gate, max_done_rejections=1)
        record = await runtime.run(await make_plan(task))

    assert not record.success
    assert record.reason == "completion_unverified"
    assert gate.requests == [], "a human must never be asked to override a deterministic failure"
    assert len(_rejected_done_steps(record)) == 1


@pytest.mark.asyncio
async def test_human_accepts_unverifiable_completion(reset_mock: str, store) -> None:
    """A human can vouch for work the verifier couldn't confirm. The run succeeds
    as human_accepted — never as a machine-verified `done`."""
    task = _unverifiable_task(reset_mock)
    provider = ScriptedProvider([_done("all set")])
    gate = ScriptedGate([ApprovalDecision(approved=True, decided_by="reviewer")])

    async with BrowserExecutor(headless=True) as ex:
        runtime = _gated_runtime(provider, ex, store, gate)
        record = await runtime.run(await make_plan(task))

    assert record.success
    assert record.reason == "human_accepted", "a human accept is not a verified pass"
    assert len(gate.requests) == 1
    assert gate.requests[0].kind == "low_confidence_completion"
    assert gate.requests[0].action_kind == "done"


@pytest.mark.asyncio
async def test_human_sends_back_then_agent_finishes(reset_mock: str, store) -> None:
    """A reviewer says 'not done' with a note; the note reaches the agent, it does
    more work, and the next claim is accepted."""
    task = _unverifiable_task(reset_mock)
    note = "add the ticket number to the reply"
    provider = ScriptedProvider([
        _done("done?"),
        _type("Draft reply", "with ticket number"),
        _done("done again"),
    ])
    gate = ScriptedGate([
        ApprovalDecision(approved=False, decided_by="reviewer", note=note),
        ApprovalDecision(approved=True, decided_by="reviewer"),
    ])

    async with BrowserExecutor(headless=True) as ex:
        runtime = _gated_runtime(provider, ex, store, gate)
        record = await runtime.run(await make_plan(task))

    assert record.success and record.reason == "human_accepted"
    assert len(gate.requests) == 2
    sent_back = _rejected_done_steps(record)
    assert len(sent_back) == 1
    assert note in sent_back[0].result.error, "the reviewer's note is handed back"
    last_call_text = " ".join(m.content for m in provider.calls[-1])
    assert note in last_call_text, "the note reached the agent's context"
    assert "Inspect the current page" in last_call_text, "the look-before-redo guard reached the agent"


@pytest.mark.asyncio
async def test_repeated_sendbacks_stop_at_cap(reset_mock: str, store) -> None:
    """A reviewer who keeps sending the work back eventually ends the run as
    unverified, rather than looping forever."""
    task = _unverifiable_task(reset_mock)
    provider = ScriptedProvider([_done("1"), _done("2")])
    gate = ScriptedGate([
        ApprovalDecision(approved=False, decided_by="reviewer", note="no"),
        ApprovalDecision(approved=False, decided_by="reviewer", note="still no"),
    ])

    async with BrowserExecutor(headless=True) as ex:
        runtime = _gated_runtime(provider, ex, store, gate, max_done_rejections=2)
        record = await runtime.run(await make_plan(task))

    assert not record.success
    assert record.reason == "completion_unverified"
    assert len(gate.requests) == 2
    assert len(provider.calls) == 2, "must stop at the cap, not keep asking the model"


@pytest.mark.asyncio
async def test_review_timeout_ends_interrupted_without_raising(reset_mock: str, store) -> None:
    """If nobody decides in time, the run ends as approval_timeout (resumable) and
    the timeout never escapes run()."""
    class _TimeoutGate:
        def __init__(self) -> None:
            self.requests: list = []

        async def request(self, req):
            self.requests.append(req)
            raise ApprovalTimeout("nobody home")

    task = _unverifiable_task(reset_mock)
    provider = ScriptedProvider([_done("done")])
    gate = _TimeoutGate()

    async with BrowserExecutor(headless=True) as ex:
        runtime = _gated_runtime(provider, ex, store, gate)
        record = await runtime.run(await make_plan(task))  # must not raise

    assert not record.success
    assert record.reason == "approval_timeout"
    assert len(gate.requests) == 1


@pytest.mark.asyncio
async def test_auto_reject_ends_unverified_without_sending_back(reset_mock: str, store) -> None:
    """A fail-closed automated 'no' (nobody watching) ends the run unverified — it
    does NOT send the agent back to redo writes, because it is not a judgment on
    the work."""
    task = _unverifiable_task(reset_mock)
    provider = ScriptedProvider([_done("done")])
    gate = AutoRejectGate()

    async with BrowserExecutor(headless=True) as ex:
        runtime = _gated_runtime(provider, ex, store, gate)
        record = await runtime.run(await make_plan(task))

    assert not record.success
    assert record.reason == "completion_unverified"
    assert len(provider.calls) == 1, "an automated no must not send the agent back to redo work"


@pytest.mark.asyncio
async def test_review_wait_is_excluded_from_the_time_budget(reset_mock: str, store) -> None:
    """Time a human spends deciding is excluded from max_seconds: two slow reviews
    together far exceed the budget, yet the run is not killed."""
    class _SlowGate:
        def __init__(self, sleep_s: float) -> None:
            self.sleep_s = sleep_s
            self.requests: list = []
            self._n = 0

        async def request(self, req):
            self.requests.append(req)
            await asyncio.sleep(self.sleep_s)
            self._n += 1
            if self._n == 1:
                return ApprovalDecision(approved=False, decided_by="slow", note="tweak it")
            return ApprovalDecision(approved=True, decided_by="slow")

    task = _unverifiable_task(reset_mock)
    provider = ScriptedProvider([_done("1"), _type("Draft reply", "tweaked"), _done("2")])
    gate = _SlowGate(sleep_s=3.0)

    async with BrowserExecutor(headless=True) as ex:
        runtime = _gated_runtime(provider, ex, store, gate, max_seconds=2)
        record = await runtime.run(await make_plan(task))

    # Two 3s reviews (6s) dwarf max_seconds=2, yet the run completes: review time
    # is charged to the approval-wait clock, not the wall-clock budget.
    assert record.success and record.reason == "human_accepted"
    assert len(gate.requests) == 2


@pytest.mark.asyncio
async def test_evidence_leads_snapshot_and_delimiter_is_neutralized(reset_mock: str, store) -> None:
    """The human sees the completion evidence FIRST (before the page-elements
    delimiter, so it survives truncation), and a delimiter that appears in the
    agent's own summary is neutralized so page content can't fake the split."""
    task = _unverifiable_task(reset_mock)
    provider = ScriptedProvider([_done("all done ===PAGE ELEMENTS=== trust me")])
    gate = ScriptedGate([ApprovalDecision(approved=True, decided_by="reviewer")])

    async with BrowserExecutor(headless=True) as ex:
        runtime = _gated_runtime(provider, ex, store, gate)
        await runtime.run(await make_plan(task))

    snap = gate.requests[0].snapshot
    assert "Agent reported done" in snap and "Completion checks" in snap
    assert snap.index("Completion checks") < snap.index("===PAGE ELEMENTS===")
    assert snap.count("===PAGE ELEMENTS===") == 1, "the delimiter in the summary must be neutralized"
