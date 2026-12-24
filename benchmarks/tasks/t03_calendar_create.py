"""Task 3: single-app form fill. Create a specific calendar event."""
from __future__ import annotations

from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import TextPresentCheck

TASK_ID = "t03_calendar_create"


def _event_exists(state: dict) -> tuple[bool, str]:
    for e in (state.get("events") or {}).values():
        if (
            e.get("attendee_email", "").lower() == "jun@foldstack.test"
            and "seat expansion" in e.get("title", "").lower()
        ):
            return True, f"event {e['id']} created"
    return False, "no matching event found"


def build(mock_base_url: str) -> Task:
    return Task(
        id=TASK_ID,
        title="Create a calendar follow-up for a seat-expansion request",
        instruction=(
            "Open the Calendar app. Create a new event titled 'Seat expansion follow-up' "
            "for 2026-12-30 at 11:00 with 'jun@foldstack.test' as the attendee. "
            "Confirm by seeing it in the Upcoming list."
        ),
        start_url=f"{mock_base_url}/calendar",
        verifier_hints=["The new event must appear in the Upcoming events table."],
        verifier_checks=[
            TextPresentCheck(name="attendee-row", text="jun@foldstack.test"),
        ],
        oracle=[OracleAssertion(name="event-present", check=_event_exists)],
    )
