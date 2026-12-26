"""A plan that earns its size: today's size and why, the last weeks, the switch, the Desk card with ONE block."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from planner.engine.earned import WEEK
from planner.services import earned
from planner.timeutil import fmt_minutes, now, today, week_start
from planner.web.deps import back, db, fint, flash, fstr, redirect, render

router = APIRouter()


@router.get("/earned", response_class=HTMLResponse)
def page(request: Request):
    with db() as s:
        return render(request, "earned.html", e=earned.status(s))


@router.get("/earned/card", response_class=HTMLResponse)
def card(request: Request):
    """Today's one block, in place of the Desk's "Next up" (204 = nothing, keep it)."""
    with db() as s:
        e = earned.status(s)
        blocks = earned.todays_blocks(s, now()) if e["enabled"] else []
        if not blocks:
            return HTMLResponse(status_code=204)  # htmx keeps the normal "Next up"
        return render(request, "earned_card.html", e=e, main=blocks[0], rest=blocks[1:])


@router.post("/earned/toggle")
async def toggle(request: Request):
    on = fstr(await request.form(), "on") == "1"
    with db() as s:
        earned.set_enabled(s, on)
    flash(request, "On: the next plan follows what you finish." if on
          else "Off: the next plan uses your normal limits.")
    return redirect(back(request, "/earned"))


@router.post("/earned/min")
async def set_min(request: Request):
    minutes = fint(await request.form(), "minutes", 0)
    try:
        with db() as s:
            earned.set_min(s, minutes)
        flash(request, f"Minimum per day: {fmt_minutes(minutes)}. It counts the next time you plan or re-plan.")
    except ValueError as exc:
        flash(request, str(exc), "err")
    return redirect(back(request, "/earned"))


@router.post("/earned/full-week")
async def full_week(request: Request):
    form = await request.form()
    on = fstr(form, "on") == "1"
    ws = week_start(today()) + (WEEK if fstr(form, "week") == "next" else 0 * WEEK)
    with db() as s:
        earned.set_full_week(s, ws, on)
    flash(request, ("Full plan for that week." if on else "Back to the earned size for that week.")
          + " It counts the next time you plan or re-plan it.")
    return redirect(back(request, "/earned"))
