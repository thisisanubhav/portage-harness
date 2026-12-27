"""Vision fallback: when the DOM resolver finds nothing, locate the target in a
screenshot and click by coordinate — DOM when it's there, pixels when it isn't.

A canvas-drawn "Send reply" control (chaos flag `canvas_controls`) has no role,
no accessible name and no text node, so every DOM tier returns 0. The scripted
locators here use the control's real bounding box, which proves the plumbing
(screenshot -> locate -> click -> effect check). A model's true coordinate
accuracy is a separate, model-dependent check, not asserted here.
"""
from __future__ import annotations

import json
from urllib.request import Request, urlopen

import pytest

from benchmarks.tasks.t01_draft_urgent_shipment import build as build_t01
from portage.executor import BrowserExecutor
from portage.handoff import ApprovalDecision, ScriptedGate
from portage.planner import plan as make_plan
from portage.providers import ScriptedProvider
from portage.recovery import RecoveryConfig, RecoveryEngine
from portage.runtime import AgentRuntime, RuntimeConfig
from portage.schemas.actions import ActionResult, Click, Target
from portage.vision import Located, ModelVisionLocator, ScriptedVisionLocator


def test_message_with_images_becomes_multimodal_wire() -> None:
    from portage.providers.base import Message
    from portage.providers.openai_compat import _to_wire

    assert _to_wire(Message(role="user", content="hi")) == {"role": "user", "content": "hi"}
    multi = _to_wire(Message(role="user", content="look", images=["data:image/png;base64,AAA"]))
    assert multi["content"][0] == {"type": "text", "text": "look"}
    assert multi["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}
    assert "images" not in multi


def _chaos(base: str, **flags) -> None:
    req = Request(base + "/__chaos", data=json.dumps(flags).encode(),
                  method="POST", headers={"content-type": "application/json"})
    with urlopen(req, timeout=2):
        pass


def _state(base: str) -> dict:
    with urlopen(base + "/__state", timeout=2) as r:
        return json.load(r)


def _draft_then_send() -> list[str]:
    return [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "On it — ETA 15 minutes.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Send reply"}}),
        json.dumps({"kind": "done", "summary": "sent"}),
    ]


def _draft_then_save() -> list[str]:
    return [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "Draft in progress.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        json.dumps({"kind": "done", "summary": "saved"}),
    ]


class BBoxLocator:
    """Deterministic locator that returns a control's true normalized center, so
    the click actually lands on the canvas. Records the names it was asked for."""

    def __init__(self, executor: BrowserExecutor, selector: str, *, label: str | None = None) -> None:
        self._ex = executor
        self._selector = selector
        self._label = label
        self.calls: list[str] = []

    async def locate(self, *, screenshot_png: bytes, target: Target) -> Located:
        self.calls.append(target.name)
        box = await self._ex.page.locator(self._selector).bounding_box()
        vw, vh = self._ex.viewport
        return Located(
            found=True,
            nx=(box["x"] + box["width"] / 2) / vw,
            ny=(box["y"] + box["height"] / 2) / vh,
            label=self._label if self._label is not None else target.name,
            confidence=1.0, detail="bbox",
        )


def _runtime(provider, ex, *, gate=None, locator=None, policy=None):
    cfg = RecoveryConfig(max_retries_per_step=0)
    if policy is not None:
        cfg = RecoveryConfig(max_retries_per_step=0, policy=policy)
    return AgentRuntime(
        provider=provider, executor=ex,
        config=RuntimeConfig(max_steps=10, max_seconds=30),
        recovery=RecoveryEngine(ex, cfg, locator=locator),
        gate=gate,
        store=None if gate is None else _NullStore(),
    )


class _NullStore:
    """Minimal store so a gate can be configured in tests that don't persist."""
    async def start_execution(self, **k): ...
    async def finish_execution(self, **k): ...
    async def record_step(self, **k): ...
    async def save_checkpoint(self, **k): ...
    async def expire_pending_approvals(self, *a, **k): ...
    async def mark_running(self, *a, **k): ...


# ---- the DOM control really is invisible to the resolver ----

@pytest.mark.asyncio
async def test_canvas_send_has_no_dom_handle(reset_mock: str) -> None:
    _chaos(reset_mock, canvas_controls=True)
    async with BrowserExecutor(headless=True) as ex:
        from portage.schemas.actions import Navigate
        await ex.step(Navigate(url=f"{reset_mock}/inbox/tkt_01"))
        page = ex.page
        assert await page.get_by_role("button", name="Send reply").count() == 0
        assert await page.get_by_text("Send reply").count() == 0
        assert await page.locator("#send-canvas").count() == 1


