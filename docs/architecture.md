# Architecture

## Component diagram

```mermaid
flowchart LR
    U[User / NL task] --> PL[Planner]
    PL --> RT[Agent Runtime<br/>observe → reason → act → verify]
    RT -->|action| REC[Recovery Engine<br/>retry · backoff · loop detect]
    REC -->|action| EX[Browser Executor<br/>Playwright + tiered semantic selectors]
    REC -.-> POL[Policy Engine<br/>allowlist · approver · redact]
    EX -->|observation| RT
    RT -->|step + checkpoint| MEM[(SQLite Memory)]
    RT --> VF[Verifier<br/>deterministic + model fallback]
    VF -->|evidence| OUT[Execution Result]
    RT --> TEL[Telemetry<br/>latency · tokens · tier wins]
    TEL --> DB[(SQLite)]
    DB --> API[FastAPI<br/>/api/executions]
    API --> DASH[Dashboard<br/>React + Tailwind]
    RT <--> PROV[Provider<br/>OpenAI-compat: Groq / Ollama / OpenAI / scripted]

    subgraph Mocks[Mock workspace — one FastAPI process]
        INB[Inbox]
        CRM[CRM]
        CAL[Calendar]
        ST{{/__state — oracle only}}
        CH{{/__chaos — fault injector}}
    end
    EX --> Mocks
    BENCH[Benchmark Oracle] -.reads.-> ST
    BENCH -.toggles.-> CH

    classDef oracle fill:#fff7ed,stroke:#ea580c,color:#9a3412
    class ST,CH,BENCH oracle
```

## The nine components, each in one paragraph

**Planner** (`packages/portage/planner/`). Converts a natural-language
instruction into 2–6 sub-goals. With a provider it asks the LLM for JSON
goals; without one it splits on connectives. The sub-goals are surfaced in
the dashboard and seed the step-level prompt.

**Agent Runtime** (`packages/portage/runtime/`). The loop: observe →
reason → act → verify. Budgets are deterministic (`max_steps`, `max_tokens`,
`max_seconds`). Parsing of the LLM's action tolerates code fences and
surrounding prose but never invents fields. A `done` action is a claim —
verified separately: after the run by default, or mid-run before the claim
is accepted when `verify_on_done` is on (opt-in).

**Browser Executor** (`packages/portage/executor/`). Primitive actions over
Playwright: navigate, click, type, extract, wait, screenshot. Targets are
semantic descriptors (role + accessible name + nth), resolved by a tiered
fallback chain: `role+name → label → placeholder → text → css`. Which tier
won is recorded every step — that's the reliability signal that survives
to the dashboard.

**Context Manager** (inlined in `runtime/prompts.py`). The step prompt
carries the task, sub-goals, current observation, and a trimmed action
history: the last 6 steps verbatim, older steps as one-line summaries.

**Memory** (`packages/portage/memory/`, `packages/portage/db/`).
SQLAlchemy async with aiosqlite. Three tables: `executions`, `steps`,
`checkpoints`. `create_all` at startup; no migrations because the surface
area doesn't warrant them. A checkpoint lands after every successful
non-`done` action. Budget-driven exits are recorded as `interrupted` so a
resume knows to pick them up.

**Recovery Engine** (`packages/portage/recovery/`). Sits between runtime
and executor. On a failed step: retry up to N with exponential backoff.
Loop detection via a rolling window — three identical failures short-circuit
further attempts. All retry / loop / policy events are structured records.
The engine does NOT synthesize new actions; alt-strategy is the LLM's job.

**Verifier** (`packages/portage/verifier/`). Deterministic by default:
per-task `DomCheck` / `UrlCheck` / `TextPresentCheck` assertions declared
on the Task, run against the live browser after the agent says done — or,
opt-in via `verify_on_done`, before the claim is accepted, with any reload
on a scratch page so the agent's live page is untouched.
Optional model judge for a weaker secondary signal. Confidence is `high`
only when both agree; `medium` when deterministic passes alone; `low`
when deterministic fails.

**Policy Engine** (`packages/portage/policy/`). Pure functions, no I/O.
Domain allowlist on `Navigate`. Consequential-action gate: targets whose
accessible name hits a marker (send, submit, pay, charge, delete, remove,
post) require an approver callback. Secret redaction for logs (OpenAI,
Groq, GitHub, Slack, Bearer, long opaque strings).

**Telemetry** (inlined in runtime + executor). Per-step reasoning latency,
per-action duration, per-step tokens, winning-tier counter, recovery events.
Written through the memory store so the dashboard reads real numbers.

## The oracle / verifier wall

The runtime verifier only reads what a production deployment would have —
DOM, URL, re-navigation to the task's own URLs. It is **forbidden from
reading `/__state`**. The oracle, used only by the benchmark runner to
score A/B comparisons, is the one that reads ground truth.

Keeping them separate is what makes the benchmark comparison credible.
If the verifier could read ground truth, it would always pass; the A/B
would be rigged.

## Trade-offs recorded as they were made

- **aiosqlite over Postgres.** Single-machine demo, small write volume,
  no migration surface. SQLAlchemy keeps the door open for Postgres later.
- **One FastAPI process for all three mocks.** Cheaper than three apps,
  one deterministic DOM. The three apps are three route prefixes.
- **Playwright over CDP.** Better auto-wait semantics, cheap accessibility
  tree, straightforward headless-and-headed parity.
- **One OpenAI-compatible client, four providers.** Groq, Ollama's `/v1`
  shim, OpenAI, and ScriptedProvider all share the same `complete()`
  surface. Swapping is a configuration change.
- **Discriminated-union action schema.** Narrow surface = fewer ways for
  the LLM to go off-script. The parser tolerates fence + prose but never
  invents fields.
- **Server-rendered static HTML for the mocks.** No JavaScript framework
  in the mocks means the only DOM variable is the chaos config, which
  makes the injected-failure story the only variable in benchmarks.
- **Recovery engine does not reinterpret LLM intent.** It only re-executes
  what it was handed. Alt-strategy synthesis is the LLM's job on the next
  step, after it sees the failure in history. This stays small and
  reviewable.
