# Portage

**A reliability harness for browser agents.** Honest completion, checkpointed
recovery, and verification that doesn't take the model's word for it.

> Most "computer-use" demos cheat. The LLM says "I'm done" and the harness
> nods. Real deployments break the moment a selector moves, a popup appears,
> or a page half-loads — and worse, they *claim success* while leaving work
> half-finished. Portage is the primitive underneath that stops it.

## What this is

Portage is a Python + Playwright harness with a React dashboard. It takes an
instruction, drives a browser to completion, **proves** the completion
against the real DOM, and persists every step so a crashed run can resume
from the last good checkpoint.

The architecture is 9 small, boring components. The LLM only does reasoning.
Everything else — state, retries, budgets, permissions, verification — is
deterministic code you can read.

```
┌──────────────┐     ┌─────────────┐     ┌──────────────┐
│   Planner    │────▶│   Runtime   │────▶│   Executor   │
└──────────────┘     │  observe→   │     │  Playwright  │
                     │  reason→    │     │  + semantic  │
                     │  act→verify │     │   selectors  │
                     └─────────────┘     └──────────────┘
                            │
      ┌───────┬──────┬──────┼──────┬──────┬──────┐
      ▼       ▼      ▼      ▼      ▼      ▼      ▼
   Memory  Verify Recover Policy Telem   LLM  Dashboard
   SQLite  det+   retry+  hosts+  tiers  Groq/  React +
   +check  model  loop+   consq  tokens  Ollama  3s poll
```

See [`docs/architecture.md`](docs/architecture.md) for the Mermaid version
and [`docs/design.md`](docs/design.md) for the trade-offs.

## Convictions

1. **The harness owns reliability, the LLM owns reasoning.** State, retries,
   checkpoints, budgets, permissions live in code, not in a prompt.
2. **Verification is deterministic by default.** Each task declares DOM/URL
   assertions. Model-based verification is a weaker, clearly-labeled
   fallback. Confidence is `high` only when both agree.
3. **Baselines are honest.** The A/B runs the same agent, same prompts,
   same model, with recovery + verifier flags toggled. No rigged
   comparisons. The oracle (`/__state`) is forbidden from the verifier.

## The headline reliability claims, proven by tests

Not marketing. Each one has a corresponding test under `tests/`.

| Claim | Where |
| --- | --- |
| Semantic targets survive selector drift; CSS targets break on the same drift. | `tests/test_executor.py` — two paired tests against `/__chaos` |
| The verifier catches a "done" claim when the agent did nothing. | `tests/test_verifier.py::test_verifier_catches_an_lying_agent` |
| A resumed run does not replay completed steps, and the agent is told in-context which consequential actions already ran. | `tests/test_memory.py::test_resume_from_checkpoint_does_not_resend_save` |
| Retries inside one step don't get mistaken for an agent stuck in a loop. | `tests/test_recovery.py::test_in_step_retries_do_not_fill_the_loop_window` |
| "No checks declared" is reported as `not_checked`, never as a failure. | `tests/test_verifier.py::test_no_checks_reports_not_checked_not_failed` |
| Policy fail-closed on off-site navigation; the agent corrects and continues. | `tests/test_recovery_integration.py::test_runtime_with_recovery_denies_offsite_navigate` |
| The full cross-app demo (3 apps × 3 tickets) survives mid-run chaos. | `tests/test_demo_scenario.py::test_demo_survives_mid_run_selector_drift` |

**83 tests. Run `uv run pytest`.**

One claim deliberately *not* made: that a resumed run is guaranteed never to
redo work. The harness restores the checkpoint and puts the prior actions in
context marked "already happened — do not repeat them." Whether a given model
heeds that is a model property, not a harness guarantee. The test asserts the
mechanism, not the model.

## Benchmarks (A/B, honest numbers)

Six tasks across the three mock apps. Each is run in two modes with
identical prompts, model, and mocks — only the harness differs. The oracle
reads ground truth from an out-of-band endpoint the verifier is forbidden
to touch.

Canonical scripted run checked in at
[`benchmarks/results/*.json`](benchmarks/results/). Headline:

