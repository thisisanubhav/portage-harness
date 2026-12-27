# Portage

**A reliability harness for browser agents.** Honest completion, checkpointed
recovery, and verification that doesn't take the model's word for it.

When a ticket page returned HTTP 503 once, the scripted baseline saved
**0 of 5 drafts**. Portage retried the same request and saved **5 of 5**.
Both agents reported success every time. The difference showed up in the
saved drafts and the recovery log.

[![Dashboard walkthrough showing a failed draft check and a successful retry](docs/portage.gif)](docs/portage.mp4)

[Watch the 90-second captioned demo](docs/portage.mp4) · [Reproduce it](docs/demo.md)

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
| The agent pauses before a consequential action and sends only what a human approves; an approved send runs exactly once; a rejection blocks it and returns the human's note to the agent. | `tests/test_handoff.py` |
| When the DOM resolver finds nothing, the vision fallback locates a *benign* target in a screenshot and clicks it; consequential controls are DOM-only; an off-target, mislabeled, consequential, or no-effect locate is refused, not clicked. | `tests/test_vision.py` |

**127 tests. Run `uv run pytest`.**

One claim deliberately *not* made: that a resumed run is guaranteed never to
redo work. The harness restores the checkpoint and puts the prior actions in
context marked "already happened — do not repeat them." Whether a given model
heeds that is a model property, not a harness guarantee. The test asserts the
mechanism, not the model.

## Human-in-the-loop: step in before it sends

The harness owns reliability; a human owns the irreversible call. When the
agent is about to take a **consequential** action (send, submit, pay, delete,
post), it pauses, holds the live browser page, and writes an approval request
to the same SQLite the dashboard reads. The dashboard shows a "waiting for you"
banner with the action, the target, and a snapshot of the page the agent would
act on. You **approve** it, or **reject with guidance**:

- **Approve** → the held page resumes and the action runs **once** (an approved
  write is never retried — one approval, one attempt).
- **Reject** → the action never reaches the site, and your note is returned to
  the agent as context for its next step.
- **No answer** → on timeout the run ends *interrupted* with no side effect; it
  is never silently approved.

The agent holds the page open the whole time rather than checkpoint-and-resume,
so text it has already typed is still there when you approve. The wait does not
count against the run's time budget. This is review of a consequential step —
approve or reject with guidance — not taking over the browser.

See it live (deterministic, no model or API key needed):

```bash
./scripts/dev.sh                          # mocks + api + dashboard
uv run python scripts/handoff_demo.py     # drafts a reply, then pauses to SEND
# open http://127.0.0.1:5173 and Approve or Reject the banner
```

## Vision fallback: DOM when it's there, pixels when it isn't

The semantic resolver wins on real accessibility markup. When it can't — a
control drawn on a `<canvas>`, an icon with no accessible name — the harness
falls back to **locating the target in a screenshot and clicking by
coordinate**, instead of giving up. The winning path is recorded as the
`vision` tier, so the dashboard shows exactly when the semantic path was
bypassed.

It is deliberately narrow and guarded:

- **Benign clicks only — consequential actions are DOM-only.** A pixel click on
  a control with no DOM name has no trustworthy ground truth that it is the right
  control. Rather than build a model-checks-model approval flow, a consequential
  action (Send, Pay, Delete…) is never performed by vision: if the DOM can't
  resolve it, it fails honestly. Vision recovers the *benign* clicks DOM
  resolution missed.
- **DOM first, always.** Vision runs only after DOM resolution *fails* (not on a
  timeout — the click may already have landed), only for a `Click`, and only for
  a named (not css-only) target.
- **The model only proposes a location.** It returns a normalized point and the
  label it read; it never decides whether an action runs. If it reads the control
  it found as consequential, vision refuses — so a benign request can't be
  steered onto a Send.
- **Located points are checked against the real page.** The point must be in the
  viewport and its label must match the request. If a *named* DOM control sits
  under the point, `elementFromPoint` confirms its real name matches and is not
  consequential, so a mislabeled locate that lands on the wrong control is
  refused. (A nameless canvas control yields no name to check — there the
  model-read-label refusal is the only guard, a documented limit.)
- **A pixel click must actually do something.** A coordinate click always
  "succeeds" mechanically, so the harness polls for a page change (URL or full
  visible body text) for a few seconds — a click that changes nothing is a
  failure, visible to loop detection. If the page can't be read before the click,
  it doesn't click.
- **Off by default, cost-capped.** Enable with `PORTAGE_VISION_ENABLED` +
  `PORTAGE_VISION_MODEL` (a vision model on your OpenAI-compatible endpoint);
  calls per run are capped and their tokens count toward the budget. By default
  vision reuses the active provider's endpoint; set `PORTAGE_VISION_BASE_URL` /
  `PORTAGE_VISION_API_KEY` to run it on a different one — e.g. keep a text
  provider for the agent loop and use Gemini's OpenAI-compatible endpoint for
  vision.

**Status: proven end to end with a real vision model.** Every guard is covered
by `tests/test_vision.py` against canvas controls that no DOM tier can see. The
full path — model drives the loop, DOM resolution misses, the vision model
locates the control, the click lands, the oracle confirms the mutation — runs
as a benchmark A/B. `t10_draft_on_canvas` draws the `Save draft` / `Send reply`
controls on `<canvas>` elements with no role, name or text, so only vision can
click Save. Same Groq loop (`qwen/qwen3.8-27b`) + Gemini vision
(`gemini-3.8-flash`), vision toggled:

| | Vision **on** | Vision **off** |
| --- | --- | --- |
| Outcome | done + oracle + verified | never saved (ran to `max_seconds`) |
| Steps | 4 | 28 |
| `Save draft` | Gemini clicked after DOM missed twice | DOM exhausted every tier, 0 matches |
| Accidental send | none | none |

