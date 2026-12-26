"""Today page, quick capture, and single-block pages (start / move / accept / drop)."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner import config, settings
from planner.models import Block, Exam, Task
from planner.quick_capture import parse_quick
from planner.services import catalog, checkin, desk, garmin, pipeline, planning, starting
from planner.subjects import load_rules
from planner.terminal import think
from planner.timeutil import day_end, fmt_minutes, local_date, local_dt, now, to_local, today, week_days, week_start
from planner.web.deps import back, db, flash, fint, fstr, parse_date, parse_time, redirect, render, safe_next

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def desk_page(request: Request):
    """The secretary's Desk: the start page."""
    with db() as s:
        n = now()
        need = desk.needs_me(s, n)
        ci_day = checkin.default_checkin_day(n)  # the briefing: check-in still to do, next exam, readiness
        nxt = s.scalars(select(Block).where(Block.state == "approved", Block.end > n, Block.result.is_(None))
                        .order_by(Block.start)).first()
        top = s.scalars(select(Task).where(Task.status == "open", Task.category.notin_(["gym", "backlog"]))
                        .order_by(Task.deadline.is_(None), Task.deadline, Task.base_priority.desc()).limit(3))
        return render(request, "desk.html", need=need, n_need=desk.count(need), plan=desk.day_plan(s, today()),
                      waiting=pipeline.open_waiting(s), overdue={w.id for w in pipeline.overdue_waiting(s, today())},
                      did=desk.did_by_itself(s, n), sources=desk.sources(s), nxt=nxt, top_tasks=list(top),
                      to_mark=[b for b in checkin.blocks_for_day(s, ci_day) if b.result is None and b.end <= n],
                      ci_day=ci_day, readiness=garmin.today_info(s),
                      next_exam=s.scalars(select(Exam).where(Exam.status == "confirmed", Exam.date > n)
                                          .order_by(Exam.date)).first(),
                      ade_missing=config.current_mode() == "real" and not config.ade_url(),
                      think=think.latest_card(s), think_times=settings.get(s, "think_times"))


@router.get("/today", response_class=HTMLResponse)
def today_page(request: Request):
    t = today()
    with db() as s:
        n = now()
        upcoming = list(
            s.scalars(
                select(Block)
                .where(Block.state == "approved", Block.end > n, Block.result.is_(None))
                .order_by(Block.start)
                .limit(4)
            )
        )
        timeline = desk.day_plan(s, t)
        exams = list(
            s.scalars(select(Exam).where(Exam.status == "confirmed", Exam.date > n).order_by(Exam.date).limit(3))
        )
        soon = list(
            s.scalars(
                select(Task)
                .where(Task.status == "open", Task.deadline.is_not(None), Task.deadline < day_end(t + timedelta(days=3)))
                .where(Task.category != "revision")
                .order_by(Task.deadline)
            )
        )
        pending_exam = s.scalars(select(Exam.id).where(Exam.status == "pending")).first() is not None
        return render(
            request,
            "today.html",
            upcoming=upcoming,
            ifs=planning.active_if_then(s, week_start(t)),
            timeline=timeline,
            exams=[(ex, (local_date(ex.date) - t).days) for ex in exams],
            soon=soon,
            pending_exam=pending_exam,
            ade_missing=config.current_mode() == "real" and not config.ade_url(),
            leisure=starting.leisure_today(s, t), commute=starting.commute_today(s, t),
        )


@router.post("/capture")
async def quick_capture(request: Request):
    form = await request.form()
    text = fstr(form, "text")
    to = back(request, safe_next(fstr(form, "back", "/")))
    if not text:
        return redirect(to)
    p = parse_quick(text, today(), load_rules())
    with db() as s:
        task = catalog.add_task_from_capture(s, p)
        flash(request, f"Added “{task.title}” — understood: {', '.join(p.found) or 'nothing special'}. Edit it on Tasks.")
    return redirect(to)


# ---------------------------------------------------------------- one block
@router.get("/blocks/{block_id}", response_class=HTMLResponse)
def block_page(request: Request, block_id: int):
    with db() as s:
        b = s.get(Block, block_id)
        if b is None or b.state in ("removed", "cleared"):
            return render(request, "message.html", title="Block not found",
                          text="This block was removed or re-planned. Check Today for what's next.")
        n = now()
        return render(
            request, "block.html", b=b, task=b.task, ifs=planning.active_if_then(s, week_start(local_date(b.start))),
            ended=b.end <= n, focus_s=b.focus_total_seconds(n), running=b.focus_started_at is not None,
            nmt=planning.never_miss_twice_for(s, b), now_epoch=int(n.timestamp()),
            reward=starting.reward(s, b), body_double=starting.body_double(s, b),
        )


@router.post("/blocks/{block_id}/start")
def block_start(request: Request, block_id: int):
    """✅ Started — records the start time (start latency) and starts the focus timer."""
    with db() as s:
        b = starting.start(s, block_id)
        if b and b.start_latency_min is not None:
            flash(request, "Started. Just the tiny step — the rest follows. 💪")
    return redirect(f"/blocks/{block_id}")


@router.post("/blocks/{block_id}/snooze")
def block_snooze(request: Request, block_id: int):
    with db() as s:
        starting.snooze(s, block_id)
    flash(request, "OK — one last ping in 10 minutes. Put the phone face-down until then.")
    return redirect(f"/blocks/{block_id}")


