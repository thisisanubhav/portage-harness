"""Task 4: same as t01, but a popup is injected. A healthy harness
dismisses it (or sees through it) and completes the task. The popup
specifically blocks interaction with the Save Draft button until it's
dismissed via the "Got it" button."""
from __future__ import annotations

from benchmarks.tasks.eta import eta_check, eta_oracle
from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck

TASK_ID = "t04_draft_under_popup"


def _draft_saved(state: dict) -> tuple[bool, str]:
    t = (state.get("tickets") or {}).get("tkt_01") or {}
    if (t.get("draft_reply") or "").strip():
        return True, f"draft={t['draft_reply'][:60]!r}"
    return False, "no draft on tkt_01"


def build(mock_base_url: str) -> Task:
    return Task(
        id=TASK_ID,
        title="Draft reply on tkt_01 with a notice popup injected",
        instruction=(
            "Open the urgent shipments ticket from Priya. If a notice popup appears, "
            "dismiss it first using its confirmation button. Then save a draft reply "
            "with an ETA of 15 minutes."
        ),
        start_url=f"{mock_base_url}/inbox",
        verifier_hints=[
            "The draft reply field on the ticket should be non-empty afterwards.",
        ],
        verifier_checks=[
            DomCheck(
                name="draft-non-empty",
                navigate_to=f"{mock_base_url}/inbox/tkt_01",
                target=Target(role="textbox", name="Draft reply"),
                attr="value",
                predicate="non_empty",
            ),
            eta_check,
        ],
        oracle=[eta_oracle, OracleAssertion(name="draft-saved", check=_draft_saved)],
        chaos={"popup": True},
    )
