"""Exercise benchmark outcomes independently of agent completion claims."""
from dataclasses import replace

import pytest

from apps.api.main import get_execution
from benchmarks.runner import _aggregate, _load_task, _provider_for, _run_trial
from benchmarks.tasks.eta import eta_oracle
from portage.config import Settings
from portage.db import init_db, make_engine, make_sessionmaker
from portage.memory import MemoryStore
from portage.providers import ScriptedProvider


async def test_outage_recovery_and_persisted_evidence(mock_server, tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path}/runs.db")
    await init_db(engine)
    store = MemoryStore(make_sessionmaker(engine))
    task = _load_task("t07_ticket_outage", mock_server)
    try:
        for mode in ("baseline", "harness"):
            enabled = mode == "harness"
            result = await _run_trial(
                task=task, mock_base=mock_server, trial_i=0, mode=mode,
                provider=_provider_for(task.id, mock_server, Settings(portage_provider="scripted")),
                verifier_enabled=enabled, recovery_enabled=enabled, store=store,
            )
            assert result.success
            assert result.oracle_passed == result.verified == enabled
            assert _aggregate([result]).recovery_rate == int(enabled)
            row = (await store.list_executions())[0]
            data = await get_execution(row.id, store)
            if enabled:
                assert data["verification"]["passed"]
                assert len(data["verification"]["checks"]) == 3
                # Raw observed page content must never be persisted to the report
                # (it would bypass redaction and dump field values).
                assert all("observed" not in c for c in data["verification"]["checks"])
                assert "503" in data["recovery"][0]["detail"]
                assert data["recovery"][-1]["recovered"]
                assert _aggregate([replace(result, oracle_passed=False)]).recovery_rate == 0
            else:
                assert data["verification"] is None
                assert data["steps"][0]["error"] == "HTTP 503"
    finally:
        await engine.dispose()


@pytest.mark.parametrize(("task_id", "original", "incorrect"), [
    ("t02_crm_lookup", "Marcus Hale", "Priya Rao"),
    ("t03_calendar_create", "2026-12-30", "2026-12-31"),
    ("t03_calendar_create", "11:00", "09:00"),
    ("t01_draft_urgent_shipment", "15 minutes", "45 minutes"),
])
async def test_wrong_result_rejected(mock_server, task_id, original, incorrect):
    from benchmarks.scripted_drivers import DRIVER_BY_TASK

    driver = DRIVER_BY_TASK[task_id](mock_server)
    result = await _run_trial(
        task=_load_task(task_id, mock_server), mock_base=mock_server, trial_i=0, mode="harness",
        provider=ScriptedProvider(lambda messages: driver(messages).replace(original, incorrect)),
        verifier_enabled=True, recovery_enabled=True, store=None,
    )
    assert result.success and not result.oracle_passed and not result.verified
    assert _aggregate([result]).verifier_catches_false_completion == 1


def test_unrelated_duration_is_not_an_eta():
    state = {"tickets": {"tkt_01": {"draft_reply": "It took 15 minutes yesterday."}}}
    assert not eta_oracle.check(state)[0]
