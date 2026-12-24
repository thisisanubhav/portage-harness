# Portage

**A reliability harness for browser agents.**

Portage is the primitive underneath a browser-using agent that makes it actually finish work: honest completion signals, checkpointed recovery, and verification that doesn't take the model's word for it.

> When the water breaks, you carry the boat around the obstacle. Portage does the same thing for an agent whose DOM just shifted or whose nav call just stalled — resume from the last good checkpoint, retry under a different strategy, and *prove* the task landed before marking it done.

## Why this exists

Most "computer-use" demos cheat. The LLM says "I'm done" and the harness nods. Real deployments break the moment a selector moves, a popup appears, or a page half-loads — and worse, they *claim success* while leaving work half-finished.

Portage is designed around three convictions:

1. **The harness owns reliability, the LLM owns reasoning.** State, retries, checkpoints, budgets and permissions live in code, not in a prompt.
2. **Verification is deterministic by default.** Each task declares assertions on DOM, URL, and extracted shape. Model-based verification is a weaker, clearly-labeled fallback.
3. **Baselines must be honest.** The A/B harness runs the same agent, same prompts, same model, with recovery/verify flags toggled. No rigged comparisons.

## Status

Early. Vertical slice landing first. See the [roadmap](docs/roadmap.md).

## Quick start

```bash
# Python 3.12 via uv
uv sync
uv run playwright install chromium

# Node for the dashboard
cd apps/web && npm install && cd ../..

# Set up env
cp .env.example .env
# Fill in GROQ_API_KEY (free at console.groq.com) or leave empty to use local Ollama

# Run everything
./scripts/dev.sh
```

## Architecture

See [docs/architecture.md](docs/architecture.md) for the Mermaid diagram and component breakdown.

Short version:

- **Planner** — NL → structured plan (pydantic schema).
- **Agent Runtime** — observe → reason → act → verify loop.
- **Browser Executor** — Playwright primitives with a semantic-first selector resolver.
- **Context Manager** — summarizes stale steps, caps the window.
- **Memory** — SQLite-backed executions, steps, checkpoints, actions, failures, verifications.
- **Recovery Engine** — bounded retries, exponential backoff, loop detection, alternative strategies, replan trigger, human-approval gate.
- **Verifier** — deterministic assertions primary, model-based secondary (clearly labeled).
- **Policy Engine** — domain allowlist, execution budgets, secret redaction, human approval for consequential actions.
- **Telemetry** — per-action latency, token accounting, selector-tier wins, retry trees.

## Benchmarks

5 tasks across 3 mock apps (inbox, CRM, calendar), each run N trials in baseline mode and harness mode. Oracle scores results from an out-of-band `/__state` endpoint the runtime verifier never touches.

Results are checked in at [benchmarks/results/](benchmarks/results/) with the model ID and run date. No fabricated numbers.

## License

MIT. See [LICENSE](LICENSE).