# ---- consequential controls are DOM-only; vision never sends ----

@pytest.mark.asyncio
async def test_canvas_send_without_vision_cannot_be_actioned(reset_mock: str) -> None:
    _chaos(reset_mock, canvas_controls=True)
    gate = ScriptedGate([ApprovalDecision(approved=True, decided_by="t")])
    async with BrowserExecutor(headless=True) as ex:
        rec = await _runtime(ScriptedProvider(_draft_then_send()), ex, gate=gate).run(
            await make_plan(build_t01(reset_mock)))
    assert _state(reset_mock)["counts"]["sent"] == 0
    send_step = next(s for s in rec.steps if s.action and s.action.kind == "click"
                     and getattr(s.action.target, "name", "") == "Send reply")
    assert send_step.result is not None and not send_step.result.ok


@pytest.mark.asyncio
async def test_canvas_send_is_never_sent_via_vision(reset_mock: str) -> None:
    # Even with a vision locator AND a human approval, a consequential Send drawn
    # on a canvas is NOT clicked by vision: consequential actions are DOM-only, so
    # a pixel click with no DOM ground truth is never used for a write.
    _chaos(reset_mock, canvas_controls=True)
    gate = ScriptedGate([ApprovalDecision(approved=True, decided_by="reviewer")])
    async with BrowserExecutor(headless=True) as ex:
        locator = BBoxLocator(ex, "#send-canvas")
        await _runtime(ScriptedProvider(_draft_then_send()), ex, gate=gate, locator=locator).run(
            await make_plan(build_t01(reset_mock)))
    assert _state(reset_mock)["counts"]["sent"] == 0
    assert locator.calls == []  # vision was never consulted for the Send


@pytest.mark.asyncio
async def test_consequential_target_is_dom_only_in_maybe_vision() -> None:
    # Defense in depth: a consequential target reaching _maybe_vision directly is
    # refused before the locator is called.
    locator = ScriptedVisionLocator({"Send reply": (0.5, 0.5)})
    ex = _StubEx()
    engine = RecoveryEngine(ex, RecoveryConfig(), locator=locator)
    fail = ActionResult(ok=False, kind="click", error="no element", resolution_failed=True)
    out = await engine._maybe_vision(Click(target=Target(role="button", name="Send reply")), 0, fail)
    assert out is fail and locator.calls == [] and not ex.clicked


@pytest.mark.asyncio
async def test_canvas_send_rejected_sends_zero(reset_mock: str) -> None:
    _chaos(reset_mock, canvas_controls=True)
    gate = ScriptedGate([ApprovalDecision(approved=False, decided_by="reviewer", note="no")])
    async with BrowserExecutor(headless=True) as ex:
        locator = BBoxLocator(ex, "#send-canvas")
        await _runtime(ScriptedProvider(_draft_then_send()), ex, gate=gate, locator=locator).run(
            await make_plan(build_t01(reset_mock)))
    assert _state(reset_mock)["counts"]["sent"] == 0
    assert locator.calls == []


# ---- vision stays out of the way when the DOM works ----

@pytest.mark.asyncio
async def test_locator_not_called_when_dom_resolves(reset_mock: str) -> None:
    # canvas OFF: the real DOM Save button exists, so a benign Save resolves via
    # the DOM and the locator is never consulted.
    locator = ScriptedVisionLocator({"Save draft": (0.5, 0.5)})
    script = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "A draft.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        json.dumps({"kind": "done", "summary": "saved"}),
    ]
    async with BrowserExecutor(headless=True) as ex:
        rec = await _runtime(ScriptedProvider(script), ex, locator=locator).run(
            await make_plan(build_t01(reset_mock)))
    assert rec.success
    assert locator.calls == []
    assert rec.tier_counts.get("vision") is None


@pytest.mark.asyncio
async def test_locator_not_called_on_a_non_resolution_failure() -> None:
    # A failure that is NOT a resolution failure (e.g. a timeout) must not trigger
    # vision — the click may already have landed.
    locator = ScriptedVisionLocator({"x": (0.5, 0.5)})
    engine = RecoveryEngine(_StubEx(), RecoveryConfig(), locator=locator)
    timeout_fail = ActionResult(ok=False, kind="click", error="timeout", resolution_failed=False)
    out = await engine._maybe_vision(Click(target=Target(role="button", name="x")), 0, timeout_fail)
    assert out is timeout_fail
    assert locator.calls == []


# ---- bad locations never click ----

