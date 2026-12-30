"""A stale read is inconclusive, never a failed write.

The scenario this guards: the agent saves a draft, the write commits
server-side, but the read-back is briefly stale (replica lag, eventual
consistency). The page says "no draft". Without a settle window the verifier
calls that a real miss, hands the claim back, and the agent writes a *second*
time. That is the duplicate-write bug, arrived at from the read side.

The rule being asserted: uncertainty must trigger another observation, not
another mutation. So when every read inside the window comes back empty, the
verdict is `inconclusive` and the run ends unverified, with exactly one write
on the server.

Write counts and event counts are read from `/__state` here because this is a
test. The verifier itself never reads it, and nothing in these assertions runs
inside the harness.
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
from portage.verifier.checks import DomCheck

_TICKET = "tkt_02"
_DRAFT = "Thanks, logged as a feature request, we'll follow up."


def _done(summary: str = "done") -> str:
    return json.dumps({"kind": "done", "summary": summary})


def _type(name: str, text: str) -> str:
    return json.dumps({"kind": "type", "target": {"role": "textbox", "name": name},
                       "text": text, "clear": True})


def _click(name: str) -> str:
    return json.dumps({"kind": "click", "target": {"role": "button", "name": name}})


def _set_chaos(base: str, **flags) -> None:
    req = Request(base + "/__chaos", data=json.dumps(flags).encode(),
                  headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=2) as r:
        r.read()


def _server_state(base: str) -> dict:
    with urlopen(base + "/__state", timeout=2) as r:
        return json.load(r)


def _settling_draft_check(base: str, *, settle_ms: int) -> DomCheck:
    """The t11-style reload check, with a settle window switched on."""
    return DomCheck(
        name="draft-persisted", navigate_to=f"{base}/inbox/{_TICKET}",
        target=Target(role="textbox", name="Draft reply"),
        attr="value", predicate="non_empty",
        settle_ms=settle_ms, poll_interval_ms=50,
    )


def _write_once_then_offer_more() -> list[str]:
    """Save once and claim done, then stand ready to save AGAIN.

    The extra steps are the trap. If the harness treats the stale read as a real
    miss it hands the claim back, the agent takes this second write, and the
    "exactly one write" assertion fails. Scripting only one write would let the
    test pass for the wrong reason.
    """
    return [
        _type("Draft reply", _DRAFT),
        _click("Save draft"),
        _done("drafted and saved"),
        _type("Draft reply", _DRAFT),
        _click("Save draft"),
        _done("drafted and saved, again"),
    ]


@pytest.mark.asyncio
async def test_draft_visible_inside_the_window_passes(reset_mock: str) -> None:
    """The write lands and the read catches up mid-window, so the claim is
    accepted on the first `Done`, with one write and one draft."""
    _set_chaos(reset_mock, draft_read_stale_ms=400)
    task = build_t05(reset_mock)
    task.verifier_checks = [_settling_draft_check(reset_mock, settle_ms=4000)]

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=ScriptedProvider(_write_once_then_offer_more()), executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True),
        )
        record = await runtime.run(await make_plan(task))

    assert record.success, f"reason={record.reason} summary={record.summary}"
    assert record.reason == "done"

    state = _server_state(reset_mock)
    assert state["draft_write_attempts"].get(_TICKET) == 1, (
        "the settle window must re-read, never re-write"
    )
    assert state["counts"]["drafts"] == 1
    assert (state["tickets"][_TICKET].get("draft_reply") or "").strip() == _DRAFT


@pytest.mark.asyncio
async def test_reads_empty_until_deadline_stay_unknown(reset_mock: str) -> None:
    """Every read in the window comes back empty. The result must be unknown,
    not failed, and above all must not provoke a second write."""
    # Stale far longer than the window, so the draft is never visible in time.
    _set_chaos(reset_mock, draft_read_stale_ms=30_000)
    task = build_t05(reset_mock)
    task.verifier_checks = [_settling_draft_check(reset_mock, settle_ms=300)]

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=ScriptedProvider(_write_once_then_offer_more()), executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True),
        )
        record = await runtime.run(await make_plan(task))

    # Unknown, not failed: the run does not claim success, and does not blame
    # the agent for work it actually did.
    assert not record.success
    assert record.reason == "completion_unverified", (
        f"a stale read must end unverified, not as a miss (got {record.reason!r})"
    )

    state = _server_state(reset_mock)
    assert state["draft_write_attempts"].get(_TICKET) == 1, (
        "an inconclusive read must not be handed back to the agent as a miss; "
        "doing so makes it write a second time"
    )
    assert state["counts"]["drafts"] == 1, "exactly one draft on the server"
    # The write really did land, which is the whole point: the harness was
    # wrong to be uncertain, and was right not to act on that uncertainty.
    assert (state["tickets"][_TICKET].get("draft_reply") or "").strip() == _DRAFT


@pytest.mark.asyncio
async def test_without_a_window_a_missing_draft_is_still_a_real_miss(
    reset_mock: str,
) -> None:
    """Regression guard for t05 and t11.

    Settle is opt-in. With no window, an empty read stays a hard failure that is
    handed back to the agent, which is what those benchmarks depend on.
    """
    _set_chaos(reset_mock, draft_read_stale_ms=0)
    task = build_t05(reset_mock)
    task.verifier_checks = [_settling_draft_check(reset_mock, settle_ms=0)]
    # Claim done before doing anything, then actually do it.
    script = [_done("already handled"), _type("Draft reply", _DRAFT),
              _click("Save draft"), _done("drafted and saved")]

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=ScriptedProvider(script), executor=ex,
            config=RuntimeConfig(max_steps=10, verify_on_done=True),
        )
        record = await runtime.run(await make_plan(task))

    assert record.success and record.reason == "done"
    rejected = [s for s in record.steps
                if s.action and s.action.kind == "done" and s.result and not s.result.ok]
    assert len(rejected) == 1, "an genuinely empty draft must still be sent back"
