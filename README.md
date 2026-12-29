# Portage

**A reliability harness for browser agents.** Honest completion, checkpointed
recovery, and verification that doesn't take the model's word for it.

When a ticket page returned HTTP 503 once, the scripted baseline saved
**0 of 5 drafts**. Portage retried and saved **5 of 5**. Both agents reported
success every time — the difference only showed in the saved state.

[![Dashboard walkthrough showing a failed draft check and a successful retry](docs/portage.gif)](docs/portage.mp4)

[Watch the 90-second captioned demo](docs/portage.mp4) · [Reproduce it](docs/demo.md)

## What this is

A Python + Playwright harness with a React dashboard. It takes an instruction,
drives a browser to completion, **proves** the completion against the real DOM,
and persists every step so a crashed run resumes from the last checkpoint. The
LLM only does reasoning; state, retries, budgets, permissions and verification
are deterministic code you can read.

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

See [`docs/architecture.md`](docs/architecture.md) for the Mermaid version and
[`docs/design.md`](docs/design.md) for the trade-offs.

## Convictions

1. **The harness owns reliability, the LLM owns reasoning.** State, retries,
   checkpoints, budgets, permissions live in code, not in a prompt.
2. **Verification is deterministic by default.** Each task declares DOM/URL
   assertions; the model judge is a weaker, labeled fallback. Confidence is
   `high` only when both agree.
3. **Baselines are honest.** The A/B runs the same agent, same prompts, same
   model, toggling only the recovery + verifier flags. The scoring oracle
   (`/__state`) is forbidden from the verifier.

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
| A click/type that resolved but *timed out* is not blind-retried — the write may already have landed, so the agent is told to verify before repeating, rather than risk a duplicate. | `tests/test_recovery.py::test_effect_unknown_timeout_is_not_retried` |
| With `verify_on_done` (opt-in), a `Done` is checked against the page before it's accepted. A premature claim is handed back, and in a *scripted* run the work then lands (`oracle 0% → 100%`). If the checks can't be evaluated, the run ends unverified — or, with a gate attached and `gate_unverified_done` on, goes to a human. | `tests/test_verify_on_done.py`, `tests/test_benchmark_verify_on_done.py` |

**153 tests. Run `uv run pytest`.** One claim deliberately *not* made: that a
resumed run never redoes work. The harness marks prior actions "already
happened — do not repeat"; whether a model heeds that is a model property. The
test asserts the mechanism, not the model.

## Scripted benchmarks

[All 70 trials](benchmarks/results/20261226T144036Z_scripted.json) ran against
local Playwright mocks, same script in both modes. The table counts runs where
the agent reported done and the independent benchmark checks passed; the last
column counts passing browser verifications.

| Task | Baseline | Harness | Harness verifier |
| --- | --- | --- | --- |
| t01 shipment draft | 5/5 | 5/5 | 5/5 |
| t02 CRM lookup | 5/5 | 5/5 | 5/5 |
| t03 calendar event | 5/5 | 5/5 | 5/5 |
| t04 notice popup | 5/5 | 5/5 | 5/5 |
| t05 planted false completion | 0/5 | 0/5 | 0/5 |
| t06 selector drift | 5/5 | 5/5 | 5/5 |
| t07 one HTTP 503 | 0/5 | 5/5 | 5/5 |

- **t05 (detection):** the script declares success without typing. The harness
  flags the empty draft 5/5; baseline skips verification.
- **t06 (selector drift):** a changed CSS ID leaves the accessible name intact;
  the CSS-only control fails in `tests/test_executor.py`.
- **t07 (recovery):** each trial rejects the first ticket GET. The harness
  retries after 100 ms and saves; the baseline continues on the error page.

Fixed scripts make these repeatability checks, not real-model failure rates.
For scoring coverage and an earlier single-trial real-model run on Groq
(`qwen/qwen3.8-27b`, all 12 cells done, zero CSS fallbacks), see
[`benchmarks/README.md`](benchmarks/README.md).

## Human-in-the-loop: step in before it sends

Before a **consequential** action (send, submit, pay, delete, post) the agent
pauses, holds the live page, and writes an approval request to the SQLite the
dashboard reads. A banner shows the action, target, and a page snapshot:

- **Approve** → the held page resumes and the action runs **once** (approved
  writes are never retried).
- **Reject** → it never reaches the site; your note returns to the agent.
- **No answer** → on timeout the run ends *interrupted*, no side effect, never
  silently approved.

The page stays open (typed text survives) and the wait is off the time budget.
See it live, no API key needed:

```bash
./scripts/dev.sh                          # mocks + api + dashboard
uv run python scripts/handoff_demo.py     # drafts a reply, then pauses to SEND
# open http://127.0.0.1:5173 and Approve or Reject the banner
```

## Vision fallback: DOM when it's there, pixels when it isn't

When the semantic resolver can't find a control — one drawn on a `<canvas>`, an
icon with no accessible name — the harness locates it in a screenshot and
clicks by coordinate instead of giving up, recording the win as the `vision`
tier. It is deliberately narrow:

