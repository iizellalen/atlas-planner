"""The Desk (home page, `/desk` in Claude Code): what needs you, today's plan, what others
owe you, what the secretary did by itself, and which sources work. Read-only: it only
gathers what the other services already know."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from planner import config, settings
from planner.ingest import atlas
from planner.models import Block, EmailItem, Event, Exam, ImportRun, SecretaryAction, Task
from planner.secretary import actions
from planner.services import checkin, emails, garmin, nextup, pipeline, planning, resources, topics
from planner.timeutil import day_end, day_start, fmt_dt, local_date, now, week_start


def needs_me(s: Session, n: datetime) -> dict:
    d = local_date(n)
    return {
        "mails": [e for e in emails.inbox(s) if e.triage in ("action", "deadline")],
        "proposals": actions.pending(s),
        "topics": topics.waiting_count(s),
        "exams_to_confirm": list(s.scalars(select(Exam).where(Exam.status == "pending").order_by(Exam.date))),
        "decisions": checkin.tasks_needing_decision(s),
        "deadlines": list(s.scalars(select(Task).where(Task.status == "open", Task.deadline.is_not(None),
                                                       Task.deadline < n + timedelta(hours=48), Task.category != "revision")
                                    .order_by(Task.deadline))),
        "appointments": [e for e in planning.fixed_events(s, day_start(d), day_end(d)) if planning.event_kind(e) == "personal"],
        "clashes": nextup.clashes(s),  # NextUp and Atlas planned the same task at different times
        "readiness": [x for x in [garmin.lighter_day(s)] if x],  # low Garmin readiness -> lighter day?
        "atlas": atlas.approvals(),  # stub until Apollo (old project) has something to ask
    }


def count(need: dict) -> int:
    return sum(len(v) if isinstance(v, list) else v for v in need.values())


def day_plan(s: Session, d: date) -> list[dict]:
    """Classes + approved blocks of the day, in time order (Today page and Desk)."""
    lo, hi = day_start(d), day_end(d)
    items = [dict(start=e.start, end=e.end, title=e.title, kind="class", sub=e.location, result="", tiny="", id=None)
             for e in planning.fixed_events(s, lo, hi)]
    items += [dict(start=b.start, end=b.end, title=b.title, kind=b.kind, sub="", result=b.result or "", tiny=b.tiny_step, id=b.id)
              for b in planning.week_blocks(s, week_start(d), ("approved",)) if lo <= b.start < hi]
    return sorted(items, key=lambda x: x["start"])


def did_by_itself(s: Session, n: datetime) -> list:
    return [a for a in actions.since(s, n - timedelta(days=1)) if a.status in ("done", "undone", "failed")]


def sources(s: Session) -> list[tuple[str, bool, str]]:
    """(name, ok, detail) for every source that is set up."""
    out = []
    for name, on in (("ADE", config.ade_url()), ("Calendars", config.personal_ics_urls()), ("Moodle", config.moodle_url())):
        if on:
            src = {"ADE": "ade", "Calendars": "personal", "Moodle": "moodle"}[name]
            r = s.scalars(select(ImportRun).where(ImportRun.source == src).order_by(ImportRun.id.desc())).first()
            out.append((name, bool(r and r.ok), "not read yet" if r is None else (r.message[:80] if not r.ok else "")))
    status = settings.get_kv(s, "email_status", {})
    for a in config.email_accounts():
        st = status.get(a["label"])
        out.append((a["label"], bool(st and st["ok"]), "not checked yet" if st is None else ("" if st["ok"] else st["msg"][:80])))
    for a in apps(s):
        if a["path_set"] and a["on"]:
            st = a["status"]
            if st and st["ok"] and a.get("stale"):  # the file is fine, the data is old: ⚠️, not ❌
                out.append((a["name"], None, a["note"]))
                continue
            out.append((a["name"], bool(st and st["ok"]), "not read yet" if st is None else ("" if st["ok"] else st["msg"][:80])))
    from planner.sync import runner

    store = runner.get_store()
    if store is not None:
        ok, msg = store.status()
        out.append(("Apple", ok, "" if ok else msg[:80]))
    return out


def apps(s: Session) -> list[dict]:
    """Your other apps, read-only (More page: switch + last read; Desk status line)."""
    out = [{"key": "nextup", "name": "NextUp", "env": "NEXTUP_DB_PATH", "path_set": bool(config.nextup_db_path()),
            "on": bool(settings.get(s, "nextup_enabled")), "status": settings.get_kv(s, "nextup_status", None),
            "what": "open tasks → proposals, events → busy time"},
           {"key": "garmin", "name": "Garmin", "env": "GARMIN_DB_PATH", "path_set": bool(config.garmin_db_path()),
            "on": bool(settings.get(s, "garmin_enabled")), "status": settings.get_kv(s, "garmin_status", None),
            "what": "readiness → brief / lighter day, workouts → gym done", "url": garmin.DASHBOARD_URL},
           {"key": "resources", "name": "Resources", "env": "RESOURCES_BACKUP_FILE",
            "path_set": bool(config.resources_backup_file()), "on": bool(settings.get(s, "resources_enabled")),
            "status": settings.get_kv(s, "resources_status", None),
            "what": "watch / apply / practice items → proposals, resource of the day in the evening"},
           {"key": "flights", "name": "Flight finder", "env": "FLIGHTS_DB_PATH", "path_set": bool(config.flights_db_path()),
            "on": bool(settings.get(s, "flights_enabled")), "status": settings.get_kv(s, "flights_status", None),
            "what": "booked trips → travel mode + leave-by alert (after your yes)"}]
    fed = _fed_this_week(s)
    for a in out:
        a["fed"] = fed[a["key"]]
        a["last"] = datetime.fromisoformat(a["status"]["at"]) if a["status"] else None
        exported = (a["status"] or {}).get("exported_at")
        if exported:  # Resources: how old the data inside the backup is
            at = datetime.fromisoformat(exported)
            a["note"] = f"data from {fmt_dt(at)} ({(now() - at).days} d old)"
            a["stale"] = now() - at > timedelta(days=resources.STALE_DAYS)
    return out


def _fed_this_week(s: Session) -> dict[str, str]:
    """What each app fed into Atlas since Monday (My apps page)."""
    lo = day_start(week_start(local_date(now())))
    acts = list(s.scalars(select(SecretaryAction).where(SecretaryAction.created_at >= lo)))
    n = lambda kind, **kw: sum(1 for a in acts if a.kind == kind and all(a.payload.get(k) == v for k, v in kw.items()))
    events = s.scalar(select(func.count(Event.id)).where(Event.source == "nextup", Event.status == "active", Event.start >= lo))
    return {"nextup": f"{n('nextup_task')} task proposal(s), {n('nextup_done')} marked done, {events} busy event(s)",
            "garmin": f"{n('mark_done', why='Garmin workout')} gym session(s) matched",
            "resources": f"{n('resource_task')} task proposal(s)",
            "flights": f"{n('trip')} trip proposal(s)"}


def weekly_report(s: Session, ws: date) -> dict:
    """The secretary part of the Sunday review, for the week starting `ws`."""
    lo, hi = day_start(ws), day_end(ws + timedelta(days=6))
    mails = list(s.scalars(select(EmailItem).where(EmailItem.created_at >= lo, EmailItem.created_at <= hi,
                                                   EmailItem.triage.notin_(["ignore", "newsletter"]))))
    handled = Counter(e.account or "mail" for e in mails if e.status != "new")
    still = Counter(e.account or "mail" for e in mails if e.status == "new")
    admin_done = list(s.scalars(select(Task).where(Task.category == "admin", Task.status == "done",
                                                   Task.done_at >= lo, Task.done_at <= hi)))
    slipped = list(s.scalars(select(Task).where(Task.status == "open", Task.deadline >= lo, Task.deadline <= min(hi, now()))))
    missed = s.scalars(select(Block.id).where(Block.result == "missed", Block.start >= lo, Block.start <= hi)).all()
    return {"handled": dict(handled), "still_open": dict(still), "followups_open": len(pipeline.open_waiting(s)),
            "followups_overdue": len(pipeline.overdue_waiting(s, ws + timedelta(days=7))),
            "admin_done": [t.title for t in admin_done], "slipped": [t.title for t in slipped], "missed_blocks": len(missed),
            "gym": garmin.week_gym(s, ws)}
