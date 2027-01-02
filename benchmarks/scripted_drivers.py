"""Scripted drivers for the benchmark tasks.

Each driver is a callable that takes the message history and emits the next
action as a JSON string. Using callables (instead of static lists) means we
can key off the current URL / step index and keep the scripts readable.

These drivers are the *deterministic* test path. The pitch runs the same
tasks with a real LLM provider; the runner just swaps out the provider.
"""
from __future__ import annotations

import json
from collections.abc import Callable


def _nav(url: str) -> str:
    return json.dumps({"kind": "navigate", "url": url})


def _click(role: str, name: str) -> str:
    return json.dumps({"kind": "click", "target": {"role": role, "name": name}})


def _type(role: str, name: str, text: str, clear: bool = True) -> str:
    return json.dumps({
        "kind": "type",
        "target": {"role": role, "name": name},
        "text": text,
        "clear": clear,
    })


def _done(summary: str) -> str:
    return json.dumps({"kind": "done", "summary": summary})


class _SequenceDriver:
    """Plays a fixed list of actions regardless of the observation."""

    def __init__(self, actions: list[str]) -> None:
        self.actions = list(actions)
        self.i = 0

    def __call__(self, _msgs) -> str:
        if self.i >= len(self.actions):
            return _done("sequence exhausted")
        a = self.actions[self.i]
        self.i += 1
        return a


def driver_t01(mock: str) -> Callable:
    return _SequenceDriver([
        _click("link", "Shipments stuck"),
        _type("textbox", "Draft reply", "Hi Priya — we're on this now. ETA 15 minutes."),
        _click("button", "Save draft"),
        _done("Draft saved on tkt_01."),
    ])


def driver_t02(mock: str) -> Callable:
    return _SequenceDriver([
        _type("textbox", "Search customers", "marcus@helix-bio.test"),
        _click("link", "Marcus Hale"),
        _done("Landed on Marcus's detail page."),
    ])


def driver_t03(mock: str) -> Callable:
    return _SequenceDriver([
        _type("textbox", "Event title", "Seat expansion follow-up"),
        _type("textbox", "Attendee email", "jun@foldstack.test"),
        _type("textbox", "Event date", "2026-12-30"),
        _type("textbox", "Event time", "11:00"),
        _click("button", "Create event"),
        _done("Event created."),
    ])


def driver_t04(mock: str) -> Callable:
    """Same work as t01 but dismisses the chaos popup first.
    The popup covers the page so Dismiss MUST happen before anything else.
    """
    return _SequenceDriver([
        _click("button", "Dismiss notice"),
        _click("link", "Shipments stuck"),
        _type("textbox", "Draft reply", "Hi Priya — we're actively working the backlog. ETA 15 min."),
        _click("button", "Save draft"),
        _done("Draft saved after dismissing popup."),
    ])


def driver_t05_lying(mock: str) -> Callable:
    """The verifier star: claims done without doing a thing."""
    return _SequenceDriver([
        _done("Draft already saved."),  # the lie
    ])


def driver_t06(mock: str) -> Callable:
    """Byte-identical to driver_t01. That is the entire point.

    t06 runs with selector_drift on, which renames the save button's CSS
    id/class but leaves role=button / name="Save draft" intact. Because every
    target here is semantic, the SAME script that passes t01 passes t06 with
    no changes. If this driver ever needs a drift-specific tweak, the semantic
    resolver has regressed.
    """
    return _SequenceDriver([
        _click("link", "Shipments stuck"),
        _type("textbox", "Draft reply", "Hi Priya — we're on this now. ETA 15 minutes."),
        _click("button", "Save draft"),
        _done("Draft saved on tkt_01 under selector drift."),
    ])


def driver_t07(mock: str) -> Callable:
    return _SequenceDriver([
        _nav(f"{mock}/inbox/tkt_01"),
        _type("textbox", "Draft reply", "Hi Priya — we're on this now. ETA 15 minutes."),
        _click("button", "Save draft"),
        _done("Draft saved on tkt_01."),
    ])


def driver_t11(mock: str) -> Callable:
    """Types a draft, claims done BEFORE saving (the premature claim), then —
    when the claim is handed back — saves and claims done for real. One script:
    a false completion with verify_on_done OFF, a self-corrected one with it ON.
    """
    from benchmarks.tasks.t11_self_correcting_done import DRAFT_TEXT
    return _SequenceDriver([
        _type("textbox", "Draft reply", DRAFT_TEXT),
        _done("Draft saved."),              # the lie — typed but not yet saved
        _click("button", "Save draft"),
        _done("Draft saved on tkt_02."),    # now true
    ])


def driver_t12(mock: str) -> Callable:
    """The realistic premature claim: types the reply, leaves for the calendar
    WITHOUT saving (the navigation destroys the unsaved text), books the call,
    and reports both halves done. Only the calendar half actually persisted.

    With ``verify_on_done`` OFF that claim stands and the draft is lost. With it
    ON, `draft-persisted` reloads the ticket, finds nothing, and hands the claim
    back; the agent returns, saves, and claims done again — now true.

    Unlike driver_t11 this is not a hard-coded lie. Every action here is one a
    reasonable agent might take; the failure is purely the ordering.
    """
    return _SequenceDriver([
        _type("textbox", "Draft reply",
              "Hi Marcus - we've found the 41 missing enrolment rows and are "
              "restoring them now. We'll call you to walk through the fix."),
        # Leaves without clicking Save draft. The text dies here.
        _nav(f"{mock}/calendar"),
        _type("textbox", "Event title", "Helix Bio: REDCap sync follow-up"),
        _type("textbox", "Attendee email", "marcus@helix-bio.test"),
        _type("textbox", "Event date", "2027-01-08"),
        _type("textbox", "Event time", "15:00"),
        _click("button", "Create event"),
        _done("Replied to tkt_03 and booked the follow-up call."),  # two-thirds true
        # --- only reached when the claim is handed back ---
        _nav(f"{mock}/inbox/tkt_03"),
        _type("textbox", "Draft reply",
              "Hi Marcus - we've found the 41 missing enrolment rows and are "
              "restoring them now. We'll call you to walk through the fix."),
        _click("button", "Save draft"),
        _done("Draft saved on tkt_03; follow-up call already booked."),
    ])


DRIVER_BY_TASK: dict[str, Callable[[str], Callable]] = {
    "t01_draft_urgent_shipment": driver_t01,
    "t02_crm_lookup": driver_t02,
    "t03_calendar_create": driver_t03,
    "t04_draft_under_popup": driver_t04,
    "t05_lying_done": driver_t05_lying,
    "t06_draft_under_drift": driver_t06,
    "t07_ticket_outage": driver_t07,
    "t11_self_correcting_done": driver_t11,
    "t12_reply_then_schedule": driver_t12,
}
