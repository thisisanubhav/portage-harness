# Known limitations

This is a working single-machine harness, not a production-ready platform.
Being honest about what it doesn't do is part of the pitch.

## Scope limits intentional at v1

- **Mocks only.** The 3 mock apps are deterministic, server-rendered HTML
  with accessibility-first markup. Real sites are noisier: ad frames,
  cookie banners, shadow DOM, canvas, auth. Each would need a targeted
  primitive.
- **6 tasks, not 20.** The 20-task spec would stretch surface area
  without changing the claim. The 6 tasks exercise single-app, cross-app,
  popup chaos, selector drift, and the honesty test.
- **There is no MCP server.** Not stubbed, not scaffolded — absent. It's
  on the roadmap and `grep -ri mcp packages apps` returns nothing, which
  is the honest state. A 1–2 day follow-up, not a blocker.
- **The dashboard does not show verifier evidence.** Executions, steps,
  tiers, latency and tokens are persisted and rendered; verification
  results are not in the schema and appear only in the benchmark JSON.
- **The dashboard polls every 3s; there is no WebSocket streaming.** The
  Vite config proxies a WS path that nothing currently uses.
- **Docker not shipped.** The one-command script handles local dev.
- **No scheduled/background runs.** Executions are human-initiated via
  CLI or (later) via a dashboard button.

## Behavioural limits worth naming

- **Verification is post-run.** The benchmark invokes the verifier after
  the runtime stops, including failed runs. It does not feed verification
  evidence back to the agent during execution.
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
- **Semantic resolver weakness is logged, not corrected.** When `css`
  wins, the dashboard shows red tier bars. Nothing automatically falls
  back to vision or asks the LLM to try again with a different target.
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

- **The scripted A/B measures reporting honesty, not throughput.** On
  tasks where nothing fails, baseline and harness run identical action
  sequences: recovery only engages on a real failure, and the verifier is
  post-hoc. The headline is "the baseline reports success it didn't
  earn," not "the harness gets more done." This framing is only valid
  for the scripted provider; under a real model the two modes sample
  independently, so the committed Groq run is a single-trial capability
  check, not a powered comparison.
- **t05's catch rate is fault injection, not a real-model result.** The
  100% false-completion that the verifier catches in t05 comes from a
  scripted driver that deliberately claims `done` without acting — the
  same category of controlled fault as `/__chaos`. In the fresh
  twelve-cell real-model run, the declared checks detected **zero** false
  completions; CRM has no oracle, so this is not complete detection coverage.
  The t05 number proves the mechanism works; it is not evidence that real models lie on
  this task set. A task that provokes genuine over-claiming under a real
  model is on the roadmap.
- **The committed scripted run exercises the harness, not model quality.**
  Scripted mode is deterministic and CI-safe; it proves the plumbing, not
  that a model reasons well. A real-model Groq run is committed alongside
  it ([fresh runner output](../benchmarks/results/20261226T125233Z_groq.json))
  as a capability check, not a powered A/B.
- **Six tasks is a small n.** 5 trials x 6 tasks x 2 modes. Enough to
  demonstrate the scripted mechanism; the real-model run uses one trial
  per cell and does not establish a general reliability rate.
- **Assertions cover only part of each instruction.** t02 has no oracle
  assertions: its `oracle_passed=True` is a default, not independent evidence.
  Its harness cell checks the CRM detail URL and heading; baseline has no
  independent completion check. t01 checks a saved draft of at least 20
  characters and no collateral drafts; t04–t06 check a saved nonempty draft.
  These checks do not establish reply quality or the requested 15-minute
  promise. t03's oracle checks title and attendee, and its verifier checks
  attendee text; neither checks the requested event date or time.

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
  names, not a fuzzy marker list.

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
   escape-hatch share would rise, and you'd want a vision fallback.
2. The policy engine's consequential-name list would need per-site
   tuning. You'd curate `allow_hosts` and `consequential_name_markers`
   from a real inventory, not a hunch.

Neither is architectural rework; both are tuning. The components that
would stay intact are the verifier, the checkpoint/resume path, the
budget enforcement, and the oracle/verifier wall for benchmarking.
