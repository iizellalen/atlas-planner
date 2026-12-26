"""Exams: confirm the ones detected in ADE, add topics + confidence -> spaced revision plan."""

from __future__ import annotations

from datetime import time, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner import settings
from planner.engine.revision import revision_dates, sessions_for_confidence
from planner.models import Exam, Topic
from planner.services import catalog, planning, topics
from planner.subjects import load_rules
from planner.timeutil import fmt_minutes, local_date, local_dt, now, today, week_start
from planner.web.deps import db, ffloat, fint, flash, fstr, parse_date, parse_rows, parse_time, redirect, render

router = APIRouter()


@router.get("/exams", response_class=HTMLResponse)
def exams_page(request: Request):
    t = today()
    with db() as s:
        pending = list(s.scalars(select(Exam).where(Exam.status == "pending", Exam.date > now()).order_by(Exam.date)))
        gap = float(settings.get(s, "revision_gap_fraction"))
        last_before = int(settings.get(s, "revision_last_days_before"))
        horizon = int(settings.get(s, "revision_horizon_days"))
        confirmed = []
        weekly = settings.get(s, "revision_mode") != "spaced"
        roles: dict[int, list[str]] = {}
        if weekly:  # which week revises for which IE (this week and next)
            wd = {1: int(settings.get(s, "revision_near_weekday_min")), 2: int(settings.get(s, "revision_next_weekday_min"))}
            we = int(settings.get(s, "revision_weekend_day_min"))
            for label, ws in (("this week", week_start(t)), ("next week", week_start(t) + timedelta(days=7))):
                for rank, ex in enumerate(planning.weekly_ies(s, ws), 1):
                    txt = f"{label}: IE #{rank}, {fmt_minutes(wd[rank])} on weekdays"
                    if rank == 1 and we:
                        txt += f" + {fmt_minutes(we)} Saturday and Sunday"
                    roles.setdefault(ex.id, []).append(txt)
        for ex in s.scalars(select(Exam).where(Exam.status == "confirmed").order_by(Exam.date)):
            past = ex.date <= now()
            days = (local_date(ex.date) - t).days
            plan = []
            if not past and not weekly:
                for tp in [x for x in ex.topics if x.ready]:
                    n_total = sessions_for_confidence(tp.confidence)
                    dates = revision_dates(t, local_date(ex.date), max(n_total - tp.sessions_done, 0), gap, last_before, horizon)
                    plan.append(dict(name=tp.name, confidence=tp.confidence, done=tp.sessions_done, total=n_total, dates=dates))
            confirmed.append(dict(ex=ex, past=past, days=days, plan=plan, roles=roles.get(ex.id, []), waiting=not any(x.ready for x in ex.topics),
                                  topics=[{"topic": tp.name, "confidence": tp.confidence} for tp in ex.topics
                                          if tp.status == "kept"]))
        return render(request, "exams.html", pending=pending, confirmed=confirmed, subjects=load_rules().subject_names,
                      default_day=t + timedelta(days=14), to_verify=topics.pending(s))


@router.post("/exams/{exam_id}/status")
async def exam_status(request: Request, exam_id: int):
    form = await request.form()
    status = fstr(form, "status")
    if status not in ("confirmed", "ignored"):
        return redirect("/exams")
    with db() as s:
        catalog.set_exam_status(s, exam_id, status)
        ex = s.get(Exam, exam_id)
        if ex and form.get("coef"):
            ex.coefficient = ffloat(form, "coef", ex.coefficient, 0.5, 10)
    flash(request, "Exam confirmed — now add its topics." if status == "confirmed" else "Ignored.")
    return redirect("/exams")


@router.post("/exams/{exam_id}/topics")
async def exam_topics(request: Request, exam_id: int):
    form = await request.form()
    rows = [(r["topic"], fint({"v": r["confidence"]}, "v", 3, 1, 5)) for r in parse_rows(form, "tp", ["topic", "confidence"]) if r["topic"]]
    with db() as s:
        ex = s.get(Exam, exam_id)
        if ex is None:
            return redirect("/exams")
        ex.coefficient = ffloat(form, "coef", ex.coefficient, 0.5, 10)
        catalog.set_topics(s, exam_id, rows)
    flash(request, "Topics saved. Generate the week proposal to place the revision sessions.")
    return redirect("/exams")


@router.post("/exams/topic/{topic_id}")
async def exam_topic_verify(request: Request, topic_id: int):
    """✅ keep (with the name as edited) + confidence, or 🗑 reject."""
    form = await request.form()
    with db() as s:
        try:
            if fstr(form, "action") == "reject":
                topics.reject(s, topic_id)
                flash(request, "Topic rejected.")
            else:
                tp = s.get(Topic, topic_id)
                name = fstr(form, "name")
                if tp and name and name != tp.name:
                    topics.rename(s, topic_id, name)
                topics.keep(s, topic_id)
                conf = fint(form, "confidence", 0, 0, 5)
                if conf:
                    topics.set_confidence(s, topic_id, conf)
                    flash(request, "Topic ready — it gets revision sessions at the next plan.")
                else:
                    flash(request, "Kept. Give it a confidence 1–5 to make it ready.", "warn")
        except ValueError as exc:
            flash(request, str(exc), "err")
    return redirect("/exams")


@router.post("/exams/add")
async def exam_add(request: Request):
    form = await request.form()
    title = fstr(form, "title")
    d, a = parse_date(fstr(form, "day")), parse_time(fstr(form, "start"), time(13, 30))
    if not title or d is None:
        flash(request, "Give a title and a date.", "warn")
        return redirect("/exams")
    start = local_dt(d, a)
    with db() as s:
        catalog.add_manual_exam(s, title, fstr(form, "subject"), start,
                                start + timedelta(minutes=fint(form, "duration", 120, 30, 300)), ffloat(form, "coef", 1, 0.5, 10))
    flash(request, "Exam added (and blocked in your calendar).")
    return redirect("/exams")
