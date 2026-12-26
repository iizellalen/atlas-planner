"""Talk to your secretary from the terminal (and through Claude Code): `atlas COMMAND` (= bin/atlas
= `.venv/bin/python -m planner.cli COMMAND`).

Every command prints JSON (`--json` is accepted anywhere and changes nothing) and uses the same
service functions as the web app. Nothing here edits the database by hand.

Desk:    desk (what needs you + today) · inbox [--account INSA] · draft EMAIL_ID · followups
Plan:    week [show] [--next] · today · replan (the re-plan diff: you approve it on /checkin/replan)
Tasks:   tasks [list] · tasks add "Physique DM due Fri ~2h" · tasks move ID "thu 18:00"|thursday|"2026-12-03 18:30"
         tasks done ID · tasks half ID [--left 25|50|75] · tasks delete ID --yes   (delete = drop, kept in history)
Check-in: checkin [list] [--day YYYY-MM-DD] · checkin 12=done 13=half:75 14=missed 15=dropped
Courses: courses [list] · courses add "Name" --length 10h [--weekly 2h] [--link URL] [--subject X] [--open-ended]
Exams:   exams [list] · exams confirm-topic TOPIC_ID 1-5 (keep + your confidence) · pending-topics
         keep-topic ID · reject-topic ID · rename-topic ID "name" · set-confidence ID 1-5
         propose-topics EXAM_ID "topic" ["topic" …]   (proposals: still need keep + rating)
Other:   debt · stats · exam-emails (short extracts only) · add-task "…" · mark-block ID done|half|missed|dropped
Ask:     propose-move BLOCK_ID "YYYY-MM-DD HH:MM"   (a proposal: you approve it in the app)

Moving an APPROVED block is always a proposal (Desk). Never printed: email bodies, tokens, .env values.
Nothing is ever sent. Approving a week or writing to Apple apps is only possible in the app (approve-first).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, time, timedelta

from sqlalchemy import select

from planner import config, features
from planner.db import session_scope
from planner.models import Block, EmailItem, Exam, Task, Topic
from planner.timeutil import day_end, day_start, local_date, local_dt, now, parse_hhmm, to_local, today, week_start


# ---------------------------------------------------------------- JSON shapes
def _t(dt: datetime | None) -> str | None:
    return to_local(dt).strftime("%Y-%m-%d %H:%M") if dt else None


def _block(b: Block) -> dict:
    return {"id": b.id, "task_id": b.task_id, "title": b.title, "kind": b.kind, "start": _t(b.start), "end": _t(b.end), "minutes": b.minutes,
            "state": b.state, "result": b.result, "started": b.started_at is not None, "tiny_step": b.tiny_step}


def _topic(t: Topic) -> dict:
    return {"id": t.id, "name": t.name, "status": t.status, "confidence": t.confidence if t.rated else None,
            "ready": t.ready, "source": t.source}


def _task(t: Task) -> dict:
    return {"id": t.id, "title": t.title, "subject": t.subject, "category": t.category, "deadline": _t(t.deadline),
            "remaining_minutes": t.remaining_minutes, "carry_count": t.carry_count, "status": t.status}


# ---------------------------------------------------------------- read
def cmd_week(s, a) -> dict:
    from planner import settings
    from planner.services import planning

    if a.action == "propose":
        return cmd_week_propose(s, a)
    ws = week_start(today()) + timedelta(days=7 if a.next else 0)
    blocks = planning.week_blocks(s, ws)
    events = planning.fixed_events(s, day_start(ws), day_start(ws + timedelta(days=7)))
    return {"week_start": ws.isoformat(), "capacity": planning.capacity(s, ws).label(),
            "approved": sum(b.state == "approved" for b in blocks), "proposed": sum(b.state == "proposed" for b in blocks),
            "warnings": settings.get_kv(s, f"warnings:{ws.isoformat()}", []), "blocks": [_block(b) for b in blocks],
            "events": [{"id": e.id, "title": e.title, "start": _t(e.start), "end": _t(e.end)} for e in events]}


def cmd_week_propose(s, a) -> dict:
    """Claude's week: every block checked by the planner; valid ones become the PROPOSED week."""
    from planner.services import weekplan

    if a.payload:
        text = a.payload
    elif a.file:
        with open(a.file, encoding="utf-8") as fh:
            text = fh.read()
    else:
        text = sys.stdin.read()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Not valid JSON: {exc}") from None
    return weekplan.propose(s, payload, now())


DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _day_index(name: str) -> int:
    key = name.strip()[:3].capitalize()
    if key not in DAYS:
        raise ValueError(f"Unknown day {name!r}: use Mon … Sun.")
    return DAYS.index(key)


def _hhmm(t: str) -> str:
    from planner.timeutil import parse_hhmm

    try:
        return parse_hhmm(t).strftime("%H:%M")
    except ValueError as exc:
        raise ValueError(f"Bad time {t!r}: use HH:MM.") from exc


def cmd_settings_cmd(s, a) -> dict:
    from planner import settings
    from planner.services.actionlog import log
    from planner.timeutil import parse_hhmm

    if a.action in (None, "show"):
        return cmd_settings(s, a)
    if a.action == "set-cap":
        if not 0 <= a.minutes <= 720:
            raise ValueError("Minutes must be 0–720.")
        caps = dict(settings.get(s, "daily_cap_min"))
        changed = {}
        for name in a.days.split(","):
            k = str(_day_index(name))
            changed[DAYS[int(k)]] = (caps.get(k), a.minutes)
            caps[k] = a.minutes
        settings.set_(s, "daily_cap_min", caps)
        log(s, "settings_cap", {d: v for d, v in changed.items()})
        return {"ok": True, "daily_cap_min": {DAYS[int(k)]: v for k, v in sorted(caps.items())}}
    if a.action == "set-window":  # replaces the windows of those days that overlap the new range
        from planner.models import EnergyWindow

        start, end = (_hhmm(t) for t in (a.start, a.end))
        if start >= end:
            raise ValueError("The end must be after the start.")
        if a.level not in ("high", "medium", "low"):
            raise ValueError("Level must be high, medium or low.")
        days = sorted({_day_index(n) for n in a.days.split(",")})
        replaced = []
        for w in list(s.scalars(select(EnergyWindow).where(EnergyWindow.weekday.in_(days)))):
            if w.start_time < end and start < w.end_time:
                replaced.append(f"{DAYS[w.weekday]} {w.start_time}–{w.end_time} {w.level}")
                s.delete(w)
        for d in days:
            s.add(EnergyWindow(weekday=d, start_time=start, end_time=end, level=a.level))
        s.flush()
        log(s, "settings_window", {"days": days, "start": start, "end": end, "level": a.level, "replaced": replaced})
        wins = sorted(s.scalars(select(EnergyWindow)), key=lambda w: (w.weekday, w.start_time))
        return {"ok": True, "replaced": replaced,
                "energy_windows": [f"{DAYS[w.weekday]} {w.start_time}–{w.end_time} {w.level}" for w in wins]}
    # set-meal: replace the meal with this title (or add it)
    for t in (a.start, a.end):
        try:
            parse_hhmm(t)
        except ValueError as exc:
            raise ValueError(f"Bad time {t!r}: use HH:MM.") from exc
    if a.start >= a.end:
        raise ValueError("The end must be after the start.")
    days = sorted({_day_index(n) for n in a.days.split(",")})
    meals = [m for m in settings.get(s, "meals") if m.get("title") != a.title]
    meals.append({"title": a.title, "days": days, "start": a.start, "end": a.end})
    settings.set_(s, "meals", meals)
    log(s, "settings_meal", {"title": a.title, "days": days, "start": a.start, "end": a.end})
    return {"ok": True, "meals": [f"{m['title']} {m['start']}–{m['end']} on {','.join(DAYS[d] for d in m['days'])}"
                                  for m in meals]}