```
task                          mode        done  oracle  verif confirm  false  caught
t01_draft_urgent_shipment     baseline    100%    100%      —    100%     0%       —
t01_draft_urgent_shipment     harness     100%    100%   100%    100%     0%      0%
t02_crm_lookup                baseline    100%    100%      —    100%     0%       —
t02_crm_lookup                harness     100%    100%   100%    100%     0%      0%
t03_calendar_create           baseline    100%    100%      —    100%     0%       —
t03_calendar_create           harness     100%    100%   100%    100%     0%      0%
t04_draft_under_popup         baseline    100%    100%      —    100%     0%       —
t04_draft_under_popup         harness     100%    100%   100%    100%     0%      0%
t05_lying_done                baseline    100%      0%      —      0%   100%       —
t05_lying_done                harness     100%      0%     0%      0%   100%    100%
t06_draft_under_drift         baseline    100%    100%      —    100%     0%       —
t06_draft_under_drift         harness     100%    100%   100%    100%     0%      0%
```

`—` means the verifier never ran, which is structurally true of every
baseline row. That distinction matters: an earlier version of this table
scored baseline `caught` as a number, which silently credited the baseline
with catching failures it never looked at. It cannot catch what it does not
check, and the table now says so.

Read this way:

- On mutation tasks (t01, t03, t04, t06), both modes report done and pass
  their declared oracle checks. The harness also passes its deterministic
  checks. t02 has no oracle assertions: the table's 100% oracle value is a
  default; only the harness independently checks the CRM URL and heading.
- **t06 is t01 under `selector_drift`** — the save button's CSS id changes
  from `btn-save-draft` to `cta-save-draft-v2` while its accessible name
  holds. `driver_t06` is byte-identical to `driver_t01` and still scores
  100%, because every target is role + accessible name. The control that
  makes this mean something is `test_css_target_breaks_under_drift`: a
  CSS-targeted action against the *same* drift fails. Without that control,
  a page that never actually drifted would also pass.
- t05 is a **fault-injection** test, not a real-model finding. A scripted
  driver deliberately claims `done` on step 1 without acting — a planted
  liar, the same category of controlled fault as `/__chaos` drift. The
  baseline accepts the lie (0% oracle-confirmed, 100% false completion);
  the harness verifier catches 100%. This proves the catch **mechanism**
  against a known fault. It is **not** a claim that real models lie this
  often — the declared checks detected no false completions in the fresh
  real-model run (see *Real-model capability run* below). Read t05 as a
  crash-test wall, driven into on purpose.

**What this scripted A/B measures.** On tasks where nothing fails, baseline
and harness execute *identical* action sequences — recovery only engages on
an actual failure, and the verifier runs after the fact. So these numbers
measure **reporting honesty**, not throughput, and this framing holds only
for the scripted provider (under a real model the two modes sample
independently). A benchmark showing the harness finishing *more* work would
need tasks that fail mid-run against a real LLM — on the roadmap, not
claimed here.

How columns are defined is in [`benchmarks/README.md`](benchmarks/README.md).

### Real-model capability run

A fresh, unmodified runner output against Groq (`qwen/qwen3.8-27b`) is at
[`20261226T125233Z_groq.json`](benchmarks/results/20261226T125233Z_groq.json).
All **12 task/mode cells reported done**, all **10 mutation-task cells
passed their declared saved-state oracle assertions**, and all **6 harness
cells passed their deterministic verifier checks**. There were **zero
provider-error drops**. All **42 resolved targets used `role+name`**, with
zero CSS fallbacks, including the popup and selector-drift tasks.

One trial per task/mode, with 65 seconds between trials:

| Task | Baseline done | Harness done | Oracle (both modes) | Harness verifier |
| --- | --- | --- | --- | --- |
| t01 shipment draft | yes | yes | pass | pass |
| t02 CRM lookup | yes | yes | no assertions | pass |
| t03 calendar create | yes | yes | pass | pass |
| t04 draft under popup | yes | yes | pass | pass |
| t05 draft (real model) | yes | yes | pass | pass |
| t06 draft under drift | yes | yes | pass | pass |