- **Benign clicks only.** A pixel click on a nameless control has no trustworthy
  ground truth, so a consequential action (Send, Pay, Delete…) is *never*
  performed by vision — it fails honestly instead.
- **DOM first.** Vision runs only after DOM resolution fails, only for a
  `Click`, only for a named target. The model proposes a point and the label it
  read; it never decides whether an action runs.
- **Checked against the page.** The point must be in the viewport, its label
  must match, and any named control under it is confirmed via `elementFromPoint`
  to be the right, non-consequential one. A click that changes nothing (URL or
  body text) is a failure, visible to loop detection.
- **Off by default, cost-capped.** Enable with `PORTAGE_VISION_ENABLED` +
  `PORTAGE_VISION_MODEL`; `PORTAGE_VISION_BASE_URL` / `_API_KEY` run it on a
  separate endpoint (e.g. a text provider for the loop, Gemini for vision).

**Proven end to end.** `t10_draft_on_canvas` draws Save/Send on nameless
canvases, so only vision can click Save. Same Groq loop + Gemini vision
(`gemini-3.8-flash`), vision toggled:

| | Vision **on** | Vision **off** |
| --- | --- | --- |
| Outcome | done + oracle + verified | never saved (`max_seconds`) |
| Steps | 4 | 28 |
| `Save draft` | Gemini clicked after DOM missed twice | DOM exhausted every tier |
| Accidental send | none | none |

The gap is exactly the vision tier, and the Send canvas was never clicked in
either arm. Reproduce with `--tasks t10_draft_on_canvas` (opt-in; a scripted
run forces `locator=None`).

## Quick start

```bash
# Python 3.12 via uv + Chromium
uv sync --extra dev
uv run playwright install chromium

# Web
cd apps/web && npm install && cd ../..

# Env (Groq free key at console.groq.com, or leave empty for scripted/Ollama)
cp .env.example .env

# One command: mocks + API + dashboard
./scripts/dev.sh                  # mocks :8081 · api :8080 · web :5173

# Benchmarks (writes to SQLite, dashboard picks it up live)
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner --trials 5
# For Groq: set GROQ_API_KEY + GROQ_MODEL in .env, and pace to limit 429s.
PORTAGE_PROVIDER=groq uv run python -m benchmarks.runner --trials 1 --pace-seconds 65
```

Every dashboard row is a real trial — selector-tier bars, latencies and token
counts read from SQLite. Select a run to inspect checks, observed values, and
retries.

## Components

| Path | What it does |
| --- | --- |
| `packages/portage/planner/` | NL → sub-goals (LLM or naive split). |
| `packages/portage/runtime/` | observe → reason → act → verify loop. Budgets, parsing, dispatch, telemetry, resume. |
| `packages/portage/executor/` | Playwright primitives + tiered semantic resolver (role+name → label → placeholder → text → css). Logs which tier won. |
| `packages/portage/verifier/` | Deterministic checks primary (DOM / URL / text), model judge secondary and labeled. Never reads `/__state`. |
| `packages/portage/recovery/` | Bounded retries with backoff, loop detection, structured events. |
| `packages/portage/policy/` | Domain allowlist, consequential-action classification + approval gate, secret redaction. |
| `packages/portage/handoff/` | Human-in-the-loop gate: pause, hold the live page, resolve via scripted/auto/DB-polling. |
| `packages/portage/vision/` | Vision fallback locator. Scripted + model-backed; the recovery engine owns the click and the guards. |
| `packages/portage/memory/` | SQLite persistence: executions, steps, checkpoints. |
| `packages/portage/providers/` | One OpenAI-compatible client (Groq / Ollama / OpenAI) + ScriptedProvider. |
| `apps/mocks/` | Three mock apps (inbox, CRM, calendar) in one FastAPI process + `/__state`, `/__chaos`, `/__reset`. |
| `apps/api/` · `apps/web/` | FastAPI backend serving `/api/executions`; React + Vite + Tailwind dashboard. |
| `benchmarks/` | 7 default tasks + runner + canonical scripted result. |

## Honest limitations

See [`docs/limitations.md`](docs/limitations.md). Short list:

- **Mocks only.** Real sites are a different problem (ads, cookie banners,
  shadow DOM, auth). No MCP server yet.
- **Vision clicks benign targets only.** Typing and below-the-fold targets
  aren't handled; a nameless canvas control can't be verified against the DOM,
  so a mislocated benign click is only guarded by the model-read label.
  Coordinate accuracy is proven with Gemini on the mocks but is model-dependent.
- **The model judge** (verifier fallback, vision locator) is
  model-quality-dependent and labeled as such.
- **The human gate** classifies "consequential" by accessible *name* (English
  markers) — a raw `css` selector or non-English label isn't caught. Pausing on
  a low-confidence *completion* is planned, not shipped.

## License

MIT. See [`LICENSE`](LICENSE).