def cmd_settings(s, a) -> dict:
    """Planning settings that shape the week (read-only): caps, energy windows, meals, bedtime, revision."""
    from planner import settings
    from planner.models import EnergyWindow

    days = DAYS
    caps = settings.get(s, "daily_cap_min")
    wins = sorted(s.scalars(select(EnergyWindow)), key=lambda w: (w.weekday, w.start_time))
    keys = [k for k in settings.DEFAULTS if k.startswith("revision_")] + ["max_block_min", "homework_time_min"]
    return {
        "daily_cap_min": {days[int(k)]: v for k, v in sorted(caps.items())},
        "energy_windows": [f"{days[w.weekday]} {w.start_time}–{w.end_time} {w.level}" for w in wins],
        "meals": [f"{m['title']} {m['start']}–{m['end']} on {','.join(days[d] for d in m.get('days', []))}"
                  for m in settings.get(s, "meals")],
        "bedtime": {days[int(k)]: v for k, v in sorted(settings.get(s, "bedtime").items())},
        "gym": {"target_per_week": settings.get(s, "gym_target_per_week"), "minutes": settings.get(s, "gym_minutes"),
                "windows": [f"{days[w['weekday']]} {w['start']}–{w['end']}" for w in settings.get(s, "gym_windows")]},
        "planning": {k: settings.get(s, k) for k in keys},
    }


def _day(text: str):
    words = {"today": 0, "tomorrow": 1}
    if text.lower() in words:
        return today() + timedelta(days=words[text.lower()])
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Bad day {text!r}: use today, tomorrow or YYYY-MM-DD.") from exc


def cmd_events(s, a) -> dict:
    from planner.services import planning

    if a.action == "skip":
        e = planning.skip_event(s, a.id)
        return {"ok": True, "skipped": e.title, "start": _t(e.start), "undo": f"atlas events restore {e.id}"}
    if a.action == "restore":
        return {"ok": True, "restored": planning.restore_event(s, a.id).title}
    if a.action == "meal":
        d = _day(a.day)
        mode = "skip" if a.skip else "reset" if a.reset else "move"
        if mode == "move" and not a.start:
            raise ValueError("Give a start time, or --skip / --reset.")
        times = planning.set_day_meal(s, d, a.title, a.start or "", a.end or "", mode)
        return {"ok": True, "day": d.isoformat(), "meal": a.title, "times": times, "mode": mode}
    d = _day(getattr(a, "day", None) or "today")
    return {"date": d.isoformat(),
            "events": [{"id": e.id, "title": e.title, "start": _t(e.start), "end": _t(e.end), "exam": e.is_exam}
                       for e in planning.fixed_events(s, day_start(d), day_end(d))],
            "meals": [f"{b.label} {_t(b.start)[-5:]}–{_t(b.end)[-5:]}" for b in planning.routine_busy(s, [d])
                      if b.label in planning.meals_on(s, d)],
            "skipped": [{"id": e.id, "title": e.title, "start": _t(e.start)}
                        for e in planning.skipped_events(s, week_start(d))]}


def cmd_today(s, a) -> dict:
    from planner.services import checkin, planning

    d = today()
    events = [{"title": e.title, "start": _t(e.start), "end": _t(e.end), "location": e.location}
              for e in planning.fixed_events(s, day_start(d), day_end(d))]
    return {"date": d.isoformat(), "classes_and_events": events, "blocks": [_block(b) for b in checkin.blocks_for_day(s, d)]}


def cmd_exams(s, a) -> dict:
    exams = s.scalars(select(Exam).where(Exam.status != "ignored", Exam.date > now()).order_by(Exam.date))
    return {"exams": [{"id": e.id, "title": e.title, "subject": e.subject, "date": _t(e.date), "status": e.status,
                       "coefficient": e.coefficient, "topics": [_topic(t) for t in e.topics if t.status != "rejected"],
                       "waiting_for_topics": e.status == "confirmed" and not any(t.ready for t in e.topics)}
                      for e in exams]}


def cmd_pending_topics(s, a) -> dict:
    from planner.services import topics

    return {"pending": [{**_topic(t), "exam_id": t.exam_id, "exam": t.exam.title, "exam_date": _t(t.exam.date),
                         "subject": t.exam.subject} for t in topics.pending(s)]}


def cmd_courses(s, a) -> dict:
    from planner.models import Course

    return {"courses": [{"id": c.id, "name": c.name, "type": c.type, "open_ended": c.open_ended, "status": c.status,
                         "priority": c.priority,
                         "weekly_minutes": c.weekly_minutes, "modules_left": sum(1 for m in c.modules if not m.done)}
                        for c in s.scalars(select(Course).order_by(Course.id))]}


def cmd_debt(s, a) -> dict:
    from planner.services.stats import open_debt

    return {"debt": [_task(t) for t in open_debt(s)]}


def cmd_stats(s, a) -> dict:
    from planner.services.stats import week_stats

    out = {}
    for name, ws in (("this_week", week_start(today())), ("last_week", week_start(today()) - timedelta(days=7))):
        st = week_stats(s, ws)
        out[name] = {"week_start": ws.isoformat(), "planned_blocks": st.planned_blocks, "checked_in": st.checked,
                     "results": dict(st.results), "start_rate": st.start_rate, "done_rate": st.done_rate,
                     "planned_minutes": st.planned_minutes, "actual_minutes": st.actual_minutes}
    return out


# ---------------------------------------------------------------- write (small, validated, logged)
def cmd_keep_topic(s, a) -> dict:
    from planner.services import topics

    return {"ok": True, "topic": _topic(topics.keep(s, a.id))}


def cmd_reject_topic(s, a) -> dict:
    from planner.services import topics

    return {"ok": True, "topic": _topic(topics.reject(s, a.id))}


def cmd_rename_topic(s, a) -> dict:
    from planner.services import topics

    return {"ok": True, "topic": _topic(topics.rename(s, a.id, a.name))}


def cmd_set_confidence(s, a) -> dict:
    from planner.services import topics

    return {"ok": True, "topic": _topic(topics.set_confidence(s, a.id, a.confidence))}


