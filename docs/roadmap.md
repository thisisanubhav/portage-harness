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

Git log is the audit trail; each commit message states what was built and
what was tested.

## Known limits (held at v1 scope)

See [`limitations.md`](limitations.md) for the long version.

- Mocks only — real-site hardening is out of scope.
- 6 benchmark tasks, not 20 — enough to cover the five surfaces.
- MCP server is stubbed, not implemented.
- Docker not shipped.

## Planned next

1. **Mid-run verifier.** Move the verifier from end-of-task into an inner
   feedback loop the LLM can read. This also unlocks a second
   human-in-the-loop trigger: pausing on a *low-confidence completion*, not
   only on a consequential action (the gate's completion trigger is designed
   but not shipped for exactly this reason).
2. **Alt-strategy hints in the recovery engine.** Suggest widened targets
   in the observation when a resolver fails.
3. **Replan trigger when loop detection fires.** Re-invoke the planner
   with failure evidence instead of just stopping.
4. **MCP server** exposing the executor + current execution as tools.
5. **Vision fallback** when `tier_counts["css"]` dominates — the signal
   that the semantic path has broken for a page.
