"""Courses you add yourself: modules, pace ↔ target date, progress, fixed-time courses."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner.engine.courses import (
    ModuleInfo,
    on_track,
    progress,
    split_total,
    target_for_pace,
    weekly_minutes_for_target,
)
from planner import settings
from planner.models import Course, CourseSession, EnergyWindow, Module, Task
from planner.llm import features as llm
from planner.services import courses as course_svc
from planner.services import catalog
from planner.services.actionlog import log
from planner.timeutil import WEEKDAYS_EN, fmt_minutes, now, today, week_start
from planner.web.deps import db, ffloat, fint, flash, fstr, parse_date, parse_rows, parse_time, redirect, render

router = APIRouter()


def _windows(s) -> list[dict]:
    """Energy windows as choosable 'slots' for preferred / forbidden times."""
    out = []
    for w in s.scalars(select(EnergyWindow).order_by(EnergyWindow.weekday, EnergyWindow.start_time)):
        key = f"{w.weekday}|{w.start_time}|{w.end_time}"
        out.append({"key": key, "label": f"{WEEKDAYS_EN[w.weekday]} {w.start_time}–{w.end_time} ({w.level})",
                    "slot": {"weekday": w.weekday, "start": w.start_time, "end": w.end_time}})
    return out


def _slots_from(form, name: str, windows: list[dict]) -> list[dict]:
    keys = set(form.getlist(name))
    return [w["slot"] for w in windows if w["key"] in keys]


@router.get("/courses", response_class=HTMLResponse)
def courses_page(request: Request):
    t = today()
    with db() as s:
        cards, done, archived = [], [], []
        all_courses = list(s.scalars(select(Course).order_by(Course.status, Course.priority.desc(), Course.id)))
        names = {c.id: c.name for c in all_courses}
        for c in all_courses:
            if c.status == "done":
                done.append(dict(c=c, hours=course_svc.real_hours(c)))
                continue
            if c.status == "archived":
                archived.append(c)
                continue
            if c.open_ended:  # no length: this week's minutes and the running total only
                wk_done, wk_budget = course_svc.week_progress(s, c, week_start(t))
                cards.append(dict(c=c, open=True, week_done=wk_done, week_budget=wk_budget,
                                  total_real=course_svc.real_minutes(s, c), modules=[],
                                  pref_keys={f"{p['weekday']}|{p['start']}|{p['end']}" for p in c.preferred_slots}))
                continue
            infos = [ModuleInfo(m.id, m.order, m.title, m.est_minutes, m.done) for m in c.modules]
            done_min, total_min, frac = progress(infos)
            ok, expected = on_track(infos, c.start_date, c.target_date, t)
            cards.append(dict(
                c=c, open=False, done_min=done_min, total_min=total_min, frac=frac, ok=ok, expected=expected,
                finish=course_svc.finish_estimate(c, t) if c.type == "self_paced" else None,
                fix=course_svc.behind_fix(c, t) if ok is False else None,
                ratio=course_svc.course_ratio(c),
                after_name=names.get(c.after_course_id),
                modules=[{"id": m.id, "title": m.title, "minutes": m.est_minutes, "done": m.done} for m in c.modules],
                pref_keys={f"{p['weekday']}|{p['start']}|{p['end']}" for p in c.preferred_slots},
            ))
        return render(request, "courses.html", cards=cards, done=done, archived=archived, windows=_windows(s), default_target=t + timedelta(weeks=8),
                      default_until=t + timedelta(weeks=12),
                      others=[(c.id, c.name) for c in all_courses if c.type == "self_paced" and not c.open_ended],
                      max_active=settings.get(s, "max_active_courses"),
                      open_total=course_svc.open_ended_weekly_total(s),
                      open_count=sum(1 for c in all_courses if c.open_ended and c.status == "active"))


@router.post("/courses/{course_id}")
async def course_save(request: Request, course_id: int):
    form = await request.form()
    with db() as s:
        c = s.get(Course, course_id)
        if c is None:
            return redirect("/courses")
        status = fstr(form, "status")
        c.status = status if status in ("active", "paused", "queued", "archived") else c.status
        after = fint(form, "after", 0)
        c.after_course_id = after if after and after != c.id and not c.open_ended else None
        for cs in c.sessions:
            cs.prep_min = fint(form, f"prep{cs.id}", cs.prep_min or 0, 0, 120)
            cs.after_min = fint(form, f"after{cs.id}", cs.after_min or 0, 0, 120)
        c.priority = fint(form, "priority", c.priority, 1, 4)
        c.weekly_minutes = fint(form, "pace", c.weekly_minutes, 0, 1200)
        c.max_session_min = fint(form, "max_session", c.max_session_min, 15, 240)
        c.preferred_slots = _slots_from(form, "pref", _windows(s))
        if c.type == "self_paced" and not c.open_ended:
            keep = set()
            for i, r in enumerate(parse_rows(form, "mod", ["id", "title", "minutes", "done"])):
                if not r["title"]:
                    continue
                m = s.get(Module, int(r["id"])) if r["id"].isdigit() else None
                if m is None or m.course_id != c.id:
                    m = Module(course_id=c.id, title=r["title"])
                    s.add(m)
                m.title, m.order = r["title"], i + 1
                m.est_minutes = int(r["minutes"]) if r["minutes"].isdigit() else 45
                m.done = bool(r["done"])
                s.flush()
                keep.add(m.id)
            for m in list(c.modules):
                if m.id not in keep and not m.done:
                    for t in s.scalars(select(Task).where(Task.module_id == m.id)):
                        t.module_id = None  # detach before deleting the module
                        if t.status == "open":
                            t.status = "dropped"
                    c.modules.remove(m)
        log(s, "edit_course", {"course_id": c.id})
    flash(request, "Course saved.")
    return redirect("/courses")


@router.post("/courses/{course_id}/done")
def course_done(request: Request, course_id: int):
    """You finished it (open-ended courses have no modules to tick)."""
    with db() as s:
        name = course_svc.mark_done(s, course_id, now())
        hours = course_svc.real_hours(s.get(Course, course_id)) if name else 0
    flash(request, f"🎓 “{name}” done: {hours} h of real work. It left the plan." if name else "Already done.")
    return redirect("/courses")


@router.post("/courses/{course_id}/delete")
def course_delete(request: Request, course_id: int):
    with db() as s:
        name = course_svc.delete_course(s, course_id)
    flash(request, f"Deleted “{name}”. Its open modules left the plan." if name else "That course was already gone.")
    return redirect("/courses")


@router.post("/courses/{course_id}/restore")
def course_restore(request: Request, course_id: int):
    with db() as s:
        c = s.get(Course, course_id)
        if c is not None and c.status == "archived":
            c.status = "queued"  # becomes active at the next plan if there's room (max active courses)
            log(s, "edit_course", {"course_id": c.id, "status": "queued"})
    flash(request, "Restored. It joins the plan when there's room for another active course.")
    return redirect("/courses")


@router.post("/courses/add/self_paced")
async def course_add_self_paced(request: Request):
    form = await request.form()
    name = fstr(form, "name")
    if not name:
        flash(request, "A course needs a name.", "warn")
        return redirect("/courses")
    t = today()
    with db() as s:
        windows = _windows(s)
        if fstr(form, "how") == "open":  # no length: just a weekly budget, you mark it done yourself
            pace = fint(form, "pace", 60, 15, 1200)
            catalog.add_course(
                s, name, "self_paced", fstr(form, "link"), fstr(form, "category"), fint(form, "priority", 2, 1, 4),
                weekly_minutes=pace, start_date=t, max_session_min=fint(form, "max_session", 45, 15, 240),
                preferred_slots=_slots_from(form, "pref", windows), forbidden_slots=_slots_from(form, "forb", windows),
                open_ended=True,
            )
            flash(request, f"Added “{name}”: {pace} min/week, open-ended. Press Mark as done when you finish it.")
            return redirect("/courses")
        if fstr(form, "how") == "list":
            mods = []
            for line in fstr(form, "modules").splitlines():
                if not line.strip():
                    continue
                title, _, mins = line.partition(";")
                mods.append((title.strip(), int(mins.strip()) if mins.strip().isdigit() else 45))
        elif fstr(form, "how") == "syllabus":
            mods, _ = llm.parse_syllabus(fstr(form, "syllabus")[:8000])
            if not mods:
                flash(request, "I found no modules in that text — one module per line, please.", "warn")
                return redirect("/courses")
        else:
            mods = split_total(int(ffloat(form, "total_h", 10, 0.5, 500) * 60), fint(form, "mod_size", 45, 15, 180), "Module")
        total = sum(mn for _, mn in mods)
        target = parse_date(fstr(form, "target"), t + timedelta(weeks=8))
        if fstr(form, "pace_mode") == "target":
            pace, tgt = weekly_minutes_for_target(total, t, target), target
        else:
            pace = fint(form, "pace", 90, 15, 1200)
            tgt = target_for_pace(total, t, pace)
        catalog.add_course(
            s, name, "self_paced", fstr(form, "link"), fstr(form, "category"), fint(form, "priority", 2, 1, 4),
            modules=mods, weekly_minutes=int(pace), target_date=tgt, start_date=t,
            max_session_min=fint(form, "max_session", 45, 15, 240),
            preferred_slots=_slots_from(form, "pref", windows), forbidden_slots=_slots_from(form, "forb", windows),
        )
    flash(request, f"Added “{name}”: {len(mods)} modules, {fmt_minutes(int(pace))}/week → finish ≈ {tgt.strftime('%d/%m/%Y')}.")
    return redirect("/courses")


@router.post("/courses/add/fixed")
async def course_add_fixed(request: Request):
    form = await request.form()
    name = fstr(form, "name")
    tm = parse_time(fstr(form, "start"))
    if not name or tm is None:
        flash(request, "Give a name and a start time (e.g. 18:00).", "warn")
        return redirect("/courses")
    t = today()
    wd = fint(form, "weekday", 0, 0, 6)
    with db() as s:
        catalog.add_course(
            s, name, "fixed", fstr(form, "link"), fstr(form, "category"), fint(form, "priority", 2, 1, 4),
            sessions=[{"weekday": wd, "start_time": tm.strftime("%H:%M"), "duration_min": fint(form, "duration", 60, 15, 300),
                       "start_date": parse_date(fstr(form, "from"), t), "end_date": parse_date(fstr(form, "until"), t + timedelta(weeks=12))}],
        )
        for cs in s.scalars(select(CourseSession).join(Course).where(Course.name == name)):
            cs.prep_min, cs.after_min = fint(form, "prep", 0, 0, 120), fint(form, "after", 0, 0, 120)
    flash(request, f"Added fixed course “{name}”. It now blocks {WEEKDAYS_EN[wd]} {tm.strftime('%H:%M')}.")
    return redirect("/courses")