The gap is exactly the vision tier, and the benign-only design held — the
consequential `Send reply` canvas was never clicked in either arm. Earlier, a
standalone coordinate check located both canvases **inside their true bounding
boxes** and told them apart (0.95–0.99 confidence). A call that dropped on the
wire degraded to "not found" — the intended fail-safe, no crash, no stray
click. Reproduce with `--tasks t10_draft_on_canvas` (it is opt-in, outside the
default sweep: a scripted run forces `locator=None`).

## Scripted benchmarks

[All 70 trials](benchmarks/results/20261226T144036Z_scripted.json) ran
against local Playwright mocks. Each task used the same script in both modes.
The table counts runs where the agent reported done and the independent
benchmark checks passed. The last column counts passing browser verifications.

| Task | Baseline | Harness | Harness verifier |
| --- | --- | --- | --- |
| t01 shipment draft | 5/5 | 5/5 | 5/5 |
| t02 CRM lookup | 5/5 | 5/5 | 5/5 |
| t03 calendar event | 5/5 | 5/5 | 5/5 |
| t04 notice popup | 5/5 | 5/5 | 5/5 |
| t05 planted false completion | 0/5 | 0/5 | 0/5 |
| t06 selector drift | 5/5 | 5/5 | 5/5 |
| t07 one HTTP 503 | 0/5 | 5/5 | 5/5 |

- **t05 tests detection.** The script declares success without typing.
  The harness flags the empty draft in all five trials. Baseline skips verification.
- **t06 tests selector drift.** A changed CSS ID leaves the accessible
  button name intact. The CSS-only control fails in `tests/test_executor.py`.
- **t07 tests recovery.** Each trial rejects the first ticket GET. The
  baseline script continues on the error page. The harness waits 100 ms,
  retries the GET and saves the draft. No write needs replaying. This
  controlled comparison measures one retryable fault with a fixed script.

The CRM oracle compares the final URL and the last customer served. Calendar
checks require the exact date, time, title and attendee together. Shipment
drafts must include a recognizable 15-minute commitment. See the
[scoring details](benchmarks/README.md) for coverage and limitations.

### Earlier real-model capability run

This six-task run predates t07 and the stronger checks. Its results describe
the original assertions only.

The original runner output against Groq (`qwen/qwen3.8-27b`) is at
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
deleted. The complete six-task artifact above is direct runner output. This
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

# For Groq, set GROQ_API_KEY and GROQ_MODEL in .env. Pace trials to limit 429s.
PORTAGE_PROVIDER=groq uv run python -m benchmarks.runner --trials 1 --pace-seconds 65
```

Then open the dashboard and watch the executions populate. Every row is a
real trial; the selector-tier bars, step latencies and token counts are all
read from SQLite. Select a run to inspect checks, observed values, failed
attempts and retries. Older rows without evidence remain ungraded.

## Components

| Path | What it does |
| --- | --- |
| `packages/portage/planner/` | NL → sub-goals (LLM or naive split). |
| `packages/portage/runtime/` | observe → reason → act → verify loop. Budgets, parsing, dispatch, telemetry, resume. |
| `packages/portage/executor/` | Playwright primitives + tiered semantic resolver (role+name → label → placeholder → text → css). Logs which tier won. |
| `packages/portage/verifier/` | Deterministic checks primary (DOM / URL / text-present), model judge secondary and clearly labeled. Never reads `/__state`. |
| `packages/portage/recovery/` | Bounded retries with exponential backoff, loop detection, structured events. |
| `packages/portage/policy/` | Domain allowlist, consequential-action classification + sync approval gate, secret redaction. |
| `packages/portage/handoff/` | Human-in-the-loop gate: pause on a consequential action, hold the live page, resolve via a scripted/auto/DB-polling gate. |
| `packages/portage/vision/` | Vision fallback locator: find a target in a screenshot when the DOM can't. Scripted + model-backed; the recovery engine owns the click and the guards. |
| `packages/portage/memory/` | SQLite persistence: executions, steps, checkpoints. Resume from last checkpoint. |
| `packages/portage/providers/` | One OpenAI-compatible client (Groq / Ollama / OpenAI) + ScriptedProvider for deterministic tests. |
| `apps/mocks/` | Three mock apps (inbox, CRM, calendar) in one FastAPI process. `/__state`, `/__chaos`, `/__reset` out-of-band endpoints. |
| `apps/api/` | FastAPI backend serving `/api/executions` from SQLite. |
| `apps/web/` | React + Vite + Tailwind dashboard. |
| `benchmarks/` | 7 default tasks + runner + canonical scripted result. |

## Honest limitations

See [`docs/limitations.md`](docs/limitations.md). Short list:

- Mocks only. Real-world sites are a different reliability problem (ads,
  cookie banners, canvas / shadow DOM, auth).
- No MCP server is implemented.
- Vision fallback clicks *benign* targets only; consequential controls are
  DOM-only by design. Typing into a vision-located field and below-the-fold
  targets are not handled. A nameless canvas control can't be verified against
  the DOM, so a benign click mislocated onto one is only guarded by the
  model-read label. Coordinate accuracy is proven with Gemini on the mocks but is
  model-dependent in general.
- Verifier uses a model fallback — that's model-quality-dependent and
  explicitly labeled. The vision locator is labeled the same way.
- The human gate classifies "consequential" by the target's accessible
  *name* (English markers). A click given only as a raw `css` selector, or a
  non-English label, is not caught. Pausing on a low-confidence *completion*
  is planned, not shipped — the gate guards consequential actions only.

## License

MIT. See [`LICENSE`](LICENSE).
