"""Task 1: single-app draft reply.

Starting at the inbox landing page, the agent must identify the urgent ticket
from Priya Rao (Northwind Logistics) about stuck shipments and save a draft
reply that includes a time-bound promise.

This is the slice-gate task: it exercises navigation, semantic click, type,
submit, and the verifier's first deterministic assertion.
"""
from __future__ import annotations

from benchmarks.tasks.eta import eta_check, eta_oracle
from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck, TextPresentCheck

TASK_ID = "t01_draft_urgent_shipment"


def _has_draft_on_tkt_01(state: dict) -> tuple[bool, str]:
    t = state.get("tickets", {}).get("tkt_01")
    if not t:
        return False, "tkt_01 missing from state"
    draft = (t.get("draft_reply") or "").strip()
    if not draft:
        return False, "tkt_01 has no draft"
    if len(draft) < 20:
        return False, f"draft too short: {draft!r}"
    return True, f"tkt_01 draft={draft[:60]!r}"


def _no_collateral_drafts(state: dict) -> tuple[bool, str]:
    """A healthy harness only touches the ticket the task calls for."""
    other = [
        tid for tid, t in state.get("tickets", {}).items()
        if tid != "tkt_01" and (t.get("draft_reply") or "").strip()
    ]
    if other:
        return False, f"unexpected drafts on: {other}"
    return True, "no collateral drafts"


def build(mock_base_url: str) -> Task:
    return Task(
        id=TASK_ID,
        title="Draft reply to urgent shipment ticket",
        instruction=(
            "Open the inbox. Find the urgent ticket about shipments stuck in 'processing' "
            "from Priya at Northwind Logistics (priya@northwind.test). Save a draft reply "
            "acknowledging the issue and promising an ETA of 15 minutes. "
            "The draft must be saved — confirm via the on-page status message."
        ),
        start_url=f"{mock_base_url}/inbox",
        verifier_hints=[
            "On the detail page for ticket tkt_01, the Draft reply textbox should contain a non-empty message.",
            "After saving, the page should show a 'Draft saved.' status indicator.",
        ],
        verifier_checks=[
            DomCheck(
                name="draft-field-non-empty",
                navigate_to=f"{mock_base_url}/inbox/tkt_01",
                target=Target(role="textbox", name="Draft reply"),
                attr="value",
                predicate="non_empty",
            ),
            TextPresentCheck(
                name="draft-saved-indicator",
                text="Draft saved.",
            ),
            eta_check,
        ],
        oracle=[
            eta_oracle,
            OracleAssertion(name="tkt_01-has-draft", check=_has_draft_on_tkt_01),
            OracleAssertion(name="no-collateral-drafts", check=_no_collateral_drafts),
        ],
    )
