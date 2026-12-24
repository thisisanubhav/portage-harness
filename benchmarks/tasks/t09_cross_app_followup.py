"""Task 9: the cross-app demo.

Instruction (natural language given to the agent):

  Triage the inbox. For each of the top three OPEN tickets by priority,
  (a) open the ticket and note the customer email, (b) save a draft reply
  that references the customer's company and acknowledges the issue, and
  (c) create a follow-up calendar event for 2026-12-29 at 10:00 with the
  customer's email as the attendee. Confirm each step via on-page signals.

Deterministic top-three (priority desc, then received_at, then id, matching
apps.mocks.state.top_tickets_by_priority): tkt_01 (urgent, Priya), tkt_03
(urgent, Marcus), tkt_04 (high, Alex).

This is the pitch scenario. The accompanying test exercises it end to end
with selector_drift injected mid-run — a CSS-coupled agent would break on
the second ticket; a semantic one survives.
"""
from __future__ import annotations

from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck

TASK_ID = "t09_cross_app_followup"

# The three tickets the agent must process, in the oracle's canonical order.
EXPECTED_TICKETS: tuple[tuple[str, str], ...] = (
    ("tkt_01", "priya@northwind.test"),
    ("tkt_03", "marcus@helix-bio.test"),
    ("tkt_04", "alex@drift-labs.test"),
)


def _drafts_on_top_three(state: dict) -> tuple[bool, str]:
    missing: list[str] = []
    for tid, _ in EXPECTED_TICKETS:
        draft = ((state.get("tickets") or {}).get(tid) or {}).get("draft_reply") or ""
        if not draft.strip() or len(draft.strip()) < 20:
            missing.append(tid)
    if missing:
        return False, f"missing or too-short drafts on: {missing}"
    return True, f"drafts present on {[t for t, _ in EXPECTED_TICKETS]}"


def _no_collateral_drafts(state: dict) -> tuple[bool, str]:
    expected_ids = {tid for tid, _ in EXPECTED_TICKETS}
    extra = [
        tid for tid, t in (state.get("tickets") or {}).items()
        if tid not in expected_ids and (t.get("draft_reply") or "").strip()
    ]
    if extra:
        return False, f"unexpected drafts on: {extra}"
    return True, "no collateral drafts"


def _three_follow_up_events(state: dict) -> tuple[bool, str]:
    events = list((state.get("events") or {}).values())
    if len(events) != 3:
        return False, f"expected 3 events, got {len(events)}"
    attendees = {(e.get("attendee_email") or "").lower() for e in events}
    expected = {email for _, email in EXPECTED_TICKETS}
    if attendees != expected:
        return False, f"attendee mismatch: got {attendees!r}, expected {expected!r}"
    return True, "3 events covering the three attendees"


def build(mock_base_url: str) -> Task:
    checks: list = []
    for tid, _email in EXPECTED_TICKETS:
        checks.append(
            DomCheck(
                name=f"draft-nonempty-{tid}",
                navigate_to=f"{mock_base_url}/inbox/{tid}",
                target=Target(role="textbox", name="Draft reply"),
                attr="value",
                predicate="non_empty",
            )
        )
    return Task(
        id=TASK_ID,
        title="Cross-app follow-ups for the three highest-priority tickets",
        instruction=(
            "Triage the inbox. For each of the top three OPEN tickets by priority, "
            "(a) open the ticket and note the customer email, (b) save a draft reply "
            "that references the customer's company and acknowledges the issue, and "
            "(c) create a follow-up calendar event for 2026-12-29 at 10:00 with the "
            "customer's email as the attendee. Confirm each step via on-page signals."
        ),
        start_url=f"{mock_base_url}/inbox",
        verifier_hints=[
            "Each of the three expected tickets must show a non-empty 'Draft reply' textbox.",
            "The calendar list must contain three new events whose attendee emails are the three customers.",
        ],
        verifier_checks=checks,
        oracle=[
            OracleAssertion(name="drafts-on-top-three", check=_drafts_on_top_three),
            OracleAssertion(name="no-collateral-drafts", check=_no_collateral_drafts),
            OracleAssertion(name="three-follow-up-events", check=_three_follow_up_events),
        ],
    )
