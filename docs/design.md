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

## Human-in-the-loop: hold the page, don't resume it

The gate pauses before a consequential action and waits for a person. The
non-obvious decision is that it keeps the live browser page **open** and polls,
rather than reusing the checkpoint/resume path. Resume only restores a URL (see
the limitations note): if the agent has typed a reply but not sent it, a
checkpoint restore would lose that text while the history still says "already
happened — do not repeat." The agent could then submit an empty form. Holding
the page is the correct seam for "step in anytime."

Three rules fall out of treating this as *review of an irreversible step*:

- **One approval, one attempt.** An approved write runs once with no retry. A
  retry could submit twice if the first click landed but reported failure —
  the opposite of what review is for.
- **A rejection is a failed outcome, with the note attached.** The guidance
  goes back into the agent's context so it can change course, and the rejection
  counts toward loop detection, so an agent that keeps re-proposing the *same*
  rejected action is eventually stopped (an agent that alternates actions can
  still slip the loop window — that bound is `max_steps`).
- **The wait is excluded from the time budget, and a timeout never approves.**
  A person taking five minutes must not trip `max_seconds` the instant they
  approve; and silence ends the run *interrupted* with no side effect.

Policy stays pure: it only *classifies* an action as consequential. The async
wait lives in the runtime, and the decision is carried over SQLite — the same
store the dashboard reads — so the agent process and the dashboard/API need no
direct channel. That is the whole integration surface.

## Vision fallback: a locator, not a driver

"DOM when it's there, pixels when it isn't." When the tiered resolver finds
nothing, the harness screenshots the page, asks a vision model for the target's
center, and clicks that coordinate. The non-obvious decisions:

- **It lives in the recovery engine, never in `resolve()`.** The verifier's DOM
  checks call `resolve()`; putting vision there would make "deterministic"
  verification depend on a model. Keeping it in recovery means the baseline and
  the verifier never touch it, and vision is strictly opt-in. (The benchmark
  runner does attach a locator — but only when vision is enabled *and* the
  provider isn't the scripted one, so deterministic sweeps stay deterministic.)
- **Benign clicks only; consequential actions are DOM-only.** This is the key
  decision. A pixel click on a nameless control (the whole reason vision exists)
  has no trustworthy ground truth that it is the approved control — the model
  both locates it and names it, so a mislabel is self-consistent. Rather than
  stack model-checks-model mitigations, a consequential action simply never uses
  vision: it is DOM-only, and fails honestly if the DOM can't resolve it. That
  removes the gate-bypass risk entirely instead of trying to bound it.
- **The model only proposes a location.** The locator returns a point and a
  label. The engine validates (in viewport, label matches the request, not a
  control the model reads as consequential) and, where a *named* DOM element
  sits under the point, confirms via `elementFromPoint` that the real element
  matches and isn't consequential. Policy and the human gate never move into the
  model's hands.
- **Trigger on resolution failure, not `css` dominance.** An earlier framing
  pitched triggering when the `css` tier dominates — but a `css` win means the
  element *resolved*. The real signal that the semantic path is dead is finding
  nothing at all, so that is the trigger (and never a timeout, where the click
  may already have landed).
- **A pixel click is verified by effect.** `page.mouse.click(x, y)` always
  succeeds mechanically. The engine polls the page fingerprint (URL + full
  visible body text) for a few seconds after the click; if nothing changes it is
  a failure, visible to loop detection. If the page can't even be read before the
  click, it doesn't click.

Like the verifier's model judge, this is a labeled, model-quality-dependent
signal. The mechanism and every guard are tested against canvas controls no DOM
tier can see, and the coordinate accuracy is confirmed end-to-end with Gemini
(`gemini-3.8-flash`), which located both canvas controls inside their true boxes.
That is one model on the mocks — accuracy on other models and real pages is still
an open measurement.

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
| no checks | (none) | `not_checked` | nobody looked — NOT a failure |
| no checks | pass/fail | low | model-only; weakest signal we emit |

The `not_checked` row is load-bearing. `deterministic_passed` is a bool, so
a task declaring zero checks reports `False` — which reads identically to
"checked and failed" unless the caller consults `deterministic_ran` first.
Conflating those two is how a harness ends up reporting that work failed
when in truth nobody verified it. Any metric built on `passed` must gate on
`deterministic_ran`; the benchmark runner's `verifier_ran` flag exists for
exactly this reason, after an earlier version of the `caught` metric got it
wrong and credited the baseline with catches it never made.

The matrix shape is deliberate. Deterministic is primary; model is a
secondary, labeled signal. A model that disagrees never overrides a
passing deterministic set; it only *lowers* the confidence attached to
that pass. A failing deterministic set is low confidence regardless of
what the model says — the model cannot rescue a task that didn't happen.

## Verifying a `Done` claim mid-run

The verifier also runs *inside* the loop, before a `Done` is accepted —
opt-in via `RuntimeConfig.verify_on_done`, off by default so the standard
benchmark and its published numbers are unchanged. When a task declares
checks and the flag is on, a `Done` is checked against those checks before
the run is allowed to succeed:

- **Page-safe.** A check that reloads a page runs on a throwaway scratch
  page in the same browser context, never the agent's live page — so
  verifying a claim can't destroy typed-but-unsaved text or corrupt the
  final URL. The proof task `t11_self_correcting_done` depends on this: it
  types a draft, claims done before saving, and the reload check must not
  lose the typed text, or the agent's later Save would persist nothing.
- **Three states, not two.** A check that *couldn't be evaluated* (the
  verifier's own page load failed, an unreachable target) is `inconclusive`,
  distinct from a genuine miss. A genuine miss is handed back to the agent
  with the check name and the observed page state — never the expected
  value, which would hand the harness arm the answer and break the A/B.
  Bounded by `max_done_rejections`.
- **Inconclusive → a human, optionally.** When verification is inconclusive
  and a human gate is attached (`gate_unverified_done`), the claim is handed
  to a person: accept as complete (`reason=human_accepted`, never recorded
  as a verified pass) or send back. A fail-closed automated reject, or no
  human in time, ends the run `completion_unverified` / `approval_timeout`,
  not a false success. A *genuine* failure is never gated — a human doesn't
  get to override a deterministic "no".

This is the inner feedback the LLM needs to self-correct: `t11` turns a
false completion (baseline: `oracle=0%`, `false=100%`) into a real one
(harness + flag: `oracle=100%`, `false=0%`, with one mid-run rejection).
The recovery there is *scripted* — it proves the mechanism and its page
safety, not that a live model will catch and fix its own premature claim.

## Why the recovery engine doesn't synthesize actions

The recovery engine retries. It does not rewrite the agent's action with
a different target. The LLM gets to see the failure in the next step's
history and decide a different approach. This keeps the engine small and
reviewable (~110 lines) and keeps the recovery logic outside the model.

The downside: a bad LLM will keep emitting the same failing action. The
loop detector catches that — three identical failures in a four-step
window and the engine short-circuits.

One subtlety worth recording: only the **final outcome** of each
`execute()` call enters the loop window. Counting in-step retries there
would mean a single exhausted step (3 attempts at the default config)
alone meets the threshold, short-circuiting the very next step before the
LLM had one chance to try a different target. Retrying and looping are
different failures and the window must only see the latter.

## Budgets as first-class citizens

`max_steps`, `max_tokens`, `max_seconds` are enforced in the main loop.
A budget exit is not a failure — it's an **interrupted** execution the
store marks differently from a fatal one. A resume then picks it up from
the last checkpoint without re-executing finished work.

Resume does two things, and the second one is the one that matters.
Restoring the browser to the checkpoint URL is the obvious half. The
non-obvious half is **rebuilding the action history from persisted steps**
and appending an explicit "the actions above ALREADY HAPPENED — do not
repeat them" marker. Without that, a resumed agent starts with an empty
context and has to re-derive everything from page state; on any page where
the prior work isn't plainly visible it will redo it, including
consequential actions.

What the harness guarantees: it does not itself replay completed steps,
step indices stay contiguous, and the prior actions are unmissable in the
resumed prompt. What it cannot guarantee: that a given model heeds them.
That line is drawn explicitly in the test and in the README.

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

1. **~~Hook the verifier into the runtime loop.~~** Done — see "Verifying a
   `Done` claim mid-run" above. `verify_on_done` checks a `Done` before
   accepting it and hands a premature claim back to the agent; the
   remaining gap is a *live-model* self-correction result (today's proof is
   scripted).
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