@pytest.mark.asyncio
async def test_vision_not_found_does_not_act(reset_mock: str) -> None:
    _chaos(reset_mock, canvas_controls=True)
    locator = ScriptedVisionLocator({})  # never finds anything
    async with BrowserExecutor(headless=True) as ex:
        rec = await _runtime(ScriptedProvider(_draft_then_save()), ex, locator=locator).run(
            await make_plan(build_t01(reset_mock)))
    assert _state(reset_mock)["counts"]["sent"] == 0
    save_step = next(s for s in rec.steps if s.action and getattr(s.action.target, "name", "") == "Save draft")
    assert save_step.result is not None and not save_step.result.ok


@pytest.mark.asyncio
async def test_vision_label_mismatch_does_not_click(reset_mock: str) -> None:
    _chaos(reset_mock, canvas_controls=True)
    async with BrowserExecutor(headless=True) as ex:
        # Locates a point but reports a different label than requested.
        locator = BBoxLocator(ex, "#save-canvas", label="Something else")
        await _runtime(ScriptedProvider(_draft_then_save()), ex, locator=locator).run(
            await make_plan(build_t01(reset_mock)))
    assert _state(reset_mock)["counts"]["sent"] == 0


# ---- benign vision clicks that succeed / fail by effect ----

class _StubEx:
    """Executor stub for the effect-check logic. The click lands, but the page
    fingerprint does whatever `signatures` dictates (default: never changes)."""

    viewport = (1280, 800)

    def __init__(self, signatures=None) -> None:
        self.tier_counts: dict[str, int] = {}
        self.clicked = False
        self._sigs = list(signatures or [])

        class _P:
            url = "http://local/x"
        self.page = _P()

    async def screenshot_bytes(self) -> bytes:
        return b""

    async def element_at(self, nx: float, ny: float) -> dict:
        return {"hit": True, "name": "", "interactive": False, "tag": "div", "role": ""}

    async def page_signature(self):
        if self._sigs:
            return self._sigs.pop(0)
        return ("http://local/x", 42)  # stable default -> "no change"

    async def click_at(self, nx: float, ny: float) -> ActionResult:
        self.clicked = True
        return ActionResult(ok=True, kind="click", tier="vision", url="http://local/x")


def _benign_click(name="Open menu"):
    return Click(target=Target(role="button", name=name))


@pytest.mark.asyncio
async def test_vision_click_with_no_effect_is_a_failure() -> None:
    ex = _StubEx()
    engine = RecoveryEngine(
        ex, RecoveryConfig(vision_effect_timeout_s=0.3),
        locator=ScriptedVisionLocator({"Open menu": (0.5, 0.5)}))
    fail = ActionResult(ok=False, kind="click", error="no element", resolution_failed=True)
    out = await engine._maybe_vision(_benign_click(), 0, fail)
    assert ex.clicked and not out.ok and "no visible page change" in out.error


@pytest.mark.asyncio
async def test_await_change_polls_past_a_stall() -> None:
    # Unchanged for the first two polls, then changes — the poller must catch it.
    ex = _StubEx(signatures=[("u", 1), ("u", 1), ("u", 2)])
    engine = RecoveryEngine(ex, RecoveryConfig(vision_effect_timeout_s=3.0), locator=ScriptedVisionLocator({}))
    assert await engine._await_change(("u", 1)) is True


@pytest.mark.asyncio
async def test_vision_not_clicked_if_page_unreadable_before() -> None:
    class _Unreadable(_StubEx):
        async def page_signature(self):
            raise RuntimeError("navigating")
    ex = _Unreadable()
    engine = RecoveryEngine(ex, RecoveryConfig(), locator=ScriptedVisionLocator({"Open menu": (0.5, 0.5)}))
    fail = ActionResult(ok=False, kind="click", error="no element", resolution_failed=True)
    out = await engine._maybe_vision(_benign_click(), 0, fail)
    assert out is fail and not ex.clicked


@pytest.mark.asyncio
async def test_canvas_save_without_gate_succeeds_via_vision(reset_mock: str) -> None:
    # "Save draft" is benign, so no gate is involved; the canvas Save control is
    # actioned by vision and the draft is saved.
    _chaos(reset_mock, canvas_controls=True)
    async with BrowserExecutor(headless=True) as ex:
        locator = BBoxLocator(ex, "#save-canvas")
        rec = await _runtime(ScriptedProvider(_draft_then_save()), ex, locator=locator).run(
            await make_plan(build_t01(reset_mock)))
    assert _state(reset_mock)["counts"]["sent"] == 0
    assert rec.tier_counts.get("vision") == 1
    save_step = next(s for s in rec.steps if s.action and getattr(s.action.target, "name", "") == "Save draft")
    assert save_step.result is not None and save_step.result.ok


