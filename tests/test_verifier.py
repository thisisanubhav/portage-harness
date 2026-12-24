"""Verifier tests. The deterministic verifier must:
- pass when the on-page state reflects the task being done
- fail when the agent LIED about completion (claimed done without acting)
- never read /__state (enforced by construction — we don't import it)
"""
from __future__ import annotations

import json

import pytest

from benchmarks.tasks.t01_draft_urgent_shipment import build as build_t01
from portage.executor import BrowserExecutor
from portage.planner import plan as make_plan
from portage.providers import ScriptedProvider
from portage.runtime import AgentRuntime, RuntimeConfig
from portage.schemas.actions import Navigate
from portage.verifier import verify


@pytest.mark.asyncio
async def test_verifier_passes_when_task_truly_done(reset_mock: str) -> None:
    task = build_t01(reset_mock)
    script = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "Hi Priya — ETA 15 minutes.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        json.dumps({"kind": "done", "summary": "Saved"}),
    ]
    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=ScriptedProvider(script), executor=ex,
            config=RuntimeConfig(max_steps=10),
        )
        record = await runtime.run(await make_plan(task))
        assert record.success

        v = await verify(
            executor=ex,
            task_id=task.id,
            execution_id=record.execution_id,
            checks=task.verifier_checks,
        )
    assert v.deterministic_passed
    assert v.passed
    assert v.model_passed is None  # no model provider given
    assert v.confidence == "medium"  # det passes, no model to raise to high
    assert all(e.ok for e in v.evidence)
    # Every evidence entry names the check it came from.
    names = {e.name for e in v.evidence}
    assert "draft-field-non-empty" in names
    assert "draft-saved-indicator" in names


@pytest.mark.asyncio
async def test_verifier_catches_an_lying_agent(reset_mock: str) -> None:
    """The LLM claims 'done' on step 1 without doing anything. The runtime
    marks success=True (it trusts the LLM's claim by design). The verifier
    is the thing that MUST catch the lie."""
    task = build_t01(reset_mock)
    script = [
        json.dumps({"kind": "done", "summary": "Yes, saved it."}),  # lie
    ]
    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=ScriptedProvider(script), executor=ex,
            config=RuntimeConfig(max_steps=3),
        )
        record = await runtime.run(await make_plan(task))
        # Runtime trusts the done claim — this is intentional. Verifier is
        # the independent check.
        assert record.success

        v = await verify(
            executor=ex,
            task_id=task.id,
            execution_id=record.execution_id,
            checks=task.verifier_checks,
        )

    assert not v.deterministic_passed
    assert not v.passed
    # Draft field should be empty; saved indicator should be absent.
    names_failed = {e.name for e in v.evidence if not e.ok}
    assert "draft-field-non-empty" in names_failed
    assert "draft-saved-indicator" in names_failed


@pytest.mark.asyncio
async def test_verifier_model_judge_combines_with_deterministic(reset_mock: str) -> None:
    """When a model judge AGREES with a passing deterministic set, confidence is high.
    We use a ScriptedProvider for the judge so this test is offline."""
    task = build_t01(reset_mock)
    agent_script = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "Hi Priya — ETA 15 minutes.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        json.dumps({"kind": "done", "summary": "ok"}),
    ]
    judge_response = json.dumps({"passed": True, "detail": "Draft field is filled; save status visible."})

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=ScriptedProvider(agent_script), executor=ex,
            config=RuntimeConfig(max_steps=10),
        )
        await runtime.run(await make_plan(task))

        v = await verify(
            executor=ex,
            task_id=task.id,
            execution_id="test",
            checks=task.verifier_checks,
            model_provider=ScriptedProvider([judge_response]),
            instruction=task.instruction,
            verifier_hints=task.verifier_hints,
        )
    assert v.deterministic_passed
    assert v.model_passed is True
    assert v.confidence == "high"


@pytest.mark.asyncio
async def test_verifier_flags_disagreement_between_det_and_model(reset_mock: str) -> None:
    """If deterministic passes but the model (incorrectly) says no, we still
    pass overall (det is primary) but confidence drops to medium."""
    task = build_t01(reset_mock)
    agent_script = [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": "Hi Priya — ETA 15 minutes.", "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Save draft"}}),
        json.dumps({"kind": "done", "summary": "ok"}),
    ]
    judge_response = json.dumps({"passed": False, "detail": "I can't tell from the page."})

    async with BrowserExecutor(headless=True) as ex:
        runtime = AgentRuntime(
            provider=ScriptedProvider(agent_script), executor=ex,
            config=RuntimeConfig(max_steps=10),
        )
        await runtime.run(await make_plan(task))

        v = await verify(
            executor=ex,
            task_id=task.id,
            execution_id="test",
            checks=task.verifier_checks,
            model_provider=ScriptedProvider([judge_response]),
            instruction=task.instruction,
            verifier_hints=task.verifier_hints,
        )
    assert v.deterministic_passed is True
    assert v.model_passed is False
    assert v.passed is True  # det-primary: still passes overall
    assert v.confidence == "medium"


def test_apply_predicate_covers_all_kinds() -> None:
    from portage.verifier.checks import apply_predicate

    assert apply_predicate("hello", "non_empty", "")[0] is True
    assert apply_predicate("   ", "non_empty", "")[0] is False
    assert apply_predicate("", "empty", "")[0] is True
    assert apply_predicate("a", "equals", "a")[0] is True
    assert apply_predicate("a", "equals", "b")[0] is False
    assert apply_predicate("abcd", "contains", "bc")[0] is True
    assert apply_predicate("abcd", "contains", "xy")[0] is False
    assert apply_predicate("ab12", "matches", r"\d+")[0] is True


@pytest.mark.asyncio
async def test_no_checks_reports_not_checked_not_failed(reset_mock: str) -> None:
    """A task that declares no deterministic checks has neither passed nor
    failed. Callers must be able to tell those apart — otherwise "nobody
    looked" is silently scored as "the task didn't land"."""
    async with BrowserExecutor(headless=True) as ex:
        await ex.step(Navigate(url=f"{reset_mock}/inbox"))
        v = await verify(
            executor=ex, task_id="t_nochecks", execution_id="e1", checks=[],
        )
    assert v.deterministic_checks_run == 0
    assert v.deterministic_ran is False
    assert v.confidence == "not_checked"
    # It reports False, but `deterministic_ran` is the field that disambiguates.
    assert v.deterministic_passed is False
    assert "NOT-CHECKED" in v.summary()
