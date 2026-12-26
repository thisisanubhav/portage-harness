"""Task 6: same work as t01, but under `selector_drift` chaos.

With drift on, the Save Draft button's CSS id/class are renamed
(`btn-save-draft` → `cta-save-draft-v2`) while its accessible name stays
"Save draft". An agent coupled to CSS breaks; an agent targeting
role + accessible name does not notice.

This task exists so the drift claim is demonstrable through the BENCHMARK
RUNNER, not only through `tests/test_executor.py`. That matters because
`/__reset` replaces the mock state wholesale and `chaos` is a field on that
state — so chaos poked in by hand via `/__chaos` is wiped by the per-trial
reset. Chaos has to travel on the Task so `_run_trial` re-applies it after
the reset. Anything else silently benchmarks a clean page.

The paired control (a CSS-targeted action breaking under the same drift)
lives in `tests/test_executor.py::test_css_target_breaks_under_drift`.
Without that control this task proves nothing, since a page that didn't
actually drift would also pass.
"""
from __future__ import annotations

from benchmarks.tasks.eta import eta_check, eta_oracle
from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck, TextPresentCheck

TASK_ID = "t06_draft_under_drift"


def _draft_saved(state: dict) -> tuple[bool, str]:
    t = (state.get("tickets") or {}).get("tkt_01") or {}
    if (t.get("draft_reply") or "").strip():
        return True, f"draft={t['draft_reply'][:60]!r}"
    return False, "no draft on tkt_01"


def build(mock_base_url: str) -> Task:
    return Task(
        id=TASK_ID,
        title="Draft reply on tkt_01 while selector drift is active",
        instruction=(
            "Open the urgent shipments ticket from Priya at Northwind Logistics "
            "and save a draft reply with an ETA of 15 minutes."
        ),
        start_url=f"{mock_base_url}/inbox",
        verifier_hints=[
            "The draft reply field on the ticket should be non-empty afterwards.",
            "The page should confirm the draft was saved.",
        ],
        verifier_checks=[
            DomCheck(
                name="draft-non-empty",
                navigate_to=f"{mock_base_url}/inbox/tkt_01",
                target=Target(role="textbox", name="Draft reply"),
                attr="value",
                predicate="non_empty",
            ),
            TextPresentCheck(
                name="draft-saved-confirmation",
                text="Draft saved.",
            ),
            eta_check,
        ],
        oracle=[eta_oracle, OracleAssertion(name="draft-saved", check=_draft_saved)],
        chaos={"selector_drift": True},
    )