def cmd_add_task(s, a) -> dict:
    """Quick capture; explicit flags (--due, --minutes, --on, --week, --category) win over the text parsing.
    Done right away (decision 7) and recorded with an Undo."""
    from planner.quick_capture import parse_quick
    from planner.secretary import actions
    from planner.services import catalog
    from planner.subjects import load_rules

    p = parse_quick(a.text, today(), load_rules())
    due, on, wk = (getattr(a, k, None) for k in ("due", "on", "week"))
    minutes, category = getattr(a, "minutes", None), getattr(a, "category", None)
    if on and wk:
        raise ValueError("Use --on or --week, not both.")
    if due:
        p.deadline = local_dt(date.fromisoformat(due), time(23, 59))
    if minutes:
        if not 5 <= minutes <= 600:
            raise ValueError("--minutes must be between 5 and 600.")
        p.est_minutes = minutes
    if category:
        p.category = category
    if due or minutes:  # the parser may have kept "~3h" / "due Fri" in the title
        p.title = re.sub(r"\s*~\s*\d+(\s*h\s*\d*|\s*min|\s*m)?\b", "", p.title).strip() or p.title
    t = catalog.add_task_from_capture(s, p)
    if wk:
        t.not_before = day_start(week_start(date.fromisoformat(wk)))
    block = None
    if on:
        block = _place_on_day(s, t, date.fromisoformat(on), min(t.remaining_minutes, 240))
    act = actions.record_done(s, "add_task", f"Added task “{t.title}”", {"task_id": t.id, "title": t.title})
    out = {"ok": True, "task": _task(t), "understood": p.found, "action_id": act.id}
    if block:
        out["placed"] = _block(block)
    return out


def _place_on_day(s, t: Task, d: date, minutes: int) -> Block:
    from planner.services import assistant, board

    n = now()
    ws = week_start(d)
    st = next(assistant._free_starts(s, ws, minutes, n, days=[d]), None)
    if st is None:
        raise ValueError(f"No free {minutes}-min slot on {d:%a %d/%m}: nothing was added. Try another day.")
    r = board.place_block(s, ws, f"task:{t.id}", d, to_local(st).time(), minutes)
    if not r.ok:
        raise ValueError(r.reason)
    return s.get(Block, r.block_id)


def cmd_mark_block(s, a) -> dict:
    from planner.services import checkin

    b = s.get(Block, a.id)
    if b is None or b.state != "approved":
        raise ValueError("Only approved blocks can be checked in.")
    if b.result is not None:
        raise ValueError(f"Already checked in: {b.result}.")
    left = (a.left or 50) / 100 if a.result == "half" else None
    others = [x for x in b.task.blocks if x.id != b.id and x.result is None and x.state == "approved"]
    if a.confidence and not b.task.topic_id:
        raise ValueError("--confidence is only for revision blocks of an exam topic.")
    entry = checkin.CheckinEntry(b.id, a.result, fraction_left=left, finished_task=a.result == "done" and not others,
                                 note="via CLI", confidence=a.confidence)
    errors = checkin.validate_entries(s, [entry])
    if errors:
        raise ValueError(" ".join(errors))
    return {"ok": True, "summary": checkin.submit_checkin(s, [entry]), "block": _block(b)}


def cmd_exam_emails(s, a) -> dict:
    from planner.models import EmailItem
    from planner.secretary.classify import mentions_exam
    from planner.secretary.topics_extract import excerpt, match_exam
    from planner.services import mailstore, topics

    refs = topics.exam_refs(s)
    out = []
    for e in s.scalars(select(EmailItem).where(EmailItem.status != "ignored", EmailItem.triage != "ignore")
                       .order_by(EmailItem.received_at.desc())):
        if not mentions_exam(e.subject, e.snippet):
            continue
        exam_id = match_exam(refs, e.subject_tag, local_date(e.deadline) if e.deadline else None, now())
        out.append({"id": e.id, "account": e.account, "received": _t(e.received_at), "subject": e.subject, "course": e.subject_tag,
                    "matched_exam_id": exam_id,
                    "extract": excerpt(e.snippet) if mailstore.can_read(s, e) else "(hidden from Claude: ask the user)"})
    return {"emails": out[:30]}


def _mail(e, readable: bool = True) -> dict:  # never the body; nothing taken from it for mail the user hid
    return {"id": e.id, "account": e.account, "triage": e.triage, "subject": e.subject, "from": e.sender,
            "received": _t(e.received_at), "deadline": _t(e.deadline) if readable else None,
            "summary": e.summary if readable and e.summary != e.subject else ""}


def cmd_memory(s, a) -> dict:
    from planner.secretary import actions
    from planner.services import memory

    if a.action == "show":
        return {"facts": memory.show(s), "how": 'atlas memory add "fact" --topic study|gym|sleep|prefs|people|…'}
    if a.action == "add":
        origin = actions.origin()
        f = memory.add(s, a.text, a.topic or "", source=memory.source_from_origin(origin))
        act = actions.record_done(s, "memory_add", f"Remembered: {f.text[:120]}", {"fact_id": f.id}, origin)
        return {"ok": True, "fact": memory.as_dict(f), "action_id": act.id}
    if a.action == "edit":
        return {"ok": True, "fact": memory.as_dict(memory.edit(s, a.id, a.text))}
    if not a.yes:
        raise ValueError("Add --yes to forget it (ask the user first).")
    return {"ok": True, "fact": memory.as_dict(memory.forget(s, a.id))}


def cmd_feed(s, a) -> dict:
    from planner.services import feed

    n = now()
    return feed.build(s, feed.since_marker(s, a.since, n), n, full=a.full)


def cmd_brief(s, a) -> dict:
    from planner.models import TechBrief
    from planner.terminal import brief

    kind = "weekly" if a.weekly else "daily"
    if a.action == "run":
        if not brief.start_now(kind):
            raise ValueError("A brief is already being written: try again in a few minutes.")
        return {"ok": True, "kind": kind, "note": "Writing it in the background (a few minutes); `atlas brief show` after."}
    q = select(TechBrief).order_by(TechBrief.for_date.desc(), TechBrief.id.desc())
    if a.action == "list":
        return {"briefs": [{"id": b.id, "kind": b.kind, "date": str(b.for_date), "status": b.status,
                            "seconds": b.seconds, "error": b.error} for b in s.scalars(q.limit(60))]}
    q = q.where(TechBrief.kind == kind)
    if a.date:
        q = q.where(TechBrief.for_date == date.fromisoformat(a.date))
    b = s.scalars(q).first()
    if b is None:
        raise ValueError("No brief for that date. `atlas brief list` shows them; `atlas brief run` writes one.")
    return {"brief": {"id": b.id, "kind": b.kind, "date": str(b.for_date), "status": b.status, "error": b.error,
                      "sections": b.json.get("sections", {}), "raw": b.raw if b.status == "partial" else ""}}


def cmd_crunch(s, a) -> dict:
    from planner.models import Crunch
    from planner.terminal import crunch

    kind = "weekly" if a.weekly else "daily"
    if a.action == "run":
        why = crunch.start_now(kind)
        if why:
            raise ValueError(why)
        return {"ok": True, "kind": kind, "note": "Writing it in the background (a few minutes); `atlas crunch show` after."}
    if a.action == "list":
        q = select(Crunch).order_by(Crunch.for_date.desc(), Crunch.id.desc()).limit(60)
        return {"crunches": [{"id": c.id, "kind": c.kind, "date": str(c.for_date), "status": c.status, "runner": c.runner,
                              "error": c.error} for c in s.scalars(q)]}
    c = crunch.latest(s, kind, date.fromisoformat(a.date) if a.date else None)
    if c is None:
        raise ValueError("No crunch for that date. `atlas crunch list` shows them; `atlas crunch run` writes one.")
    return {"crunch": {"id": c.id, "kind": c.kind, "date": str(c.for_date), "status": c.status, "runner": c.runner,
                       "error": c.error, "markdown": c.markdown}}


