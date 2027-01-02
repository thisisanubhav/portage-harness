# Every claim, and the test that holds it

Not marketing. Each row has a corresponding test under `tests/`.
**166 tests, all passing. Run `uv run pytest`.**

| Claim | Where |
| --- | --- |
| Semantic targets survive selector drift; CSS targets break on the same drift. | `tests/test_executor.py`, two paired tests against `/__chaos` |
| The verifier catches a "done" claim when the agent did nothing. | `tests/test_verifier.py::test_verifier_catches_an_lying_agent` |
| A resumed run does not replay completed steps, and the agent is told in-context which consequential actions already ran. | `tests/test_memory.py::test_resume_from_checkpoint_does_not_resend_save` |
| Retries inside one step don't get mistaken for an agent stuck in a loop. | `tests/test_recovery.py::test_in_step_retries_do_not_fill_the_loop_window` |
| "No checks declared" is reported as `not_checked`, never as a failure. | `tests/test_verifier.py::test_no_checks_reports_not_checked_not_failed` |
| The API reports `verifier_ran`, so a consumer can tell an unchecked record from a failed one. | `tests/test_api.py::test_api_reports_verifier_ran_so_unchecked_never_reads_as_failed` |
| Policy fail-closed on off-site navigation; the agent corrects and continues. | `tests/test_recovery_integration.py::test_runtime_with_recovery_denies_offsite_navigate` |
| The full cross-app demo (3 apps x 3 tickets) survives mid-run chaos. | `tests/test_demo_scenario.py::test_demo_survives_mid_run_selector_drift` |
| The agent pauses before a consequential action and sends only what a human approves; an approved send runs exactly once; a rejection blocks it and returns the human's note to the agent. | `tests/test_handoff.py` |
| When the DOM resolver finds nothing, the vision fallback locates a *benign* target in a screenshot and clicks it; consequential controls are DOM-only; an off-target, mislabeled, consequential, or no-effect locate is refused, not clicked. | `tests/test_vision.py` |
| A click/type that resolved but *timed out* is not blind-retried. The write may already have landed, so the agent is told to verify before repeating, rather than risk a duplicate. | `tests/test_recovery.py::test_effect_unknown_timeout_is_not_retried` |
| A stale read is inconclusive, not a failed write. With a check's `settle_ms` window set, an empty read is re-read until the deadline; if it is still empty the verdict is `inconclusive` and the claim is never handed back, so the agent does not write a second time. Exactly one write reaches the server. Without a window, a missing value stays a hard failure, which t05 and t11 depend on. | `tests/test_stale_read_inconclusive.py` |
| The API separates "could not tell" from "checks disagreed", so an inconclusive run is not painted as a failure. | `tests/test_api.py::test_api_separates_inconclusive_checks_from_real_disagreement` |
| With `verify_on_done` (opt-in), a `Done` is checked against the page before it's accepted. A premature claim is handed back, and in a *scripted* run the work then lands (`oracle 0% -> 100%`). If the checks can't be evaluated, the run ends unverified, or with a gate attached and `gate_unverified_done` on, goes to a human. | `tests/test_verify_on_done.py`, `tests/test_benchmark_verify_on_done.py` |

| Mid-run verification can be isolated from everything else the harness turns on: `--verify-on-done isolate` runs two full harness arms differing only in that flag, and the override beats a task's own opt-in in both directions. Arms interleave, so a rate limit truncates both alike. | `tests/test_benchmark_t12_live_ab.py` |

## The live-model A/B, and why it came back null

`t11` proves mid-run self-correction with a `ScriptedProvider` hard-coded to
lie, so it cannot say whether a live model makes the mistake unprompted.
`t12_reply_then_schedule` was built to find out: answer-free oracle (any
sensible reply passes), two app surfaces, and a draft that only a `Save draft`
submit persists — so leaving for the calendar destroys unsaved text. Nothing on
the page is misleading and the instruction says "save"; the task is deliberately
**not** rigged to force the failure.

`qwen/qwen3.8-27b` on Groq, vision off, `--verify-on-done isolate`:

| Arm | n | confirmed success | false completions | rejections | steps |
| --- | --- | --- | --- | --- | --- |
| `harness_vod_off` | 8 | 8/8 | **0** | 0 | 9 every trial |
| `harness_vod_on` | 1 | 1/1 | 0 | 0 | 9 |

**The model never claimed `Done` prematurely.** Nine steps and ~10.1k input
tokens on every single trial — it saved the draft before navigating, every
time. With zero false completions in the control arm there is nothing for
`verify_on_done` to repair, so the A/B is null by construction, not by
insufficient power. Three earlier Groq sweeps of `ALL_TASKS` agree: **0 false
completions in 20 scored trials**, 28 across all four runs.

Two honest limits on that table. The `vod_on` arm is n=1 because 7 trials died
on Groq rate limits: the arms ran back-to-back, so the first spent the
per-minute budget and starved the second. That ordering bug is fixed (arms now
interleave, with a regression test) but the run above predates the fix, and the
`vod_on` arm has not been re-measured. And one model on one task is not a
result about models in general.

What this does support: on short, well-labelled, single-save tasks, a competent
model does not fabricate completions, and the premature-`Done` machinery earns
nothing. It is insurance against a failure these tasks do not produce. Whether
it pays on eventually-consistent writes, ambiguous save states, or longer
multi-surface chains is still open — that is where to point it next.

## One claim deliberately not made

That a resumed run never redoes work. The harness marks prior actions "already
happened, do not repeat"; whether a model heeds that is a model property. The
test asserts the mechanism, not the model.

## The vision tier, measured end to end

`t10_draft_on_canvas` draws Save/Send on nameless canvases, so only vision can
click Save. Same Groq loop plus Gemini vision (`gemini-3.8-flash`), vision
toggled:

| | Vision **on** | Vision **off** |
| --- | --- | --- |
| Outcome | done + oracle + verified | never saved (`max_seconds`) |
| Steps | 4 | 28 |
| `Save draft` | Gemini clicked after DOM missed twice | DOM exhausted every tier |
| Accidental send | none | none |

The gap is exactly the vision tier, and the Send canvas was never clicked in
either arm. Reproduce with `--provider groq --tasks t10_draft_on_canvas` and
vision configured; it is opt-in, and a scripted run forces `locator=None`.

Vision can run on a separate endpoint from the reasoning loop:
`PORTAGE_VISION_ENABLED` and `PORTAGE_VISION_MODEL` turn it on, while
`PORTAGE_VISION_BASE_URL` and `PORTAGE_VISION_API_KEY` point it elsewhere, for
example a text provider for the loop and Gemini for vision.

See [`design.md`](design.md) for why vision is a locator and never a driver.
