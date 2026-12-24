"""Task 2: single-app read + extract. Agent must find a specific customer
in the CRM and extract their company name."""
from __future__ import annotations

from portage.schemas.actions import Target
from portage.schemas.task import Task
from portage.verifier.checks import DomCheck, UrlCheck

TASK_ID = "t02_crm_lookup"


def build(mock_base_url: str) -> Task:
    return Task(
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
            UrlCheck(name="on-marcus-detail", predicate="contains", expected="/crm/cus_02"),
            DomCheck(
                name="heading-marcus",
                target=Target(role="heading", name="Marcus Hale"),
                attr="text",
                predicate="contains",
                expected="Marcus Hale",
            ),
        ],
    )
