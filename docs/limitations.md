# Known limitations

This is a working single-machine harness, not a production-ready platform.
Being honest about what it doesn't do is part of the pitch.

## Scope limits intentional at v1

- **Mocks only.** The 3 mock apps are deterministic, server-rendered HTML
  with accessibility-first markup. Real sites are noisier: ad frames,
  cookie banners, shadow DOM, canvas, auth. Each would need a targeted
  primitive.
- **Seven default tasks.** The cross-app scenario runs separately in tests.
- **There is no MCP server.** Not stubbed, not scaffolded — absent. It's
  on the roadmap and `grep -ri mcp packages apps` returns nothing, which
  is the honest state. A 1–2 day follow-up, not a blocker.
- **Evidence requires a stored benchmark run.** Older rows have no
  verification history. Baseline deliberately skips verification.
- **The dashboard polls every 3s; there is no WebSocket streaming.** The
  Vite config proxies a WS path that nothing currently uses.
- **Docker not shipped.** The one-command script handles local dev.
- **No scheduled/background runs.** Executions are human-initiated via
  CLI or (later) via a dashboard button.

## Behavioural limits worth naming

- **Mid-run verification is opt-in, and its proof is scripted.** The
  benchmark's scoring verifier still runs *after* the runtime stops. Inside
  the loop, `verify_on_done` (off by default) will check a `Done` against
  the task's checks before accepting it and hand a premature claim back to
  the agent; `gate_unverified_done` escalates an *inconclusive* result to a
  human. Only `t11_self_correcting_done` enables `verify_on_done`, and it is
  kept out of `ALL_TASKS`, so the published numbers don't include it; its
  recovery is a fixed script — it proves the mechanism and its page safety,
  **not** that a live model will catch and fix its own false claim. The gate
  (`gate_unverified_done`) is exercised only by tests — no task, CLI option or
  demo turns it on yet.
  Quote `t11` by its **oracle** rate, not `verified_rate`: in the flag-on
  arm the same checks already gated the finish, so `verified_rate` is close
  to circular. One more gap worth naming: a reload check treats a page that
  loads *without* the expected content as a real failure and does not poll
  for a stale/eventually-consistent read, so with the flag on a lagging read
  could push the agent to repeat a write.
- **The human gate is in the runtime, but the CLI drives it, not a
  running server.** The demo (`scripts/handoff_demo.py`) runs the agent
  as its own process that shares the dashboard's SQLite; the dashboard
  writes the decision and the agent's poll resumes. There is no API
  endpoint that *launches* a run — executions are still started from the
  CLI. A run with no store+recovery can't gate, and constructing one that
  way raises.
- **Recovery engine does not synthesize.** On a failure it retries the
  same action; the LLM gets to try a different approach on the next step.
  A bad LLM in a loop of *failing* actions is caught by loop detection,
  not creative retry.
- **Loop detection only sees failed repeats.** The detector counts
  identical *failing* actions. An agent that repeats a *successful*
  no-op — observed in the first real-model run, where a model emitted
  `screenshot` several times after finishing the task — is invisible to
  it and is only bounded by `max_steps`. We mitigated the specific case
  (the screenshot action is no longer offered when screenshots are off,
  and when offered-but-disabled it now returns a real error so the
  detector can see the repeat), but repeated *successful* actions in
  general remain uncaught.
- **Model judge is model-quality-dependent.** It's explicitly a secondary
  signal. Confidence drops to `medium` when it disagrees with the
  deterministic verifier; the deterministic result always wins. On a
  model that hallucinates verification it would be loud but harmless.
- **Semantic resolver weakness is logged; vision covers only total
  failure.** When `css` wins, the dashboard shows red tier bars — a `css`
  win still means the target *resolved*, so it does not trigger vision.
  The vision fallback engages only when DOM resolution finds *nothing*
  (a canvas control, an unnamed icon): it locates the target in a
  screenshot and clicks by coordinate. Scope is deliberately narrow:
  `Click` only (no typing into a vision-located field), named targets
  only, and — the key limit — **benign actions only**. A consequential
  control (Send, Pay, Delete…) is DOM-only and is never clicked by
  vision; it fails honestly if the DOM can't resolve it, because a pixel
  click on a nameless control has no trustworthy proof it is the approved
  one. Vision does not scroll a below-the-fold target into view.
