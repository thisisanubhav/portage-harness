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

1. **Live-model self-correction.** The mid-run verifier (phase 15) and its
   `t11` proof are shipped, but the proof is *scripted* — it shows the
   mechanism, not that a real model will catch and fix its own premature
   `Done`. A powered A/B under a live model is the open measurement. A
   related gap: a check reloads once and treats a loaded-but-empty page as a
   real miss — it does not poll for an eventually-consistent write, so a
   lagging read could push the agent to repeat a write.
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
