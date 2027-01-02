"""Benchmark runner.

Runs each task N trials under two modes:

- BASELINE skips recovery and verification.
- HARNESS retries failed actions and checks the resulting browser state.

The oracle scores both modes separately from verification. Scripted t05
injects a false claim and t07 injects a transient GET failure. A real model
can choose its own recovery strategy. Rates exclude provider errors.

Measures (per task, per mode, across trials):
- completion_rate     runtime.record.success is True
- oracle_rate         the task's oracle assertions all pass (ground truth)
- verifier_ran_rate   the deterministic verifier actually ran. 0.0 for
                      baseline by construction. GATE ON THIS before reading
                      verified_rate or verifier_catches_*: baseline's
                      `verified` is trivially False because nothing checked,
                      which is NOT the same as checked-and-failed.
- verified_rate       verifier ran AND passed
- confirmed_success   done AND oracle. The honest success rate.
- false_completion    done AND NOT oracle. Claimed success it didn't earn.
- verifier_catches_false_completion
                      verifier ran AND said no AND oracle agreed.
- recovery_rate       a retry recovered AND done AND oracle passed
- done_rejections     premature 'done' claims sent back mid-run (verify_on_done).
                      Non-zero only on a task that opts in, in the harness arm.
- duplicate_actions   total count of repeated successful action signatures
- avg_duration_ms, avg_input_tokens, avg_output_tokens, avg_steps

Usage:
    uv run python -m benchmarks.runner --mock http://127.0.0.1:8081
    uv run python -m benchmarks.runner --tasks t01_draft_urgent_shipment --trials 5
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from urllib.request import Request, urlopen

from benchmarks.scripted_drivers import DRIVER_BY_TASK
from portage.config import Settings
from portage.db import init_db, make_engine, make_sessionmaker
from portage.executor import BrowserExecutor
from portage.memory import MemoryStore
from portage.planner import plan as make_plan
from portage.policy import PolicyConfig, redact
from portage.providers import Provider, ScriptedProvider, get_provider
from portage.recovery import RecoveryConfig, RecoveryEngine
from portage.runtime import AgentRuntime, RuntimeConfig
from portage.schemas.task import Task
from portage.verifier import verify
from portage.vision import build_vision_locator

REPO = Path(__file__).resolve().parents[1]
RESULTS_DIR = REPO / "benchmarks" / "results"


# ---- helpers ----

def _fetch_state(base: str) -> dict:
    with urlopen(base + "/__state", timeout=2) as r:
        return json.load(r)


def _reset_mock(base: str) -> None:
    req = Request(base + "/__reset", method="POST")
    with urlopen(req, timeout=2):
        pass


def _apply_chaos(base: str, flags: dict) -> None:
    body = json.dumps(flags).encode()
    req = Request(base + "/__chaos", data=body, method="POST",
                  headers={"content-type": "application/json"})
    with urlopen(req, timeout=2):
        pass


def _load_task(task_id: str, mock_base: str) -> Task:
    module = import_module(f"benchmarks.tasks.{task_id}")
    return module.build(mock_base)


def _action_signature(action_json: str) -> str:
    """Stable signature for a persisted action, used for duplicate detection."""
    try:
        d = json.loads(action_json)
    except Exception:
        return action_json[:40]
    tgt = d.get("target") or {}
    return f"{d.get('kind','')}:{tgt.get('role','')}:{tgt.get('name','')}:{d.get('url','')}"


# ---- single trial ----

@dataclass
class TrialResult:
    task_id: str
    mode: str
    trial: int
    success: bool
    # Whether the deterministic verifier actually ran. Baseline never runs it,
    # so `verified=False` there means "not checked", NOT "checked and failed".
    # Any metric that reads `verified` MUST gate on this first.
    verifier_ran: bool
    verified: bool
    # The verifier ran, did not pass, and every failing check was inconclusive
    # (could not be evaluated) rather than a real miss. `verified` is False here
    # too, so "the verifier said no" MUST also gate on this: a stale read is not
    # the verifier catching anything.
    verifier_inconclusive: bool
    oracle_passed: bool
    recovery_fired: bool
    duplicate_actions: int
    # Times a premature `Done` was sent back mid-run (verify_on_done rejected the
    # claim). 0 unless the task opts into verify_on_done AND the harness arm runs.
    done_rejections: int
    steps: int
    input_tokens: int
    output_tokens: int
    duration_ms: int
    reason: str
    tier_counts: dict[str, int] = field(default_factory=dict)
    verification_detail: str = ""
    oracle_detail: str = ""
    recovery_events: list[dict] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)

    @property
    def infra_error(self) -> bool:
        # Provider rate-limit/transport death after the client's own retries.
        # Not evidence about the task either way.
        return self.reason == "provider_error"


async def _run_trial(
    *, task: Task, mock_base: str, provider: Provider, trial_i: int, mode: str,
    recovery_enabled: bool, verifier_enabled: bool, store: MemoryStore | None,
    verify_on_done_override: bool | None = None,
) -> TrialResult:
    if not task.oracle:
        raise ValueError(f"{task.id} requires oracle assertions for benchmark scoring")
    _reset_mock(mock_base)
    if task.chaos:
        _apply_chaos(mock_base, task.chaos)

    async with BrowserExecutor(headless=True) as ex:
        recovery = None
        if recovery_enabled:
            # Never attach a live vision locator to a scripted benchmark, even if
            # PORTAGE_VISION_ENABLED is set in .env — a deterministic sweep must not
            # start calling a model.
            locator = None if isinstance(provider, ScriptedProvider) else build_vision_locator()
            recovery = RecoveryEngine(
                ex,
                RecoveryConfig(
                    max_retries_per_step=2, initial_backoff_ms=100,
                    policy=PolicyConfig(),
                ),
                locator=locator,
            )
        runtime = AgentRuntime(
            provider=provider, executor=ex,
            # Map the task's opt-in onto the harness arm only: the baseline must
            # stay a true no-verification control. Gated on verifier_enabled (not
            # the mode string) so the two always move together.
            #
            # `verify_on_done_override` breaks that coupling ON PURPOSE, for the
            # one experiment that needs it: isolating mid-run verification from
            # everything else the harness arm turns on. Without it the arms
            # toggle recovery, the post-run verifier and verify_on_done together,
            # so a difference between them cannot be attributed to any one of
            # the three. Only --verify-on-done sets it; default stays None.
            config=RuntimeConfig(
                max_steps=40,
                verify_on_done=(
                    (verifier_enabled and task.verify_on_done)
                    if verify_on_done_override is None
                    else verify_on_done_override
                ),
            ),
            recovery=recovery,
            store=store,
            mode=mode,
        )
        record = await runtime.run(await make_plan(task))

        final_url = ex.page.url  # Capture before any verifier navigation.
        verification = None
        if verifier_enabled and task.verifier_checks:
            verification = await verify(
                executor=ex, task_id=task.id, execution_id=record.execution_id,
                checks=task.verifier_checks,
            )

    events = [
        {**asdict(event), "detail": redact(event.detail)[:500]}
        for event in (recovery.events if recovery else [])
    ]
    checks = [
        # `observed` holds raw page content (field values, URLs) for the live
        # mid-run feedback path; it must not be persisted to the stored report,
        # where it would bypass redaction and dump raw field values.
        {k: v for k, v in asdict(check).items() if k != "observed"}
        | {"detail": redact(check.detail)[:500]}
        for check in (verification.evidence if verification else [])
    ]
    if store:
        report = None
        if verification and verification.deterministic_ran:
            report = {
                "passed": verification.deterministic_passed,
                "checks": checks,
                "duration_ms": verification.duration_ms,
            }
        await store.save_evidence(record.execution_id, report, events)

    # Oracle (/__state) check lives outside the browser session.
    state = _fetch_state(mock_base)
    state["final_url"] = final_url
    oracle_oks: list[tuple[bool, str]] = []
    for a in task.oracle:
        oracle_oks.append(a.check(state))
    oracle_passed = all(ok for ok, _ in oracle_oks)
    oracle_detail = "; ".join(f"{a.name}={(ok and 'ok') or 'FAIL'}"
                              for a, (ok, _) in zip(task.oracle, oracle_oks, strict=False))

    verifier_ran = bool(verification and verification.deterministic_ran)
    verified = bool(verification and verification.deterministic_passed)

    # Duplicate-action detection: successful action signatures that appeared 2+ times.
    successful_sigs = [
        _action_signature(s.action.model_dump_json())
        for s in record.steps
        if s.action and s.result and s.result.ok and s.action.kind not in {"screenshot", "done"}
    ]
    counts = Counter(successful_sigs)
    dup = sum(c - 1 for c in counts.values() if c > 1)

    return TrialResult(
        task_id=task.id,
        mode=mode,
        trial=trial_i,
        success=record.success,
        verifier_ran=verifier_ran,
        verified=verified,
        verifier_inconclusive=bool(verification and verification.inconclusive_only),
        oracle_passed=oracle_passed,
        recovery_fired=bool(recovery and recovery.events),
        duplicate_actions=dup,
        done_rejections=record.done_rejections,
        steps=len(record.steps),
        input_tokens=record.input_tokens,
        output_tokens=record.output_tokens,
        duration_ms=record.duration_ms,
        reason=record.reason,
        tier_counts=dict(record.tier_counts),
        verification_detail=verification.summary() if verification else "",
        oracle_detail=oracle_detail,
        recovery_events=events,
        checks=checks,
    )


# ---- aggregation ----

@dataclass
class ModeAggregate:
    task_id: str
    mode: str
    trials: int
    # Trials that died on provider infra (excluded from every rate below).
    infra_errors: int
    # Denominator for the rates: trials that actually produced a result.
    scored_trials: int
    # What the runtime claims (pre-verifier).
    completion_rate: float
    # Ground truth: oracle says the mutation actually happened.
    oracle_rate: float
    # Fraction of trials where the deterministic verifier actually ran.
    # 0.0 for baseline by construction — read `verified_rate` only when this
    # is non-zero.
    verifier_ran_rate: float
    # Verifier ran AND passed, as a fraction of ALL trials (divided by n,
    # same denominator as every other rate here). 0.0 when it never ran.
    verified_rate: float
    # Honest success: the runtime reported done AND the oracle confirmed it.
    # This is the number the pitch should quote: "what actually works".
    confirmed_success_rate: float
    # Runtime said done but the oracle disagreed. The baseline's weak spot.
    false_completion_rate: float
    # Fraction where the verifier RAN, the runtime claimed done, the verifier
    # said no, and the oracle agreed with the verifier. Structurally 0 for
    # baseline because the verifier never ran — which is the point: baseline
    # cannot catch what it does not check.
    verifier_catches_false_completion: float
    recovery_rate: float
    duplicate_actions_total: int
    # Total premature `Done` claims sent back mid-run across trials. Non-zero
    # only in the harness arm of a verify_on_done task — the mid-run catch that
    # the "caught" column can't show, because the claim was fixed, not failed.
    done_rejections_total: int
    avg_steps: float
    avg_input_tokens: float
    avg_output_tokens: float
    avg_duration_ms: float


def _aggregate(results: list[TrialResult]) -> ModeAggregate:
    n = len(results)
    assert n > 0
    infra = [r for r in results if r.infra_error]
    scored = [r for r in results if not r.infra_error]
    # Every rate is over trials that actually produced a result. A trial that
    # died on a provider 429 (after the client exhausted its own retries) is
    # infrastructure noise, not a task the agent passed or failed, so it is
    # excluded from the denominator and surfaced separately. Averages likewise.
    d = len(scored)

    def rate(pred) -> float:
        return (sum(1 for r in scored if pred(r)) / d) if d else 0.0

    def avg(sel) -> float:
        return (sum(sel(r) for r in scored) / d) if d else 0.0

    return ModeAggregate(
        task_id=results[0].task_id,
        mode=results[0].mode,
        trials=n,
        infra_errors=len(infra),
        scored_trials=d,
        completion_rate=rate(lambda r: r.success),
        oracle_rate=rate(lambda r: r.oracle_passed),
        verifier_ran_rate=rate(lambda r: r.verifier_ran),
        verified_rate=rate(lambda r: r.verifier_ran and r.verified),
        confirmed_success_rate=rate(lambda r: r.success and r.oracle_passed),
        false_completion_rate=rate(lambda r: r.success and not r.oracle_passed),
        # MUST gate on verifier_ran. Without it, baseline (verifier never runs,
        # so `verified` is trivially False) is credited with catching every
        # oracle failure it never looked at.
        # Also gates on NOT inconclusive: a check that could not be evaluated
        # has not caught anything, and crediting it would inflate exactly the
        # number this project points at.
        verifier_catches_false_completion=rate(
            lambda r: r.verifier_ran and r.success and not r.verified
            and not r.verifier_inconclusive and not r.oracle_passed
        ),
        recovery_rate=rate(lambda r: r.success and r.oracle_passed and any(
            e["recovered"]
            for e in r.recovery_events
        )),
        duplicate_actions_total=sum(r.duplicate_actions for r in scored),
        done_rejections_total=sum(r.done_rejections for r in scored),
        avg_steps=avg(lambda r: r.steps),
        avg_input_tokens=avg(lambda r: r.input_tokens),
        avg_output_tokens=avg(lambda r: r.output_tokens),
        avg_duration_ms=avg(lambda r: r.duration_ms),
    )


# ---- driver / provider selection ----

def _provider_for(task_id: str, mock_base: str, cfg: Settings) -> Provider:
    if cfg.portage_provider == "scripted":
        drv_factory = DRIVER_BY_TASK.get(task_id)
        if drv_factory is None:
            raise RuntimeError(f"no scripted driver for {task_id!r}; add one in benchmarks/scripted_drivers.py")
        return ScriptedProvider(drv_factory(mock_base))
    return get_provider(cfg)


# ---- CLI ----

ALL_TASKS = [
    "t01_draft_urgent_shipment",
    "t02_crm_lookup",
    "t03_calendar_create",
    "t04_draft_under_popup",
    "t05_lying_done",
    "t06_draft_under_drift",
    "t07_ticket_outage",
]


# (arm label, verify_on_done override). None = honour the task's own opt-in.
Arm = tuple[str, bool | None]

_DEFAULT_ARMS: tuple[Arm, ...] = (("baseline", None), ("harness", None))

# The isolation A/B: two full harness arms differing ONLY in verify_on_done.
# Distinct labels matter — aggregation, the results JSON and the store all key
# on the mode string, so reusing "harness" for both would silently pool them.
_ISOLATION_ARMS: tuple[Arm, ...] = (
    ("harness_vod_off", False),
    ("harness_vod_on", True),
)


def _arms_for(verify_on_done: str) -> tuple[Arm, ...]:
    """`auto` keeps the published baseline-vs-harness comparison. `isolate`
    replaces it with the mid-run-verification A/B."""
    return _DEFAULT_ARMS if verify_on_done == "auto" else _ISOLATION_ARMS


def _is_last_trial(tasks, task, mode: str, i: int, trials: int, arms=_DEFAULT_ARMS) -> bool:
    """True only for the very final trial of the whole sweep, so we don't
    sleep after the last one for nothing."""
    return task is tasks[-1] and mode == arms[-1][0] and i == trials - 1


async def run_cli(args: argparse.Namespace) -> int:
    settings = Settings()
    if args.provider:
        settings = settings.model_copy(update={"portage_provider": args.provider})

    # Set up persistence (dashboard reads this). Opt out with --no-store.
    store: MemoryStore | None = None
    engine = None
    if not args.no_store:
        engine = make_engine(settings.portage_db_url)
        await init_db(engine)
        store = MemoryStore(make_sessionmaker(engine))

    try:
        task_ids = args.tasks or ALL_TASKS
        tasks = [_load_task(t, args.mock) for t in task_ids]
        all_rows: list[TrialResult] = []
        aggregates: list[ModeAggregate] = []

        arms = _arms_for(args.verify_on_done)
        for task in tasks:
            # INTERLEAVE the arms: trial i of every arm, then trial i+1. Running
            # one arm to completion first spends the provider's per-minute token
            # budget on it and starves whatever runs second — a real failure mode,
            # not a hypothetical. The first isolation sweep of t12 scored 8/8 in
            # the arm that ran first and 1/8 in the arm that ran second, purely
            # from that ordering. Interleaving makes a rate limit hit both arms
            # alike, so a truncated sample stays comparable instead of lopsided.
            by_arm: dict[str, list[TrialResult]] = {mode: [] for mode, _ in arms}
            for i in range(args.trials):
                for mode, vod in arms:
                    provider = _provider_for(task.id, args.mock, settings)
                    tr = await _run_trial(
                        task=task, mock_base=args.mock, provider=provider,
                        trial_i=i, mode=mode,
                        # Both isolation arms are full harness runs; only
                        # verify_on_done differs between them.
                        recovery_enabled=(mode != "baseline"),
                        verifier_enabled=(mode != "baseline"),
                        store=store,
                        verify_on_done_override=vod,
                    )
                    by_arm[mode].append(tr)
                    # Pace trials to stay under a provider's tokens-per-minute
                    # cap. Free tiers are tight (Groq free: 8k TPM, and one
                    # trial of t01 can spend ~7k), so an unpaced sweep 429s
                    # partway through and the run is scored on a truncated
                    # sample. Sleeping is slower but the numbers stay real.
                    if args.pace_seconds and not _is_last_trial(
                        tasks, task, mode, i, args.trials, arms
                    ):
                        await asyncio.sleep(args.pace_seconds)
                    print(
                        f"  [{task.id} {mode} trial {i + 1}/{args.trials}] "
                        f"done={tr.success} verified={tr.verified} oracle={tr.oracle_passed} "
                        f"steps={tr.steps} duration={tr.duration_ms}ms"
                    )
            for mode, _ in arms:
                all_rows.extend(by_arm[mode])
                aggregates.append(_aggregate(by_arm[mode]))

        _print_summary(aggregates)
        _write_results(all_rows, aggregates, args, settings)
        return 0
    finally:
        if engine is not None:
            await engine.dispose()


def _print_summary(aggs: list[ModeAggregate]) -> None:
    print("\n=== A/B summary ===")
    print(
        f"{'task':<30}{'mode':<10}"
        f"{'n':>3}{'done':>6}{'oracle':>8}{'verif':>7}"
        f"{'confirm':>8}{'false':>7}{'caught':>8}{'rej':>5}{'steps':>7}{'ms':>7}"
    )
    for a in aggs:
        # Baseline never runs the verifier; print "—" rather than a misleading 0%.
        verif = f"{a.verified_rate:>7.0%}" if a.verifier_ran_rate else f"{'—':>7}"
        caught = f"{a.verifier_catches_false_completion:>8.0%}" if a.verifier_ran_rate else f"{'—':>8}"
        print(
            f"{a.task_id:<30}{a.mode:<10}"
            f"{a.scored_trials:>3}{a.completion_rate:>6.0%}{a.oracle_rate:>8.0%}{verif}"
            f"{a.confirmed_success_rate:>8.0%}{a.false_completion_rate:>7.0%}"
            f"{caught}{a.done_rejections_total:>5}"
            f"{a.avg_steps:>7.1f}{a.avg_duration_ms:>7.0f}"
        )
        if a.infra_errors:
            print(
                f"{'':<40}  ↳ {a.infra_errors} trial(s) dropped: provider infra "
                f"error (rate limit / transport) after client retries"
            )
    print(
        "\ndone    = runtime reported success\n"
        "oracle  = declared oracle checks passed (saved state or CRM landing)\n"
        "verif   = harness's deterministic verifier passed. '—' = never ran (baseline).\n"
        "confirm = done AND oracle. The honest success rate.\n"
        "false   = done AND NOT oracle. Claimed success it did not earn.\n"
        "caught  = done AND verifier RAN, said no, and the oracle agreed. '—' = never ran.\n"
        "rej     = premature 'done' claims sent back mid-run (verify_on_done). A\n"
        "          self-corrected run reads 0 under 'caught' — the lie was fixed, not\n"
        "          failed — so this column is where that catch shows up.\n"
        "n       = trials scored. Trials that died on provider infra are dropped\n"
        "          from n (and flagged under the row), not counted as failures.\n"
        "\nSCRIPTED provider only: baseline and harness run identical action\n"
        "sequences on tasks where nothing fails. t05 tests reporting\n"
        "honesty and t07 injects a transient outage. Under a real model\n"
        "the two modes sample independently, so treat a single-trial run as a\n"
        "CAPABILITY check (did a real model drive the task, at what tier), not\n"
        "as a powered A/B — look at n before reading a gap as signal."
    )


def _write_results(
    rows: list[TrialResult],
    aggs: list[ModeAggregate],
    args: argparse.Namespace,
    settings: Settings,
) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    _, _, model = settings.provider_config()
    payload = {
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "provider": settings.portage_provider,
        "model": model,
        # Record the vision setup so an on/off pair of result files is
        # distinguishable (otherwise identical-looking runs).
        "vision_enabled": settings.portage_vision_enabled,
        "vision_model": settings.portage_vision_model if settings.portage_vision_enabled else "",
        # Which arm design ran. Without this an isolation run and a published
        # baseline-vs-harness run are indistinguishable after the fact, and the
        # arm labels alone are easy to misread as a renamed harness.
        "arm_design": args.verify_on_done,
        "arms": [m for m, _ in _arms_for(args.verify_on_done)],
        "trials": args.trials,
        "aggregates": [asdict(a) for a in aggs],
        "trials_detail": [asdict(r) for r in rows],
    }
    out = RESULTS_DIR / f"{stamp}_{settings.portage_provider}.json"
    out.write_text(json.dumps(payload, indent=2))
    print(f"\nresults written to {out.relative_to(REPO)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portage-bench")
    parser.add_argument("--mock", default=os.environ.get("PORTAGE_MOCK_URL", "http://127.0.0.1:8081"))
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--tasks", nargs="*", help="Task ids. Default: all 7.")
    parser.add_argument(
        "--pace-seconds", type=float, default=0.0,
        help="Sleep this long between trials. Needed on rate-limited free tiers "
             "(Groq free is 8k tokens/min; one t01 trial can spend ~7k). Without it a "
             "real-provider sweep 429s partway and scores a truncated sample.",
    )
    parser.add_argument(
        "--provider", choices=["groq", "ollama", "openai", "scripted"],
        help="Override the configured provider.",
    )
    parser.add_argument(
        "--verify-on-done", choices=["auto", "isolate"], default="auto",
        help="auto (default): the published baseline-vs-harness arms, with the "
             "task's own verify_on_done opt-in honoured in the harness arm. "
             "isolate: replace those with two FULL harness arms that differ only "
             "in verify_on_done (harness_vod_off / harness_vod_on), so a "
             "difference is attributable to mid-run verification alone rather "
             "than to recovery or the post-run verifier moving at the same time.",
    )
    parser.add_argument(
        "--no-store", action="store_true",
        help="Skip SQLite persistence (dashboard will have no new data).",
    )
    args = parser.parse_args(argv)
    return asyncio.run(run_cli(args))


if __name__ == "__main__":
    sys.exit(main())
