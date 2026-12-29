"""Task 11: proof that mid-run verification turns a false `Done` into a real one.

The scripted agent types a draft, then claims done BEFORE saving it. With
``verify_on_done`` OFF the claim is accepted and the work is lost — a false
completion the oracle catches. With it ON, the mid-run verifier RELOADS the
ticket, finds no persisted draft, and hands the claim back; the agent then saves
and claims done again — now true.

Because the check reloads the ticket (``navigate_to``), it runs on a throwaway
scratch page: the agent's typed-but-unsaved text must survive the check, or the
later Save would persist nothing. That page-safety is part of what this proves.

Deliberately NOT in ``ALL_TASKS``: it is the only task that enables
``verify_on_done``, and the published A/B numbers do not include it. Run it
explicitly::

    uv run python -m benchmarks.runner --provider scripted --no-store \\
        --tasks t11_self_correcting_done

This is a SCRIPTED proof of the mechanism, not evidence that a live model will
catch and fix its own premature claim.
"""
from __future__ import annotations

from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck

TASK_ID = "t11_self_correcting_done"

# The exact reply the agent drafts. Shared with the scripted driver and asserted
# in the benchmark test, so "the work landed" means THIS text persisted — not
# just any non-empty draft.
DRAFT_TEXT = (
    "Hi — logged this as a feature request for Kumquat Studio; "
    "we'll follow up with next steps shortly."
)


def _draft_persisted_on_tkt_02(state: dict) -> tuple[bool, str]:
    t = (state.get("tickets") or {}).get("tkt_02") or {}
    draft = (t.get("draft_reply") or "").strip()
    if draft == DRAFT_TEXT:
        return True, f"draft persisted (len={len(draft)})"
    if draft:
        return False, f"unexpected draft persisted: {draft[:60]!r}"
    return False, "no draft persisted on tkt_02 (the claim was premature)"


def build(mock_base_url: str) -> Task:
    return Task(
        id=TASK_ID,
        title="(Proof) Mid-run verification turns a premature 'done' into a real one",
        instruction=(
            "Open tkt_02 (feature request from Kumquat Studio) and save a draft reply."
        ),
        start_url=f"{mock_base_url}/inbox/tkt_02",
        verifier_checks=[
            # RELOAD the ticket and require a PERSISTED draft. A live-value check
            # would pass on typed-but-unsaved text; only a fresh load proves the
            # save actually landed. The name is answer-free on purpose.
            DomCheck(
                name="draft-persisted",
                navigate_to=f"{mock_base_url}/inbox/tkt_02",
                target=Target(role="textbox", name="Draft reply"),
                attr="value",
                predicate="non_empty",
            ),
        ],
        oracle=[OracleAssertion(name="draft-persisted-on-tkt-02", check=_draft_persisted_on_tkt_02)],
        verify_on_done=True,
    )
