# Roadmap

Phase-gated. Each phase lands as one commit after lint + tests.

| Phase | Deliverable | Gate |
| --- | --- | --- |
| 1 | Env + repo skeleton. uv + Python 3.12, FastAPI stubs, Vite+Tailwind shell, Playwright installed, pytest smoke green. | `uv run pytest -q` green, web build green. |
| 2 | Unified mock app (inbox / CRM / calendar) with `/__state` and `/__chaos`. Static server-rendered HTML. | Each mock renders and `/__state` returns a deterministic snapshot. |
| 3 | Playwright executor with semantic selector resolver (role → text → css) and primitive actions. | Executor tests pass against mock. |
| 4 | Provider abstraction (OpenAI-compatible: Groq default, Ollama fallback, OpenAI optional) + `ScriptedProvider` for tests. | Scripted tests green; real Groq call smoke-checked locally. |
| 5 | Planner + agent runtime loop + first benchmark task end-to-end. **Slice gate.** | One task passes under `ScriptedProvider` and (locally) under Groq. |
| 6 | SQLite persistence, checkpoints, resumable executions. | Interrupted task resumes without re-doing completed steps. |
| 7 | Verifier (deterministic primary, model fallback). | Per-task assertions wired; verifier never reads `/__state`. |
| 8 | Recovery engine + policy engine. | Loop detector trips; retry with alt strategy; human-approval gate blocks consequential action. |
| 9 | Cross-app demo task + controlled failure injection. | Demo scenario passes with `/__chaos` enabled. |
| 10 | Dashboard with live WS streaming. | Browser view, timeline, verifier evidence, pause/resume all working. |
| 11 | Benchmark runner + A/B results (baseline vs harness). | Real numbers checked in with model ID and date. |
| 12 | Docs, design doc, Loom script, demo script. | README + architecture doc + 2-page design doc shippable. |

## Known limits (expected at v1 scope)

- Mock apps only — not pointed at real sites.
- MCP surface stubbed, not implemented.
- Docker not shipped in v1.
- 5 benchmark tasks, not 20.

## Future

- MCP server exposing executor primitives as tools.
- Real-site hardening (ad/cookie blocker, popup auto-dismiss policies).
- Vision-first fallback when DOM is useless (canvas, shadow-DOM-heavy UIs).
- Multi-tab orchestration with explicit cross-tab state passing.
