"""Recovery wired into the runtime, against the real mock. Proves that a
transient nav stall is retried transparently and the agent reaches done.
"""
from __future__ import annotations

import json
from urllib.request import Request, urlopen

import pytest

from benchmarks.tasks.t01_draft_urgent_shipment import build as build_t01
from portage.executor import BrowserExecutor
from portage.planner import plan as make_plan
from portage.policy import PolicyConfig
from portage.providers import ScriptedProvider
from portage.recovery import RecoveryConfig, RecoveryEngine
from portage.runtime import AgentRuntime, RuntimeConfig


def _chaos(base: str, **flags) -> None:
    body = json.dumps(flags).encode()
    req = Request(base + "/__chaos", data=body, method="POST",
                  headers={"content-type": "application/json"})
    with urlopen(req, timeout=2):
        pass


@pytest.mark.asyncio
async def test_runtime_with_recovery_survives_nav_stall(reset_mock: str) -> None:
    """Chaos injects a 200ms nav stall on /inbox/{id}. With a short per-action
    timeout, the first click misses its wait; the recovery engine retries and
    the task still finishes."""
    _chaos(reset_mock, nav_stall_ms=200)

    task = build_t01(reset_mock)
    script = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "On it — ETA 15 minutes.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        json.dumps({"kind": "done", "summary": "Saved."}),
    ]

    async with BrowserExecutor(headless=True, default_timeout_ms=5000) as ex:
        recovery = RecoveryEngine(
            ex,
            RecoveryConfig(
                max_retries_per_step=2, initial_backoff_ms=50,
                policy=PolicyConfig(),  # no allowlist for this test
            ),
        )
        runtime = AgentRuntime(
            provider=ScriptedProvider(script), executor=ex,
            config=RuntimeConfig(max_steps=10),
            recovery=recovery,
        )
        record = await runtime.run(await make_plan(task))

    assert record.success, record.summary


@pytest.mark.asyncio
async def test_runtime_with_recovery_denies_offsite_navigate(reset_mock: str) -> None:
    """Policy allowlist prevents an attempt to navigate off-mock. The LLM
    emits a bad Navigate; the runtime records a failed step and keeps going."""
    task = build_t01(reset_mock)
    script = [
        # Try to go off-mock.
        json.dumps({"kind": "navigate", "url": "https://evil.test/"}),
        # Recover: do the right thing.
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "On it — ETA 15 minutes.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        json.dumps({"kind": "done", "summary": "Saved."}),
    ]

    # Allowlist only 127.0.0.1 — off-site is forbidden.
    async with BrowserExecutor(headless=True) as ex:
        policy = PolicyConfig(allowed_hosts=frozenset({"127.0.0.1"}))
        recovery = RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=0, policy=policy))
        runtime = AgentRuntime(
            provider=ScriptedProvider(script), executor=ex,
            config=RuntimeConfig(max_steps=10),
            recovery=recovery,
        )
        record = await runtime.run(await make_plan(task))

    assert record.success
    # First post-navigate step should be the denied one.
    assert record.steps[0].action.kind == "navigate"
    assert record.steps[0].result is not None
    assert not record.steps[0].result.ok
    assert "policy" in record.steps[0].result.error
    # Recovery engine should have logged a policy event.
    assert recovery is not None
    assert any(e.kind == "policy" for e in recovery.events)
