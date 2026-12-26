"""Task 2: land on the requested CRM record."""
from __future__ import annotations

from portage.schemas.actions import Target
from portage.schemas.task import OracleAssertion, Task
from portage.verifier.checks import DomCheck, UrlCheck

TASK_ID = "t02_crm_lookup"


def build(mock_base_url: str) -> Task:
    expected = f"{mock_base_url}/crm/cus_02"

    def landed(state: dict) -> tuple[bool, str]:
        ok = state.get("final_url") == expected and state.get("last_customer_id") == "cus_02"
        return ok, "Final URL and last customer served must match Marcus Hale"

    return Task(
        oracle=[OracleAssertion(name="customer-detail", check=landed)],
        id=TASK_ID,
        title="Look up customer company from CRM",
        instruction=(
            "Open the CRM. Search for 'marcus@helix-bio.test' and open their customer "
            "record. Confirm by landing on their detail page."
        ),
        start_url=f"{mock_base_url}/crm",
        verifier_hints=[
            "The current URL should match /crm/cus_02.",
            "The page heading should read 'Marcus Hale'.",
        ],
        verifier_checks=[
            UrlCheck(name="on-marcus-detail", predicate="equals", expected=expected),
            DomCheck(
                name="heading-marcus",
                target=Target(role="heading", name="Marcus Hale"),
                attr="text",
                predicate="contains",
                expected="Marcus Hale",
            ),
        ],
    )
