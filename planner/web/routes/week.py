"""Week: generate a proposal, accept / move / drop blocks, approve, export .ics, protected time."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from planner import settings
from planner.engine.week_templates import TEMPLATE_LABELS
from planner.services import board, explain, planning
from planner.timeutil import fmt_day, local_date, local_dt, today, week_start
from planner.web.calendar_grid import render_week, week_items
from planner.web.deps import db, fint, flash, fstr, parse_date, parse_time, redirect, render, safe_next

router = APIRouter()


def pick_week(ws: str | None, default: date | None = None) -> date:
    """?ws=YYYY-MM-DD (any day of the week works) -> that week's Monday."""
    return week_start(parse_date(ws, default or today()))


@router.get("/week", response_class=HTMLResponse)
def week_page(request: Request, ws: str | None = None):
    w = pick_week(ws)
    with db() as s:
        blocks = planning.week_blocks(s, w)
        days, items = week_items(s, w)
        cap = planning.capacity(s, w)
        return render(
            request,
            "week.html",
            ws=w,
            this_ws=week_start(today()),
            blocks=blocks,
            by_day=[(d, [b for b in blocks if local_date(b.start) == d]) for d in days],
            # phone agenda: classes / exams / appointments of each day next to your blocks
            fixed_by_day={d: [it for it in items if it.state == "fixed" and it.kind != "routine" and local_date(it.start) == d]
                          for d in days},
            proposed=[b for b in blocks if b.state == "proposed"],
            approved=[b for b in blocks if b.state == "approved"],
            cap=cap,
            warnings=settings.get_kv(s, f"warnings:{w.isoformat()}", []) or [],
            grid=render_week(days, items, today(), interactive=True),
            tray=board.tray(s, w),
            week_days=days,
            template=planning.week_template_name(s, w),
            suggested=planning.suggested_template(s, w),
            template_labels=TEMPLATE_LABELS,
            skipped=planning.skipped_events(s, w),
            meal_titles=list(dict.fromkeys(m["title"] for m in settings.get(s, "meals"))),
            why=explain.week_facts(s, w)[:5],
        )


@router.post("/week/template")
async def week_template(request: Request):
    form = await request.form()
    w = pick_week(fstr(form, "ws"))
    name = fstr(form, "template")
    if name in TEMPLATE_LABELS:
        with db() as s:
            settings.set_kv(s, f"week_template:{w.isoformat()}", name)
        flash(request, f"{TEMPLATE_LABELS[name]} — press Generate proposal to re-plan with it.")
    return redirect(f"/week?ws={w.isoformat()}")


@router.post("/week/generate")
async def week_generate(request: Request):
    form = await request.form()
    w = pick_week(fstr(form, "ws"))
    with db() as s:
        res = planning.generate_proposal(s, w)
    flash(request, f"Proposal ready: {res.created} block(s). Dashed = proposed.")
    return redirect(safe_next(fstr(form, "back"), f"/week?ws={w.isoformat()}"))


@router.post("/week/approve")
async def week_approve(request: Request):
    form = await request.form()
    w = pick_week(fstr(form, "ws"))
    with db() as s:
        n = planning.approve_week(s, w)
        if form.get("export"):
            planning.export_week_ics(s, w)
    flash(request, f"Week approved ({n} block(s)). Export the .ics to put it in your calendar.")
    return redirect(safe_next(fstr(form, "back"), f"/week?ws={w.isoformat()}"))


@router.get("/week/export.ics")
def week_export(ws: str | None = None):
    """Download the approved blocks + deadlines (with alarms). On iPhone: 'Add all' to Calendar."""
    w = pick_week(ws)
    with db() as s:
        data, path = planning.export_week_ics(s, w)
    return Response(
        data,
        media_type="text/calendar",
        headers={"Content-Disposition": f'attachment; filename="{Path(path).name}"'},
    )