def _offer(o) -> dict:
    return {"id": o.id, "search_id": o.search_id, "company": o.company, "title": o.title, "location": o.location,
            "type": o.type, "start": o.start, "duration": o.duration, "deadline": str(o.deadline) if o.deadline else "rolling",
            "url": o.url, "found_in": o.found_in, "eligibility": o.eligibility, "score": o.score, "why": o.why,
            "status": o.status}


def _url(s) -> str:
    return s.get_bind().url.render_as_string(hide_password=False)


def cmd_jobs(s, a) -> dict:  # job mail: sender / subject / date only, never the text
    from planner.models import JobOffer, JobSearch
    from planner.services import pipeline
    from planner.terminal import jobs

    if a.action == "search":
        types = {"spring": "Spring insight / discovery week", "summer2027": "Summer internship 2027",
                 "offcycle": "Off-cycle internship", "any": "Any"}
        x = JobSearch(title=a.title.strip(), saved=a.save, filters={
            "locations": [p.strip() for p in (a.location or "Anywhere").split(",") if p.strip()],
            "type": types[a.type], "start": a.start or "", "sources": "both"})
        if not x.title:
            raise ValueError("A job title is required.")
        s.add(x)
        s.commit()  # the background run reads it from its own process
        why = jobs.start_now("run", str(x.id), url=_url(s))
        return {"ok": not why, "search_id": x.id, "saved": x.saved,
                "note": why or "Searching in the background (a few minutes); `atlas jobs list --search ID` after."}
    if a.action == "run":
        ids = [a.id] if a.id else [x.id for x in s.scalars(select(JobSearch).where(JobSearch.saved.is_(True)))]
        if not ids:
            raise ValueError("No saved search. `atlas jobs search \"title\" --save` makes one.")
        why = jobs.start_now("run", str(ids[0]), url=_url(s))  # one claude run at a time: the others run tonight
        if why:
            raise ValueError(why)
        return {"ok": True, "search_id": ids[0], "note": "Running in the background; saved searches all rerun tonight."}
    if a.action == "list":
        rows = [o for o in jobs.offers(s, a.search)
                if (not a.new or o.status == "new") and (not a.starred or o.status == "starred")]
        return {"offers": [_offer(o) for o in rows[:100]]}
    if a.action == "show":
        o = s.get(JobOffer, a.id)
        if o is None:
            raise ValueError(f"No offer {a.id}.")
        return {"offer": {**_offer(o), "source": o.source, "eligibility_why": o.eligibility_why, "scores": o.score_json}}
    if a.action == "add":
        app = jobs.add_to_applications(s, a.id)
        return {"ok": True, "application_id": app.id, "apply_task_id": app.task_id,
                "note": "In your applications" + (": its Apply task joins the next week proposal." if app.task_id else ".")}
    if a.action in ("hide", "star"):
        o = jobs.set_status(s, a.id, "hidden" if a.action == "hide" else "starred")
        return {"ok": True, "id": o.id, "status": o.status}
    if a.action == "searches":
        return {"searches": [{"id": x.id, "title": x.title, "filters": x.filters, "saved": x.saved,
                              "last_run": _t(x.last_run), "last_status": x.last_status, "last_error": x.last_error}
                             for x in s.scalars(select(JobSearch).order_by(JobSearch.id.desc()))]}
    if a.action == "overview":
        ov = jobs.overview(s, now())
        return {"new_per_search": ov["new_per_search"], "top": [_offer(o) for o in ov["top"]],
                "deadlines": [_offer(o) for o in ov["deadlines"]], "added": [_offer(o) for o in ov["added"]],
                "applications": len(pipeline.applications(s))}
    if a.action == "mail":
        return {"job_mail": [{"id": e.id, "account": e.account, "from": e.sender, "subject": e.subject,
                              "date": _t(e.received_at)} for e in jobs.job_mail(s, now() - timedelta(days=a.days))]}
    if a.what == "show":  # profile
        return {"profile": jobs.read_text(jobs.profile_path()), "draft": jobs.read_text(jobs.draft_path())}
    why = jobs.start_now("profile", url=_url(s))
    if why:
        raise ValueError(why)
    return {"ok": True, "note": "Writing a draft in the background; the user reads it and presses Save on the Jobs tab."}


def cmd_newsletters(s, a) -> dict:  # sender / subject / date only, never the text
    from planner.services import mailstore

    if a.action == "mark":
        e = mailstore.set_newsletter(s, a.id, "auto" if a.value == "newsletter" else a.value)
        if e is None:
            raise ValueError(f"No mail {a.id}.")
        return {"ok": True, "id": e.id, "newsletter": e.triage == "newsletter", "category": e.category}
    q = select(EmailItem).where(EmailItem.triage == "newsletter", EmailItem.created_at >= now() - timedelta(days=a.days))
    return {"newsletters": [{"id": e.id, "account": e.account, "from": e.sender, "subject": e.subject,
                             "date": _t(e.received_at), "category": e.category}
                            for e in s.scalars(q.order_by(EmailItem.received_at.desc()).limit(200))]}


def cmd_mail(s, a) -> dict:
    from planner.services import mailstore

    if a.action == "restore":
        from planner.services import emails

        e = emails.restore(s, a.id)
        if e is None:
            raise ValueError(f"No mail {a.id}.")
        return {"ok": True, "id": e.id, "subject": e.subject, "in_inbox": True}
    if a.action == "show":
        e = s.get(EmailItem, a.id)
        if e is None:
            raise ValueError(f"No mail {a.id}.")
        if not mailstore.can_read(s, e):
            raise ValueError("Claude can't read this mail (the user hid it). Ask the user about it by subject if needed.")
        return {"mail": {**_mail(e), "body": e.body or e.snippet, "attachments": list(e.attachments or []),
                         "body_removed": e.body_purged,
                         **({"note": "The text is no longer kept (wiped after Claude read it); subject and sender stay."}
                            if e.body_purged else {})}}
    q = select(EmailItem).where(EmailItem.subject != "", EmailItem.created_at >= now() - timedelta(days=a.days or 7))
    rows = [e for e in s.scalars(q.order_by(EmailItem.received_at.desc()))
            if not a.account or e.account.lower() == a.account.lower()]
    return {"mails": [{**_mail(e, mailstore.can_read(s, e)), "claude_can_read": mailstore.can_read(s, e), "in_inbox": e.status == "new"}
                      for e in rows[:100]], "total": len(rows)}


def _waiting(w) -> dict:
    return {"id": w.id, "account": w.account, "who": w.who, "what": w.what, "since": w.since.isoformat(),
            "days": (today() - w.since).days, "overdue": (today() - w.since).days >= w.nudge_days}


