"""Recovery engine tests. Exercised against a fake executor so retry /
loop-detection behavior is isolated from browser flakiness."""
from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from portage.policy import PolicyConfig
from portage.recovery import RecoveryConfig, RecoveryEngine
from portage.schemas.actions import Click, Navigate, Target


@dataclass
class _FakePage:
    url: str = "http://127.0.0.1:8081/inbox"


@dataclass
class _FakeExecutor:
    """Minimal duck-type of BrowserExecutor for the RecoveryEngine tests.

    `scripts` is a list of lists: scripts[action_call_index] is the sequence
    of ActionResults that will be returned for successive calls to .step()
    for THAT action-call-index. In tests we just set one flat script that
    returns in order.
    """
    results: list = field(default_factory=list)
    call_log: list = field(default_factory=list)
    _page: _FakePage = field(default_factory=_FakePage)

    @property
    def page(self) -> _FakePage:
        return self._page

    async def step(self, action):
        self.call_log.append(action)
        return self.results.pop(0)


def _ok(action):
    from portage.schemas.actions import ActionResult

    return ActionResult(ok=True, kind=action.kind, url="http://x", tier="role+name")


def _fail(action, msg="boom"):
    from portage.schemas.actions import ActionResult

    return ActionResult(ok=False, kind=action.kind, error=msg, url="http://x")


@pytest.mark.asyncio
async def test_recovery_passthrough_when_action_succeeds() -> None:
    action = Click(target=Target(role="button", name="Save"))
    ex = _FakeExecutor(results=[_ok(action)])
    engine = RecoveryEngine(ex, RecoveryConfig(policy=PolicyConfig()))
    r = await engine.execute(action, step_index=0)
    assert r.ok
    assert len(ex.call_log) == 1
    assert engine.events == []


@pytest.mark.asyncio
async def test_recovery_retries_on_transient_fail() -> None:
    action = Click(target=Target(role="button", name="Save"))
    ex = _FakeExecutor(results=[_fail(action, "timeout"), _ok(action)])
    engine = RecoveryEngine(
        ex, RecoveryConfig(max_retries_per_step=2, initial_backoff_ms=1, policy=PolicyConfig()),
    )
    r = await engine.execute(action, step_index=0)
    assert r.ok
    assert len(ex.call_log) == 2
    assert any(e.kind == "retry" and "recovered" in e.detail for e in engine.events)


@pytest.mark.asyncio
async def test_recovery_gives_up_after_bounded_retries() -> None:
    action = Click(target=Target(role="button", name="Save"))
    ex = _FakeExecutor(results=[_fail(action, "x") for _ in range(10)])
    engine = RecoveryEngine(
        ex, RecoveryConfig(max_retries_per_step=2, initial_backoff_ms=1, policy=PolicyConfig()),
    )
    r = await engine.execute(action, step_index=0)
    assert not r.ok
    # 1 initial + 2 retries = 3 calls.
    assert len(ex.call_log) == 3
    assert any(e.kind == "retry" and "gave up" in e.detail for e in engine.events)


@pytest.mark.asyncio
async def test_recovery_loop_detection_short_circuits() -> None:
    action = Click(target=Target(role="button", name="Save"))
    # 3 identical failures across 3 calls will trip loop detection on the 4th.
    ex = _FakeExecutor(results=[_fail(action) for _ in range(20)])
    engine = RecoveryEngine(
        ex,
        RecoveryConfig(
            max_retries_per_step=0,  # no in-step retries; just raw failures
            initial_backoff_ms=1,
            loop_window=4, loop_fail_threshold=3,
            policy=PolicyConfig(),
        ),
    )
    for i in range(3):
        r = await engine.execute(action, step_index=i)
        assert not r.ok
    # 4th call should short-circuit before calling executor.
    calls_before = len(ex.call_log)
    r = await engine.execute(action, step_index=3)
    assert not r.ok
    assert "loop" in r.error
    assert len(ex.call_log) == calls_before  # no new call to executor
    assert any(e.kind == "loop" for e in engine.events)


@pytest.mark.asyncio
async def test_recovery_policy_denies_before_executor() -> None:
    policy = PolicyConfig(allowed_hosts=frozenset({"127.0.0.1"}))
    ex = _FakeExecutor(results=[])  # should never be called
    engine = RecoveryEngine(ex, RecoveryConfig(policy=policy))
    r = await engine.execute(Navigate(url="https://evil.test/"), step_index=0)
    assert not r.ok
    assert "policy" in r.error
    assert ex.call_log == []
    assert any(e.kind == "policy" for e in engine.events)
