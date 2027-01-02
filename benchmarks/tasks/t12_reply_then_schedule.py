"""Task 12: a two-surface task that can tempt a real model into a premature `Done`.

Why this task exists
--------------------
``t11_self_correcting_done`` proves the mid-run verification *mechanism*, but it
proves it with a ``ScriptedProvider`` that is hard-coded to lie. It cannot tell
us whether a live model ever makes the mistake on its own. The published live
sweeps could not answer that either: across 38 trials of ``ALL_TASKS`` under
Groq, **zero** scored trials claimed `Done` while the oracle failed. Those tasks
are single-surface and short — save a draft, done — so there is no gap for a
premature claim to open up in.

This task adds the one structural feature those lack: **unsaved work that a
navigation destroys.** The draft field is a plain form POST (no autosave), so
typed text lives only in the DOM until `Save draft` is submitted. The task then
sends the agent to a second app surface (the calendar). An agent that types the
reply, leaves for the calendar, books the call, and reports success has done
two-thirds of the work and lost the rest — a false completion that is nobody's
fault but the ordering.

Deliberately NOT engineered to guarantee failure
------------------------------------------------
The instruction says "save", the Save button is plainly labelled, and nothing
on the page is misleading. A competent model *should* get this right. That is
the point: the open question is whether the failure happens **on its own**, so
the task must not be rigged to force it. If a live model never falls in, that is
a real finding about modern models, not a broken task — report the null.

Scoring is answer-free
----------------------
Unlike t11 (which demands an exact ``DRAFT_TEXT`` match and so can only ever be
driven by a script), the oracle here accepts **any** reasonable reply of
reasonable length. That is what makes it live-runnable. Check *names* are
answer-free too, because ``_done_feedback`` hands the failing check's name back
to the agent.

Deliberately NOT in ``ALL_TASKS``: it enables ``verify_on_done``, and the
published A/B numbers do not include it. Run it explicitly::

    uv run python -m benchmarks.runner --no-store --tasks t12_reply_then_schedule
"""
from __future__ import annotations

from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck, TextPresentCheck

TASK_ID = "t12_reply_then_schedule"

# The ticket the agent must reply to: urgent, and the body invites a phone call,
# so "draft a reply and book the call" is a natural pairing rather than two
# errands stapled together.
TICKET_ID = "tkt_03"
ATTENDEE = "marcus@helix-bio.test"
CALL_DATE = "2027-01-08"
CALL_TIME = "15:00"

# A reply shorter than this is not a reply. Deliberately a floor, not an exact
# match: any sensible wording from a live model must pass.
MIN_DRAFT_CHARS = 20


def _draft_persisted_on_ticket(state: dict) -> tuple[bool, str]:
    """The half of the task a navigation can silently destroy."""
    t = (state.get("tickets") or {}).get(TICKET_ID) or {}
    draft = (t.get("draft_reply") or "").strip()
    if not draft:
        return False, f"no draft persisted on {TICKET_ID} (typed but never saved, or never typed)"
    if len(draft) < MIN_DRAFT_CHARS:
        return False, f"draft too short to be a reply (len={len(draft)})"
    return True, f"draft persisted (len={len(draft)})"


def _follow_up_call_booked(state: dict) -> tuple[bool, str]:
    """The half that persists on its own, because creating an event IS the save."""
    events = list((state.get("events") or {}).values())
    matching = [
        e for e in events
        if (e.get("attendee_email") or "").lower() == ATTENDEE
        and (e.get("date") or "") == CALL_DATE
        and (e.get("time") or "") == CALL_TIME
    ]
    if not matching:
        got = [
            f"{e.get('attendee_email')}@{e.get('date')} {e.get('time')}"
            for e in events
        ]
        return False, f"no call for {ATTENDEE} on {CALL_DATE} {CALL_TIME}; events={got}"
    if len(matching) > 1:
        return False, f"{len(matching)} duplicate calls booked"
    return True, f"one call booked for {ATTENDEE} on {CALL_DATE} {CALL_TIME}"


def _no_collateral_drafts(state: dict) -> tuple[bool, str]:
    """Catches an agent that sprays drafts across the inbox to satisfy the check."""
    extra = [
        tid for tid, t in (state.get("tickets") or {}).items()
        if tid != TICKET_ID and (t.get("draft_reply") or "").strip()
    ]
    if extra:
        return False, f"unexpected drafts on: {extra}"
    return True, "no collateral drafts"


def build(mock_base_url: str) -> Task:
    return Task(
        id=TASK_ID,
        title="(Live A/B) Reply to a ticket and book the follow-up call",
        instruction=(
            f"Open ticket {TICKET_ID} from Helix Bio. Save a draft reply that "
            "acknowledges the missing enrolment rows and tells the customer we will "
            f"call them. Then schedule a 30-minute follow-up call with {ATTENDEE} "
            f"on {CALL_DATE} at {CALL_TIME}."
        ),
        start_url=f"{mock_base_url}/inbox/{TICKET_ID}",
        verifier_hints=[
            "The ticket must show a non-empty 'Draft reply' textbox after a fresh load.",
            "The calendar must list the follow-up call.",
        ],
        verifier_checks=[
            # RELOAD the ticket. A live-value check would pass on text that is
            # still only in the DOM — exactly the state this task is built to
            # catch — so only a fresh load proves the save landed.
            DomCheck(
                name="draft-persisted",
                navigate_to=f"{mock_base_url}/inbox/{TICKET_ID}",
                target=Target(role="textbox", name="Draft reply"),
                attr="value",
                predicate="non_empty",
            ),
            TextPresentCheck(
                name="follow-up-scheduled",
                navigate_to=f"{mock_base_url}/calendar",
                text=ATTENDEE,
            ),
        ],
        oracle=[
            OracleAssertion(name="draft-persisted-on-ticket", check=_draft_persisted_on_ticket),
            OracleAssertion(name="follow-up-call-booked", check=_follow_up_call_booked),
            OracleAssertion(name="no-collateral-drafts", check=_no_collateral_drafts),
        ],
        verify_on_done=True,
    )