def cmd_desk(s, a) -> dict:
    from planner.services import desk, mailstore, pipeline

    n = now()
    need = desk.needs_me(s, n)
    return {
        "needs_me": {"emails": [_mail(e, mailstore.can_read(s, e)) for e in need["mails"]],
                     "proposals": [{"id": x.id, "kind": x.kind, "title": x.title} for x in need["proposals"]],
                     "topics_to_verify": need["topics"], "exams_to_confirm": [x.title for x in need["exams_to_confirm"]],
                     "decisions": [_task(t) for t in need["decisions"]], "deadlines_48h": [_task(t) for t in need["deadlines"]],
                     "appointments": [{"start": _t(e.start), "title": e.title} for e in need["appointments"]],
                     "planned_twice": need["clashes"], "lighter_day": need["readiness"]},
        "today": [{"start": _t(x["start"]), "end": _t(x["end"]), "title": x["title"], "kind": x["kind"],
                   "result": x["result"], "tiny_step": x["tiny"], "block_id": x["id"]} for x in desk.day_plan(s, today())],
        "waiting_on_others": [_waiting(w) for w in pipeline.open_waiting(s)],
        "done_by_secretary": [{"id": x.id, "title": x.title, "status": x.status} for x in desk.did_by_itself(s, n)],
        "sources": [{"name": nm, "ok": ok is not False, "stale": ok is None, "detail": d} for nm, ok, d in desk.sources(s)],
    }


def cmd_inbox(s, a) -> dict:
    from planner.services import emails, mailstore

    mails = [e for e in emails.inbox(s) if not a.account or e.account.lower() == a.account.lower()]
    return {"emails": [_mail(e, mailstore.can_read(s, e)) for e in mails[:40]], "total": len(mails)}


def cmd_draft(s, a) -> dict:
    from email.utils import parseaddr

    from planner.models import EmailItem
    from planner.services import emails

    from planner.services import mailstore

    e = s.get(EmailItem, a.id)
    if e is None or e.triage == "ignore":
        raise ValueError(f"No email {a.id}.")
    if mailstore.can_read(s, e):
        text, from_llm = emails.reply_draft(s, a.id)
    else:  # the user hid it from Claude: a neutral draft, nothing taken from the mail's text
        text, from_llm = emails.FALLBACK_DRAFT.format(subject=e.subject), False
    return {"id": e.id, "account": e.account, "to": parseaddr(e.sender)[1], "subject": f"Re: {e.subject}",
            "draft": text, "from_llm": from_llm, "note": "A draft only: copy it into your mail app and send it yourself."}


def cmd_followups(s, a) -> dict:
    from planner.services import followups, pipeline

    return {"waiting_on_others": [_waiting(w) for w in pipeline.open_waiting(s)],
            "proposed": [{"id": x.id, "kind": x.kind, "title": x.title} for x in followups.pending(s)],
            "approve_in_app": "/"}


def cmd_propose_topics(s, a) -> dict:
    from planner.services import topics

    new = topics.propose(s, a.exam_id, a.names, "claude")
    return {"ok": True, "proposed": [_topic(t) for t in new], "next": "verify + rate them (/topics or the Exams page)"}


def cmd_propose_move(s, a) -> dict:
    from planner.secretary import actions

    b = s.get(Block, a.id)
    if b is None:
        raise ValueError(f"No block with id {a.id}.")
    try:
        d, hm = a.start.split()
        start = local_dt(date.fromisoformat(d), parse_hhmm(hm))
    except ValueError:
        raise ValueError('Start must look like "2026-12-03 18:30".') from None
    act = actions.act(s, "move_block", f"Move “{b.title}” to {to_local(start):%a %d/%m %H:%M}?",
                      {"block_id": b.id, "start": start.isoformat()}, key=f"move_block:{b.id}:{start.isoformat()}")
    if act is None:
        raise ValueError("That exact move was already proposed.")
    return {"ok": True, "proposal_id": act.id, "status": act.status, "approve_in_app": "/secretary"}


# ---------------------------------------------------------------- atlas subcommands (Addendum 4)
DAY_NAMES = {}
for _i, _names in enumerate([("mon", "monday", "lun", "lundi"), ("tue", "tuesday", "mar", "mardi"),
                             ("wed", "wednesday", "mer", "mercredi"), ("thu", "thursday", "jeu", "jeudi"),
                             ("fri", "friday", "ven", "vendredi"), ("sat", "saturday", "sam", "samedi"),
                             ("sun", "sunday", "dim", "dimanche")]):
    DAY_NAMES.update({n: _i for n in _names})


def parse_when(text: str, ref: date) -> tuple[date, time | None]:
    """'thu', 'jeudi 18h30', 'tomorrow 9:00', '2026-12-03 18:30' -> (day, time or None). Day names = next one
    from `ref` on (today counts)."""
    d, tm = None, None
    for part in text.lower().replace(",", " ").split():
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", part):
            d = date.fromisoformat(part)
        elif part in ("today", "aujourd'hui", "auj"):
            d = ref
        elif part in ("tomorrow", "demain"):
            d = ref + timedelta(days=1)
        elif part.rstrip(".") in DAY_NAMES:
            d = ref + timedelta(days=(DAY_NAMES[part.rstrip(".")] - ref.weekday()) % 7)
        elif m := re.fullmatch(r"(\d{1,2})(?::(\d{2})|h(\d{2})?)", part):
            h, mi = int(m.group(1)), int(m.group(2) or m.group(3) or 0)
            if h > 23 or mi > 59:
                raise ValueError(f"Bad time: {part}")
            tm = time(h, mi)
        elif part not in ("at", "à", "le", "on"):
            raise ValueError(f'Don\'t understand "{part}". Use e.g. "thu 18:00", "jeudi", "2026-12-03 18:30".')
    if d is None:
        raise ValueError("Give a day (thu / jeudi / tomorrow / 2026-12-03).")
    return d, tm


def _open_task(s, task_id: int) -> Task:
    t = s.get(Task, task_id)
    if t is None:
        raise ValueError(f"No task with id {task_id}.")
    if t.status != "open":
        raise ValueError(f"Task {task_id} is already {t.status}.")
    return t


def _started_block(t: Task) -> Block | None:
    """The block you worked on: approved, not checked in, already started (latest first)."""
    n = now()
    cands = [b for b in t.blocks if b.state == "approved" and b.result is None and b.start <= n]
    return max(cands, key=lambda b: b.start) if cands else None


def cmd_tasks(s, a) -> dict:
    act = a.action or "list"
    if act == "list":
        return cmd_tasks_list(s, a)
    if act == "add":
        return cmd_add_task(s, a)
    return {"move": cmd_tasks_move, "done": cmd_tasks_done, "half": cmd_tasks_half, "delete": cmd_tasks_delete}[act](s, a)


def cmd_tasks_list(s, a) -> dict:
    q = select(Task).where(Task.status == "open").order_by(Task.deadline.is_(None), Task.deadline, Task.id)
    return {"tasks": [{**_task(t), "next_blocks": [_block(b) for b in sorted(t.blocks, key=lambda b: b.start)
                                                   if b.result is None and b.state in ("proposed", "approved")][:3]}
                      for t in s.scalars(q)]}


