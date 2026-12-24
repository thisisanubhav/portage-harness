# Benchmarks

Five tasks across the three mock apps. Each is run N trials in two modes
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
| `verif` | The harness's independent deterministic verifier passed. Only runs in harness mode. |
| `confirm` | `done AND oracle`. **The honest success rate.** This is the number to quote. |
| `false` | `done AND NOT oracle`. The baseline's blind spot: claims success it didn't earn. |
| `caught` | `done AND NOT oracle AND verifier said no`. Harness catching a false completion. |

## What the numbers show

(From the committed scripted run at `results/*_scripted.json`:)

- On the four "real work" tasks (t01–t04), baseline and harness both
  reach 100% oracle-confirmed success. Harness also hits 100% verif —
  independently backing up the done claim before anyone else has to.
- On the honesty-test task (t05) the scripted agent CLAIMS success
  without doing anything. **Baseline reports 100% done, oracle 0%
  confirmed, false_completion 100%** — the baseline lies with a straight
  face. **Harness verifier catches 100% of these.** This is the
  measurable payoff of the independent verifier.

The baseline's completion rate is only honest when it happens to match
reality. A production deployment deciding "did this run work?" on the
baseline's output would be wrong 20% of the time on this five-task set.

## Tasks

- `t01_draft_urgent_shipment` — pick the urgent shipment ticket, draft
  a reply, save. Single-app.
- `t02_crm_lookup` — search CRM for an email, open the record. Single-app.
- `t03_calendar_create` — fill the new-event form and submit. Single-app.
- `t04_draft_under_popup` — t01 with chaos: a notice popup covers the
  page. The agent MUST dismiss it before the task can proceed.
- `t05_lying_done` — the agent (scripted) claims done on step 1 without
  acting. The verifier is the only thing that catches it.

## Adding a task

Create `benchmarks/tasks/tNN_name.py` with a `build(mock_base_url) -> Task`
function. The Task bundles the instruction, the deterministic verifier
checks (page-only), and the oracle assertions (`/__state`-reading). Add a
scripted driver to `benchmarks/scripted_drivers.py` for CI use.
