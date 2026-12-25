"""Executor + semantic resolver tests. These run real Chromium against the mock
workspace. They are the proof that the harness can actually drive a page end to
end — the slice gate in Phase 5 depends on this working."""
from __future__ import annotations

import json
from urllib.request import Request, urlopen

import pytest

from portage.executor import BrowserExecutor
from portage.schemas.actions import Click, Extract, Navigate, Screenshot, Target, Type


def _state(base: str) -> dict:
    with urlopen(base + "/__state", timeout=2) as r:
        return json.load(r)


def _chaos(base: str, **flags) -> None:
    body = json.dumps(flags).encode()
    req = Request(base + "/__chaos", data=body, method="POST",
                  headers={"content-type": "application/json"})
    with urlopen(req, timeout=2):
        pass


pytestmark = pytest.mark.asyncio


async def test_navigate_and_observe(reset_mock: str) -> None:
    async with BrowserExecutor(headless=True) as ex:
        r = await ex.step(Navigate(url=reset_mock + "/inbox"))
        assert r.ok, r.error
        obs = await ex.observe()
        assert "Inbox" in obs.title
        # The snapshot should list the ticket row for tkt_01.
        assert "Shipments stuck" in obs.snapshot
        # And the nav links should resolve as role=link.
        assert 'link "CRM"' in obs.snapshot


async def test_click_through_to_detail(reset_mock: str) -> None:
    async with BrowserExecutor(headless=True) as ex:
        assert (await ex.step(Navigate(url=reset_mock + "/inbox"))).ok
        r = await ex.step(Click(target=Target(
            role="link",
            name="Open ticket Shipments stuck in 'processing' for 3 hours",
        )))
        assert r.ok, r.error
        assert r.tier == "role+name"
        assert "/inbox/tkt_01" in ex.page.url


async def test_save_draft_e2e_via_semantic_targets(reset_mock: str) -> None:
    async with BrowserExecutor(headless=True) as ex:
        assert (await ex.step(Navigate(url=reset_mock + "/inbox/tkt_01"))).ok
        assert (await ex.step(Type(
            target=Target(role="textbox", name="Draft reply"),
            text="Hi Priya — on it. We'll have the backlog cleared within the hour.",
        ))).ok
        r = await ex.step(Click(target=Target(role="button", name="Save draft")))
        assert r.ok, r.error
        assert r.tier == "role+name"

    st = _state(reset_mock)
    assert st["counts"]["drafts"] == 1
    assert "on it" in st["tickets"]["tkt_01"]["draft_reply"].lower()


async def test_semantic_target_survives_selector_drift(reset_mock: str) -> None:
    """With selector_drift on, the CSS id of the save-draft button is renamed.
    A semantic (role+name) agent should NOT care — the accessible name is intact.
    This is the central reliability claim of the harness."""
    _chaos(reset_mock, selector_drift=True)
    async with BrowserExecutor(headless=True) as ex:
        assert (await ex.step(Navigate(url=reset_mock + "/inbox/tkt_01"))).ok
        assert (await ex.step(Type(
            target=Target(role="textbox", name="Draft reply"),
            text="Working on it.",
        ))).ok
        r = await ex.step(Click(target=Target(role="button", name="Save draft")))
        assert r.ok, r.error
        assert r.tier == "role+name"

    assert _state(reset_mock)["counts"]["drafts"] == 1


async def test_css_target_breaks_under_drift(reset_mock: str) -> None:
    """Opposite of the semantic test: a fixed-CSS agent is the control. If it
    DID keep working under drift, the demo would prove nothing."""
    _chaos(reset_mock, selector_drift=True)
    async with BrowserExecutor(headless=True) as ex:
        assert (await ex.step(Navigate(url=reset_mock + "/inbox/tkt_01"))).ok
        r = await ex.step(Click(target=Target(css="#btn-save-draft")))
        assert not r.ok
        assert "resolve" in (r.error or "")


async def test_extract_page_level(reset_mock: str) -> None:
    async with BrowserExecutor(headless=True) as ex:
        assert (await ex.step(Navigate(url=reset_mock + "/inbox"))).ok
        r = await ex.step(Extract(target=None))
        assert r.ok
        assert "Shipments stuck" in r.data


async def test_extract_specific_target(reset_mock: str) -> None:
    async with BrowserExecutor(headless=True) as ex:
        assert (await ex.step(Navigate(url=reset_mock + "/crm/cus_01"))).ok
        r = await ex.step(Extract(target=Target(role="heading", name="Priya Rao"), attr="text"))
        assert r.ok
        assert "Priya Rao" in r.data


async def test_tier_counts_record_each_resolution(reset_mock: str) -> None:
    async with BrowserExecutor(headless=True) as ex:
        assert (await ex.step(Navigate(url=reset_mock + "/inbox/tkt_01"))).ok
        await ex.step(Type(
            target=Target(role="textbox", name="Draft reply"),
            text="x",
        ))
        await ex.step(Click(target=Target(role="button", name="Save draft")))
        counts = ex.tier_counts
        assert counts.get("role+name", 0) >= 2


@pytest.mark.asyncio
async def test_screenshot_action_errors_when_disabled(reset_mock: str) -> None:
    """With no screenshots_dir, the screenshot action is a real failure, not a
    silent success. The model needs the feedback, and a genuine ok=False lets
    the failure-based loop detector catch an agent that keeps asking."""
    async with BrowserExecutor(headless=True) as ex:  # no screenshots_dir
        await ex.step(Navigate(url=f"{reset_mock}/inbox"))
        r = await ex.step(Screenshot())
    assert r.ok is False
    assert "disabled" in (r.error or "")


@pytest.mark.asyncio
async def test_screenshot_action_succeeds_when_enabled(reset_mock: str, tmp_path) -> None:
    async with BrowserExecutor(headless=True, screenshots_dir=tmp_path) as ex:
        await ex.step(Navigate(url=f"{reset_mock}/inbox"))
        r = await ex.step(Screenshot())
    assert r.ok is True
    assert r.screenshot_path is not None