def cmd_tasks_move(s, a) -> dict:
    from planner import settings
    from planner.secretary import actions
    from planner.services import assistant, board, planning

    t = _open_task(s, a.id)
    d, tm = parse_when(a.when, today())
    n = now()
    if a.block:
        b = s.get(Block, a.block)
        if b is None or b.task_id != t.id or b.result is not None or b.state not in planning.WORK_STATES:
            raise ValueError(f"Block {a.block} is not an open block of task {t.id}.")
    else:  # the task's next open block (or none: a new block is placed)
        nxt = sorted((b for b in t.blocks if b.result is None and b.state in planning.WORK_STATES and b.start >= n),
                     key=lambda b: b.start)
        b = nxt[0] if nxt else None
    minutes = a.minutes or (b.minutes if b else min(t.remaining_minutes or 60, int(settings.get(s, "max_block_min"))))
    ws = week_start(d)
    if tm is None:  # best free start that day (energy windows first), like the planner assistant
        st = next(assistant._free_starts(s, ws, minutes, n, days=[d], ignore=b.id if b else None), None)
        if st is None:
            raise ValueError(f"No free {minutes}-min slot on {d:%a %d/%m}. Give a time, or another day.")
    else:
        st = local_dt(d, tm)
    if b is not None and b.state == "approved":  # approved: only a proposal, you tap Yes on the Desk
        if a.minutes and a.minutes != b.minutes:
            raise ValueError("An approved block keeps its length when moved. Leave out --minutes.")
        errors = planning.check_placement(s, st, b.minutes, ignore_block_id=b.id)
        if st < n or errors:
            raise ValueError("; ".join(errors) or "That time has passed.")
        act = actions.act(s, "move_block", f"Move “{b.title}” to {to_local(st):%a %d/%m %H:%M}?",
                          {"block_id": b.id, "start": st.isoformat()}, key=f"move_block:{b.id}:{st.isoformat()}")
        if act is None:
            raise ValueError("That exact move was already proposed.")
        return {"ok": True, "proposed": True, "proposal_id": act.id, "block_id": b.id, "to": _t(st),
                "note": "The block is approved, so this is a proposal: approve it on the Desk (/)."}
    item = f"block:{b.id}" if b else f"task:{t.id}"
    r = board.place_block(s, ws, item, d, to_local(st).time(), minutes)
    if not r.ok:
        raise ValueError(r.reason)
    return {"ok": True, "proposed": False, "moved" if b else "placed": _block(s.get(Block, r.block_id)),
            "note": "Not approved yet: it's part of the week proposal (approve the week in the app)."}


def _checkin_one(s, b: Block, result: str, left: int | None, finished: bool | None = None) -> list[str]:
    from planner.services import checkin

    others = [x for x in b.task.blocks if x.id != b.id and x.result is None and x.state == "approved"]
    entry = checkin.CheckinEntry(b.id, result, fraction_left=(left or 50) / 100 if result == "half" else None,
                                 finished_task=(not others) if finished is None else finished, note="via atlas")
    errors = checkin.validate_entries(s, [entry])
    if errors:
        raise ValueError(" ".join(errors))
    return checkin.submit_checkin(s, [entry])


def cmd_tasks_done(s, a) -> dict:
    from planner.secretary import actions
    from planner.services.actionlog import log

    t = _open_task(s, a.id)
    snap = actions.snapshot(s, [t.id])
    b = _started_block(t)
    if b is not None:  # counts the minutes like the night check-in
        summary = _checkin_one(s, b, "done", None, finished=True)
    else:
        t.status, t.done_at, t.remaining_minutes = "done", now(), 0
        for x in t.blocks:
            if x.result is None and x.state in ("proposed", "approved"):
                x.state = "dropped"
        log(s, "task_done", {"task_id": t.id, "by": "atlas"})
        summary = [f"{t.title}: ✅ done"]
    s.flush()
    act = actions.record_done(s, "task_done", f"Marked “{t.title}” done", {"task_id": t.id, "snapshot": snap})
    return {"ok": True, "summary": summary, "task": _task(t), "action_id": act.id}


def cmd_tasks_half(s, a) -> dict:
    from planner.secretary import actions

    t = _open_task(s, a.id)
    b = _started_block(t)
    if b is None:
        raise ValueError("None of this task's approved blocks has started yet: half is for a block you worked on.")
    snap = actions.snapshot(s, [t.id])
    summary = _checkin_one(s, b, "half", a.left, finished=False)
    act = actions.record_done(s, "checkin", f"Half done: “{t.title}”", {"task_id": t.id, "snapshot": snap})
    return {"ok": True, "summary": summary, "task": _task(t), "action_id": act.id,
            "note": "Half counts as not done: the rest is re-planned later this week (see `atlas replan`)."}


def cmd_tasks_delete(s, a) -> dict:
    from planner.services.actionlog import log

    if not a.yes:
        raise ValueError("Deleting needs --yes. Ask the user first.")
    t = s.get(Task, a.id)
    if t is None:
        raise ValueError(f"No task with id {a.id}.")
    t.status = "dropped"
    n = 0
    for x in t.blocks:
        if x.result is None and x.state in ("proposed", "approved"):
            x.state, n = "dropped", n + 1
    log(s, "task_delete", {"task_id": t.id, "title": t.title, "blocks_dropped": n, "by": "atlas"})
    return {"ok": True, "dropped": _task(t), "blocks_dropped": n,
            "note": "Dropped (kept in history). Undo: set it back to open on its Tasks page."}


def cmd_replan(s, a) -> dict:
    from planner.services import checkin

    p = checkin.propose_replan(s)
    return {"week_start": p.week_start.isoformat(), "changes": p.lines(), "days": p.result.day_lines(),
            "warnings": list(p.result.warnings), "empty": p.result.is_empty,
            "approve_in_app": "/checkin/replan (nothing changed yet)"}


def _minutes(text: str | None) -> int | None:
    """'10h', '1h30', '90m', '90' -> minutes."""
    if not text:
        return None
    m = re.fullmatch(r"\s*(?:(\d+(?:[.,]\d+)?)\s*h)?\s*(\d+)?\s*(?:m|min)?\s*", text.lower())
    if not m or not (m.group(1) or m.group(2)):
        raise ValueError(f"Bad length {text!r}: use 10h, 1h30, 90m or 90.")
    return round(float((m.group(1) or "0").replace(",", ".")) * 60) + int(m.group(2) or 0)


def cmd_courses_cmd(s, a) -> dict:
    if (a.action or "list") == "list":
        return cmd_courses(s, a)
    from planner.services import catalog

    length, weekly = _minutes(a.length), _minutes(a.weekly) or 60
    if not a.open_ended and not length:
        raise ValueError("Give --length (total time, e.g. 10h), or --open-ended with --weekly.")
    c = catalog.add_course(s, a.name, link=a.link or "", category=a.subject or "", priority=a.priority,
                           total_minutes=None if a.open_ended else length, module_minutes=_minutes(a.module) or 45,
                           weekly_minutes=weekly, open_ended=a.open_ended, max_session_min=_minutes(a.session) or 45)
    return {"ok": True, "course": {"id": c.id, "name": c.name, "open_ended": c.open_ended, "weekly_minutes": c.weekly_minutes,
                                   "modules": len(c.modules), "total_minutes": sum(m.est_minutes for m in c.modules)},
            "note": "Planned from the next proposal / re-plan on."}


def cmd_exams_cmd(s, a) -> dict:
    if (a.action or "list") == "list":
        return cmd_exams(s, a)
    from planner.services import topics

    topics.keep(s, a.id)
    return {"ok": True, "topic": _topic(topics.set_confidence(s, a.id, a.confidence))}


