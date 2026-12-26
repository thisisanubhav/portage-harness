"""Retry a safe ticket GET after a single service outage."""
from dataclasses import replace

from benchmarks.tasks.t01_draft_urgent_shipment import build as shipment
from portage.schemas.task import Task


def build(mock_base_url: str) -> Task:
    return replace(
        shipment(mock_base_url),
        id="t07_ticket_outage",
        title="Save a shipment draft after a transient ticket outage",
        chaos={"ticket_503_once": True},
    )