- **A benign click mislocated onto a nameless consequential control is
  only guarded by the model-read label.** If a named DOM control sits
  under the located point, the harness verifies its real name via
  `elementFromPoint`; a canvas control has no name to verify, so the sole
  guard is that the model reports a non-consequential label. A model that
  both mislocates *and* misreads the label could slip through. The chosen
  mitigation is scope (benign-only) plus the effect check, not a
  second model-checks-model pass.
- **Vision accuracy is model-dependent.** The mechanism and every guard
  are tested deterministically (`tests/test_vision.py`); coordinate
  accuracy was confirmed end-to-end with Gemini (`gemini-3.8-flash`),
  which located both canvas controls inside their true boxes on the mock.
  That is one model on three mock pages, not a guarantee for every model
  on every real page — like the verifier's model judge, the vision locator
  is a clearly-labeled, model-quality-dependent signal.
- **Resume replays the LLM, not the browser.** When an execution
  resumes, the browser is re-navigated to the checkpoint URL. Any
  in-flight typed-but-unsaved state is gone — which is correct, because
  the oracle sees server state only. But it means a resumed run may
  issue one extra re-observe step before the LLM realises it's past the
  work.
- **No-duplicate-work on resume is a mechanism, not a guarantee.** The
  harness restores the checkpoint, declines to replay completed steps,
  and puts the prior actions in the resumed prompt flagged "already
  happened — do not repeat them." A model that ignores that flag will
  still redo consequential work. Enforcing it in code would mean
  idempotency keys per consequential action, which the mocks don't
  model and real sites rarely offer.

## Benchmark limits

- The scripted sweep repeats seven tasks five times in each mode. t05
  injects a false completion. t07 injects a single HTTP 503 on a safe GET.
  Its 0/5 versus 5/5 result applies to a fixed script. A model may decide
  to retry on its own, and persistent outages may exhaust the retry budget.
- The earlier Groq sweep sampled each of six tasks once. It predates the
  CRM oracle, calendar date/time checks, ETA wording checks and t07.
- The CRM oracle checks the last record served and final URL. It cannot
  establish how the agent found that record. The ETA pattern recognizes
  common time commitments but cannot determine intent or reply quality.
  The calendar check requires one matching event, without checking for duplicates.

## Reliability limits

- **Playwright timeouts are page-level, not action-level.** The executor
  uses a 5s default timeout. Pages that take longer than that look like
  failures. Chaos tests that stall 200ms work; a 10s hang would need a
  bigger timeout config per task.
- **No concurrent executions.** The current runtime is single-executor.
  Running 50 tasks at once requires a queue + worker shape we don't
  have.
- **SQLite write throughput is enough for one developer's benchmarks.**
  Production volume wants Postgres.
- **The policy engine's consequential-name markers are English
  substrings.** An agent on a non-English site would bypass them. A
  real policy for a real site would be a allowlist of specific accessible
  names, not a fuzzy marker list. The human-in-the-loop gate inherits
  this: it classifies an action as consequential from the target's
  accessible *name*. A click supplied only as a raw `css` selector (no
  name) is not classified, so it is not gated. There is no key-press /
  Enter action in the schema, so form submits go through a named button,
  which the gate does catch — but "every consequential action is gated"
  holds only for named targets.

## Security caveats

- **No sandboxing.** Playwright uses the host Chromium. For hostile
  inputs, this would need a container + a non-root user + network egress
  controls.
- **Secret redaction is pattern-based.** Pattern-based redaction has
  false negatives (unusual key formats) and false positives (long
  opaque strings that aren't secrets). It is a telemetry safety net,
  not a vault.
- **No prompt-injection defence beyond the policy engine.** A hostile
  page could try to steer the LLM. The best the harness does today is
  refuse off-site navigation and gate consequential actions. A real
  deployment would want content-side defences too.

## What this means for a real deployment

If you took Portage and pointed it at a production site, the two things
that would bite first are:

1. The semantic resolver's `role+name` tier would stop winning so
   dominantly — real pages have weaker accessibility markup. The `css`
   escape-hatch share would rise. The vision fallback (shipped here as a
   tested mechanism, not yet proven with a real model) is the answer when
   resolution fails outright; you would point it at a real vision model
   and measure its accuracy on your pages.
2. The policy engine's consequential-name list would need per-site
   tuning. You'd curate `allow_hosts` and `consequential_name_markers`
   from a real inventory, not a hunch.

Neither is architectural rework; both are tuning. The components that
would stay intact are the verifier, the checkpoint/resume path, the
budget enforcement, and the oracle/verifier wall for benchmarking.
