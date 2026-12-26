"""Sunday review (20–30 min): look back -> look ahead -> big rocks -> if-then -> draft & approve."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner import settings
from planner.models import IfThen, Task
from planner.services import goals as goals_svc
from planner.services import desk, planning, review, stats
from planner.timeutil import local_date, today, week_start
from planner.web.calendar_grid import render_week, week_items
from planner.web.deps import db, flash, fstr, parse_date, parse_rows, redirect, render

router = APIRouter()
STEPS = ["Look back", "Look ahead", "Big rocks", "If-then", "Draft & approve"]


def default_ws():
    t = today()
    return week_start(t) + timedelta(days=7) if t.weekday() >= 4 else week_start(t)


@router.get("/review", response_class=HTMLResponse)
def review_page(request: Request, ws: str | None = None, step: int = 1):
    w = week_start(parse_date(ws, default_ws()))
    last = w - timedelta(days=7)
    step = step if 1 <= step <= 5 else 1
    t = today()
    with db() as s:
        rev = review.get_or_create(s, w)
        ctx = dict(ws=w, last_ws=last, step=step, steps=STEPS, rev=rev, this_ws=week_start(t))
        if step == 1:
            st = stats.week_stats(s, last)
            biggest = max(st.minutes_by_category.values(), default=0) or 1
            ctx.update(st=st, biggest=biggest, ratios=stats.subject_ratios(s), debt=stats.open_debt(s),
                       goals=review.hours_vs_goals(st.minutes_by_category, settings.get(s, "goal_split")),
                       tag_goals=goals_svc.current(s, w), sec=desk.weekly_report(s, last))
        elif step == 2:
            la = review.look_ahead(s, w)
            ctx.update(la=la, exam_days={ex.id: (local_date(ex.date) - t).days for ex in la.exams_4w})
        elif step == 3:
            ctx["open_tasks"] = [
                x for x in s.scalars(select(Task).where(Task.status == "open")) if x.category not in ("gym", "backlog")
            ]
        elif step == 4:
            ctx["ifs"] = [{"cue": i.cue, "action": i.action}
                          for i in s.scalars(select(IfThen).where(IfThen.active.is_(True), IfThen.week_start.is_(None)))]
            ctx["week_ifs"] = list(s.scalars(select(IfThen).where(IfThen.active.is_(True), IfThen.week_start == w)))
        else:
            days, items = week_items(s, w)
            ctx.update(
                proposed=planning.week_blocks(s, w, ("proposed",)),
                approved=planning.week_blocks(s, w, ("approved",)),
                cap=planning.capacity(s, w),
                grid=render_week(days, items, t),
            )
        return render(request, "review.html", **ctx)


@router.post("/review/reflection")
async def save_reflection(request: Request):
    form = await request.form()
    w = week_start(parse_date(fstr(form, "ws"), default_ws()))
    with db() as s:
        review.save_reflection(s, w, fstr(form, "worked"), fstr(form, "blocked"), fstr(form, "change"), fstr(form, "month_goal"))
    flash(request, "Reflections saved.")
    return redirect(f"/review?ws={w.isoformat()}&step=2")


@router.post("/review/rocks")
async def save_rocks(request: Request):
    form = await request.form()
    w = week_start(parse_date(fstr(form, "ws"), default_ws()))
    picked = [int(v) for v in form.getlist("rock") if str(v).isdigit()]
    if len(picked) > 3:
        flash(request, "Pick 3 big rocks at most — that's the point.", "warn")
        return redirect(f"/review?ws={w.isoformat()}&step=3")
    with db() as s:
        review.set_big_rocks(s, w, picked)
    flash(request, "Big rocks saved (×1.5 priority this week).")
    return redirect(f"/review?ws={w.isoformat()}&step=4")


@router.post("/review/ifthen")
async def save_ifthen(request: Request):
    form = await request.form()
    w = week_start(parse_date(fstr(form, "ws"), default_ws()))
    pairs = [(r["cue"], r["action"]) for r in parse_rows(form, "it", ["cue", "action"]) if r["cue"] and r["action"]]
    with db() as s:
        for i in s.scalars(select(IfThen).where(IfThen.active.is_(True), IfThen.week_start.is_(None))):
            s.delete(i)
        s.flush()
        review.save_if_then(s, None, pairs)
        if fstr(form, "risk") or fstr(form, "pm_action"):
            review.save_premortem(s, w, fstr(form, "risk"), fstr(form, "pm_cue") or fstr(form, "risk"), fstr(form, "pm_action"))
    flash(request, f"{len(pairs)} if-then plan(s) saved.")
    return redirect(f"/review?ws={w.isoformat()}&step=5")
