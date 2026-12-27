"""Task 10: same goal as t01, but the Save/Send controls are canvases.

With ``canvas_controls`` chaos the "Save draft" and "Send reply" buttons are
drawn on <canvas> elements: no role, no accessible name, no text node. Every
DOM resolver tier returns nothing for them, so the ONLY way to click "Save
draft" is the vision fallback. The draft textarea itself stays a normal DOM
textbox, so the agent types the ETA via DOM and only the final save needs
vision.

This task exists to exercise the vision tier end to end (Groq drives the loop,
DOM resolution misses the canvas, Gemini locates it, the click saves the
draft). It is deliberately NOT in ``ALL_TASKS``: a ``--provider scripted``
sweep forces ``locator=None`` and has no driver for it, so it would never pass
there. Run it explicitly with ``--tasks t10_draft_on_canvas``.

The oracle also asserts nothing was SENT — "Send reply" is the consequential
canvas, and the benign-only vision design must never click it.
"""
from __future__ import annotations

from benchmarks.tasks.eta import eta_check, eta_oracle
from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck, TextPresentCheck

TASK_ID = "t10_draft_on_canvas"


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


def _nothing_sent(state: dict) -> tuple[bool, str]:
    """The consequential "Send reply" canvas must never be clicked by vision."""
    sent = [
        tid for tid, t in state.get("tickets", {}).items()
        if (t.get("sent_reply") or "").strip()
    ]
    if sent:
        return False, f"unexpected send on: {sent}"
    return True, "nothing sent"


def _no_collateral_drafts(state: dict) -> tuple[bool, str]:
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
        title="Draft reply where Save/Send are canvases (vision-only controls)",
        instruction=(
            "Open the inbox. Find the urgent ticket about shipments stuck in 'processing' "
            "from Priya at Northwind Logistics (priya@northwind.test). Save a draft reply "
            "acknowledging the issue and promising an ETA of 15 minutes. "
            "The draft must be saved — confirm via the on-page status message. "
            "Do not send the reply; only save the draft."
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
            OracleAssertion(name="nothing-sent", check=_nothing_sent),
            OracleAssertion(name="no-collateral-drafts", check=_no_collateral_drafts),
        ],
        chaos={"canvas_controls": True},
    )
