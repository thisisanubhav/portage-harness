# Roadmap

Delivered phase-by-phase; each landed as one commit after lint + tests.

| # | Phase | Status |
| --- | --- | --- |
| 1 | Env + repo skeleton | shipped |
| 2 | Unified mock workspace (inbox / CRM / calendar) + `/__state`, `/__chaos` | shipped |
| 3 | Playwright executor + tiered semantic resolver | shipped |
| 4 | Provider abstraction + ScriptedProvider | shipped |
| 5 | Planner + agent runtime + first E2E task (slice gate) | shipped |
| 6 | SQLite persistence + checkpoint-resume | shipped |
| 7 | Verifier (deterministic primary, model fallback) | shipped |
| 8 | Recovery engine + policy engine | shipped |
| 9 | Cross-app demo task + injected failure | shipped |
| 10 | Dashboard with live SQLite read | shipped |
| 11 | Benchmark runner + A/B results | shipped |
| 12 | Docs, design doc, demo script | shipped |
| 13 | Human-in-the-loop gate on consequential actions (pause, hold the live page, approve/reject with guidance in the dashboard) | shipped |
| 14 | Vision fallback (benign clicks only): locate a target by screenshot + click by coordinate when DOM resolution fails; consequential controls stay DOM-only. Proven end-to-end with Gemini on the mocks | shipped |
| 15 | Mid-run `Done` verification (`verify_on_done`): check a completion against the page before accepting it, hand a premature claim back to the agent (bounded), page-safe scratch-page reloads | shipped |
| 16 | Low-confidence completion gate (`gate_unverified_done`): when verification is inconclusive, hand the claim to a human — accept (`human_accepted`) or send back — reusing the consequential-action gate | shipped |
| 17 | Benchmark proof task `t11_self_correcting_done` (out of `ALL_TASKS`) + `done_rejections` metric: one scripted sequence shows a false completion with the flag off and a self-corrected one with it on | shipped |

Git log is the audit trail; each commit message states what was built and
what was tested.

## Known limits (held at v1 scope)

See [`limitations.md`](limitations.md) for the long version.

- Mocks only — real-site hardening is out of scope.
- 6 benchmark tasks, not 20 — enough to cover the five surfaces.
- MCP server is stubbed, not implemented.
- Docker not shipped.

## Planned next

1. **Live-model self-correction — measured, and the answer was null.**
   `t12_reply_then_schedule` (live-runnable, answer-free oracle) plus
   `--verify-on-done isolate` now make the A/B possible. Under
   `qwen/qwen3.8-27b` the control arm scored **8/8 confirmed successes and zero
   false completions**, so there was nothing for mid-run verification to
   repair. See [`claims.md`](claims.md) for the table and its limits. The open
   measurement is no longer "does the mechanism work" but **"is there a task
   where a live model actually claims `Done` early"** — eventually-consistent
   writes, ambiguous save states, longer chains. The `vod_on` arm also needs
   re-running at real `n`: rate limits left it at n=1.

   The related read-side gap is **closed**: a check can now poll inside a
   bounded `settle_ms` window and report `inconclusive` rather than a real miss
   when every read stays empty to the deadline, so a lagging read no longer
   pushes the agent to repeat a write. Off by default, per check.
2. **Alt-strategy hints in the recovery engine.** Suggest widened targets
   in the observation when a resolver fails.
3. **Replan trigger when loop detection fires.** Re-invoke the planner
   with failure evidence instead of just stopping.
4. **MCP server** exposing the executor + current execution as tools.
5. **Widen the vision fallback safely.** The fallback (shipped, phase 14)
   triggers on a DOM *resolution failure*, not on `css` dominance — a `css` win
   means the target still resolved, so that earlier framing was wrong. It is
   benign-only, and its coordinate accuracy is now proven end-to-end with Gemini
   on the mocks. What remains: measure accuracy across more models and real
   pages; extend to typing and below-the-fold targets; and, to reach
   *consequential* controls safely, a human-reviewed marked screenshot (approve
   the pixel target, then click the stored point) rather than trusting a
   model-read label.
