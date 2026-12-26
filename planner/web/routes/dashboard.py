"""Dashboard (one screen), plan history, debt view."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from planner.services import dashboard, history
from planner.timeutil import today, week_start
from planner.web.deps import back, db, fint, flash, fstr, parse_date, redirect, render

router = APIRouter()


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard_page(request: Request):
    with db() as s:
        d = dashboard.build(s, today())
        return render(request, "dashboard.html", d=d, this_ws=week_start(today()))


@router.post("/dashboard/screen-time")
async def screen_time(request: Request):
    form = await request.form()
    ws = week_start(parse_date(fstr(form, "ws"), today()))
    with db() as s:
        dashboard.set_screen_time(s, ws, fint(form, "minutes", 0, 0, 1440))
    flash(request, "Screen time saved.")
    return redirect("/dashboard")


@router.get("/history", response_class=HTMLResponse)
def history_page(request: Request, ws: str | None = None):
    w = week_start(parse_date(ws, today()))
    with db() as s:
        days, rows = history.plan_vs_reality(s, w)
        return render(request, "history.html", ws=w, this_ws=week_start(today()), versions=history.versions(s, w),
                      days=days, rows=rows, labels=history.REASON_LABELS,
                      biggest=max([max(x.planned, x.done) for x in days] + [1]))


@router.post("/history/restore/{version_id}")
def history_restore(request: Request, version_id: int):
    with db() as s:
        n = history.restore(s, version_id)
    flash(request, f"Plan restored ({n} block(s) changed). This restore can itself be undone below.")
    return redirect(back(request, "/history"))