@router.post("/events/{event_id}/{op}")
async def event_skip(request: Request, event_id: int, op: str):
    form = await request.form()
    if op not in ("skip", "restore"):
        return redirect("/week")
    try:
        with db() as s:
            e = planning.skip_event(s, event_id) if op == "skip" else planning.restore_event(s, event_id)
            title = e.title
    except ValueError as exc:
        flash(request, str(exc), "err")
    else:
        flash(request, f"Skipped “{title}”: that time is free (restore it below the week)." if op == "skip" else f"“{title}” is back.")
    return redirect(safe_next(fstr(form, "back", "/week"), "/week"))


@router.post("/week/meal")
async def week_meal(request: Request):
    """One day only: move, skip or reset a meal."""
    form = await request.form()
    d = parse_date(fstr(form, "day"))
    mode = fstr(form, "mode") or "move"
    back = safe_next(fstr(form, "back", "/week"), "/week")
    if d is None or mode not in ("move", "skip", "reset"):
        flash(request, "Give a day.", "err")
        return redirect(back)
    try:
        with db() as s:
            times = planning.set_day_meal(s, d, fstr(form, "title"), fstr(form, "start"), fstr(form, "end"), mode)
    except ValueError as exc:
        flash(request, str(exc), "err")
    else:
        done = f"at {times[0]}–{times[1]}" if times else ("skipped" if mode == "skip" else "back to the usual time")
        flash(request, f"{fstr(form, 'title')} on {fmt_day(d)}: {done}.")
    return redirect(back)


@router.post("/week/protected")
async def week_protected(request: Request):
    form = await request.form()
    w = pick_week(fstr(form, "ws"))
    d = parse_date(fstr(form, "day"))
    a, z = parse_time(fstr(form, "start")), parse_time(fstr(form, "end"))
    title = fstr(form, "title") or "Protected time"
    if d is None or a is None or z is None or z <= a:
        flash(request, "Give a day and a start before the end (e.g. 20:00 → 22:00).", "err")
    else:
        with db() as s:
            planning.add_fixed_event(s, title, local_dt(d, a), local_dt(d, z))
        flash(request, "Protected time added. Regenerate the proposal to plan around it.")
    return redirect(f"/week?ws={w.isoformat()}")


# ---------------------------------------------------------------- why + edits in words
@router.get("/week/why", response_class=HTMLResponse)
def week_why(request: Request, ws: str | None = None):
    w = pick_week(ws)
    with db() as s:
        lines, from_llm = explain.explain(s, w)
    title = "Why this plan?" + (" (rephrased by the LLM from Python's facts)" if from_llm else "")
    return render(request, "brief.html", lines=lines, title=title)


@router.post("/week/edit", response_class=HTMLResponse)
async def week_edit(request: Request):
    """Step 1: understand the sentence and SHOW what would change. Nothing is saved yet."""
    form = await request.form()
    w = pick_week(fstr(form, "ws"))
    with db() as s:
        prev = explain.understand(s, w, fstr(form, "text")[:300])
        return render(request, "week_edit.html", ws=w, prev=prev, text=fstr(form, "text")[:300])


@router.post("/week/edit/apply")
async def week_edit_apply(request: Request):
    """Step 2: you tapped "Do it" -> apply (Python re-checks the slot)."""
    form = await request.form()
    w = pick_week(fstr(form, "ws"))
    op = fstr(form, "op")
    if op not in ("move", "drop", "resize"):
        return redirect(f"/week?ws={w.isoformat()}")
    new_start = None
    if op == "move":
        try:
            new_start = datetime.fromisoformat(fstr(form, "new_start"))
        except ValueError:
            flash(request, "Bad time.", "err")
            return redirect(f"/week?ws={w.isoformat()}")
    with db() as s:
        errors = explain.apply(s, op, fint(form, "block_id", 0), new_start, fint(form, "minutes", 30, 10, 300))
    flash(request, "; ".join(errors) if errors else "Plan changed.", "err" if errors else "ok")
    return redirect(f"/week?ws={w.isoformat()}")