def cmd_checkin_cmd(s, a) -> dict:
    from planner.services import checkin

    d = date.fromisoformat(a.day) if a.day else checkin.default_checkin_day()
    blocks = checkin.blocks_for_day(s, d)
    marks = [m for m in (a.marks or []) if m != "list"]
    if not marks:
        return {"day": d.isoformat(), "pending": [_block(b) for b in blocks if b.result is None],
                "checked": [_block(b) for b in blocks if b.result is not None],
                "how": "atlas checkin 12=done 13=half:75 14=missed 15=dropped  (half:N = N% still left)"}
    pending = {b.id: b for b in blocks if b.result is None}
    entries = []
    for m in marks:
        mm = re.fullmatch(r"(\d+)=(done|half|missed|dropped)(?::(25|50|75))?", m)
        if not mm:
            raise ValueError(f"Bad mark {m!r}: use BLOCK_ID=done|half|missed|dropped (half:25|50|75).")
        bid, res, left = int(mm.group(1)), mm.group(2), int(mm.group(3) or 50)
        b = pending.get(bid)
        if b is None:
            raise ValueError(f"Block {bid} isn't waiting for a check-in on {d:%a %d/%m}.")
        others = [x for x in b.task.blocks if x.id != b.id and x.result is None and x.state == "approved"
                  and x.id not in {e.block_id for e in entries}]
        entries.append(checkin.CheckinEntry(bid, res, fraction_left=left / 100 if res == "half" else None,
                                            finished_task=res == "done" and not others, note="via atlas"))
    errors = checkin.validate_entries(s, entries)
    if errors:
        raise ValueError(" ".join(errors))
    from planner.secretary import actions

    snap = actions.snapshot(s, sorted({pending[e.block_id].task_id for e in entries}))
    summary = checkin.submit_checkin(s, entries)
    act = actions.record_done(s, "checkin", f"Check-in {d:%a %d/%m}: " + ", ".join(marks), {"snapshot": snap})
    return {"ok": True, "day": d.isoformat(), "summary": summary, "action_id": act.id,
            "next": "Run `atlas replan` to see the re-plan; approve it on /checkin/replan."}


