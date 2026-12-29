"""Benchmark proof: verify_on_done turns a false completion into a real one.

t11 is the only task that opts into verify_on_done. The SAME scripted sequence
(type a draft, claim done before saving, then save, then claim done) runs under
three arms, to isolate the flag from the baseline/harness recovery+verifier
toggle:

- baseline               — the premature claim is accepted; the work never lands.
- harness, flag OFF      — the end verifier CATCHES the lie, but nothing fixes it.
- harness, flag ON       — the mid-run verifier sends it back; the agent self-
                           corrects and the work lands for real.

This is a scripted proof of the mechanism, not evidence a live model will fix
its own false claim.
"""
import json
from dataclasses import replace
from urllib.request import urlopen

from benchmarks.runner import ALL_TASKS, _aggregate, _load_task, _provider_for, _run_trial
from benchmarks.tasks.t11_self_correcting_done import DRAFT_TEXT, TASK_ID
from portage.config import Settings


def _scripted(mock: str):
    return _provider_for(TASK_ID, mock, Settings(portage_provider="scripted"))


async def test_false_completion_without_the_flag(mock_server):
    """Baseline: the premature 'done' is accepted, the work never lands."""
    result = await _run_trial(
        task=_load_task(TASK_ID, mock_server), mock_base=mock_server, trial_i=0,
        mode="baseline", provider=_scripted(mock_server),
        verifier_enabled=False, recovery_enabled=False, store=None,
    )
    assert result.success            # the agent claims done...
    assert not result.oracle_passed  # ...but the draft was never saved
    assert result.done_rejections == 0


async def test_harness_flag_off_catches_but_does_not_fix(mock_server):
    """Harness arm with the flag off: the end-of-task verifier catches the false
    claim, but nothing corrects it mid-run — so the work still never lands."""
    task = replace(_load_task(TASK_ID, mock_server), verify_on_done=False)
    result = await _run_trial(
        task=task, mock_base=mock_server, trial_i=0, mode="harness",
        provider=_scripted(mock_server),
        verifier_enabled=True, recovery_enabled=True, store=None,
    )
    assert result.success
    assert result.verifier_ran and not result.verified  # caught
    assert not result.oracle_passed                      # but not fixed
    assert result.done_rejections == 0
    assert _aggregate([result]).verifier_catches_false_completion == 1


async def test_harness_flag_on_self_corrects(mock_server):
    """Harness arm with the flag on: the mid-run verifier sends the premature
    claim back; the agent saves and finishes for real. Exactly one rejection,
    and the exact drafted text persists."""
    task = _load_task(TASK_ID, mock_server)  # verify_on_done=True by construction
    assert task.verify_on_done
    result = await _run_trial(
        task=task, mock_base=mock_server, trial_i=0, mode="harness",
        provider=_scripted(mock_server),
        verifier_enabled=True, recovery_enabled=True, store=None,
    )
    assert result.success
    assert result.oracle_passed          # the work actually landed
    assert result.verified               # the end verifier agrees
    assert result.done_rejections == 1   # caught once, mid-run
    assert _aggregate([result]).done_rejections_total == 1
    # The EXACT drafted text persisted — proof the typed-but-unsaved text survived
    # the mid-run reload check (page safety) and was then saved.
    with urlopen(mock_server + "/__state", timeout=2) as r:
        state = json.load(r)
    assert state["tickets"]["tkt_02"]["draft_reply"].strip() == DRAFT_TEXT


def test_proof_task_is_isolated_from_the_published_sweep():
    """t11 must never leak into the standard sweep, and no ALL_TASKS task may
    enable verify_on_done — the published numbers stay what they were."""
    assert TASK_ID not in ALL_TASKS
    for tid in ALL_TASKS:
        # build() only string-interpolates the base URL, so a placeholder is fine
        # for reading the flag off each task.
        task = _load_task(tid, "http://127.0.0.1:0")
        assert not task.verify_on_done, f"{tid} must not opt into verify_on_done"