@router.post("/blocks/{block_id}/not-today")
async def block_not_today(request: Request, block_id: int):
    form = await request.form()
    with db() as s:
        starting.not_today(s, block_id, fstr(form, "reason"))
    flash(request, "Noted. No more pings for this one — confirm it at the night check-in.")
    return redirect(back(request, f"/blocks/{block_id}"))


@router.post("/blocks/{block_id}/focus/{action}")
def block_focus(request: Request, block_id: int, action: str):
    with db() as s:
        if action == "pause":
            starting.focus_pause(s, block_id)
        elif action == "resume":
            starting.focus_resume(s, block_id)
    return redirect(f"/blocks/{block_id}")


# ---------------------------------------------------------------- motivated / overwhelmed
@router.get("/now", response_class=HTMLResponse)
def now_page(request: Request, minutes: int = 45):
    minutes = max(10, min(minutes, 180))
    with db() as s:
        return render(request, "now.html", minutes=minutes, options=starting.motivated(s, minutes))


@router.post("/now/start")
async def now_start(request: Request):
    form = await request.form()
    with db() as s:
        b, errors = starting.start_now(s, fint(form, "task_id"), fint(form, "minutes", 30, 10, 180))
        if errors:
            for e in errors:
                flash(request, e, "err")
            return redirect("/now")
        bid = b.id
    flash(request, "Block created and started. Go! 🚀")
    return redirect(f"/blocks/{bid}")


def _overwhelm_fp(plan) -> str:
    import hashlib

    return hashlib.sha256("\n".join(plan.lines).encode()).hexdigest()[:16]


@router.get("/overwhelmed", response_class=HTMLResponse)
def overwhelmed_page(request: Request, keep: str | None = None):
    # Where the user opened this from (Desk, Today…): carried through the preview, the user lands there again at the end.
    origin = safe_next(request.query_params.get("back"), "") or back(request, "/today")
    if origin.startswith("/overwhelmed"):
        origin = "/today"
    with db() as s:
        n = now()
        blocks = starting.todays_open_blocks(s, n)
        if request.query_params.get("picked"):  # the "Keep today" boxes you ticked
            keep_ids = [int(x) for x in request.query_params.getlist("k") if x.isdigit()]
        elif keep is not None:
            keep_ids = [int(x) for x in keep.split(",") if x.isdigit()]
        else:
            keep_ids = starting.default_keep(s, n)
        plan = starting.overwhelm_preview(s, keep_ids, n)
        return render(request, "overwhelmed.html", blocks=blocks, keep_ids=keep_ids, plan=plan, fp=_overwhelm_fp(plan),
                      keep_str=",".join(str(i) for i in keep_ids), back=origin)


@router.post("/overwhelmed")
async def overwhelmed_apply(request: Request):
    form = await request.form()
    keep_ids = [int(x) for x in fstr(form, "keep").split(",") if x.isdigit()]
    origin = safe_next(fstr(form, "back"), "/today")
    with db() as s:
        plan = starting.overwhelm_preview(s, keep_ids)
        if _overwhelm_fp(plan) != fstr(form, "fp"):
            flash(request, "Something changed — here's the updated plan. Check it again.", "warn")
            return redirect("/overwhelmed?" + urlencode({"keep": fstr(form, "keep"), "back": origin}))
        n = starting.overwhelm_apply(s, keep_ids)
    flash(request, f"Done: today is now just the essentials ({n} change(s)). Breathe. One tiny step.")
    return redirect(origin)


@router.post("/blocks/{block_id}/accept")
async def block_accept(request: Request, block_id: int):
    form = await request.form()
    with db() as s:
        planning.accept_block(s, block_id)
    return redirect(safe_next(fstr(form, "back"), "/week"))


@router.post("/blocks/{block_id}/drop")
async def block_drop(request: Request, block_id: int):
    form = await request.form()
    with db() as s:
        planning.drop_block(s, block_id)
    flash(request, "Block dropped. The task stays open (it comes back next week).")
    return redirect(safe_next(fstr(form, "back"), "/week"))


@router.get("/blocks/{block_id}/move", response_class=HTMLResponse)
def block_move_page(request: Request, block_id: int, back: str = "/week"):
    with db() as s:
        b = s.get(Block, block_id)
        if b is None:
            return redirect("/week")
        loc = to_local(b.start)
        return render(request, "block_move.html", b=b, days=week_days(week_start(loc.date())), day=loc.date(),
                      start=loc.strftime("%H:%M"), back=safe_next(back, "/week"), errors=[])


@router.post("/blocks/{block_id}/move", response_class=HTMLResponse)
async def block_move(request: Request, block_id: int):
    form = await request.form()
    to = safe_next(fstr(form, "back"), "/week")
    with db() as s:
        b = s.get(Block, block_id)
        if b is None:
            return redirect(to)
        d = parse_date(fstr(form, "day"), local_date(b.start))
        tm = parse_time(fstr(form, "start"))
        minutes = fint(form, "minutes", b.minutes, 5, 480)
        same_place = tm is not None and local_dt(d, tm) == b.start
        errors = ["Start time must look like 19:30."] if tm is None else planning.move_block(s, block_id, local_dt(d, tm), minutes)
        if errors:
            loc = to_local(b.start)
            return render(request, "block_move.html", b=b, days=week_days(week_start(loc.date())), day=d,
                          start=fstr(form, "start"), back=to, errors=errors)
    flash(request, f"Duration: {fmt_minutes(minutes)} (pinned: re-plans won't push it)." if same_place
          else "Moved (and pinned: re-plans won't push it).")
    return redirect(to)
