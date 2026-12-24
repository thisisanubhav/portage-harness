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

> "t05 is paired with an agent that says 'done' on step 1 without doing
> anything. Baseline accepts it. The harness's verifier should catch it."

Switch to dashboard. Point at the row.

> "Baseline: 100% done, 0% confirmed, 100% false completion.
> Harness: 100% caught."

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

Terminal:

```bash
curl -X POST http://127.0.0.1:8081/__chaos \
  -H 'content-type: application/json' \
  -d '{"selector_drift": true}'
# Confirm:
curl -s http://127.0.0.1:8081/__state | jq .chaos
```

Say:

> "selector_drift renames the Save Draft button's CSS id — `btn-save-draft`
> becomes `cta-save-draft-v2`. A CSS-coupled agent breaks. The semantic
> one — role=button, name='Save draft' — doesn't notice."

Run the task again:

```bash
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner \
  --trials 1 --tasks t01_draft_urgent_shipment
```

> "Same task, chaos on, harness still green. Baseline on this one works too
> because the scripted driver uses semantic targets — the real control is
> `tests/test_executor.py::test_css_target_breaks_under_drift`."

## 1:05 — The interrupted-run resume (15s)

Terminal:

```bash
uv run pytest tests/test_memory.py::test_resume_from_checkpoint_does_not_resend_save -v
```

> "This is the resume test. It runs t01 to a budget limit mid-task, the
> store marks the execution 'interrupted', then a second run picks up from
> the last checkpoint. The scripted LLM only emits `done` — it has no
> opportunity to re-click Save Draft. The test asserts the draft count
> stays at exactly 1. No duplicate consequential action."

Green.

## 1:20 — Close (10s)

> "71 tests. One SQLite. One machine. The entire harness is small enough to
> read: ~2.5k lines of Python. The pitch is the bottom of the dashboard —
> real numbers, not slides. If you want the primitive under your Browser
> app, this is what I think it looks like."

End.

## Recording tips

- Use a dark terminal background that matches the dashboard theme.
- Hide the browser URL bar.
- Pre-run `scripts/dev.sh` and the first few benchmark trials so the
  dashboard is populated when recording starts.
- 1080p, no zoom.
