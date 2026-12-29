# Portage

**A reliability harness for browser agents.** Honest completion, checkpointed
recovery, and verification that doesn't take the model's word for it.

A ticket page returned HTTP 503 once. The scripted baseline saved **0 of 5
drafts**. Portage retried and saved **5 of 5**. Both agents reported success
every time; the difference only showed in the saved state.

[![Dashboard walkthrough showing a failed draft check and a successful retry](docs/portage.gif)](docs/portage.mp4)

[Watch the 90-second captioned demo](docs/portage.mp4) · [Reproduce it](docs/demo.md)

## What it does

An agent that says "done" is making a claim, not a report. Portage drives a
browser to completion and then refuses to take the claim at face value.

**It retries what broke.** Portage backed off, tried the page again, and saved
the draft; the baseline carried on against the error page. Every step is also
checkpointed to SQLite, so a crashed run can resume instead of starting over.

**It checks the claim before accepting it.** With `verify_on_done` (opt-in), a
`Done` is tested against the real DOM first. In a separate scripted run the
agent claims done before saving; Portage reloads the ticket, finds no draft,
and hands the claim back with the failing check's name and what was on the
page, never the expected value. The agent saves, and the work lands.

**It asks a person before anything irreversible.** Send, submit, pay, delete and
post pause the run and hold the live page. Approve and it runs exactly once.
Reject and it never reaches the site, and your note goes back to the agent. No
answer and the run ends interrupted, never silently approved.

**It finds controls by meaning,** resolving `role+name -> label -> placeholder
-> text -> css` and logging which tier won, so drift that breaks a CSS target
leaves the accessible name intact.

## The rule it is built on

**"Not checked" is never "failed."** A task declaring no checks reports
`not_checked`, and the baseline never runs the verifier at all, so the dashboard
shows it as "Not checked", not as a failure. The LLM does the reasoning; state,
retries, budgets, permissions and verification are deterministic code you can
read.

## Quick start

```bash
uv sync --extra dev                     # Python 3.12 via uv
uv run playwright install chromium
cd apps/web && npm install && cd ../..

cp .env.example .env                    # Groq key optional; scripted needs none
./scripts/dev.sh                        # mocks :8081 · api :8080 · web :5173
```

With that running, see the human gate in a second terminal, no API key needed:

```bash
uv run python scripts/handoff_demo.py   # drafts a reply, then pauses to SEND
# open http://127.0.0.1:5173 and Approve or Reject the banner
```

The published sweep is 70 scripted trials on local mocks; fixed scripts make
these repeatability checks, not real-model failure rates. To run them, see
[`benchmarks/README.md`](benchmarks/README.md).

## Read on

[Claims and their tests](docs/claims.md) ·
[Architecture](docs/architecture.md) ·
[Design notes](docs/design.md) ·
[Benchmarks](benchmarks/README.md) ·
[Limitations](docs/limitations.md)

It runs against mocks, not real sites, so ads, cookie banners, shadow DOM and
auth are untouched problems. The model judge and the optional vision fallback
are model-quality-dependent and labeled as such, and the human gate classifies
"consequential" by English accessible name.

## License

MIT. See [`LICENSE`](LICENSE).