@pytest.mark.asyncio
async def test_canvas_save_via_vision_survives_nav_stall(reset_mock: str) -> None:
    # The effect check must poll past a slow re-render, not give up after one tick.
    _chaos(reset_mock, canvas_controls=True, nav_stall_ms=400)
    async with BrowserExecutor(headless=True) as ex:
        locator = BBoxLocator(ex, "#save-canvas")
        rec = await _runtime(ScriptedProvider(_draft_then_save()), ex, locator=locator).run(
            await make_plan(build_t01(reset_mock)))
    save_step = next(s for s in rec.steps if s.action and getattr(s.action.target, "name", "") == "Save draft")
    assert save_step.result is not None and save_step.result.ok


@pytest.mark.asyncio
async def test_vision_point_on_wrong_dom_control_refuses(reset_mock: str) -> None:
    # canvas OFF: the real DOM Send button exists. The agent asks for a benign
    # "Save draft now" that does not resolve; vision reports that label but the
    # point lands on the real Send button. The element-under-point check refuses.
    script = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft now"}}),
        json.dumps({"kind": "done", "summary": "tried"}),
    ]
    async with BrowserExecutor(headless=True) as ex:
        locator = BBoxLocator(ex, "#btn-send-reply", label="Save draft now")
        recovery = RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=0), locator=locator)
        runtime = AgentRuntime(
            provider=ScriptedProvider(script), executor=ex,
            config=RuntimeConfig(max_steps=10), recovery=recovery)
        await runtime.run(await make_plan(build_t01(reset_mock)))
    assert _state(reset_mock)["counts"]["sent"] == 0
    assert any(e.kind == "vision" and "not the requested" in e.detail for e in recovery.events)


@pytest.mark.asyncio
async def test_model_locator_provider_error_does_not_crash() -> None:
    class _Raising:
        name = "x"
        model = "x"

        async def complete(self, *a, **k):
            raise RuntimeError("vision endpoint down")

    located = await ModelVisionLocator(_Raising()).locate(
        screenshot_png=b"", target=Target(role="button", name="Send reply"))
    assert not located.found and "vision-error" in located.detail


@pytest.mark.asyncio
async def test_vision_refuses_a_control_it_reads_as_consequential(reset_mock: str) -> None:
    # Agent asks to click a benign "reply now" (no DOM match); vision reads the
    # control as "Send reply now" (consequential). Vision must refuse to click it.
    _chaos(reset_mock, canvas_controls=True)
    script = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "reply now"}}),
        json.dumps({"kind": "done", "summary": "tried"}),
    ]
    async with BrowserExecutor(headless=True) as ex:
        locator = BBoxLocator(ex, "#send-canvas", label="Send reply now")
        recovery = RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=0), locator=locator)
        runtime = AgentRuntime(
            provider=ScriptedProvider(script), executor=ex,
            config=RuntimeConfig(max_steps=10), recovery=recovery)
        await runtime.run(await make_plan(build_t01(reset_mock)))
    assert _state(reset_mock)["counts"]["sent"] == 0
    assert any(e.kind == "vision" and "will not click" in e.detail for e in recovery.events)


# ---- parsing and the factory ----

def test_confidence_word_parses_without_crashing() -> None:
    from portage.vision.locator import _parse
    out = _parse('{"found": true, "x": 0.5, "y": 0.5, "label": "Go", "confidence": "high"}')
    assert out.found and out.confidence == pytest.approx(0.9)


def test_build_vision_locator_off_returns_none() -> None:
    from portage.config import Settings
    from portage.vision import build_vision_locator
    # _env_file=None so a developer's .env can't flip these settings.
    assert build_vision_locator(Settings(_env_file=None, portage_vision_enabled=False)) is None


def test_build_vision_locator_enabled_without_model_raises() -> None:
    import pytest as _pytest

    from portage.config import Settings
    from portage.vision import build_vision_locator
    with _pytest.raises(RuntimeError, match="PORTAGE_VISION_MODEL"):
        build_vision_locator(Settings(
            _env_file=None, portage_vision_enabled=True, portage_vision_model=""))


def test_vision_config_never_leaks_active_key_to_a_separate_endpoint() -> None:
    from portage.config import Settings
    s = Settings(
        _env_file=None, portage_provider="groq", groq_api_key="GROQ_SECRET",
        portage_vision_base_url="https://vision.example/v1", portage_vision_api_key="")
    base, key, _ = s.vision_config()
    assert base == "https://vision.example/v1"
    assert key == ""  # the active provider's key is NOT sent to another endpoint
