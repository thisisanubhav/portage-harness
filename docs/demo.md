# Demo script

90-second Loom. Dashboard open, terminal visible on the side.

## 0:00 — Hook (10s)

> "Most computer-use demos cheat. The LLM says 'I'm done' and the
> harness nods. This one doesn't."

(Dashboard shown. Zero executions.)

## 0:10 — Run the honesty test (15s)

Terminal:

```bash
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner \
  --trials 5 --tasks t05_lying_done
```

Say:

> "t05 is a fault-injection test. I pair the runtime with a scripted
> driver that says 'done' on step 1 without doing anything — a planted
> liar, the same idea as injecting selector drift. Baseline accepts the
> claim; the harness verifier should catch it."

Switch to dashboard. Point at the row.

> "Baseline: 100% done, 0% confirmed, 100% false completion.
> Harness: 100% caught."

Be honest about what it is and isn't:

> "This proves the verifier catches a false completion. It does NOT
> claim real models lie this often — in my real-model run the model
> had no false completions detected by its declared checks. t05 tests the
> mechanism, the way a crash test needs a wall you drive into on purpose."

## 0:25 — Run the clean cross-app demo (20s)

Terminal:

```bash
./scripts/dev.sh  # already running
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner \
  --trials 3 --tasks t09_cross_app_followup
```

(Note: t09 isn't in `ALL_TASKS` by default. Pass it explicitly.)

Dashboard: watch 3 harness executions appear.

> "Triage the inbox, pick the top three urgent tickets, draft a referenced
> reply for each, create a follow-up calendar event. Three mock apps, one
> task. All 24 actions use `role + name` — the semantic tier bar is pure
> green on every row."

Click one row. Step table shows every action, its tier, its latency.

## 0:45 — Inject chaos (20s)

**Do NOT poke `/__chaos` by hand here.** `_run_trial` calls `/__reset` at
the start of every trial, `/__reset` replaces the mock state wholesale, and
`chaos` is a field on that state — so hand-set chaos is wiped before the
agent takes its first step and you'd be demoing a clean page. Chaos has to
travel on the Task. `t06_draft_under_drift` exists for exactly this.

Terminal:

```bash
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner \
  --trials 3 --tasks t06_draft_under_drift
```

Say:

> "t06 is the same work as t01, with `selector_drift` on. The Save Draft
> button's CSS id changes — `btn-save-draft` becomes `cta-save-draft-v2` —
> while its accessible name stays 'Save draft'."

Open `benchmarks/scripted_drivers.py` side by side, `driver_t01` next to
`driver_t06`:

> "These two drivers are byte-identical. That's the whole point. Same
> script, drifted DOM, still 100% — because every target is role plus
> accessible name, not a CSS path."

Then the control:

```bash
uv run pytest tests/test_executor.py -k drift -v
```

> "And here's the control, which matters more than the green run: a
> CSS-targeted action against the *same* drift. It breaks. If it didn't,
> the passing run above would prove nothing — a page that never actually
> drifted would also pass."

Both green (`test_css_target_breaks_under_drift` asserts the break).

## 1:05 — The interrupted-run resume (15s)

Terminal:

```bash
uv run pytest tests/test_memory.py -k resume -v
```

> "Two resume tests. The first runs t01 to a budget limit mid-task — after
> the draft is saved. The store marks it 'interrupted', not 'failed', and a
> second run picks up from the last checkpoint."

> "The important part is what the resumed agent is *told*. Restoring the URL
> isn't enough — an agent resuming with an empty context has to re-derive
> everything from the page, and where the prior work isn't visible it redoes
> it. So the harness rebuilds the action history from persisted steps and
> marks it 'already happened — do not repeat them'. The test asserts on the
> actual prompt the provider receives, not just on the outcome."

> "The second test is the one I'd push on if I were reviewing this. The
> prompt builder only keeps the last six actions verbatim and compresses
> older ones to one line. On a 24-action task a compressed `click -> ok`
> tells a resumed agent nothing about *which* ticket it already drafted. So
> that test drives eight steps before the interrupt and asserts the target
> name survives the compression."

Be straight about the boundary:

> "What this guarantees: the harness doesn't replay completed steps and makes
> the prior actions unmissable. What it doesn't guarantee: that a given model
> obeys. That's a model property, and the README says so rather than
> pretending the harness enforces it."

Green.

## 1:20 — Close (10s)

> "83 tests. One SQLite. One machine. The harness itself is small enough to
> read in an afternoon: ~2,300 lines of Python under packages/portage. The
> real numbers, not slides. If you want the primitive under your Browser
> app, this is what I think it looks like."

End.

## Recording tips

- Use a dark terminal background that matches the dashboard theme.
- Hide the browser URL bar.
- Pre-run `scripts/dev.sh` and the first few benchmark trials so the
  dashboard is populated when recording starts.
- 1080p, no zoom.
