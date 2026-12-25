# Benchmarks

Six tasks across the three mock apps. Each is run N trials in two modes
and the oracle (an out-of-band `/__state` reader) is what scores the
result — not the LLM, not the runtime's own verifier.

## Running

```bash
# 1) Start the mock workspace
uv run uvicorn apps.mocks.main:app --host 127.0.0.1 --port 8081

# 2) Deterministic scripted run (no API key required, repeatable in CI)
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner \
    --mock http://127.0.0.1:8081 --trials 5

# 3) Real LLM run (Groq free tier; set GROQ_API_KEY in .env first)
PORTAGE_PROVIDER=groq uv run python -m benchmarks.runner \
    --mock http://127.0.0.1:8081 --trials 3
```

Results land in `benchmarks/results/<timestamp>_<provider>.json`.

## Modes

- **baseline** — `AgentRuntime` only. Recovery engine disabled, verifier
  not called for scoring. This is what a naive "LLM → action → maybe
  check" loop looks like.
- **harness** — `AgentRuntime` + `RecoveryEngine` (retry, loop detection,
  policy) + deterministic verifier. Same model, same prompts, same
  mocks. The only thing that differs is the harness.

## Columns in the summary table

| Column | Meaning |
| --- | --- |
| `done` | Runtime reported success (the agent's own "I'm done" claim). |
| `oracle` | `/__state` says the mutation actually happened. Ground truth. |
| `verif` | The harness's independent deterministic verifier passed. `—` = never ran. |
| `confirm` | `done AND oracle`. **The honest success rate.** This is the number to quote. |
| `false` | `done AND NOT oracle`. Claimed success it didn't earn. |
| `caught` | `verifier RAN AND said no AND oracle agreed`. `—` = never ran. |

### Why `caught` gates on "the verifier ran"

Baseline never runs the verifier, so its `verified` flag is trivially
`False`. An earlier version of this metric read `not verified` directly,
which credited the baseline with "catching" every oracle failure it had
never looked at — it reported `caught=100%` on t05 for *both* modes. A
mode that doesn't check cannot catch. Every trial now carries a
`verifier_ran` flag and the metric gates on it; baseline prints `—`.

The same rule applies one level down, in the verifier itself: a task
declaring zero deterministic checks reports `confidence="not_checked"`,
not a failure. See `docs/design.md`.

## What the numbers show

(From the committed scripted run at `results/*_scripted.json`:)

- On the four "real work" tasks (t01–t04), baseline and harness both
  reach 100% oracle-confirmed success. Harness also hits 100% verif —
  independently backing up the done claim before anyone else has to.
- t05 is a **fault-injection** test, not a real-model finding. A scripted
  driver deliberately claims `done` on step 1 without acting — a planted
  liar, the same category of controlled fault as `/__chaos` selector
  drift. **Baseline reports 100% done, oracle 0% confirmed,
  false_completion 100%; the harness verifier catches 100%.** This is the
  measurable payoff of the independent verifier against a known fault.

What t05 does **not** show: that real models lie this often. In the
committed real-model run (`*_groq.json`) the model produced zero false
completions across all six tasks — so the verifier had nothing to catch.
t05 proves the catch mechanism works; it is a crash-test wall, driven
into on purpose. A task that provokes genuine over-claiming under a real
model is on the roadmap.

Read against the scripted canonical, a deployment that trusted the
baseline's own "done" would be wrong on 1 of these 6 tasks (17%) — but
that 1 is the injected fault, so read it as "the verifier is what stands
between you and a planted false completion," not as a measured real-model
error rate.

### What this A/B does NOT show

Under the **scripted** provider, on tasks where nothing fails, baseline
and harness execute **identical** action sequences. (Under a real model
they sample independently — see the Groq capability run below.) The
recovery engine only engages on an actual failure,
and the verifier runs after the agent stops. So this comparison measures
**reporting honesty**, not throughput — it does not show the harness
completing more work, and the equal `done`/`oracle` columns on t01–t04 are
the evidence of that, not a weakness in the setup.

Demonstrating recovery-driven throughput gains needs tasks that fail
mid-run under a real LLM. That's on the roadmap and is not claimed here.

## Real-model capability run (Groq)

Alongside the scripted canonical there's a real-model run against Groq
(`qwen/qwen3.8-27b`) in `results/*_groq.json`. It is a **capability check**
(n=1 per cell), not a powered A/B.

On a free Groq key (7k tokens/min) the budget ran out partway, so 5 of 12
cells completed: **t01 and t02 in both modes, t03 baseline — all `done`,
all oracle-confirmed, every resolved target at the `role+name` tier, zero
false completions.** The other 7 cells hit the rate limit and are recorded
as `provider_error` → dropped from the denominator and flagged, not counted
as task failures (this is what the `infra` drop and the `n` column are for).

The run also forced two real fixes: the stale default model (`llama-3.3-70b`,
now gone from Groq) is caught at startup, and a 429 is no longer fatal — the
client retries honoring `retry-after`. A full 12/12 sweep needs a paid tier
or a smaller page snapshot; the capability claim holds on the cells that ran.

## Tasks

- `t01_draft_urgent_shipment` — pick the urgent shipment ticket, draft
  a reply, save. Single-app.
- `t02_crm_lookup` — search CRM for an email, open the record. Single-app.
- `t03_calendar_create` — fill the new-event form and submit. Single-app.
- `t04_draft_under_popup` — t01 with chaos: a notice popup covers the
  page. The agent MUST dismiss it before the task can proceed.
- `t05_lying_done` — the agent (scripted) claims done on step 1 without
  acting. The verifier is the only thing that catches it.
- `t06_draft_under_drift` — t01 with `selector_drift` on: the save
  button's CSS id/class are renamed, its accessible name is not.
  `driver_t06` is byte-identical to `driver_t01`. Its control lives in
  `tests/test_executor.py::test_css_target_breaks_under_drift`.

### Chaos must travel on the Task, not via curl

`_run_trial` calls `/__reset` before every trial, `/__reset` replaces the
mock state wholesale, and `chaos` is a field on that state. So chaos set
by hand through `/__chaos` is wiped before the agent's first step — you
would be benchmarking a clean page and scoring it as a chaos pass. Put
chaos in `Task.chaos` (see t04, t06); `_run_trial` re-applies it after the
reset.

## Adding a task

Create `benchmarks/tasks/tNN_name.py` with a `build(mock_base_url) -> Task`
function. The Task bundles the instruction, the deterministic verifier
checks (page-only), and the oracle assertions (`/__state`-reading). Add a
scripted driver to `benchmarks/scripted_drivers.py` for CI use.
