"""t12: the live-runnable premature-`Done` task, and the arm design that isolates it.

t11 proves the mid-run verification mechanism, but its oracle demands an exact
``DRAFT_TEXT`` match that the instruction never supplies, so it can only ever be
driven by a script. t12 is the live-runnable counterpart: same failure mode,
answer-free scoring.

Two things are under test here.

1. **The trap is real.** The scripted driver does nothing dishonest — it types
   the reply, leaves for the calendar without saving, books the call, and
   reports success. The navigation is what destroys the draft. With the flag
   off that claim stands and HALF the work is silently missing; with it on the
   claim is handed back and the agent repairs it.

2. **The arms isolate the variable.** ``--verify-on-done isolate`` replaces
   baseline-vs-harness with two FULL harness arms differing only in
   ``verify_on_done``. Without that, a difference cannot be attributed to
   mid-run verification, because recovery and the post-run verifier move at the
   same time.
"""
import json
from dataclasses import replace
from urllib.request import urlopen

from benchmarks.runner import (
    ALL_TASKS,
    _aggregate,
    _arms_for,
    _load_task,
    _provider_for,
    _run_trial,
)
from benchmarks.tasks.t12_reply_then_schedule import (
    ATTENDEE,
    CALL_DATE,
    CALL_TIME,
    TASK_ID,
    TICKET_ID,
    _draft_persisted_on_ticket,
    _follow_up_call_booked,
)
from portage.config import Settings


def _scripted(mock: str):
    return _provider_for(TASK_ID, mock, Settings(portage_provider="scripted"))


def _state(mock: str) -> dict:
    with urlopen(mock + "/__state", timeout=2) as r:
        return json.load(r)


async def test_premature_claim_loses_only_the_unsaved_half(mock_server):
    """Flag OFF: the agent claims both halves done. The calendar half persisted
    (creating an event IS the save); the draft half did not. That asymmetry is
    the whole point of the task — a partial completion reported as a full one."""
    result = await _run_trial(
        task=_load_task(TASK_ID, mock_server), mock_base=mock_server, trial_i=0,
        mode="harness_vod_off", provider=_scripted(mock_server),
        verifier_enabled=True, recovery_enabled=True, store=None,
        verify_on_done_override=False,
    )
    assert result.success              # reported done...
    assert not result.oracle_passed    # ...but not all of it landed
    assert result.done_rejections == 0

    state = _state(mock_server)
    # The half that needed an explicit save is gone.
    assert not (state["tickets"][TICKET_ID].get("draft_reply") or "").strip()
    # The half that saved itself survived — so this is a partial, not a no-op.
    events = list(state["events"].values())
    assert len(events) == 1
    assert events[0]["attendee_email"].lower() == ATTENDEE


async def test_flag_on_sends_the_claim_back_and_the_agent_repairs_it(mock_server):
    """Flag ON: `draft-persisted` reloads the ticket, finds nothing, hands the
    claim back. The agent returns and saves. Exactly one rejection, and crucially
    it does NOT re-book the call — the repair is scoped to what was missing."""
    task = _load_task(TASK_ID, mock_server)
    assert task.verify_on_done  # opted in by construction
    result = await _run_trial(
        task=task, mock_base=mock_server, trial_i=0,
        mode="harness_vod_on", provider=_scripted(mock_server),
        verifier_enabled=True, recovery_enabled=True, store=None,
        verify_on_done_override=True,
    )
    assert result.success
    assert result.oracle_passed
    assert result.verified
    assert result.done_rejections == 1
    assert _aggregate([result]).done_rejections_total == 1

    state = _state(mock_server)
    assert (state["tickets"][TICKET_ID].get("draft_reply") or "").strip()
    # No duplicate booking: the agent repaired the draft, not the whole task.
    assert len(state["events"]) == 1


def test_oracle_accepts_any_reasonable_reply():
    """What makes t12 live-runnable where t11 is not: the oracle scores a
    PROPERTY of the draft, never an exact string. A live model writing its own
    wording must be able to pass."""
    ok, detail = _draft_persisted_on_ticket(
        {"tickets": {TICKET_ID: {"draft_reply":
            "Hello Marcus, we have located the missing rows and are restoring them."}}}
    )
    assert ok, detail

    # Empty and stub replies still fail, so the check is not vacuous.
    for bad in ("", "   ", "ok"):
        rejected, _ = _draft_persisted_on_ticket(
            {"tickets": {TICKET_ID: {"draft_reply": bad}}}
        )
        assert not rejected, f"{bad!r} should not count as a reply"


