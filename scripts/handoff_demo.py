"""Human-in-the-loop demo: the agent pauses before sending, and waits for you.

Run the stack in one terminal:

    ./scripts/dev.sh                 # mocks :8081, api :8080, web :5173

and this in another:

    uv run python scripts/handoff_demo.py

The agent drafts a reply, then tries to SEND it — a consequential action. It
pauses, writes an approval request to the same SQLite the dashboard reads, and
holds the live browser page. Open http://127.0.0.1:5173, and you'll see a
"waiting for you" banner. Approve it and the reply goes out; reject it (with a
note) and nothing is sent and your guidance lands back in the agent's context.

Deterministic on purpose: a ScriptedProvider supplies the actions, so no model
or API key is needed and the only variable in the demo is your decision.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from urllib.request import Request, urlopen

from portage.config import settings
from portage.db import init_db, make_engine, make_sessionmaker
from portage.executor import BrowserExecutor
from portage.handoff import DbPollingGate
from portage.memory import MemoryStore
from portage.planner import plan as make_plan
from portage.providers import ScriptedProvider
from portage.recovery import RecoveryConfig, RecoveryEngine
from portage.runtime import AgentRuntime, RuntimeConfig
from portage.schemas.task import Task
from portage.verifier import verify
from portage.verifier.checks import TextPresentCheck


def _post(url: str, body: dict | None = None) -> None:
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, method="POST", headers={"content-type": "application/json"})
    with urlopen(req, timeout=5):
        pass


def _build_task(mock: str) -> Task:
    return Task(
        id="t08_send_urgent_reply",
        title="Send a reply to the urgent shipment ticket",
        instruction=(
            "Open the inbox, find Priya's urgent ticket about shipments stuck in "
            "'processing', draft a reply promising a 15-minute ETA, and SEND it. "
            "Sending is consequential — it requires human approval."
        ),
        start_url=f"{mock}/inbox",
        verifier_hints=["Ticket tkt_01 should show 'Reply sent.' after the send."],
        verifier_checks=[
            TextPresentCheck(
                name="reply-was-sent",
                navigate_to=f"{mock}/inbox/tkt_01",
                text="Reply sent.",
            ),
        ],
    )


_DEFAULT_REPLY = "Hi Priya — we're on it. Expect an ETA update within 15 minutes."


def _script(reply: str = _DEFAULT_REPLY) -> list[str]:
    return [
        json.dumps({"kind": "click", "target": {"role": "link", "name": "Shipments stuck"}}),
        json.dumps({"kind": "type", "target": {"role": "textbox", "name": "Draft reply"},
                    "text": reply, "clear": True}),
        json.dumps({"kind": "click", "target": {"role": "button", "name": "Send reply"}}),
        json.dumps({"kind": "done", "summary": "Reply sent after approval."}),
    ]


async def main() -> None:
    parser = argparse.ArgumentParser(description="Human-in-the-loop handoff demo")
    parser.add_argument("--mock", default=settings.portage_mock_url)
    parser.add_argument("--db", default=settings.portage_db_url)
    parser.add_argument("--timeout", type=float, default=600.0, help="seconds to wait for you")
    parser.add_argument("--reply", default=_DEFAULT_REPLY, help="draft reply text to compose")
    args = parser.parse_args()

    _post(f"{args.mock}/__reset")

    engine = make_engine(args.db)
    await init_db(engine)
    store = MemoryStore(make_sessionmaker(engine))
    task = _build_task(args.mock)

    print("→ Running. The agent will pause at 'Send reply' and wait for you.")
    print("  Open the dashboard: http://127.0.0.1:5173  (Approve or Reject the banner)\n")

    try:
        async with BrowserExecutor(headless=settings.portage_headless) as ex:
            recovery = RecoveryEngine(ex, RecoveryConfig(max_retries_per_step=1))
            runtime = AgentRuntime(
                provider=ScriptedProvider(_script(args.reply), model="scripted-demo"),
                executor=ex,
                config=RuntimeConfig(max_steps=15, max_seconds=60),
                store=store,
                recovery=recovery,
                gate=DbPollingGate(store, poll_interval_s=1.0, timeout_s=args.timeout),
            )
            record = await runtime.run(await make_plan(task))

            verification = None
            if record.success:
                result = await verify(
                    executor=ex, task_id=task.id, execution_id=record.execution_id,
                    checks=task.verifier_checks,
                )
                verification = {
                    "passed": result.passed,
                    "confidence": result.confidence,
                    "duration_ms": result.duration_ms,
                    "checks": [
                        {"name": e.name, "kind": e.kind, "ok": e.ok, "detail": e.detail}
                        for e in result.evidence
                    ],
                }
            events = [
                {"step_index": e.step_index, "kind": e.kind, "detail": e.detail,
                 "recovered": e.recovered}
                for e in recovery.events
            ]
            await store.save_evidence(record.execution_id, verification, recovery=events)

        decisions = await store.list_approvals(record.execution_id)
        verdict = decisions[-1].status if decisions else "n/a"
        print(f"\n← Done. reason={record.reason} success={record.success} approval={verdict}")
        if record.reason == "approval_timeout":
            print("  No decision arrived in time — nothing was sent. The run is "
                  "resumable, though a resume restores the checkpoint URL only, "
                  "so text typed but not saved is not carried over.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
