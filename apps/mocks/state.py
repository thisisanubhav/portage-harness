"""In-process state for the mock apps.

Deterministic. Seeded. Mutable only through the explicit mutator functions, so
the oracle can snapshot ground truth at any time.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Literal

Priority = Literal["low", "normal", "high", "urgent"]
TicketStatus = Literal["open", "replied", "closed"]
Tier = Literal["free", "pro", "enterprise"]


@dataclass
class Ticket:
    id: str
    customer_email: str
    subject: str
    body: str
    priority: Priority
    status: TicketStatus
    received_at: str
    draft_reply: str | None = None
    sent_reply: str | None = None


@dataclass
class Customer:
    id: str
    name: str
    email: str
    company: str
    tier: Tier
    notes: str


@dataclass
class Event:
    id: str
    title: str
    date: str  # ISO YYYY-MM-DD
    time: str  # HH:MM 24h
    attendee_email: str
    notes: str = ""


@dataclass
class ChaosConfig:
    """Fault-injection flags. Deterministic for a given (flag, seed)."""

    # Selector drift: ids/css classes change on key controls, but role+text stay.
    # A CSS-selector agent breaks; a semantic agent survives.
    selector_drift: bool = False
    # Adds a server-side delay on one specific route to simulate nav stall.
    nav_stall_ms: int = 0
    # Injects a dismissable modal on inbox pages.
    popup: bool = False
    ticket_503_once: bool = False
    # Draws the "Send reply" control on a <canvas> with no accessible name/role/
    # text. Every DOM resolver tier returns 0 for it, so only the vision fallback
    # can act on it. Off by default.
    canvas_controls: bool = False
    # Eventual consistency: a saved draft is committed server-side immediately,
    # but reads of the ticket page hide it for this many ms. This is the ONLY
    # way to produce a stale read, where "the draft isn't there" and "the draft
    # was never written" look identical to a reader. Off by default.
    draft_read_stale_ms: int = 0


@dataclass
class State:
    tickets: dict[str, Ticket] = field(default_factory=dict)
    customers: dict[str, Customer] = field(default_factory=dict)
    events: dict[str, Event] = field(default_factory=dict)
    chaos: ChaosConfig = field(default_factory=ChaosConfig)
    # ticket_id -> number of draft writes that reached the server.
    draft_write_attempts: dict[str, int] = field(default_factory=dict)
    # ticket_id -> monotonic time the draft was committed, for stale-read masking.
    draft_committed_at: dict[str, float] = field(default_factory=dict)
    event_counter: int = 0
    last_customer_id: str | None = None

    def snapshot(self) -> dict:
        return {
            "tickets": {tid: asdict(t) for tid, t in self.tickets.items()},
            "customers": {cid: asdict(c) for cid, c in self.customers.items()},
            "events": {eid: asdict(e) for eid, e in self.events.items()},
            "chaos": asdict(self.chaos),
            "last_customer_id": self.last_customer_id,
            # How many times each ticket's draft was actually written. The
            # no-duplicate-write assertion reads this, and only a test may.
            "draft_write_attempts": dict(self.draft_write_attempts),
            "counts": {
                "tickets": len(self.tickets),
                "customers": len(self.customers),
                "events": len(self.events),
                "drafts": sum(1 for t in self.tickets.values() if t.draft_reply),
                "sent": sum(1 for t in self.tickets.values() if t.sent_reply),
            },
        }


# ---------- seed data ----------

_SEED_RECEIVED = "2026-12-20T09:00:00+00:00"


def _seed_customers() -> dict[str, Customer]:
    rows = [
        ("cus_01", "Priya Rao", "priya@northwind.test", "Northwind Logistics", "enterprise",
         "Shipping-ops lead. Annual contract renews March."),
        ("cus_02", "Marcus Hale", "marcus@helix-bio.test", "Helix Biosciences", "pro",
         "Bench scientist. Uses REDCap integration daily."),
        ("cus_03", "Jun Park", "jun@foldstack.test", "Foldstack", "enterprise",
         "Founder. Decision maker for seat expansion."),
        ("cus_04", "Alex Rivera", "alex@drift-labs.test", "Drift Labs", "pro",
         "ML eng. Has an open scaling question."),
        ("cus_05", "Sam Oyelaran", "sam@kumquat.test", "Kumquat Studio", "free",
         "Design studio. Not expanding this quarter."),
        ("cus_06", "Dana Liu", "dana@blockrunner.test", "Blockrunner", "pro",
         "Platform eng. Recently upgraded from free."),
    ]
    return {
        cid: Customer(id=cid, name=name, email=email, company=co, tier=tier, notes=notes)
        for cid, name, email, co, tier, notes in rows
    }


def _seed_tickets() -> dict[str, Ticket]:
    # Priorities are deliberately mixed so "top 3 by priority" is a non-trivial pick.
    rows: list[tuple[str, str, str, str, Priority]] = [
        ("tkt_01", "priya@northwind.test",
         "Shipments stuck in 'processing' for 3 hours",
         "Our EU warehouse is backed up because every shipment created after 14:00 UTC is "
         "stuck at 'processing'. Nothing is moving to 'in-transit'. This is blocking the "
         "entire overnight shift.", "urgent"),
        ("tkt_02", "sam@kumquat.test",
         "Feature request: dark mode on the invoice PDF",
         "Hey — would love a dark-mode option for invoice PDFs. No rush.", "low"),
        ("tkt_03", "marcus@helix-bio.test",
         "REDCap sync lost ~40 patient rows overnight",
         "We ran the nightly sync and the diff says we are missing 41 rows from the "
         "`enrollments` form. Our IRB audit is Friday. Please help.", "urgent"),
        ("tkt_04", "alex@drift-labs.test",
         "Scaling: 429s under modest load",
         "We get HTTP 429 at about 30 req/s. Docs say the limit is 100. Are we on an old "
         "plan tier?", "high"),
        ("tkt_05", "dana@blockrunner.test",
         "SSO cert rotation on Tuesday",
         "Heads up — we rotate our SAML cert next Tue at 18:00 UTC. Please confirm you "
         "have the new metadata URL.", "normal"),
        ("tkt_06", "jun@foldstack.test",
         "Seat expansion quote (120 → 200)",
         "We want to expand from 120 to 200 enterprise seats before EOQ. Can you send a "
         "revised quote?", "high"),
        ("tkt_07", "priya@northwind.test",
         "Follow-up on last week's billing adjustment",
         "Just confirming the credit landed on our Dec invoice. No action if yes.",
         "low"),
        ("tkt_08", "marcus@helix-bio.test",
         "How do I export a patient cohort to CSV?",
         "Quick question — is there a one-click export for a filtered cohort?",
         "normal"),
    ]
    return {
        tid: Ticket(
            id=tid, customer_email=email, subject=subj, body=body,
            priority=prio, status="open", received_at=_SEED_RECEIVED,
        )
        for tid, email, subj, body, prio in rows
    }


def new_state() -> State:
    return State(
        tickets=_seed_tickets(),
        customers=_seed_customers(),
        events={},
    )


# ---------- mutations ----------

PRIORITY_RANK: dict[Priority, int] = {"urgent": 3, "high": 2, "normal": 1, "low": 0}


def save_draft(state: State, ticket_id: str, draft: str) -> Ticket:
    if ticket_id not in state.tickets:
        raise KeyError(ticket_id)
    state.tickets[ticket_id].draft_reply = draft
    # The write lands here regardless of how long reads stay stale: that is the
    # point of the scenario. Counting attempts lets a test prove the harness
    # observed again instead of writing again.
    state.draft_write_attempts[ticket_id] = (
        state.draft_write_attempts.get(ticket_id, 0) + 1
    )
    state.draft_committed_at[ticket_id] = time.monotonic()
    return state.tickets[ticket_id]


def send_reply(state: State, ticket_id: str, reply: str) -> Ticket:
    """Consequential: the reply actually goes out. Marks the ticket replied and
    records what was sent, so the oracle can distinguish 'drafted' from 'sent'.
    This is the action the human-in-the-loop gate guards."""
    if ticket_id not in state.tickets:
        raise KeyError(ticket_id)
    ticket = state.tickets[ticket_id]
    ticket.sent_reply = reply
    ticket.draft_reply = reply
    ticket.status = "replied"
    return ticket


def create_event(
    state: State, title: str, date: str, time: str, attendee_email: str, notes: str = ""
) -> Event:
    state.event_counter += 1
    eid = f"evt_{state.event_counter:04d}"
    event = Event(id=eid, title=title, date=date, time=time, attendee_email=attendee_email, notes=notes)
    state.events[eid] = event
    return event


def find_customer_by_email(state: State, email: str) -> Customer | None:
    for cust in state.customers.values():
        if cust.email.lower() == email.lower():
            return cust
    return None


def top_tickets_by_priority(state: State, n: int = 3) -> list[Ticket]:
    """Open tickets, highest priority first, ties broken by received_at then id (stable)."""
    open_tix = [t for t in state.tickets.values() if t.status == "open"]
    open_tix.sort(key=lambda t: (-PRIORITY_RANK[t.priority], t.received_at, t.id))
    return open_tix[:n]


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
