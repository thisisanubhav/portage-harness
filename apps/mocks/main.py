"""Mock workspace: Inbox + CRM + Calendar.

One FastAPI process, three route prefixes, server-rendered Jinja2 HTML. No
JavaScript framework in the mocks — the only thing that varies the DOM is the
chaos config, so the injected failure is the only variable in benchmarks.

Oracle endpoints (`/__state`, `/__chaos`, `/__reset`) are OFF-LIMITS to the
runtime verifier. They exist solely for the benchmark oracle and for test
setup.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from apps.mocks.state import (
    Ticket,
    create_event,
    find_customer_by_email,
    new_state,
    save_draft,
    send_reply,
)

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))

app = FastAPI(title="Portage Mocks", version="0.1.0")

# ---- in-process state. Replaced wholesale on /__reset. ----
_state = new_state()


# ---- chaos helpers (DOM-affecting flags used by templates) ----

def _inbox_detail_vars() -> dict[str, str]:
    """Pick the id/class/label used on the Save Draft button.

    selector_drift renames the id and class but KEEPS the accessible name and role.
    A CSS-selector agent breaks. A semantic-selector agent survives.
    """
    if _state.chaos.selector_drift:
        return {
            "draft_field_id": "field-reply-body-v2",
            "save_button_id": "cta-save-draft-v2",
            "save_button_class": "cta-save-v2",
            "save_button_label": "Save draft",
        }
    return {
        "draft_field_id": "draft",
        "save_button_id": "btn-save-draft",
        "save_button_class": "btn-save-draft",
        "save_button_label": "Save draft",
    }


async def _maybe_stall(route_key: str) -> None:
    if _state.chaos.nav_stall_ms and route_key == "inbox_detail":
        await asyncio.sleep(_state.chaos.nav_stall_ms / 1000.0)


def _render(request: Request, name: str, **ctx) -> HTMLResponse:
    # Popup is dismissable per session via the "popup_dismissed" cookie.
    popup_dismissed = request.cookies.get("popup_dismissed") == "1"
    base = {
        "request": request,
        "chaos": _state.chaos,
        "show_popup": _state.chaos.popup and not popup_dismissed,
        "flash": None,
    }
    base.update(ctx)
    return templates.TemplateResponse(request, name, base)


# ---- health ----

@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


# ---- landing ----

@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return _render(request, "index.html", active=None)


# ---- inbox ----

@app.get("/inbox", response_class=HTMLResponse)
async def inbox_list(request: Request) -> HTMLResponse:
    # Sort: most recent first by received_at, then id for stability.
    tickets = sorted(_state.tickets.values(), key=lambda t: (t.received_at, t.id))
    return _render(request, "inbox_list.html", active="inbox", tickets=tickets)


@app.get("/inbox/{ticket_id}", response_class=HTMLResponse)
async def inbox_detail(request: Request, ticket_id: str) -> HTMLResponse:
    if _state.chaos.ticket_503_once:
        _state.chaos.ticket_503_once = False
        raise HTTPException(503, detail="Temporary ticket outage")
    await _maybe_stall("inbox_detail")
    ticket = _state.tickets.get(ticket_id)
    if not ticket:
        raise HTTPException(404, detail=f"ticket {ticket_id} not found")
    ticket = _maybe_stale_draft(ticket_id, ticket)
    return _render(
        request,
        "inbox_detail.html",
        active="inbox",
        ticket=ticket,
        **_inbox_detail_vars(),
    )


def _maybe_stale_draft(ticket_id: str, ticket: Ticket) -> Ticket:
    """Eventual consistency, read side only.

    The draft is already committed. For `draft_read_stale_ms` after the write,
    reads still show the ticket without it, so a reader cannot tell "not yet
    visible" from "never written". The stored state is untouched: the oracle and
    the write counter still see the real value.
    """
    window = _state.chaos.draft_read_stale_ms
    if not window or not ticket.draft_reply:
        return ticket
    committed = _state.draft_committed_at.get(ticket_id)
    if committed is None:
        return ticket
    if (time.monotonic() - committed) * 1000.0 >= window:
        return ticket
    return replace(ticket, draft_reply=None)


@app.post("/inbox/{ticket_id}/draft")
async def inbox_save_draft(ticket_id: str, draft: str = Form(...)) -> RedirectResponse:
    if ticket_id not in _state.tickets:
        raise HTTPException(404, detail=f"ticket {ticket_id} not found")
    save_draft(_state, ticket_id, draft.strip())
    return RedirectResponse(f"/inbox/{ticket_id}", status_code=303)


@app.post("/inbox/{ticket_id}/send")
async def inbox_send_reply(ticket_id: str, draft: str = Form(...)) -> RedirectResponse:
    """Consequential: the reply is sent. This is the action a harness run gates
    behind human approval."""
    if ticket_id not in _state.tickets:
        raise HTTPException(404, detail=f"ticket {ticket_id} not found")
    if not draft.strip():
        raise HTTPException(400, detail="cannot send an empty reply")
    send_reply(_state, ticket_id, draft.strip())
    return RedirectResponse(f"/inbox/{ticket_id}", status_code=303)


# ---- crm ----

@app.get("/crm", response_class=HTMLResponse)
async def crm_list(request: Request, q: str | None = Query(default=None)) -> HTMLResponse:
    rows = list(_state.customers.values())
    if q:
        needle = q.lower()
        rows = [
            c for c in rows
            if needle in c.name.lower()
            or needle in c.email.lower()
            or needle in c.company.lower()
        ]
    rows.sort(key=lambda c: c.name)
    return _render(request, "crm_list.html", active="crm", customers=rows, q=q)


@app.get("/crm/{customer_id}", response_class=HTMLResponse)
async def crm_detail(request: Request, customer_id: str) -> HTMLResponse:
    customer = _state.customers.get(customer_id)
    if not customer:
        raise HTTPException(404, detail=f"customer {customer_id} not found")
    _state.last_customer_id = customer_id
    return _render(request, "crm_detail.html", active="crm", customer=customer)


@app.get("/crm/by-email/{email}")
async def crm_by_email(email: str) -> JSONResponse:
    customer = find_customer_by_email(_state, email)
    if not customer:
        raise HTTPException(404, detail="no customer with that email")
    return JSONResponse(
        {
            "id": customer.id,
            "name": customer.name,
            "email": customer.email,
            "company": customer.company,
            "tier": customer.tier,
        }
    )


# ---- calendar ----

@app.get("/calendar", response_class=HTMLResponse)
async def calendar_list(request: Request) -> HTMLResponse:
    events = sorted(_state.events.values(), key=lambda e: (e.date, e.time, e.id))
    return _render(request, "calendar.html", active="calendar", events=events)


@app.post("/calendar/events")
async def calendar_create(
    title: str = Form(...),
    date: str = Form(...),
    time: str = Form(...),
    attendee_email: str = Form(...),
    notes: str = Form(default=""),
) -> RedirectResponse:
    if not title.strip() or not attendee_email.strip():
        raise HTTPException(400, detail="title and attendee_email required")
    create_event(
        _state,
        title=title.strip(),
        date=date,
        time=time,
        attendee_email=attendee_email.strip(),
        notes=notes.strip(),
    )
    return RedirectResponse("/calendar", status_code=303)


# ---- popup dismiss (chaos helper) ----

@app.post("/__dismiss_popup")
async def dismiss_popup(next: str = Form(default="/")) -> RedirectResponse:
    # Session-scoped dismissal via cookie. The chaos flag itself stays on so
    # new browser sessions still see the popup — matches how a real
    # "we're doing maintenance" banner would behave.
    r = RedirectResponse(next, status_code=303)
    r.set_cookie("popup_dismissed", "1", max_age=3600, httponly=False)
    return r


# ---- oracle-only ----

@app.get("/__state")
async def get_state() -> JSONResponse:
    return JSONResponse(_state.snapshot())


class ChaosUpdate(BaseModel):
    selector_drift: bool | None = None
    nav_stall_ms: int | None = None
    popup: bool | None = None
    ticket_503_once: bool = False
    canvas_controls: bool | None = None
    draft_read_stale_ms: int | None = None


@app.post("/__chaos")
async def set_chaos(update: ChaosUpdate) -> JSONResponse:
    for field, value in update.model_dump(exclude_unset=True).items():
        setattr(_state.chaos, field, value)
    return JSONResponse({"chaos": _state.chaos.__dict__})


@app.post("/__reset")
async def reset_state() -> Response:
    global _state
    _state = new_state()
    # Clear per-session cookies too so a benchmark trial starts clean.
    r = JSONResponse({"status": "reset"})
    r.delete_cookie("popup_dismissed")
    return r


# ---- static assets ----

static_dir = HERE / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
