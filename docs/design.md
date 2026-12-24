# Design notes

Two-page summary of the non-obvious decisions. Pairs with
[`architecture.md`](architecture.md), which covers the shape.

## Why this project exists

Most computer-use demos treat the agent loop as the product. The LLM picks
an action, the harness runs it, the LLM says it's done, the harness
believes it. In practice this fails in three predictable ways:

1. **Selector drift.** A/B tests, redesigns, or ordinary CSS churn move
   elements the agent memorized. The agent clicks the wrong thing — or
   nothing — and keeps going.
2. **False completion.** The LLM is a trained next-token predictor. Asked
   "did you do it?" it often says yes. Production needs an independent
   signal.
3. **Mid-run state loss.** Browsers crash, APIs timeout, selectors stall.
   Without checkpointing, the agent either re-does consequential work
   (duplicates) or drops the task on the floor.

Portage is the primitive underneath. The LLM does reasoning; everything
else is deterministic code.

## The verifier / oracle wall

**The loudest-but-easiest-to-miss thing in the repo.**

The runtime verifier may only read what a real deployment would have: the
DOM, the URL, re-navigating to the task's own pages. The benchmark oracle
reads `/__state` out-of-band. They live in different files and the
verifier does not import the oracle.

If the verifier could read `/__state`, every verification would pass and
the A/B comparison would be meaningless. The wall is the whole reason the
false-completion numbers in `benchmarks/results/*.json` are credible.

## The tiered semantic resolver

`role+name → label → placeholder → text → css`. Every step records which
tier won in `BrowserExecutor.tier_counts`, surfaced to the dashboard as
a thin bar on every execution row.

The pitch's reliability claim is measurable, not asserted: on the clean
benchmark run, `role+name` wins 100% of resolutions. The test
`test_semantic_target_survives_selector_drift` enforces it under
`/__chaos`. The paired test `test_css_target_breaks_under_drift` is the
control — if a CSS-coupled agent DIDN'T break under drift, the demo would
prove nothing.

## Why the baseline is the same runtime

The temptation is to make the baseline a different, dumber agent. That's
cheating — the comparison would reduce to "this harness is better than
nothing." Portage's baseline is the *same* runtime, *same* prompts,
*same* model, with the recovery engine detached and the verifier not
called for scoring.

The only thing that moves is the harness. The verifier catching the
lying-done agent (t05) is the harness alone.

## Confidence levels in the verifier

| deterministic | model | confidence | treatment |
| --- | --- | --- | --- |
| pass | pass | high | both agree |
| pass | (none) | medium | det passes; nothing to corroborate |
| pass | fail | medium | det wins, disagreement surfaced as evidence |
| fail | * | low | the task did not land; stop |

The matrix shape is deliberate. Deterministic is primary; model is a
secondary, labeled signal. A model that disagrees never overrides a
passing deterministic set; it only *lowers* the confidence attached to
that pass. A failing deterministic set is low confidence regardless of
what the model says — the model cannot rescue a task that didn't happen.

## Why the recovery engine doesn't synthesize actions

The recovery engine retries. It does not rewrite the agent's action with
a different target. The LLM gets to see the failure in the next step's
history and decide a different approach. This keeps the engine small and
reviewable (~110 lines) and keeps the recovery logic outside the model.

The downside: a bad LLM will keep emitting the same failing action. The
loop detector catches that — three identical failures in a four-step
window and the engine short-circuits.

## Budgets as first-class citizens

`max_steps`, `max_tokens`, `max_seconds` are enforced in the main loop.
A budget exit is not a failure — it's an **interrupted** execution the
store marks differently from a fatal one. `resume()` then picks it up
from the last checkpoint without re-executing finished work. The resume
test proves no duplicate consequential actions (the "save draft" button
is not clicked twice).

## What's out of scope for v1

- **Real-site hardening.** Ads, cookie banners, canvas-heavy apps,
  shadow-DOM-heavy UIs, auth flows. Each would need its own primitives.
- **MCP server.** The scaffold is there, the surface isn't. Three days
  of work when it matters.
- **Vision-first fallback.** When the DOM is unusable (image maps,
  canvas), screenshots + a vision model are the answer. We log screenshot
  paths today but don't act on them.
- **Multi-tab orchestration.** The executor is single-tab. Cross-tab
  work would need an explicit state-passing shape.
- **Distributed runtime.** Everything lives in one process. For
  production volume, the runtime would need a queue + worker shape with
  Postgres instead of SQLite.

## What I'd do next

1. **Hook the verifier into the runtime loop.** Today it runs after
   `done`. It should also be callable mid-run so the agent can be told
   "that step's evidence looks wrong, try again" without waiting for the
   full task. This becomes the inner feedback the LLM needs to self-correct.
2. **Alt-strategy hints in the recovery engine.** On a resolver failure,
   synthesize a slightly-looser target (e.g. drop the `exact` flag, widen
   the role) and surface it in the observation as a *suggestion* for the
   LLM. Still not synthesizing; nudging.
3. **Replan trigger.** When loop detection trips, the runtime should
   re-invoke the planner with the failure evidence, not just stop.
4. **MCP server.** Wrap the executor primitives and the current execution
   as MCP tools so other agents can drive Portage.
5. **Vision fallback when `tier_counts["css"]` dominates.** That's the
   signal that the semantic path has failed on a page; a screenshot + a
   vision call is the escape hatch.