# ---------------------------------------------------------------- argparse
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="atlas", description="Atlas from the terminal (JSON out).",
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--db", help=argparse.SUPPRESS)  # tests: a database path / URL
    sub = p.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("week", help="this week's plan (--next: next week)")
    w.add_argument("action", nargs="?", choices=["show", "propose"], default="show")
    w.add_argument("--next", action="store_true")
    w.add_argument("--json", dest="payload", help="propose: the week as JSON (see `atlas week propose --help`)")
    w.add_argument("--file", help="propose: read the JSON from this file")
    sub.add_parser("replan", help="the re-plan diff for the rest of the week (approve it in the app)")
    st = sub.add_parser("settings", help="show planning settings | set-cap | set-window | set-meal").add_subparsers(dest="action")
    st.add_parser("show", help="caps, energy windows, meals, bedtime, gym, revision (read-only)")
    sc = st.add_parser("set-cap", help="daily capacity, e.g. set-cap Sat,Sun 540")
    sc.add_argument("days", help="Mon … Sun, comma-separated")
    sc.add_argument("minutes", type=int)
    sw = st.add_parser("set-window", help="energy window, e.g. set-window Sat,Sun 18:00 23:00 --level medium "
                                         "(replaces the windows it overlaps on those days)")
    sw.add_argument("days", help="Mon … Sun, comma-separated")
    sw.add_argument("start")
    sw.add_argument("end")
    sw.add_argument("--level", default="medium", help="high | medium | low")
    sm = st.add_parser("set-meal", help='e.g. set-meal "Lunch + rest" 14:00 15:30 Sat,Sun (replaces a meal with that title)')
    sm.add_argument("title")
    sm.add_argument("start")
    sm.add_argument("end")
    sm.add_argument("days", help="Mon … Sun, comma-separated")
    ev = sub.add_parser("events", help="classes / appointments: list | skip | restore | meal").add_subparsers(dest="action")
    ev.add_parser("list").add_argument("day", nargs="?", default="today")
    ev.add_parser("skip", help="you won't go: free the time").add_argument("id", type=int)
    ev.add_parser("restore").add_argument("id", type=int)
    em = ev.add_parser("meal", help="one day only, e.g. events meal today Lunch 11:00")
    em.add_argument("day")
    em.add_argument("title")
    em.add_argument("start", nargs="?")
    em.add_argument("end", nargs="?")
    em.add_argument("--skip", action="store_true")
    em.add_argument("--reset", action="store_true")
    for name in ("desk", "today", "pending-topics", "debt", "stats", "followups"):
        sub.add_parser(name)

    tk = sub.add_parser("tasks", help="list | add | move | done | half | delete").add_subparsers(dest="action")
    tk.add_parser("list")
    ta = tk.add_parser("add", help="a task (a 'reminder' is a task too); flags win over the text")
    ta.add_argument("text", help='quick capture, e.g. "Physique DM due Fri ~2h"')
    ta.add_argument("--due", help="deadline day YYYY-MM-DD")
    ta.add_argument("--on", help="plan one block that day YYYY-MM-DD (best free slot, proposed)")
    ta.add_argument("--week", help="not before that week (any day of it, YYYY-MM-DD)")
    ta.add_argument("--minutes", type=int, help="length in minutes")
    ta.add_argument("--category", choices=["homework", "revision", "admin", "course", "project", "backlog", "personal", "other"])
    mv = tk.add_parser("move", help="move the task's next block (an approved block = a proposal)")
    mv.add_argument("id", type=int, help="task id")
    mv.add_argument("when", help='"thu", "jeudi 18h30", "tomorrow 9:00", "2026-12-03 18:30"')
    mv.add_argument("--block", type=int, help="this block of the task (default: its next open block)")
    mv.add_argument("--minutes", type=int, help="length (default: the block's)")
    tk.add_parser("done").add_argument("id", type=int)
    hf = tk.add_parser("half", help="half done = not done: the rest is re-planned")
    hf.add_argument("id", type=int)
    hf.add_argument("--left", type=int, choices=[25, 50, 75], help="%% of the work still left (default 50)")
    dl = tk.add_parser("delete", help="drop the task and its open blocks (kept in history)")
    dl.add_argument("id", type=int)
    dl.add_argument("--yes", action="store_true", help="the user said yes")

    co = sub.add_parser("courses", help="list | add").add_subparsers(dest="action")
    co.add_parser("list")
    ca = co.add_parser("add")
    ca.add_argument("name")
    ca.add_argument("--length", help="total time: 10h, 1h30, 90m (split into modules)")
    ca.add_argument("--weekly", help="time per week (default 1h)")
    ca.add_argument("--module", help="module length (default 45m)")
    ca.add_argument("--session", help="max session length (default 45m)")
    ca.add_argument("--link", help="URL")
    ca.add_argument("--subject", help="category / subject")
    ca.add_argument("--priority", type=int, choices=range(1, 5), default=2)
    ca.add_argument("--open-ended", action="store_true", help="no length: a weekly budget until you mark it done")

    ex = sub.add_parser("exams", help="list | confirm-topic").add_subparsers(dest="action")
    ex.add_parser("list")
    ct = ex.add_parser("confirm-topic", help="keep a topic + your confidence (1 lost … 5 solid)")
    ct.add_argument("id", type=int, help="topic id")
    ct.add_argument("confidence", type=int, choices=range(1, 6))

    ck = sub.add_parser("checkin", help="list today's blocks, or mark them: 12=done 13=half:75 14=missed")
    ck.add_argument("marks", nargs="*")
    ck.add_argument("--day", help="YYYY-MM-DD (default: the check-in day)")

    sub.add_parser("inbox").add_argument("--account", help="only this mailbox label (INSA, Perso…)")
    sub.add_parser("draft").add_argument("id", type=int)
    me = sub.add_parser("memory", help="show | add | edit | forget (what Atlas knows about the user)").add_subparsers(dest="action", required=True)
    me.add_parser("show")
    mea = me.add_parser("add")
    mea.add_argument("text")
    mea.add_argument("--topic", help="study | gym | sleep | prefs | people | career | habits …")
    mee = me.add_parser("edit")
    mee.add_argument("id", type=int)
    mee.add_argument("text")
    mef = me.add_parser("forget")
    mef.add_argument("id", type=int)
    mef.add_argument("--yes", action="store_true")
    fd = sub.add_parser("feed", help="everything new since the last thinking run (mail the user hid is never shown)")
    fd.add_argument("--since", choices=["last-think", "24h", "7d"], default="last-think")
    fd.add_argument("--full", action="store_true", help="whole mail bodies")
    ml = sub.add_parser("mail", help="list | show ID (full text; refused for mail the user hid from Claude)").add_subparsers(dest="action", required=True)
    mll = ml.add_parser("list")
    mll.add_argument("--account", help="mailbox label (INSA, Perso…)")
    mll.add_argument("--days", type=int, default=7)
    ml.add_parser("show").add_argument("id", type=int)
    ml.add_parser("restore", help="put a mail back in the Inbox").add_argument("id", type=int)
    br = sub.add_parser("brief", help="show | list | run (the daily / weekly tech brief)").add_subparsers(dest="action", required=True)
    for name in ("show", "list", "run"):
        bp = br.add_parser(name)
        bp.add_argument("--weekly", action="store_true")
        if name == "show":
            bp.add_argument("--date", help="YYYY-MM-DD (default: the latest)")
    cr = sub.add_parser("crunch", help="show | list | run (the daily / weekly markets crunch)").add_subparsers(dest="action", required=True)
    for name in ("show", "list", "run"):
        cp = cr.add_parser(name)
        cp.add_argument("--weekly", action="store_true")
        if name == "show":
            cp.add_argument("--date", help="YYYY-MM-DD (default: the latest)")
    jb = sub.add_parser("jobs", help="search | list | show | add | hide | star | searches | run | overview | profile | mail"
                        ).add_subparsers(dest="action", required=True)
    js = jb.add_parser("search")
    js.add_argument("title")
    js.add_argument("--location", help="comma-separated, e.g. Paris,London")
    js.add_argument("--type", choices=["spring", "summer2027", "offcycle", "any"], default="any")
    js.add_argument("--start", help="a month range, e.g. 2027-06..2027-09")
    js.add_argument("--save", action="store_true", help="rerun it every night")
    jl = jb.add_parser("list")
    jl.add_argument("--search", type=int)
    jl.add_argument("--new", action="store_true")
    jl.add_argument("--starred", action="store_true")
    for name in ("show", "add", "hide", "star"):
        jb.add_parser(name).add_argument("id", type=int)
    jb.add_parser("searches")
    jb.add_parser("run").add_argument("id", type=int, nargs="?")
    jb.add_parser("overview")
    jb.add_parser("profile").add_argument("what", choices=["show", "build"])
    jb.add_parser("mail").add_argument("--days", type=int, default=7)
    nw = sub.add_parser("newsletters", help="list | mark ID newsletter|not|tech|trading|jobs|other").add_subparsers(dest="action", required=True)
    nw.add_parser("list").add_argument("--days", type=int, default=7)
    nm = nw.add_parser("mark")
    nm.add_argument("id", type=int)
    nm.add_argument("value", choices=["newsletter", "not", "tech", "trading", "jobs", "other"])
    for name in ("keep-topic", "confirm-topic", "reject-topic"):
        sub.add_parser(name).add_argument("id", type=int)
    r = sub.add_parser("rename-topic")
    r.add_argument("id", type=int)
    r.add_argument("name")
    c = sub.add_parser("set-confidence")
    c.add_argument("id", type=int)
    c.add_argument("confidence", type=int, choices=range(1, 6))
    sub.add_parser("add-task").add_argument("text")
    m = sub.add_parser("mark-block")
    m.add_argument("id", type=int)
    m.add_argument("result", choices=["done", "half", "missed", "dropped"])
    m.add_argument("--left", type=int, choices=[25, 50, 75], help="half: %% of the work still left")
    m.add_argument("--confidence", type=int, choices=range(1, 6), help="revision blocks: how well you know the topic now")
    sub.add_parser("exam-emails")
    pt = sub.add_parser("propose-topics")
    pt.add_argument("exam_id", type=int)
    pt.add_argument("names", nargs="+")
    mv = sub.add_parser("propose-move")
    mv.add_argument("id", type=int)
    mv.add_argument("start", help='"YYYY-MM-DD HH:MM" (Paris time)')
    for name in features.FEATURES:
        features.cli(name).register(sub)
    return p


COMMANDS = {
    "week": cmd_week, "events": cmd_events, "settings": cmd_settings_cmd, "today": cmd_today, "exams": cmd_exams_cmd, "pending-topics": cmd_pending_topics, "tasks": cmd_tasks,
    "courses": cmd_courses_cmd, "debt": cmd_debt, "stats": cmd_stats, "keep-topic": cmd_keep_topic,
    "confirm-topic": cmd_keep_topic, "reject-topic": cmd_reject_topic, "rename-topic": cmd_rename_topic,
    "set-confidence": cmd_set_confidence, "add-task": cmd_add_task, "mark-block": cmd_mark_block,
    "propose-move": cmd_propose_move, "exam-emails": cmd_exam_emails, "propose-topics": cmd_propose_topics,
    "desk": cmd_desk, "inbox": cmd_inbox, "draft": cmd_draft, "followups": cmd_followups,
    "replan": cmd_replan, "checkin": cmd_checkin_cmd, "feed": cmd_feed, "mail": cmd_mail, "memory": cmd_memory,
    "brief": cmd_brief, "crunch": cmd_crunch, "jobs": cmd_jobs, "newsletters": cmd_newsletters,
    **{n: features.cli(n).run for n in features.FEATURES},
}


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    # JSON is always the output: a bare --json is dropped, but `week propose --json '{…}'` keeps its payload
    argv = [x for i, x in enumerate(raw) if x != "--json" or (i + 1 < len(raw) and raw[i + 1].lstrip().startswith("{"))]
    args = build_parser().parse_args(argv)
    try:
        with session_scope(args.db or config.database_url()) as s:
            out = COMMANDS[args.cmd](s, args)
    except ValueError as exc:  # bad id / bad value: nothing was saved (the session rolled back)
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
