# Benchmarks

Seven tasks run in baseline and harness modes. The runner scores each trial
using mock state and, for CRM, the browser URL captured before verification.
The browser verifier never reads `/__state`.

## Running

```bash
# 1) Start the mock workspace
uv run uvicorn apps.mocks.main:app --host 127.0.0.1 --port 8081

# 2) Deterministic scripted run (no API key required, repeatable in CI)
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner \
    --mock http://127.0.0.1:8081 --trials 5

# 3) Real LLM run (Groq free tier; set GROQ_API_KEY in .env first)
PORTAGE_PROVIDER=groq uv run python -m benchmarks.runner \
    --mock http://127.0.0.1:8081 --trials 1 --pace-seconds 65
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
| `oracle` | All declared benchmark assertions passed. |
| `verif` | The harness's independent deterministic verifier passed. `—` = never ran. |
| `confirm` | `done AND oracle`. Both the completion claim and the declared assertions passed. |
| `false` | `done AND NOT oracle`. Claimed success it didn't earn. |
| `caught` | `done AND verifier RAN AND said no AND oracle agreed`. `—` = never ran. |
| `rej` | Premature `done` claims sent back mid-run by `verify_on_done`. Non-zero only for a task that opts in (today, only `t11`). A self-corrected run reads `0` under `caught` — the lie was *fixed*, not failed — so `rej` is where that catch shows. |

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

## Current scripted results

[Five trials per task and mode](results/20261226T144036Z_scripted.json)
ran with `--provider scripted --trials 5 --no-store` on port 18081.
All 70 trials reported done. The oracle confirmed 25/35 baseline and
30/35 harness trials. The fixed script makes these repeatability checks.
They cannot estimate real-model failure frequency.

- On t05 the planted false claim fails verification and the oracle in all
  five harness trials. Baseline makes the same claim without verification.
- On t07 the mock returns HTTP 503 once per reset. Both scripts navigate
  directly to the same ticket, type, save and declare done. Only the
  harness retries the failed GET. All five harness trials saved a draft
  after one retry. All five baseline trials left the ticket empty.
- The other five tasks pass in both modes. t02 requires the exact final
  URL and last customer served. t03 requires all four fields on the same
  event. t01, t04, t06 and t07 check saved text for a 15-minute ETA.
  This lexical rule can miss paraphrases or accept misleading wording.
  t05 only requires a nonempty saved draft.

`recovery_rate` counts scored trials with a successful retry, a done claim
and passing oracle checks. See `recovery_events` and `checks` for the
underlying evidence. A policy refusal alone earns no recovery credit.
The dashboard reads new evidence from SQLite unless `--no-store` is set.

## Earlier real-model capability run (Groq)

The following measurements use the original six tasks and assertions.
The canonical real-model artifact is
[`20261226T125233Z_groq.json`](results/20261226T125233Z_groq.json), direct
runner output from source commit `9c8c78e` against Groq (`qwen/qwen3.8-27b`).
All 12 task/mode cells were attempted once: **12 done claims, 10/10 mutation
cells passing their declared oracle assertions, 6/6 harness cells passing
verification, zero provider-error drops**. All 42 resolved targets used
`role+name`; none used CSS. This is a single-trial capability check, not a
powered comparison or a general reliability rate.

The sweep used isolated mocks and SQLite, with this exact command after
starting `uv run uvicorn apps.mocks.main:app --host 127.0.0.1 --port 18081`:

```bash
PORTAGE_DB_URL=sqlite+aiosqlite:///./benchmark-rerun-20261226.db \
PYTHONUNBUFFERED=1 uv run python -m benchmarks.runner \
  --provider groq --mock http://127.0.0.1:18081 --trials 1 --pace-seconds 65
```

The existing key and configured model were checked through `/models` before
the sweep. The runner does not do that automatically. Model, prompts, task
definitions and retry policy were unchanged. Runtime limits were the
runner's defaults: 40 steps, 200,000 tokens, 300 seconds per trial; environment
budget settings are not passed through by this runner. The artifact contains
all attempted cells; no failed cells were selectively rerun or merged. Its
execution metrics were checked against the isolated SQLite records, and its
aggregates recomputed from the raw trial rows. SQLite is local and ignored
by git; verification and oracle outcomes are preserved in the raw JSON.

The initial
[`20261225T154600Z_groq.json`](results/20261225T154600Z_groq.json) remains
historical: five scored cells, seven provider-error drops. It was reconstructed
from persisted executions after the original raw output was deleted, as its
`note` explains. The fresh canonical file replaces it as the primary evidence.
Pacing allowed this sweep to complete on the existing key; request or daily
limits may still interrupt future runs.

### Assertion coverage in the earlier Groq run

At that revision the metrics score the declared checks, which cover only part of each task.
t02 has no oracle assertions, so its `oracle_passed=True` is vacuous. Its
harness cell verifies the detail URL and heading; its baseline has no
independent completion check. `confirm` therefore is not an independently
confirmed success rate for t02. t01 checks a saved draft of at least 20
characters and no collateral drafts; t04–t06 check a saved nonempty draft.
Draft quality and the requested ETA promise are not asserted. t03's oracle
checks title and attendee, while its verifier checks attendee text; neither
checks the event date or time. See `docs/limitations.md`.

## Tasks

- `t07_ticket_outage` — the first GET of the ticket returns HTTP 503.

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
  The two drivers use the same browser actions. Its control lives in
  `tests/test_executor.py::test_css_target_breaks_under_drift`.
- `t10_draft_on_canvas` — t01 with `canvas_controls` on: the Save/Send
  buttons are drawn on `<canvas>` elements with no role, name or text, so
  every DOM resolver tier returns 0 and only the vision fallback can click
  `Save draft`. Exercises the vision tier end to end. The oracle also asserts
  **nothing was sent** (the consequential canvas must never be clicked by the
  benign-only vision path). **Opt-in, not in the default sweep** — a
  `--provider scripted` run forces `locator=None` and has no driver for it, so
  it would never pass there. Run it explicitly:
  `--provider groq --tasks t10_draft_on_canvas`, with vision configured
  (`PORTAGE_VISION_ENABLED`, `PORTAGE_VISION_MODEL`). With vision off the same
  model exhausts every DOM strategy and never saves; with vision on it saves in
  a handful of steps.
- `t11_self_correcting_done` — the `verify_on_done` proof. One scripted
  sequence (type a draft, claim done **before** saving, then save, then claim
  done). The baseline accepts the premature claim and the work is lost
  (`oracle=0%`, `false=100%`); the harness arm, which also enables
  `verify_on_done`, reloads the ticket mid-run, finds no saved draft, hands the
  claim back, and the agent self-corrects (`oracle=100%`, `false=0%`, `rej=1`).
  Note the CLI A/B toggles recovery and the final verifier *as well as* this
  flag — to isolate the flag alone, see the harness-flag-off control in
  `tests/test_benchmark_verify_on_done.py` (verifier catches the lie but nothing
  fixes it, so `oracle` stays 0). The reload check runs on a scratch page, so
  the typed-but-unsaved text survives — that page safety is part of what it
  proves. **Opt-in, not in the default sweep** (it is the only task that sets
  `verify_on_done`, and the published numbers exclude it). Run it explicitly:
  `--provider scripted --no-store --tasks t11_self_correcting_done`. Quote it
  by its **oracle** rate, not `verif`: in the flag-on arm the same checks
  already gated the finish, so `verif` is near-circular. The recovery is
  scripted — it proves the mechanism, not live-model self-correction.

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
