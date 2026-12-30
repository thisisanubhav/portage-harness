"""Tests for the mock workspace. The invariants here are load-bearing for the
benchmark oracle: if these break, the A/B numbers lose their meaning."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from apps.mocks import main as mocks_main
from apps.mocks.state import PRIORITY_RANK, new_state, top_tickets_by_priority


@pytest.fixture
def client() -> TestClient:
    # Fresh state per test. Reassign module global rather than clear in place.
    mocks_main._state = new_state()
    return TestClient(mocks_main.app)


def test_seed_counts(client: TestClient) -> None:
    state = client.get("/__state").json()
    assert state["counts"] == {"tickets": 8, "customers": 6, "events": 0, "drafts": 0, "sent": 0}


def test_inbox_list_renders_all_tickets(client: TestClient) -> None:
    r = client.get("/inbox")
    assert r.status_code == 200
    body = r.text
    for tid in [f"tkt_0{i}" for i in range(1, 9)]:
        assert tid in body


def test_top_three_priority_picks_urgents_first() -> None:
    state = new_state()
    top = top_tickets_by_priority(state, 3)
    # Deterministic seeded set has 2 urgents and 2 highs; top-3 must contain both urgents.
    assert [t.priority for t in top].count("urgent") == 2
    # Priority rank monotone non-increasing
    ranks = [PRIORITY_RANK[t.priority] for t in top]
    assert ranks == sorted(ranks, reverse=True)


def test_save_draft_persists_and_shows_in_state(client: TestClient) -> None:
    r = client.post("/inbox/tkt_01/draft", data={"draft": "On it, ETA 15 min."}, follow_redirects=False)
    assert r.status_code == 303
    state = client.get("/__state").json()
    assert state["tickets"]["tkt_01"]["draft_reply"] == "On it, ETA 15 min."
    assert state["counts"]["drafts"] == 1


def test_save_draft_on_unknown_ticket_404s(client: TestClient) -> None:
    r = client.post("/inbox/tkt_999/draft", data={"draft": "x"})
    assert r.status_code == 404


def test_crm_lookup_by_email(client: TestClient) -> None:
    r = client.get("/crm/by-email/priya@northwind.test")
    assert r.status_code == 200
    body = r.json()
    assert body["company"] == "Northwind Logistics"
    assert body["tier"] == "enterprise"


def test_crm_search_filters(client: TestClient) -> None:
    r = client.get("/crm?q=helix")
    body = r.text
    assert "Helix Biosciences" in body
    assert "Northwind" not in body


def test_calendar_create_persists(client: TestClient) -> None:
    r = client.post(
        "/calendar/events",
        data={
            "title": "Follow-up: shipments outage",
            "date": "2026-12-26",
            "time": "10:00",
            "attendee_email": "priya@northwind.test",
            "notes": "Confirm resolution + credit.",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    state = client.get("/__state").json()
    assert state["counts"]["events"] == 1
    evt = next(iter(state["events"].values()))
    assert evt["title"] == "Follow-up: shipments outage"
    assert evt["attendee_email"] == "priya@northwind.test"


def test_chaos_selector_drift_changes_ids_but_keeps_accessible_name(client: TestClient) -> None:
    before = client.get("/inbox/tkt_01").text
    assert 'id="btn-save-draft"' in before
    assert 'aria-label="Save draft"' in before

    r = client.post("/__chaos", json={"selector_drift": True})
    assert r.status_code == 200

    after = client.get("/inbox/tkt_01").text
    assert 'id="btn-save-draft"' not in after  # id churned
    assert 'id="cta-save-draft-v2"' in after
    assert 'aria-label="Save draft"' in after  # semantic anchor intact


def test_chaos_nav_stall_slows_inbox_detail(client: TestClient) -> None:
    import time

    r = client.post("/__chaos", json={"nav_stall_ms": 250})
    assert r.status_code == 200

    t0 = time.monotonic()
    client.get("/inbox/tkt_01")
    elapsed_ms = (time.monotonic() - t0) * 1000
    assert elapsed_ms > 200, f"expected stall, elapsed={elapsed_ms:.0f}ms"


def test_reset_clears_mutations_and_chaos(client: TestClient) -> None:
    client.post("/inbox/tkt_01/draft", data={"draft": "x"})
    client.post("/__chaos", json={"selector_drift": True, "nav_stall_ms": 100})
    r = client.post("/__reset")
    assert r.status_code == 200

    state = client.get("/__state").json()
    assert state["counts"]["drafts"] == 0
    assert state["chaos"] == {
        "selector_drift": False, "nav_stall_ms": 0, "popup": False,
        "ticket_503_once": False, "canvas_controls": False,
        "draft_read_stale_ms": 0,
    }