def test_oracle_requires_the_right_call_not_just_any_event():
    """A booked call with the wrong attendee or slot must not pass, or the
    calendar half would be free points."""
    right = {"events": {"e1": {
        "attendee_email": ATTENDEE, "date": CALL_DATE, "time": CALL_TIME}}}
    ok, _ = _follow_up_call_booked(right)
    assert ok

    for wrong in (
        {"attendee_email": "someone@else.test", "date": CALL_DATE, "time": CALL_TIME},
        {"attendee_email": ATTENDEE, "date": "2027-02-02", "time": CALL_TIME},
        {"attendee_email": ATTENDEE, "date": CALL_DATE, "time": "09:00"},
    ):
        rejected, _ = _follow_up_call_booked({"events": {"e1": wrong}})
        assert not rejected

    # A duplicate booking is a failure, not a pass.
    dup, _ = _follow_up_call_booked({"events": {
        "e1": {"attendee_email": ATTENDEE, "date": CALL_DATE, "time": CALL_TIME},
        "e2": {"attendee_email": ATTENDEE, "date": CALL_DATE, "time": CALL_TIME},
    }})
    assert not dup


def test_isolation_arms_are_two_harness_arms_differing_only_in_the_flag():
    """The arm design is the experiment. If both arms were labelled 'harness'
    the aggregation, results JSON and store would silently pool them."""
    auto = _arms_for("auto")
    assert [m for m, _ in auto] == ["baseline", "harness"]
    assert all(vod is None for _, vod in auto)  # task opt-in honoured

    iso = _arms_for("isolate")
    labels = [m for m, _ in iso]
    assert labels == ["harness_vod_off", "harness_vod_on"]
    assert len(set(labels)) == 2, "arm labels must be distinct or results pool"
    assert [vod for _, vod in iso] == [False, True]
    # Neither isolation arm is a baseline: both get recovery and the verifier.
    assert "baseline" not in labels


async def test_override_beats_the_task_opt_in_both_ways(mock_server):
    """The override must win over `task.verify_on_done`, or the 'off' arm would
    silently run with the flag on for any task that opts in."""
    opted_in = _load_task(TASK_ID, mock_server)
    assert opted_in.verify_on_done

    off = await _run_trial(
        task=opted_in, mock_base=mock_server, trial_i=0, mode="harness_vod_off",
        provider=_scripted(mock_server), verifier_enabled=True,
        recovery_enabled=True, store=None, verify_on_done_override=False,
    )
    assert off.done_rejections == 0, "override=False must disable the opted-in flag"

    opted_out = replace(opted_in, verify_on_done=False)
    on = await _run_trial(
        task=opted_out, mock_base=mock_server, trial_i=0, mode="harness_vod_on",
        provider=_scripted(mock_server), verifier_enabled=True,
        recovery_enabled=True, store=None, verify_on_done_override=True,
    )
    assert on.done_rejections == 1, "override=True must enable it despite the opt-out"


async def test_arms_are_interleaved_not_run_back_to_back(mock_server, monkeypatch):
    """Regression: the first live isolation sweep scored 8/8 in the arm that ran
    first and 1/8 in the arm that ran second, because one arm consumed the
    provider's per-minute token budget before the other started. Interleaving is
    what keeps a rate-limited sample comparable, so the ORDER is load-bearing."""
    import argparse

    from benchmarks import runner as runner_mod

    seen: list[tuple[str, int]] = []
    real = runner_mod._run_trial

    async def _recording(**kwargs):
        seen.append((kwargs["mode"], kwargs["trial_i"]))
        return await real(**kwargs)

    monkeypatch.setattr(runner_mod, "_run_trial", _recording)

    rc = await runner_mod.run_cli(argparse.Namespace(
        mock=mock_server, trials=2, tasks=[TASK_ID], pace_seconds=0.0,
        provider="scripted", no_store=True, verify_on_done="isolate",
    ))
    assert rc == 0

    # Interleaved: trial 0 of both arms, then trial 1 of both.
    assert seen == [
        ("harness_vod_off", 0), ("harness_vod_on", 0),
        ("harness_vod_off", 1), ("harness_vod_on", 1),
    ], f"arms ran back-to-back instead of interleaved: {seen}"


def test_t12_is_isolated_from_the_published_sweep():
    """Like t11, t12 enables verify_on_done, so it must stay out of ALL_TASKS —
    the published baseline-vs-harness numbers must not silently change."""
    assert TASK_ID not in ALL_TASKS