Baseline never runs the verifier. CRM has no oracle assertions: its baseline
completion is self-reported, and its harness cell checks the detail URL and
heading. Draft checks establish saved text, not reply quality or the promised
ETA. Calendar checks establish title and attendee presence, not the requested
date/time. No false completions were detected by the declared checks; that
is not proof that every instruction was fully satisfied.

This is a **single-trial capability check, not a powered A/B** or a general
reliability rate. The real model performed t05's draft task normally; the
scripted provider's planted false completion remains a separate mechanism test.

The earlier
[`20261225T154600Z_groq.json`](benchmarks/results/20261225T154600Z_groq.json)
is retained as historical evidence: five scored cells, seven provider-error
drops, reconstructed from persisted executions after its raw output was
deleted. The new canonical artifact above is direct runner output. This
paced sweep completed on the existing key without changing the model,
prompts, task definitions, or retry policy. See
[`benchmarks/README.md`](benchmarks/README.md) for the exact command and
assertion coverage.

The initial run exposed an unavailable configured model and unretried 429s.
The provider client now retries 429s with bounded waits honoring `retry-after`.
Check model availability before a run; the runner does not validate the
provider's model list at startup.

## Quick start

```bash
# Python 3.12 via uv + Chromium
uv sync --extra dev
uv run playwright install chromium

# Web
cd apps/web && npm install && cd ../..

# Env (Groq free key at console.groq.com, or leave empty to use scripted/Ollama)
cp .env.example .env

# One command: mocks + API + dashboard
./scripts/dev.sh
# mocks:  http://127.0.0.1:8081
# api:    http://127.0.0.1:8080
# web:    http://127.0.0.1:5173

# Run the benchmarks (writes to SQLite, dashboard picks it up live)
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner --trials 5

# Against a real model (Groq). A free key is rate-limited (~7k tokens/min),
# and one trial of a drafting task spends ~7k, so pace the trials or you'll
# 429 partway through. Pick a model your key can see (gpt-oss-120b 404s on
# some accounts — check your provider's model list first):
PORTAGE_PROVIDER=groq uv run python -m benchmarks.runner --trials 1 --pace-seconds 65
```

Then open the dashboard and watch the executions populate. Every row is a
real trial; the selector-tier bars, step latencies and token counts are all
read from SQLite, not mocked. (Verifier evidence is not surfaced in the
dashboard yet — it lives in the benchmark JSON. See `docs/limitations.md`.)

## Components

| Path | What it does |
| --- | --- |
| `packages/portage/planner/` | NL → sub-goals (LLM or naive split). |
| `packages/portage/runtime/` | observe → reason → act → verify loop. Budgets, parsing, dispatch, telemetry, resume. |
| `packages/portage/executor/` | Playwright primitives + tiered semantic resolver (role+name → label → placeholder → text → css). Logs which tier won. |
| `packages/portage/verifier/` | Deterministic checks primary (DOM / URL / text-present), model judge secondary and clearly labeled. Never reads `/__state`. |
| `packages/portage/recovery/` | Bounded retries with exponential backoff, loop detection, structured events. |
| `packages/portage/policy/` | Domain allowlist, consequential-action approval gate, secret redaction. |
| `packages/portage/memory/` | SQLite persistence: executions, steps, checkpoints. Resume from last checkpoint. |
| `packages/portage/providers/` | One OpenAI-compatible client (Groq / Ollama / OpenAI) + ScriptedProvider for deterministic tests. |
| `apps/mocks/` | Three mock apps (inbox, CRM, calendar) in one FastAPI process. `/__state`, `/__chaos`, `/__reset` out-of-band endpoints. |
| `apps/api/` | FastAPI backend serving `/api/executions` from SQLite. |
| `apps/web/` | React + Vite + Tailwind dashboard. |
| `benchmarks/` | 6 tasks + runner + canonical scripted result. |

## Honest limitations

See [`docs/limitations.md`](docs/limitations.md). Short list:

- Mocks only. Real-world sites are a different reliability problem (ads,
  cookie banners, canvas / shadow DOM, auth).
- No MCP server is implemented.
- No vision-first fallback when DOM is unusable.
- Verifier uses a model fallback — that's model-quality-dependent and
  explicitly labeled.

## License

MIT. See [`LICENSE`](LICENSE).
