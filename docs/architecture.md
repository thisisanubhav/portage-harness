# Architecture

> Status: scaffold. Components below are stubbed in Phase 1 and filled in Phases 2–11. See [roadmap](roadmap.md).

## Component diagram

```mermaid
flowchart LR
    U[User / NL task] --> PL[Planner]
    PL --> RT[Agent Runtime<br/>observe → reason → act → verify]
    RT -->|action| EX[Browser Executor<br/>Playwright + semantic selectors]
    EX -->|observation| CTX[Context Manager]
    CTX --> RT
    RT -->|checkpoint| MEM[(SQLite Memory)]
    RT --> VF[Verifier<br/>deterministic + model fallback]
    VF -->|evidence| RT
    RT -->|failure| REC[Recovery Engine<br/>retry, alt-strategy, replan]
    REC --> RT
    RT -.consequential.-> POL[Policy Engine<br/>approvals, budgets, redaction]
    RT --> TEL[Telemetry<br/>latency, tokens, retries]
    TEL -->|WS| DASH[Dashboard]
    RT <--> PROV[Provider<br/>OpenAI-compatible: Groq / Ollama / OpenAI / scripted]

    subgraph Mocks[Mock apps — same process, isolated port]
        INB[Inbox]
        CRM[CRM]
        CAL[Calendar]
        ST{{/__state — oracle only}}
        CH{{/__chaos — fault injector}}
    end
    EX --> Mocks
    BENCH[Benchmark Oracle] -.reads.-> ST
    BENCH -.toggles.-> CH
```

## Principles

1. **Harness owns reliability, LLM owns reasoning.** Retries, checkpoints, budgets, permissions are deterministic code paths.
2. **Deterministic verification first.** `/__state` is oracle-only and the runtime verifier is forbidden from reading it. Per-task assertions live alongside the task definition.
3. **Honest baselines.** Baseline = same runtime, same prompts, same model, recovery/verify flags disabled. Not a different agent.
4. **Semantic selectors with a fallback chain.** Role+accessible-name → text → CSS. Telemetry records which tier won — that's a reliability signal in itself.

## Trade-offs recorded here as they're made

- `aiosqlite` over Postgres: single-machine demo, small write volume, no migration surface.
- One FastAPI process for all three mocks: cheaper than three apps, same deterministic DOM.
- Playwright over CDP: better auto-wait semantics; Playwright's accessibility tree lands the semantic-selector story cheaply.
